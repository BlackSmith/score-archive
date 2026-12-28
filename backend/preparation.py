"""Non-destructive page preparation and local metadata OCR."""

import csv
import io
import os
import re
import shutil
import subprocess
import threading

import pymupdf
from PIL import Image, ImageFilter, ImageOps
from pydantic import BaseModel, Field, model_validator

MAX_PIXELS = 40_000_000
OCR_SLOTS = threading.BoundedSemaphore(2)


class PageRecipe(BaseModel):
    page: int = Field(ge=0, le=199)
    rotation: int = 0
    crop: tuple[float, float, float, float] = (0, 0, 1, 1)
    split: float | None = None
    clean: bool = False

    @model_validator(mode="after")
    def valid_geometry(self):
        if self.rotation not in (0, 90, 180, 270):
            raise ValueError("Rotation must be 0, 90, 180, or 270 degrees.")
        left, top, right, bottom = self.crop
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError("Crop must be inside the rotated page.")
        if right - left < .02 or bottom - top < .02:
            raise ValueError("Keep at least 2% of the page in each dimension.")
        if self.split is not None and not .05 <= self.split <= .95:
            raise ValueError("Split must leave at least 5% on either side.")
        return self


class FileRecipe(BaseModel):
    enabled: bool = False
    pages: list[PageRecipe] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def unique_pages(self):
        if len({page.page for page in self.pages}) != len(self.pages):
            raise ValueError("A source page may only have one recipe.")
        return self


def source_image(content: bytes, media_type: str, page: int = 0) -> Image.Image:
    if media_type == "application/pdf":
        with pymupdf.open(stream=content, filetype="pdf") as pdf:
            sheet = pdf[page]
            scale = min(3, 3000 / max(sheet.rect.width, sheet.rect.height))
            pixmap = sheet.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
            return Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples)
    with Image.open(io.BytesIO(content)) as image:
        if image.width * image.height > MAX_PIXELS:
            raise ValueError("Images for preparation must not exceed 40 megapixels.")
        return ImageOps.exif_transpose(image).convert("RGB")


def prepare_page(image: Image.Image, recipe: PageRecipe):
    rotated = image.rotate(-recipe.rotation, expand=True)
    width, height = rotated.size
    left, top, right, bottom = recipe.crop
    cropped = rotated.crop((round(left * width), round(top * height),
                            round(right * width), round(bottom * height)))
    if min(cropped.size) < 2:
        raise ValueError("The crop is too small.")
    parts = [("whole", cropped)]
    if recipe.split is not None:
        cut = max(1, min(cropped.width - 1, round(cropped.width * recipe.split)))
        parts = [
            ("left", cropped.crop((0, 0, cut, cropped.height))),
            ("right", cropped.crop((cut, 0, cropped.width, cropped.height))),
        ]
    for side, part in parts:
        if recipe.clean:
            # Deliberately avoid despeckling: tiny dots may be musical notation.
            part = ImageOps.autocontrast(ImageOps.grayscale(part), cutoff=0)
        output = io.BytesIO()
        part.save(output, "PNG")
        yield side, output.getvalue()


def _profiles(mask: Image.Image):
    """Pixel occupancy per column/row, computed at preview resolution only."""
    columns = list(mask.resize((mask.width, 1), Image.Resampling.BOX).tobytes())
    rows = list(mask.resize((1, mask.height), Image.Resampling.BOX).tobytes())
    return columns, rows


def _paper_crop(image: Image.Image):
    gray = ImageOps.grayscale(image)
    light = gray.point(lambda value: 255 if value >= 190 else 0)
    columns, rows = _profiles(light)
    xs = [i for i, value in enumerate(columns) if value >= 90]
    ys = [i for i, value in enumerate(rows) if value >= 90]
    if not xs or not ys:
        return (0, 0, image.width, image.height)
    box = (xs[0], ys[0], xs[-1] + 1, ys[-1] + 1)
    # Do not mistake a small highlight on a dark/uneven photograph for a page.
    if ((box[2] - box[0]) < image.width * .5
            or (box[3] - box[1]) < image.height * .5):
        return (0, 0, image.width, image.height)
    paper = light.crop(box)
    if sum(paper.histogram()[1:]) / (paper.width * paper.height) < .7:
        return (0, 0, image.width, image.height)
    ink = gray.crop(box).point(lambda value: 255 if value < 170 else 0)
    content = ink.getbbox()
    if content is None:
        return (0, 0, image.width, image.height)
    margin = max(3, round(min(image.size) * .02))
    return (
        max(0, box[0] + content[0] - margin),
        max(0, box[1] + content[1] - margin),
        min(image.width, box[0] + content[2] + margin),
        min(image.height, box[1] + content[3] + margin),
    )


def _staff_strength(image: Image.Image):
    ink = ImageOps.grayscale(image).point(lambda value: 255 if value < 170 else 0)
    # Tolerate slight skew/antialiasing for detection only, never alter output marks.
    ink = ink.filter(ImageFilter.MaxFilter(3))
    columns, rows = _profiles(ink)
    # Several long, thin dark bands are stronger evidence than page aspect ratio.
    horizontal = sum(value >= 85 for value in rows) / len(rows)
    vertical = sum(value >= 85 for value in columns) / len(columns)
    return horizontal, vertical


def _header_rotation(image: Image.Image, executable: str):
    """OSD often mistakes notation for script; compare readable header text instead."""
    scores = {}
    for rotation in (0, 90, 180, 270):
        rotated = image.rotate(-rotation, expand=True)
        header = ImageOps.autocontrast(ImageOps.grayscale(
            rotated.crop((0, 0, rotated.width, max(1, round(rotated.height * .2))))
        ))
        buffer = io.BytesIO()
        header.save(buffer, "PNG")
        result = subprocess.run(
            [executable, "stdin", "stdout", "-l", "eng+ces", "--psm", "11", "tsv"],
            input=buffer.getvalue(), capture_output=True, timeout=2,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
        if result.returncode:
            return None
        score = 0
        for word in csv.DictReader(io.StringIO(
                result.stdout.decode("utf-8", errors="replace")), delimiter="\t"):
            if word.get("level") != "5":
                continue
            letters = sum(char.isalpha() for char in word.get("text", ""))
            confidence = float(word["conf"])
            if letters >= 3 and confidence >= 75:
                score += letters * confidence / 100
        scores[rotation] = score
    ranked = sorted(scores, key=scores.get, reverse=True)
    if scores[ranked[0]] >= 12 and scores[ranked[0]] > scores[ranked[1]] * 1.8:
        return ranked[0]
    return None


def orientation_rotation(image: Image.Image):
    """Use confident OSD/header text, then staff direction, never aspect alone."""
    executable = shutil.which("tesseract")
    if executable and OCR_SLOTS.acquire():
        try:
            buffer = io.BytesIO()
            image.save(buffer, "PNG")
            result = subprocess.run(
                [executable, "stdin", "stdout", "-l", "osd", "--psm", "0"],
                input=buffer.getvalue(), capture_output=True, timeout=5,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
            text = result.stdout.decode("utf-8", errors="replace")
            rotation = re.search(r"Rotate:\s*(0|90|180|270)\b", text)
            confidence = re.search(r"Orientation confidence:\s*([\d.]+)", text)
            if result.returncode == 0 and rotation and confidence and float(confidence[1]) >= 8:
                return int(rotation[1])
            rotation = _header_rotation(image, executable)
            if rotation is not None:
                return rotation
        except (subprocess.TimeoutExpired, OSError):
            pass
        finally:
            OCR_SLOTS.release()
    paper = image.crop(_paper_crop(image))
    horizontal, vertical = _staff_strength(paper)
    return 90 if vertical >= .015 and vertical > horizontal * 3 else 0


def automatic_recipe(image: Image.Image, page: int = 0):
    """Conservative, reproducible photo preparation; originals are never changed."""
    preview = image.copy()
    preview.thumbnail((1200, 1200))
    rotation = orientation_rotation(preview)
    preview = preview.rotate(-rotation, expand=True)
    left, top, right, bottom = _paper_crop(preview)
    crop = (left / preview.width, top / preview.height,
            right / preview.width, bottom / preview.height)
    cropped = preview.crop((left, top, right, bottom))
    split = None
    if cropped.width > cropped.height * 1.15:
        ink = ImageOps.grayscale(cropped).point(lambda value: 255 if value < 170 else 0)
        columns, _ = _profiles(ink)
        # A spread needs an actual gutter and horizontal notation on both pages.
        start, stop = round(cropped.width * .35), round(cropped.width * .65)
        gaps = []
        run = start
        for x in range(start, stop + 1):
            if x < stop and columns[x] <= 3:
                continue
            if x - run >= max(4, cropped.width * .02):
                gaps.append((run, x))
            run = x + 1
        if gaps:
            gap = min(gaps, key=lambda span: abs(sum(span) / 2 - cropped.width / 2))
            cut = round(sum(gap) / 2)
            halves = [cropped.crop((0, 0, cut, cropped.height)),
                      cropped.crop((cut, 0, cropped.width, cropped.height))]
            strengths = [_staff_strength(half) for half in halves]
            if all(horizontal >= .015 and horizontal > vertical * 3
                   for horizontal, vertical in strengths):
                split = cut / cropped.width
    return PageRecipe(page=page, rotation=rotation, crop=crop, split=split, clean=True)


def metadata_from_lines(lines: list[dict], width: int, height: int):
    """Conservative layout heuristics, not a claim of semantic certainty."""
    candidates = []
    for line in lines:
        text = re.sub(r"\s+", " ", line["text"]).strip(" |_:")
        letters = sum(char.isalpha() for char in text)
        if letters < 5 or letters / max(len(text), 1) < .65 or line["confidence"] < 70:
            continue
        if len(text) > 160 or line["top"] > height * .32:
            continue
        words = text.split()
        if len(words) < 2:
            continue
        candidates.append({**line, "text": text})
    if not candidates:
        return {"title": "", "composer": ""}
    # Titles are generally the largest text in the header; the author often sits
    # below or to the right. Musical directions are explicitly excluded.
    directions = re.compile(
        r"^(adagio|allegro|andante|moderato|animated|animato|cantus|soprano|alto|tenor|bass|"
        r"copyright|all rights|arranged|edited|arr\.|ed\.)\b|\brepeat\b", re.I
    )
    candidates = [line for line in candidates if not directions.search(line["text"])]
    if not candidates:
        return {"title": "", "composer": ""}
    # Strong vertical weighting keeps taller note/lyric fragments on the
    # continuation page of a spread from outranking its actual top heading.
    title = max(candidates, key=lambda line:
                line["height"] * line["confidence"] / (1 + line["top"] / max(1, height * .03)))
    authors = [line for line in candidates if line is not title
               and 2 <= len(line["text"].split()) <= 5
               and line["height"] <= title["height"] * 1.25
               and line["top"] <= title["top"] + max(4 * title["height"], height * .1)
               and (line["left"] > width * .4 or line["top"] > title["top"])
               and not re.search(r"\b(repeat|music|words|with|for|piano|choir)\b", line["text"], re.I)]
    if width > height * 1.15 and title.get("right", width) < width * .6:
        # A heading confined to the left half identifies that page's header;
        # do not confuse the right-hand continuation's lyrics with its author.
        authors = [line for line in authors if line["left"] < width * .55]
    author = max(authors, key=lambda line: line["confidence"] - line["top"] / height * 30) if authors else None
    return {"title": title["text"][:300], "composer": author["text"][:300] if author else ""}


def recognize_metadata(content: bytes, *, wait: bool = False):
    executable = shutil.which("tesseract")
    if not executable:
        return {"title": "", "composer": "", "warning": "OCR is unavailable. Install Tesseract or enter metadata manually."}
    image = source_image(content, "image/png")
    image.thumbnail((2600, 3500))
    # Read only the header, avoiding most lyrics and musical notation.
    header = ImageOps.autocontrast(ImageOps.grayscale(image.crop((0, 0, image.width, max(1, round(image.height * .32))))))
    buffer = io.BytesIO()
    header.save(buffer, "PNG")
    if not OCR_SLOTS.acquire(blocking=wait):
        return {"title": "", "composer": "", "warning": "OCR is busy. Try again or enter metadata manually."}
    try:
        result = subprocess.run(
            [executable, "stdin", "stdout", "-l", "eng+ces", "--psm", "11", "tsv"],
            input=buffer.getvalue(), capture_output=True, timeout=20,
            env={**os.environ, "OMP_THREAD_LIMIT": "1"},
        )
    except (subprocess.TimeoutExpired, OSError):
        return {"title": "", "composer": "", "warning": "OCR could not finish. You can enter metadata manually."}
    finally:
        OCR_SLOTS.release()
    if result.returncode:
        return {"title": "", "composer": "", "warning": "OCR could not read this page. You can enter metadata manually."}
    grouped = {}
    for row in csv.DictReader(io.StringIO(result.stdout.decode("utf-8", errors="replace")), delimiter="\t"):
        if row.get("level") != "5" or not row.get("text", "").strip():
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        grouped.setdefault(key, []).append(row)
    lines = []
    for words in grouped.values():
        lines.append({
            "text": " ".join(word["text"] for word in words),
            "left": min(int(word["left"]) for word in words),
            "right": max(int(word["left"]) + int(word["width"]) for word in words),
            "top": min(int(word["top"]) for word in words),
            "height": max(int(word["height"]) for word in words),
            "confidence": sum(float(word["conf"]) for word in words) / len(words),
        })
    values = metadata_from_lines(lines, image.width, image.height)
    return {**values, "warning": "" if values["title"] or values["composer"] else "No header metadata found. Enter it manually."}
