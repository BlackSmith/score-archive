"""Non-destructive page preparation and local metadata OCR."""

import csv
import io
import os
import re
import shutil
import subprocess
import threading
from math import ceil, floor
from statistics import median, pvariance

import pymupdf
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from pydantic import BaseModel, Field, model_validator

MAX_PIXELS = 40_000_000
OCR_SLOTS = threading.BoundedSemaphore(2)


class PageRecipe(BaseModel):
    page: int = Field(ge=0, le=199)
    rotation: int = 0
    crop: tuple[float, float, float, float] = (0, 0, 1, 1)
    split: float | None = None
    splits: list[float] = Field(default_factory=list, max_length=7)
    clean: bool = False
    sharpen: bool = False
    trim_fragments: bool = False
    refine_geometry: bool = False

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
        if self.split is not None and self.splits:
            raise ValueError("Use either a legacy split or multiple splits, not both.")
        edges = [0, *self.splits, 1]
        if any(not .02 <= right - left <= 1 for left, right in zip(edges, edges[1:])):
            raise ValueError("Splits must be ordered and leave at least 2% for each part.")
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
    cuts = [recipe.split] if recipe.split is not None else recipe.splits
    if cuts:
        edges = [0, *(round(cropped.width * cut) for cut in cuts), cropped.width]
        if any(right <= left for left, right in zip(edges, edges[1:])):
            raise ValueError("Split parts must contain at least one pixel.")
        sides = ["left", "right"] if len(cuts) == 1 else [f"part-{i + 1}" for i in range(len(edges) - 1)]
        parts = [(side, cropped.crop((left, 0, right, cropped.height)))
                 for side, left, right in zip(sides, edges, edges[1:])]
    for side, part in parts:
        if recipe.trim_fragments:
            part = _trim_edge_fragment(part)
        if recipe.refine_geometry:
            part = _refine_page(part)
        if recipe.clean:
            # Deliberately avoid despeckling: tiny dots may be musical notation.
            part = ImageOps.autocontrast(ImageOps.grayscale(part), cutoff=0)
        if recipe.sharpen:
            part = part.filter(ImageFilter.UnsharpMask(radius=1, percent=70, threshold=3))
        output = io.BytesIO()
        part.save(output, "PNG")
        yield side, output.getvalue()


def _profiles(mask: Image.Image):
    """Pixel occupancy per column/row, computed at preview resolution only."""
    columns = list(mask.resize((mask.width, 1), Image.Resampling.BOX).tobytes())
    rows = list(mask.resize((1, mask.height), Image.Resampling.BOX).tobytes())
    return columns, rows


def _threshold(image: Image.Image):
    """Otsu separation tolerates shaded paper without relying on fixed whiteness."""
    histogram = ImageOps.grayscale(image).histogram()
    total = sum(histogram)
    weighted = sum(index * count for index, count in enumerate(histogram))
    weight, moment, best, threshold = 0, 0, -1, 0
    for index, count in enumerate(histogram):
        weight += count
        moment += index * count
        if not weight or weight == total:
            continue
        score = weight * (total - weight) * (moment / weight - (weighted - moment) / (total - weight)) ** 2
        if score > best:
            best, threshold = score, index
    return threshold


def _ink(image: Image.Image):
    gray = ImageOps.grayscale(image)
    # Local darkness, rather than a global threshold, separates fine notation
    # from gradual lighting/shadows on a photographed sheet. Detection only.
    background = gray.filter(ImageFilter.BoxBlur(5))
    contrast = ImageChops.subtract(background, gray)
    return contrast.point(lambda value: 255 if value >= 12 else 0)


def _paper_crop(image: Image.Image):
    gray = ImageOps.grayscale(image)
    low, high = gray.getextrema()
    if high - low < 40:
        return (0, 0, image.width, image.height)
    threshold = _threshold(gray)
    light = gray.point(lambda value: 255 if value > threshold else 0)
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
    ink = _ink(gray.crop(box))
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
    # Safety padding around detected paper can contain the dark desk. Exclude it
    # from evidence only, not from saved pages or their small musical marks.
    width, height = image.size
    image = image.crop((round(width * .04), round(height * .06),
                        max(round(width * .96), round(width * .04) + 1),
                        max(round(height * .94), round(height * .06) + 1)))
    ink = _ink(image)
    # Tolerate slight skew/antialiasing for detection only, never alter output marks.
    ink = ink.filter(ImageFilter.MaxFilter(3))
    columns, rows = _profiles(ink)
    # Notation creates sharp row peaks, not merely a large dark-pixel count.
    # Variance remains directional even on dense/shaded photographs.
    horizontal = pvariance(rows) / (255 * 255)
    vertical = pvariance(columns) / (255 * 255)
    return horizontal, vertical


def _header_rotation(image: Image.Image, executable: str, rotations=(0, 90, 180, 270)):
    """OSD often mistakes notation for script; compare readable header text instead."""
    scores = {}
    for rotation in rotations:
        rotated = image.rotate(-rotation, expand=True)
        header = ImageOps.autocontrast(ImageOps.grayscale(
            rotated.crop((0, 0, rotated.width, max(1, round(rotated.height * .5))))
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
    paper = image.crop(_paper_crop(image))
    if executable and OCR_SLOTS.acquire():
        try:
            buffer = io.BytesIO()
            paper.save(buffer, "PNG")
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
            rotation = _header_rotation(paper, executable)
            if rotation is not None:
                return rotation
        except (subprocess.TimeoutExpired, OSError):
            pass
        finally:
            OCR_SLOTS.release()
    horizontal, vertical = _staff_strength(paper)
    return 90 if vertical >= .015 and vertical > horizontal * 3 else 0


def _page_splits(image: Image.Image):
    """Find up to eight side-by-side sheets from genuine gutters and notation."""
    if image.width <= image.height * 1.15:
        return []
    analysis = image.crop((0, round(image.height * .06), image.width, round(image.height * .94)))
    ink = _ink(analysis)
    columns, _ = _profiles(ink)
    gap_limit = max(2, min(12, median(columns) * .35))
    gaps = []
    start = None
    for x, value in enumerate([*columns, 255]):
        if value <= gap_limit:
            if start is None:
                start = x
        elif start is not None:
            if x - start >= max(3, round(image.height * .004)):
                cut = round((start + x) / 2)
                if image.height * .3 < cut < image.width - image.height * .3:
                    gaps.append(cut)
            start = None
    # Never infer page boundaries from width alone. Every resulting part must
    # contain horizontal notation, with enough width to avoid tiny false fragments.
    accepted = []
    left = 0
    for cut in gaps:
        if len(accepted) == 7 or cut - left < image.height * .3:
            continue
        part = image.crop((left, 0, cut, image.height))
        horizontal, vertical = _staff_strength(part)
        if horizontal >= .015 and horizontal > vertical * 2:
            accepted.append(cut)
            left = cut
    while accepted:
        horizontal, vertical = _staff_strength(image.crop((accepted[-1], 0, image.width, image.height)))
        if horizontal >= .015 and horizontal > vertical * 2:
            break
        accepted.pop()
    return [cut / image.width for cut in accepted]


def _trim_edge_fragment(image: Image.Image):
    """Remove only narrow, edge-clipped neighbors separated by a slanted gutter."""
    preview = image.copy()
    preview.thumbnail((1200, 1200))
    width, height = preview.size
    if height < 200 or not .55 <= width / height <= 1.15:
        return image
    horizontal, vertical = _staff_strength(preview)
    if horizontal < .015 or horizontal <= vertical * 2:
        return image
    top, bottom = round(height * .1), round(height * .9)
    ink = _ink(preview).crop((0, top, width, bottom))
    radius = max(2, round(height * .012))
    best = None
    for step in range(-10, 11):
        slope = step / 100
        aligned = ink.transform(ink.size, Image.Transform.AFFINE,
                                (1, slope, -slope * ink.height / 2, 0, 1, 0))
        columns, _ = _profiles(aligned)
        totals = [0]
        for value in columns:
            totals.append(totals[-1] + value)
        for x in range(round(height * .12), width - round(height * .12)):
            fragment, main = min(x, width - x), max(x, width - x)
            if fragment > height * .34 or main < height * .45 or fragment > main * .55:
                continue
            score = (totals[x + radius + 1] - totals[x - radius]) / (2 * radius + 1)
            if score > 20 or (best and score >= best[0]):
                continue
            # A gutter must be much quieter than the notation on both sides.
            adjacent = min(median(columns[max(0, x - round(height * .1)):x - radius]),
                           median(columns[x + radius + 1:min(width, x + round(height * .1))]))
            if score >= adjacent * .6:
                continue
            best = (score, x, slope)
    if best is None:
        return image
    _, x, slope = best
    remove_left = x < width / 2
    fragment_box = (0, 0, x, height) if remove_left else (x, 0, width, height)
    horizontal, vertical = _staff_strength(preview.crop(fragment_box))
    if horizontal < .015 or horizontal <= vertical * 2:
        return image
    main_box = (x, 0, width, height) if remove_left else (0, 0, x, height)
    horizontal, vertical = _staff_strength(preview.crop(main_box))
    if horizontal < .015 or horizontal <= vertical * 2:
        return image
    # Real complete sheets have a blank outside margin. Require ink clipped at the
    # photograph edge, not just a narrow page/aspect ratio or an internal column.
    edge = ink.crop((0, 0, radius, ink.height) if remove_left
                    else (width - radius, 0, width, ink.height))
    _, rows = _profiles(edge)
    if sum(value >= 80 for value in rows) < len(rows) * .03:
        return image
    scale_x = image.width / width
    top_x = round((x - slope * (top + bottom) / 2) * scale_x)
    bottom_x = round((x + slope * (height - (top + bottom) / 2)) * scale_x)
    # Whiten only the discarded neighbor and crop its bounding rectangle. Do not
    # deskew/resample the retained page or invent notes hidden outside the photo.
    output = image.copy()
    draw = ImageDraw.Draw(output)
    if remove_left:
        draw.polygon([(0, 0), (top_x - 1, 0), (bottom_x - 1, image.height), (0, image.height)], fill="white")
        return output.crop((min(top_x, bottom_x), 0, image.width, image.height))
    draw.polygon([(top_x, 0), (image.width, 0), (image.width, image.height), (bottom_x, image.height)], fill="white")
    return output.crop((0, 0, max(top_x, bottom_x), image.height))


def _deskew_angle(image: Image.Image):
    """Estimate a small correction from repeated, agreeing horizontal ink peaks."""
    preview = image.copy()
    preview.thumbnail((1200, 1200))
    width, height = preview.size
    if min(width, height) < 200:
        return 0
    ink = _ink(preview.crop((round(width * .06), round(height * .1),
                             round(width * .94), round(height * .9))))
    box = (round(ink.width * .08), round(ink.height * .08),
           round(ink.width * .92), round(ink.height * .92))
    scores, bands, profiles = {}, {}, {}

    def measure(angle):
        aligned = ink.rotate(angle, resample=Image.Resampling.NEAREST, fillcolor=0).crop(box)
        _, rows = _profiles(aligned)
        size = len(rows) // 3
        scores[angle] = pvariance(rows) / (255 * 255)
        bands[angle] = [pvariance(rows[i * size:(i + 1) * size]) / (255 * 255) for i in range(3)]
        profiles[angle] = rows

    coarse = [step / 4 for step in range(-20, 21)]
    for angle in coarse:
        measure(angle)
    best = max(scores, key=scores.get)
    if abs(best) == 5:
        return 0  # An optimum outside the supported range must not be guessed.
    votes = [max(coarse, key=lambda angle: bands[angle][i]) for i in range(3)]
    if sum(abs(angle - best) <= .75 for angle in votes) < 2:
        return 0
    for step in range(-4, 5):
        measure(round(best + step * .05, 2))
    best = max(scores, key=scores.get)
    if abs(best) < .2 or scores[best] < max(.008, scores[0] * 1.12):
        return 0
    # A border, broad dark block, or a single rule is not enough staff evidence.
    rows = profiles[best]
    threshold = max(40, median(rows) + 30)
    runs, start = 0, None
    for y, value in enumerate([*rows, 0]):
        if value >= threshold:
            if start is None:
                start = y
        elif start is not None:
            runs += y - start <= max(3, len(rows) * .02)
            start = None
    return best if runs >= 8 else 0


def _refined_crop(image: Image.Image, valid: Image.Image):
    """Find paper again without mistaking rotation's white corners for the page."""
    gray = ImageOps.grayscale(image)
    low, high = gray.getextrema()
    if high - low < 40:
        return (0, 0, image.width, image.height)
    threshold = _threshold(gray)
    light = ImageChops.multiply(gray.point(lambda value: 255 if value > threshold else 0), valid)
    width, height = image.size
    columns, _ = _profiles(light.crop((0, round(height * .1), width, round(height * .9))))
    _, rows = _profiles(light.crop((round(width * .1), 0, round(width * .9), height)))
    xs = [x for x, value in enumerate(columns) if value >= 180]
    ys = [y for y, value in enumerate(rows) if value >= 180]
    if (not xs or not ys or xs[-1] - xs[0] < width * .5 or ys[-1] - ys[0] < height * .5):
        return (0, 0, width, height)
    margin = max(3, round(min(width, height) * .02))
    box = (max(0, xs[0] - margin), max(0, ys[0] - margin),
           min(width, xs[-1] + 1 + margin), min(height, ys[-1] + 1 + margin))
    left, top, right, bottom = _paper_crop(image.crop(box))
    return (box[0] + left, box[1] + top, box[0] + right, box[1] + bottom)


def _refine_page(image: Image.Image):
    """Recheck each retained page, deskew once at full resolution, then recrop."""
    if min(image.size) < 200:
        return image
    preview = image.copy()
    preview.thumbnail((1600, 1600))
    executable = shutil.which("tesseract")
    rotation = 0
    if executable and OCR_SLOTS.acquire():
        try:
            rotation = _header_rotation(preview, executable, rotations=(0, 180)) or 0
        except (subprocess.TimeoutExpired, OSError):
            pass
        finally:
            OCR_SLOTS.release()
    if rotation:
        image = image.rotate(-rotation, expand=True)
    angle = _deskew_angle(image)
    valid = Image.new("L", image.size, 255)
    if angle:
        image = image.rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
        valid = valid.rotate(angle, expand=True, fillcolor=0)
    preview = image.copy()
    preview.thumbnail((1600, 1600))
    box = _refined_crop(preview, valid.resize(preview.size, Image.Resampling.NEAREST))
    # Round outward so preview-to-source scaling cannot shave off boundary pixels.
    return image.crop((floor(box[0] * image.width / preview.width), floor(box[1] * image.height / preview.height),
                       ceil(box[2] * image.width / preview.width), ceil(box[3] * image.height / preview.height)))


def automatic_recipe(image: Image.Image, page: int = 0):
    """Conservative, reproducible photo preparation; originals are never changed."""
    preview = image.copy()
    preview.thumbnail((1600, 1600))
    rotation = orientation_rotation(preview)
    preview = preview.rotate(-rotation, expand=True)
    left, top, right, bottom = _paper_crop(preview)
    crop = (left / preview.width, top / preview.height,
            right / preview.width, bottom / preview.height)
    cropped = preview.crop((left, top, right, bottom))
    splits = _page_splits(cropped)
    legacy_split = len(splits) == 1 and .05 <= splits[0] <= .95
    return PageRecipe(page=page, rotation=rotation, crop=crop,
                      split=splits[0] if legacy_split else None,
                      splits=[] if legacy_split else splits, clean=True, sharpen=True, trim_fragments=True,
                      refine_geometry=True)


def metadata_from_lines(lines: list[dict], width: int, height: int):
    """Conservative layout heuristics, not a claim of semantic certainty."""
    candidates = []
    for line in lines:
        text = re.sub(r"\s+", " ", line["text"]).strip(" |_:")
        text = re.sub(r"^[^\w]*\s+", "", text)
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
                and line.get("right", width * .98) < width * .99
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
        typical_height = median(int(word["height"]) for word in words)
        words = [word for word in words if not (
            float(word["conf"]) < 70
            and sum(char.isalpha() for char in word["text"]) < 3
            and int(word["height"]) > typical_height * 1.4
        )]
        if not words:
            continue
        lines.append({
            "text": " ".join(word["text"] for word in words),
            "left": min(int(word["left"]) for word in words),
            "right": max(int(word["left"]) + int(word["width"]) for word in words),
            "top": min(int(word["top"]) for word in words),
            "height": max(int(word["height"]) for word in words),
            "confidence": sum(float(word["conf"]) for word in words) / len(words),
        })
    values = metadata_from_lines(lines, image.width, image.height)
    if not values["title"] and not values["composer"]:
        warning = "No header metadata found. Enter it manually."
    elif not values["composer"]:
        warning = "Composer could not be confidently read. Review the metadata."
    else:
        warning = ""
    return {**values, "warning": warning}
