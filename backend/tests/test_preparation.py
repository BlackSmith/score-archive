import io
from unittest.mock import patch

import pytest
from PIL import Image
from pydantic import ValidationError

from backend.preparation import PageRecipe, metadata_from_lines, prepare_page, recognize_metadata, source_image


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
