import io
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps
from pydantic import ValidationError

from backend.preparation import (
    PageRecipe, automatic_recipe, metadata_from_lines, orientation_rotation,
    prepare_page, recognize_metadata, source_image, _trim_edge_fragment,
)


def test_geometry_and_split_order():
    image = Image.new("RGB", (200, 100), "red")
    image.paste("blue", (100, 0, 200, 100))
    result = list(prepare_page(image, PageRecipe(page=0, split=.5)))
    assert [side for side, _ in result] == ["left", "right"]
    with Image.open(io.BytesIO(result[0][1])) as left:
        assert left.size == (100, 100)
        assert left.getpixel((20, 20)) == (255, 0, 0)
    with Image.open(io.BytesIO(result[1][1])) as right:
        assert right.getpixel((20, 20)) == (0, 0, 255)
    rotated = list(prepare_page(image, PageRecipe(page=0, rotation=90, crop=(.2, .1, .9, .8))))
    with Image.open(io.BytesIO(rotated[0][1])) as page:
        assert page.size == (70, 140)


@pytest.mark.parametrize("values", [
    {"rotation": 45}, {"crop": (0, 0, 0, 1)}, {"crop": (-.1, 0, 1, 1)},
    {"crop": (0, 0, 1.1, 1)}, {"split": 0}, {"split": float("nan")},
    {"splits": [.5, .4]}, {"splits": [.5, .5]}, {"splits": [float("nan")]},
    {"splits": [.01]}, {"split": .5, "splits": [.3, .7]},
])
def test_invalid_geometry(values):
    with pytest.raises(ValidationError):
        PageRecipe(page=0, **values)


def test_exif_orientation_is_applied_once():
    image = Image.new("RGB", (50, 80), "white")
    exif = image.getexif()
    exif[274] = 6
    data = io.BytesIO()
    image.save(data, "JPEG", exif=exif)
    source = source_image(data.getvalue(), "image/jpeg")
    assert source.size == (80, 50)
    _, prepared = next(prepare_page(source, PageRecipe(page=0)))
    with Image.open(io.BytesIO(prepared)) as result:
        assert result.size == (80, 50)
        assert result.getexif().get(274) is None


def test_gentle_cleaning_preserves_tiny_notation_marks():
    image = Image.new("RGB", (100, 100), "#eeeecc")
    image.putpixel((40, 50), (0, 0, 0))
    _, content = next(prepare_page(image, PageRecipe(page=0, clean=True)))
    with Image.open(io.BytesIO(content)) as result:
        assert result.mode == "L"
        assert result.getpixel((40, 50)) == 0
        assert result.getpixel((41, 50)) >= 254


def test_sharpening_improves_soft_edges_without_resizing_or_erasing_marks():
    image = scan().filter(ImageFilter.GaussianBlur(1))
    image.putpixel((40, 100), (0, 0, 0))
    before = ImageOps.grayscale(image)
    _, content = next(prepare_page(image, PageRecipe(page=0, clean=True, sharpen=True)))
    with Image.open(io.BytesIO(content)) as result:
        assert result.size == image.size
        assert result.getpixel((40, 100)) == 0
        assert result.getpixel((41, 100)) == 255
        # Compare adjacent samples across an existing blurred horizontal edge.
        original_edge = before.getpixel((100, 177)) - before.getpixel((100, 180))
        sharpened_edge = result.getpixel((100, 177)) - result.getpixel((100, 180))
        assert sharpened_edge > original_edge
    _, unchanged = next(prepare_page(image, PageRecipe(page=0)))
    with Image.open(io.BytesIO(unchanged)) as result:
        assert ImageChops.difference(image, result).getbbox() is None


def fragment_pattern(*, left=False, clipped=True, seam=True):
    """Geometric lines only, with a slanted gutter and optional clipped neighbor."""
    image = Image.new("RGB", (900, 1200), "white")
    draw = ImageDraw.Draw(image)
    for top in (160, 400, 700, 980):
        for line in range(5):
            y = top + line * 8
            boundary = 680 + round(y * .05)
            end = boundary - 22 if seam else 899
            draw.line((30, y, end, y), fill="black", width=2)
            if seam:
                draw.line((boundary + 22, y, 899 if clipped else 875, y), fill="black", width=2)
    if seam:
        draw.line((680, 0, 740, 1199), fill="#666666", width=2)
    # A tiny isolated mark near the retained page edge must survive the mask.
    image.putpixel((690, 1050), (0, 0, 0))
    return ImageOps.mirror(image) if left else image


@pytest.mark.parametrize("left", [False, True])
def test_trim_clipped_neighbor_follows_slanted_gutter_and_keeps_real_pixels(left):
    image = fragment_pattern(left=left)
    result = _trim_edge_fragment(image)
    assert 720 <= result.width <= 755
    assert result.height == image.height
    if left:
        # Mirroring back allows the same retained-pixel checks for either edge.
        result = ImageOps.mirror(result)
        image = ImageOps.mirror(image)
    assert result.getpixel((690, 1050)) == (0, 0, 0)
    assert result.getpixel((720, 20)) == (255, 255, 255)
    assert ImageChops.difference(result.crop((0, 0, 660, 1200)),
                                image.crop((0, 0, 660, 1200))).getbbox() is None
    for top in (160, 400, 700, 980):
        for line in range(5):
            y = top + line * 8
            end = 680 + round(y * .05) - 22
            assert result.getpixel((end, y)) == image.getpixel((end, y)) == (0, 0, 0)


@pytest.mark.parametrize("left", [False, True])
def test_trim_preserves_complete_narrow_neighbor_with_blank_outer_margin(left):
    image = fragment_pattern(left=left, clipped=False)
    assert _trim_edge_fragment(image).size == image.size


def test_trim_does_not_infer_fragment_from_aspect_or_continuous_notation():
    for image in (fragment_pattern(seam=False), scan(), scan(spread=True),
                  Image.new("RGB", (900, 1200), "white")):
        assert _trim_edge_fragment(image).size == image.size


def test_fragment_trim_is_opt_in_for_explicit_recipes():
    image = fragment_pattern()
    _, unchanged = next(prepare_page(image, PageRecipe(page=0, clean=True)))
    with Image.open(io.BytesIO(unchanged)) as result:
        assert result.size == image.size
    _, trimmed = next(prepare_page(image, PageRecipe(page=0, trim_fragments=True)))
    with Image.open(io.BytesIO(trimmed)) as result:
        assert 720 <= result.width <= 755


def test_metadata_ignores_large_low_confidence_music_marks_and_lyrics():
    lines = [
        {"text": "NOW IS THE MONTH OF MAYING", "left": 346, "top": 44, "height": 26, "confidence": 95},
        {"text": "THOMAS MORLEY", "left": 898, "top": 126, "height": 17, "confidence": 97},
        {"text": "Animated", "left": 453, "top": 149, "height": 16, "confidence": 96},
        {"text": "F (repeat p)", "left": 506, "top": 161, "height": 44, "confidence": 85},
        {"text": "vs Fer", "left": 218, "top": 213, "height": 54, "confidence": 47},
        {"text": "is the month of", "left": 600, "top": 255, "height": 16, "confidence": 95},
    ]
    assert metadata_from_lines(lines, 1138, 1699) == {
        "title": "NOW IS THE MONTH OF MAYING", "composer": "THOMAS MORLEY"
    }


def test_ocr_missing_engine_is_nonfatal():
    with patch("backend.preparation.shutil.which", return_value=None):
        assert "unavailable" in recognize_metadata(b"")["warning"]


def test_spread_continuation_lyrics_do_not_outrank_left_page_heading():
    lines = [
        {"text": "NOW IS THE MONTH OF MAYING", "left": 346, "right": 1100, "top": 44, "height": 26, "confidence": 95},
        {"text": "THOMAS MORLEY", "left": 898, "right": 1100, "top": 126, "height": 17, "confidence": 92},
        {"text": "Up - on the esy grass.", "left": 1797, "right": 2200, "top": 107, "height": 36, "confidence": 79},
        {"text": "Fa la la", "left": 1800, "right": 2100, "top": 125, "height": 20, "confidence": 97},
        {"text": "is the month of", "left": 600, "right": 740, "top": 255, "height": 16, "confidence": 96},
    ]
    assert metadata_from_lines(lines, 2277, 1699) == {
        "title": "NOW IS THE MONTH OF MAYING", "composer": "THOMAS MORLEY"
    }


def scan(spread=False):
    """Geometric test pattern only; no musical work is reproduced."""
    image = Image.new("RGB", (1200 if spread else 600, 900), "white")
    draw = ImageDraw.Draw(image)
    for offset in ([0, 600] if spread else [0]):
        draw.rectangle((offset + 240, 60, offset + 360, 80), fill="black")
        for top in (180, 400, 620):
            for line in range(5):
                draw.line((offset + 60, top + line * 10,
                           offset + 540, top + line * 10), fill="black", width=2)
    return image


def test_automatic_spread_crop_and_page_order(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = scan(spread=True)
    recipe = automatic_recipe(image)
    assert recipe.rotation == 0
    assert recipe.split == pytest.approx(.5, abs=.01)
    assert 0 < recipe.crop[0] < .05
    assert 0 < recipe.crop[1] < .08
    assert .73 < recipe.crop[3] < 1
    assert recipe.clean
    assert recipe.sharpen
    assert recipe.trim_fragments
    assert recipe.refine_geometry
    assert [side for side, _ in prepare_page(image, recipe)] == ["left", "right"]


def test_automatic_staff_rotation_without_osd(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = scan().rotate(90, expand=True)
    recipe = automatic_recipe(image)
    assert recipe.rotation == 90
    assert recipe.split is None
    with Image.open(io.BytesIO(next(prepare_page(image, recipe))[1])) as page:
        assert page.height > page.width


@pytest.mark.parametrize("color", ["white", "black", "#777777"])
def test_automatic_does_not_split_or_rotate_from_aspect_alone(monkeypatch, color):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    recipe = automatic_recipe(Image.new("RGB", (1200, 800), color))
    assert recipe.rotation == 0
    assert recipe.split is None
    assert recipe.crop == (0, 0, 1, 1)


def test_landscape_single_page_with_continuous_lines_is_not_split(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = Image.new("RGB", (1200, 800), "white")
    draw = ImageDraw.Draw(image)
    for y in range(100, 700, 20):
        draw.line((50, y, 1150, y), fill="black", width=2)
    assert automatic_recipe(image).split is None


def test_automatic_crop_removes_dark_backdrop_but_keeps_all_content(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = Image.new("RGB", (800, 1100), "#222222")
    image.paste(scan(), (100, 100))
    recipe = automatic_recipe(image)
    left, top, right, bottom = recipe.crop
    assert 100 < left * 800 < 160
    assert 100 < top * 1100 < 160
    assert 640 < right * 800 < 700
    assert 760 < bottom * 1100 < 1000


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_osd_uses_only_confident_successful_rotation(monkeypatch, rotation):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=(
            f"Rotate: {rotation}\nOrientation confidence: 12.5\n".encode()
        ))

    monkeypatch.setattr("backend.preparation.subprocess.run", run)
    assert orientation_rotation(scan()) == rotation
    assert calls[0][1]["timeout"] == 5
    assert calls[0][0][-3:] == ["osd", "--psm", "0"]


@pytest.mark.parametrize("failure", ["timeout", "error", "low-confidence", "missing-fields"])
def test_osd_failure_keeps_staff_fallback_and_releases_slot(monkeypatch, failure):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")

    def run(command, **kwargs):
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, 5)
        if failure == "error":
            raise OSError("Engine failed")
        return SimpleNamespace(returncode=0, stdout=(
            b"Rotate: 180\nOrientation confidence: 1.0\n"
            if failure == "low-confidence" else b""
        ))

    monkeypatch.setattr("backend.preparation.subprocess.run", run)
    # More than the semaphore capacity: failed OSD must not consume slots forever.
    for _ in range(3):
        assert orientation_rotation(scan().rotate(90, expand=True)) == 90


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_header_readability_resolves_low_confidence_osd(monkeypatch, rotation):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")
    tested = []

    def run(command, **kwargs):
        if command[-1] == "0":
            return SimpleNamespace(returncode=0, stdout=b"Rotate: 0\nOrientation confidence: 1.0\n")
        tested.append(kwargs["input"])
        candidate = (len(tested) - 1) * 90
        text = "Example Header" if candidate == rotation else "xyz"
        confidence = 95 if candidate == rotation else 30
        return SimpleNamespace(returncode=0, stdout=(
            f"level\tconf\ttext\n5\t{confidence}\t{text}\n".encode()
        ))

    monkeypatch.setattr("backend.preparation.subprocess.run", run)
    assert orientation_rotation(scan()) == rotation
    assert len(tested) == 4


def test_ambiguous_header_does_not_override_original_orientation(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")

    def run(command, **kwargs):
        return SimpleNamespace(returncode=0, stdout=(
            b"Rotate: 180\nOrientation confidence: 1.0\n"
            if command[-1] == "0"
            else b"level\tconf\ttext\n5\t95\tExample Header\n"
        ))

    monkeypatch.setattr("backend.preparation.subprocess.run", run)
    assert orientation_rotation(scan()) == 0


@pytest.mark.parametrize("wait", [False, True])
def test_metadata_slot_policy_preserves_nonblocking_preview_and_waiting_import(monkeypatch, wait):
    acquired = []
    released = []
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")
    monkeypatch.setattr("backend.preparation.OCR_SLOTS", SimpleNamespace(
        acquire=lambda **kwargs: acquired.append(kwargs) or True,
        release=lambda: released.append(True),
    ))
    monkeypatch.setattr("backend.preparation.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=b"level\tconf\ttext\n"))
    content = io.BytesIO()
    scan().save(content, "PNG")
    recognize_metadata(content.getvalue(), wait=wait)
    assert acquired == [{"blocking": wait}]
    assert released == [True]


def test_multiple_splits_preserve_pixels_and_reading_order():
    image = Image.new("RGB", (400, 200), "white")
    for index, color in enumerate(["red", "green", "blue", "yellow"]):
        image.paste(color, (index * 100, 0, (index + 1) * 100, 200))
    result = list(prepare_page(image, PageRecipe(page=0, splits=[.25, .5, .75])))
    assert [side for side, _ in result] == ["part-1", "part-2", "part-3", "part-4"]
    for index, (_, content) in enumerate(result):
        with Image.open(io.BytesIO(content)) as part:
            assert part.size == (100, 200)
            assert part.getpixel((50, 100)) == image.getpixel((index * 100 + 50, 100))


def test_shaded_multi_sheet_photo_rotates_crops_and_splits_without_osd(monkeypatch):
    from PIL import ImageEnhance
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    paper = Image.new("RGB", (1800, 900), "white")
    for index in range(3):
        paper.paste(scan(), (index * 600, 0))
    paper = ImageEnhance.Brightness(paper).enhance(.6)
    photo = Image.new("RGB", (2000, 1300), "#222222")
    photo.paste(paper, (100, 200))
    rotated = photo.rotate(90, expand=True)
    recipe = automatic_recipe(rotated)
    assert recipe.rotation == 90
    assert len(recipe.splits) == 2
    assert recipe.crop[0] > 0 and recipe.crop[1] > 0
    assert [side for side, _ in prepare_page(rotated, recipe)] == ["part-1", "part-2", "part-3"]


def test_partial_author_at_page_edge_is_not_guessed():
    lines = [
        {"text": "EXAMPLE HEADER", "left": 200, "right": 700, "top": 30, "height": 40, "confidence": 96},
        {"text": "Example Writ", "left": 900, "right": 999, "top": 80, "height": 15, "confidence": 90},
    ]
    assert metadata_from_lines(lines, 1000, 1500) == {"title": "EXAMPLE HEADER", "composer": ""}


def test_low_confidence_tall_logo_is_excluded_from_metadata_line(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/usr/bin/tesseract")
    tsv = (
        "level\tblock_num\tpar_num\tline_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t10\t30\t50\t67\t61\toe\n"
        "5\t1\t1\t1\t100\t30\t200\t39\t96\tEXAMPLE\n"
        "5\t1\t1\t1\t310\t30\t200\t42\t96\tHEADER\n"
    )
    monkeypatch.setattr("backend.preparation.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=tsv.encode()))
    buffer = io.BytesIO()
    Image.new("RGB", (1000, 1500), "white").save(buffer, "PNG")
    result = recognize_metadata(buffer.getvalue())
    assert result["title"] == "EXAMPLE HEADER"
    assert result["composer"] == ""
    assert "Composer" in result["warning"]
