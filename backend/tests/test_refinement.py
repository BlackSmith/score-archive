import io
import json
import random
import subprocess
from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageDraw

from backend.preparation import PageRecipe, _deskew_angle, _header_rotation, _refine_page, prepare_page
from backend.tests.test_api import client
from backend.tests.test_preparation import scan


@pytest.mark.parametrize("angle", [-4.25, -2, 2.25, 4])
def test_fine_angle_tracks_both_directions(angle):
    image = scan().rotate(angle, expand=True, resample=Image.Resampling.BICUBIC, fillcolor="white")
    assert _deskew_angle(image) == pytest.approx(-angle, abs=.15)


def test_refinement_straightens_and_recrops_with_small_margin_marks(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = scan()
    draw = ImageDraw.Draw(image)
    # Distinct geometric marks exercise all page corners, without reproducing music.
    colors = ["red", "green", "blue", "purple"]
    for (x, y), color in zip([(25, 25), (575, 25), (25, 875), (575, 875)], colors):
        draw.rectangle((x, y, x + 2, y + 2), fill=color)
    tilted = image.rotate(3, expand=True, resample=Image.Resampling.BICUBIC, fillcolor="white")
    source = tilted.copy()
    result = _refine_page(tilted)
    assert _deskew_angle(result) == 0
    assert result.width < tilted.width and result.height < tilted.height
    pixels = list(result.get_flattened_data())
    assert any(r > 160 and g < 50 and b < 50 for r, g, b in pixels)
    assert any(g > 70 and r < 50 and b < 50 for r, g, b in pixels)
    assert any(b > 160 and r < 50 and g < 50 for r, g, b in pixels)
    assert any(r > 75 and b > 75 and g < 40 for r, g, b in pixels)
    assert ImageChops.difference(tilted, source).getbbox() is None


def test_final_crop_ignores_rotation_fill_and_preserves_a_small_mark(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    photo = Image.new("RGB", (800, 1100), "#222222")
    paper = scan()
    paper.putpixel((90, 40), (255, 0, 0))
    photo.paste(paper, (100, 100))
    result = _refine_page(photo)
    assert result.width < 700 and result.height < 1000
    assert (255, 0, 0) in result.get_flattened_data()


def test_blank_noise_single_rule_and_out_of_range_are_not_rotated(monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    noise = Image.frombytes("L", (600, 900), random.Random(42).randbytes(600 * 900)).convert("RGB")
    rule = Image.new("RGB", (600, 900), "white")
    ImageDraw.Draw(rule).rectangle((30, 200, 570, 230), fill="black")
    rule = rule.rotate(3, expand=True, fillcolor="white")
    for image in [Image.new("RGB", (600, 900), "white"), noise, rule, scan(),
                  scan().rotate(7, expand=True, fillcolor="white")]:
        assert _deskew_angle(image) == 0
    for color in ["white", "black", "#777777"]:
        blank = Image.new("RGB", (600, 900), color)
        assert ImageChops.difference(blank, _refine_page(blank)).getbbox() is None


def test_disagreeing_staff_bands_are_not_forced_to_a_guessed_angle():
    image = Image.new("RGB", (600, 900), "white")
    for y, angle in [(0, 3), (300, 0), (600, -3)]:
        band = Image.new("RGB", (600, 300), "white")
        draw = ImageDraw.Draw(band)
        for line in range(5):
            draw.line((50, 130 + line * 8, 550, 130 + line * 8), fill="black", width=2)
        image.paste(band.rotate(angle, fillcolor="white"), (0, y))
    assert _deskew_angle(image) == 0


def test_explicit_recipes_remain_unchanged_unless_refinement_is_enabled(monkeypatch):
    image = scan().rotate(2, expand=True, fillcolor="white")
    calls = []
    monkeypatch.setattr("backend.preparation._refine_page", lambda part: calls.append(part.size) or part)
    _, content = next(prepare_page(image, PageRecipe(page=0)))
    assert not calls
    with Image.open(io.BytesIO(content)) as result:
        assert ImageChops.difference(image, result).getbbox() is None
    list(prepare_page(image, PageRecipe(page=0, refine_geometry=True)))
    assert calls == [image.size]


def test_each_split_part_is_refined_only_after_its_fragment_trim(monkeypatch):
    calls = []

    def trim(part):
        calls.append(("trim", part.size))
        return part.crop((0, 0, part.width - 20, part.height))

    def refine(part):
        calls.append(("refine", part.size))
        return part

    monkeypatch.setattr("backend.preparation._trim_edge_fragment", trim)
    monkeypatch.setattr("backend.preparation._refine_page", refine)
    parts = list(prepare_page(scan(spread=True), PageRecipe(
        page=0, split=.5, trim_fragments=True, refine_geometry=True)))
    assert [side for side, _ in parts] == ["left", "right"]
    assert calls == [("trim", (600, 900)), ("refine", (580, 900))] * 2


@pytest.mark.parametrize("expected", [0, 180])
def test_half_turn_check_uses_confident_readable_text_including_czech(monkeypatch, expected):
    empty = b"level\tconf\ttext\n"
    readable = "level\tconf\ttext\n5\t95\tPříliš\n5\t97\tžluťoučký\n5\t96\tkůň\n".encode()
    results = iter([readable, empty] if expected == 0 else [empty, readable])
    monkeypatch.setattr("backend.preparation.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=0, stdout=next(results)))
    assert _header_rotation(scan(), "/tesseract", rotations=(0, 180)) == expected


@pytest.mark.parametrize("failure", [False, True])
def test_half_turn_correction_is_safe_and_releases_ocr_slot(monkeypatch, failure):
    image = Image.new("RGB", (300, 400), "white")
    image.paste("red", (0, 0, 50, 60))
    released = []
    rotations = []
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: "/tesseract")
    monkeypatch.setattr("backend.preparation.OCR_SLOTS", SimpleNamespace(
        acquire=lambda: True, release=lambda: released.append(True)))
    monkeypatch.setattr("backend.preparation._deskew_angle", lambda _: 0)
    monkeypatch.setattr("backend.preparation._refined_crop", lambda page, valid: (0, 0, *page.size))

    def recognize(page, executable, **kwargs):
        rotations.append(kwargs["rotations"])
        if failure:
            raise subprocess.TimeoutExpired("tesseract", 2)
        return 180

    monkeypatch.setattr("backend.preparation._header_rotation", recognize)
    result = _refine_page(image)
    expected = image if failure else image.rotate(180, expand=True)
    assert ImageChops.difference(result, expected).getbbox() is None
    assert released == [True] and rotations == [(0, 180)]


def test_real_reprocess_applies_refinement_and_preserves_original_and_metadata(client, monkeypatch):
    monkeypatch.setattr("backend.preparation.shutil.which", lambda _: None)
    image = scan().rotate(3, expand=True, resample=Image.Resampling.BICUBIC, fillcolor="white")
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    content = buffer.getvalue()
    response = client.post("/api/documents", files={"files": ("tilted.png", content)}, data={
        "title": "Saved title", "composer": "Saved composer",
        "preparation": json.dumps([{"enabled": True, "pages": [{"page": 0}]}]),
    })
    assert response.status_code == 201
    old = response.json()[0]
    response = client.post(f"/api/documents/{old['id']}/reprocess",
                           json={"expected_pages": [p["id"] for p in old["prepared_pages"]]})
    assert response.status_code == 200
    result = response.json()
    assert result["title"] == "Saved title" and result["composer"] == "Saved composer"
    assert result["files"] == old["files"]
    assert client.get(f"/api/files/{result['files'][0]['id']}").content == content
    page = result["prepared_pages"][0]
    assert page["recipe"]["refine_geometry"]
    with Image.open(io.BytesIO(client.get(f"/api/prepared-pages/{page['id']}").content)) as prepared:
        assert _deskew_angle(prepared) == 0
