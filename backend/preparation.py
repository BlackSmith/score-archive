"""Non-destructive page preparation and local metadata OCR."""

import csv
import io
import os
import re
import shutil
import subprocess
import threading

import pymupdf
from PIL import Image, ImageOps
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


def recognize_metadata(content: bytes):
    executable = shutil.which("tesseract")
    if not executable:
        return {"title": "", "composer": "", "warning": "OCR is unavailable. Install Tesseract or enter metadata manually."}
    image = source_image(content, "image/png")
    image.thumbnail((2600, 3500))
    # Read only the header, avoiding most lyrics and musical notation.
    header = ImageOps.autocontrast(ImageOps.grayscale(image.crop((0, 0, image.width, max(1, round(image.height * .32))))))
    buffer = io.BytesIO()
    header.save(buffer, "PNG")
    if not OCR_SLOTS.acquire(blocking=False):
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
