"""Local, opt-in Audiveris conversion; never synthesize missing musical material."""

import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as XML

import pymupdf
from PIL import Image
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

MAX_XML = 10 * 1024 * 1024
MAX_SCORES = 20
MAX_OMR_PAGES = 50
PDF_DPI = 300
MAX_RENDER_PIXELS = 18_000_000


class ConversionError(ValueError):
    pass


def executable():
    return shutil.which(os.environ.get("AUDIVERIS_PATH", "audiveris"))


def normalize_musicxml(content: bytes):
    """Validate a bounded score; remove DTDs and external rendering resources."""
    if not content or len(content) > MAX_XML:
        raise ConversionError("MusicXML output is empty or exceeds 10 MB.")
    try:
        root = fromstring(content, forbid_entities=True, forbid_external=True)
    except (XML.ParseError, DefusedXmlException, ValueError) as exc:
        raise ConversionError("The converter returned unsafe or invalid MusicXML.") from exc
    if root.tag != "score-partwise":
        raise ConversionError("Only partwise MusicXML scores are supported.")
    if root.find("part-list") is None or not root.findall("part/measure/note"):
        raise ConversionError("No readable musical notation was found in the conversion.")
    stack = [(root, 0)]
    count = 0
    while stack:
        node, depth = stack.pop()
        count += 1
        if count > 200_000 or depth > 64:
            raise ConversionError("MusicXML output is too complex.")
        for child in list(node):
            # Rendering must not fetch images, linked scores, or other remote data.
            if child.tag in ("image", "credit-image", "link", "opus"):
                node.remove(child)
            else:
                stack.append((child, depth + 1))
    return XML.tostring(root, encoding="utf-8", xml_declaration=True)


def read_export(path: Path):
    if path.stat().st_size > MAX_XML:
        raise ConversionError("MusicXML export exceeds 10 MB.")
    if path.suffix.lower() != ".mxl":
        return normalize_musicxml(path.read_bytes())
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if (len(entries) > 64 or sum(entry.file_size for entry in entries) > MAX_XML * 2
                    or len({entry.filename for entry in entries}) != len(entries)):
                raise ConversionError("Compressed MusicXML exceeds safety limits.")
            for entry in entries:
                name = PurePosixPath(entry.filename)
                if name.is_absolute() or ".." in name.parts or "\\" in entry.filename or entry.flag_bits & 1:
                    raise ConversionError("Unsafe compressed MusicXML archive.")
            container = archive.getinfo("META-INF/container.xml")
            if container.file_size > 64 * 1024:
                raise ConversionError("MusicXML container is too large.")
            root = fromstring(archive.read(container), forbid_entities=True, forbid_external=True)
            files = [node.get("full-path") for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "rootfile"]
            if len(files) != 1 or not files[0]:
                raise ConversionError("MusicXML must contain exactly one root score.")
            score = archive.getinfo(files[0])
            if score.file_size > MAX_XML:
                raise ConversionError("MusicXML score exceeds 10 MB.")
            return normalize_musicxml(archive.read(score))
    except (zipfile.BadZipFile, KeyError, XML.ParseError, DefusedXmlException, RuntimeError) as exc:
        raise ConversionError("Invalid compressed MusicXML export.") from exc


def _write_book(pages: list[Path], destination: Path):
    """Keep 300-DPI PDF rasterization within Audiveris' 20-megapixel limit."""
    with pymupdf.open() as pdf:
        for path in pages:
            with Image.open(path) as image:
                width, height = image.size
            scale = min(1, (MAX_RENDER_PIXELS / (width * height)) ** .5)
            # PDF dimensions are points, not pixels. Using image[0].rect imports
            # PNG DPI metadata (often 96), causing 3.125x enlargement at 300 DPI.
            sheet = pdf.new_page(width=width * scale * 72 / PDF_DPI,
                                 height=height * scale * 72 / PDF_DPI)
            sheet.insert_image(sheet.rect, filename=str(path))
        pdf.save(destination)


def _report_failure(log, result):
    """Log only a bounded diagnostic tail; do not expose engine traces to clients."""
    log.seek(0, os.SEEK_END)
    log.seek(max(0, log.tell() - 16 * 1024))
    tail = log.read().decode("utf-8", errors="replace")
    logging.getLogger(__name__).warning("Audiveris failed (%s). Output tail:\n%s", result, tail)
    return tail


def convert(pages: list[Path], workspace: Path):
    """Convert one ordered document; return every exported movement, or fail fully."""
    command = executable()
    if not command:
        raise ConversionError("Audiveris is not installed on this server.")
    if not 1 <= len(pages) <= MAX_OMR_PAGES:
        raise ConversionError("MusicXML conversion supports 1–50 prepared pages.")
    with tempfile.TemporaryDirectory(prefix="musicxml-", dir=workspace) as directory:
        area = Path(directory)
        input_path = area / "score.pdf"
        output = area / "output"
        output.mkdir()
        # A single PDF book keeps the prepared reading order and voices across pages.
        _write_book(pages, input_path)
        args = [command, "-batch", "-transcribe", "-export",
                "-constant", "org.audiveris.omr.text.Language.defaultSpecification=eng+ces",
                "-constant", "org.audiveris.omr.image.AdaptiveDescriptor.meanCoeff=0.8",
                "-output", str(output), "--", str(input_path)]
        env = {**os.environ, "JAVA_TOOL_OPTIONS":
               os.environ.get("OMR_JAVA_OPTIONS", "-Xmx2g -Djava.awt.headless=true -Dsun.java2d.uiScale=1")}
        if os.environ.get("OMR_TESSDATA_PREFIX"):
            env["TESSDATA_PREFIX"] = os.environ["OMR_TESSDATA_PREFIX"]
        try:
            with tempfile.TemporaryFile(dir=area) as log:
                with subprocess.Popen(args, cwd=area, env=env, stdin=subprocess.DEVNULL,
                                      stdout=log, stderr=subprocess.STDOUT,
                                      start_new_session=True) as process:
                    try:
                        result = process.wait(timeout=600)
                    except subprocess.TimeoutExpired as exc:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait()
                        _report_failure(log, "timeout")
                        raise ConversionError("MusicXML conversion timed out after ten minutes.") from exc
                if result:
                    tail = _report_failure(log, result)
                    if "OutOfMemoryError" in tail:
                        raise ConversionError("Audiveris ran out of memory. Prepared pages were kept.")
                    if "too low interline" in tail:
                        raise ConversionError("Staff lines are too small for reliable recognition. Use a higher-resolution image. Prepared pages were kept.")
                    if "No regularly spaced lines found" in tail:
                        raise ConversionError("Audiveris could not detect regular staff lines. Review the prepared images.")
                    if "NullPointerException" in tail or "Denominator is zero" in tail:
                        raise ConversionError("Audiveris failed while recognizing notation on one or more pages. Manual correction may be needed. Prepared pages were kept.")
                    raise ConversionError("Audiveris could not transcribe this document. Prepared pages were kept.")
        except OSError as exc:
            raise ConversionError("Audiveris could not be started on this server.") from exc
        paths = sorted((path for path in output.rglob("*")
                        if path.is_file() and path.suffix.lower() in (".mxl", ".xml", ".musicxml")),
                       key=lambda path: [int(part) if part.isdigit() else part
                                         for part in re.split(r"(\d+)", str(path))])
        if not paths or len(paths) > MAX_SCORES:
            raise ConversionError("Audiveris did not return a supported set of MusicXML scores.")
        scores = [read_export(path) for path in paths]
        if sum(map(len, scores)) > MAX_XML * 2:
            raise ConversionError("MusicXML exports exceed 20 MB.")
        return scores
