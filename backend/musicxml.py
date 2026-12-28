"""Local, opt-in Audiveris conversion; never synthesize missing musical material."""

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
from defusedxml.ElementTree import fromstring
from defusedxml.common import DefusedXmlException

MAX_XML = 10 * 1024 * 1024
MAX_SCORES = 20
MAX_OMR_PAGES = 50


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
        with pymupdf.open() as pdf:
            for path in pages:
                with pymupdf.open(path) as image:
                    rect = image[0].rect
                    sheet = pdf.new_page(width=rect.width, height=rect.height)
                    sheet.insert_image(sheet.rect, filename=str(path))
            pdf.save(input_path)
        args = [command, "-batch", "-transcribe", "-export",
                "-constant", "org.audiveris.omr.text.Language.defaultSpecification=eng+ces",
                "-output", str(output), "--", str(input_path)]
        env = {**os.environ, "JAVA_TOOL_OPTIONS":
               os.environ.get("OMR_JAVA_OPTIONS", "-Xmx2g -Djava.awt.headless=true -Dsun.java2d.uiScale=1")}
        try:
            with subprocess.Popen(args, cwd=area, env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  start_new_session=True) as process:
                try:
                    result = process.wait(timeout=600)
                except subprocess.TimeoutExpired as exc:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                    raise ConversionError("MusicXML conversion timed out after ten minutes.") from exc
            if result:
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
