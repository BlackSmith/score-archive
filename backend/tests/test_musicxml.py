import fcntl
import hashlib
import json
import zipfile
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from backend import musicxml
from backend.tests.test_api import client, image

# A single whole-measure rest is a basic notation exercise, not a musical work.
SCORE = b'''<?xml version="1.0" encoding="utf-8"?>
<score-partwise version="4.0"><work><work-title>Test rest</work-title></work>
<part-list><score-part id="P1"><part-name>Test</part-name></score-part></part-list>
<part id="P1"><measure number="1"><attributes><divisions>1</divisions>
<time><beats>4</beats><beat-type>4</beat-type></time>
<clef><sign>G</sign><line>2</line></clef></attributes>
<note><rest measure="yes"/><duration>4</duration><type>whole</type></note>
</measure></part></score-partwise>'''


def upload(client, prepared=True):
    response = client.post("/api/documents", files={"files": ("test.png", image("white"))}, data={
        "title": "Saved title", "composer": "Saved composer",
        "preparation": json.dumps([{"enabled": prepared}]),
    })
    assert response.status_code == 201
    return response.json()[0]


@pytest.fixture
def converter(monkeypatch):
    monkeypatch.setattr(musicxml, "executable", lambda: "/test/audiveris")
    monkeypatch.setattr(musicxml, "convert", lambda *args: [SCORE])


def convert(client, doc):
    return client.post(f"/api/documents/{doc['id']}/musicxml",
                       json={"expected_pages": [p["id"] for p in doc["prepared_pages"]]})


def test_conversion_adds_level_downloads_and_preserves_existing_material(client, converter):
    doc = upload(client)
    original = client.get(f"/api/files/{doc['files'][0]['id']}").content
    prepared = client.get(f"/api/prepared-pages/{doc['prepared_pages'][0]['id']}").content
    result = convert(client, doc)
    assert result.status_code == 200
    updated = result.json()
    for key in ["id", "files", "prepared_pages", "title", "composer", "created_at"]:
        assert updated[key] == doc[key]
    assert updated["omr_available"]
    score = updated["musicxml_scores"][0]
    response = client.get(f"/api/musicxml/{score['id']}")
    assert response.content == musicxml.normalize_musicxml(SCORE)
    assert response.headers["content-type"] == "application/vnd.recordare.musicxml+xml"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "attachment" in response.headers["content-disposition"]
    assert client.get(f"/api/files/{doc['files'][0]['id']}").content == original
    assert client.get(f"/api/prepared-pages/{doc['prepared_pages'][0]['id']}").content == prepared
    assert client.get("/api/documents").json()[0]["musicxml_scores"] == updated["musicxml_scores"]


def test_multiple_movements_are_ordered_and_replaced_atomically(client, converter, monkeypatch):
    doc = upload(client)
    previous = convert(client, doc).json()["musicxml_scores"]
    monkeypatch.setattr(musicxml, "convert", lambda *args: [SCORE, SCORE.replace(b"Test rest", b"Second rest")])
    result = convert(client, doc).json()
    assert [score["position"] for score in result["musicxml_scores"]] == [0, 1]
    assert client.get(f"/api/musicxml/{previous[0]['id']}").status_code == 404


@pytest.mark.parametrize("failure", ["engine", "invalid", "empty", "write", "commit"])
def test_failed_retry_keeps_previous_musicxml(client, converter, monkeypatch, failure):
    import backend.app
    doc = upload(client)
    previous = convert(client, doc).json()["musicxml_scores"]
    content = client.get(f"/api/musicxml/{previous[0]['id']}").content

    def fail(*args, **kwargs):
        raise musicxml.ConversionError("Simulated failure.")

    if failure == "engine":
        monkeypatch.setattr(musicxml, "convert", fail)
    elif failure == "invalid":
        monkeypatch.setattr(musicxml, "convert", lambda *args: [b"<invalid/>"])
    elif failure == "empty":
        monkeypatch.setattr(musicxml, "convert", lambda *args: [])
    else:
        target = backend.app if failure == "write" else backend.app.Session
        monkeypatch.setattr(target, "write_blobs" if failure == "write" else "commit", fail)
    if failure in ("write", "commit"):
        with pytest.raises(musicxml.ConversionError):
            convert(client, doc)
    else:
        assert convert(client, doc).status_code == 422
    assert client.get("/api/documents").json()[0]["musicxml_scores"] == previous
    assert client.get(f"/api/musicxml/{previous[0]['id']}").content == content


def test_missing_engine_and_unprepared_documents_are_explicit(client, monkeypatch):
    doc = upload(client, prepared=False)
    assert convert(client, doc).status_code == 422
    monkeypatch.setattr(musicxml, "executable", lambda: None)
    assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 200
    assert client.post(f"/api/documents/{doc['id']}/musicxml").status_code == 503
    assert not client.get("/api/documents").json()[0]["omr_available"]
    assert client.get("/api/musicxml/absent").status_code == 404
    assert client.post("/api/documents/absent/musicxml").status_code == 404


def test_stale_page_ids_do_not_run_conversion(client, converter, monkeypatch):
    doc = upload(client)
    monkeypatch.setattr(musicxml, "convert", lambda *args: pytest.fail("Must not run OMR"))
    assert client.post(f"/api/documents/{doc['id']}/musicxml", json={"expected_pages": []}).status_code == 409


@pytest.mark.parametrize("change", ["delete", "reprocess"])
def test_concurrent_document_changes_discard_result(client, converter, monkeypatch, change):
    doc = upload(client)

    def recognize(*args):
        if change == "delete":
            assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
        else:
            assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 200
        return [SCORE]

    monkeypatch.setattr(musicxml, "convert", recognize)
    response = convert(client, doc)
    assert response.status_code == (404 if change == "delete" else 409)
    if change != "delete":
        assert client.get("/api/documents").json()[0]["musicxml_scores"] == []


def test_only_one_omr_process_is_allowed_across_workers(client, converter):
    import backend.app
    doc = upload(client)
    with (backend.app.DATA / ".omr.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert convert(client, doc).status_code == 409


def test_shared_musicxml_blob_survives_deleting_one_document(client, converter):
    import backend.app
    first = upload(client)
    response = client.post("/api/documents", files={"files": ("second.png", image("blue"))},
                           data={"preparation": json.dumps([{"enabled": True}])})
    assert response.status_code == 201
    second = response.json()[0]
    a = convert(client, first).json()["musicxml_scores"][0]
    b = convert(client, second).json()["musicxml_scores"][0]
    content = client.get(f"/api/musicxml/{a['id']}").content
    path = backend.app.DATA / "files" / hashlib.sha256(content).hexdigest()
    assert client.delete(f"/api/documents/{first['id']}").status_code == 200
    assert path.is_file() and client.get(f"/api/musicxml/{b['id']}").content == content


def test_edited_metadata_is_not_overwritten_during_recognition(client, converter, monkeypatch):
    doc = upload(client)

    def recognize(*args):
        response = client.patch(f"/api/documents/{doc['id']}", json={
            "title": "Concurrent title", "composer": "Concurrent composer", "notes": "Personal note.",
        })
        assert response.status_code == 200
        return [SCORE]

    monkeypatch.setattr(musicxml, "convert", recognize)
    result = convert(client, doc).json()
    assert result["title"] == "Concurrent title"
    assert result["composer"] == "Concurrent composer"
    assert result["notes"] == "Personal note."


@pytest.mark.parametrize("failure", ["missing", "corrupt", "too_many"])
def test_invalid_prepared_inputs_never_run_omr(client, converter, monkeypatch, failure):
    import backend.app
    doc = upload(client)
    with backend.app.Session(backend.app.engine) as db:
        page = db.get(backend.app.PreparedPage, doc["prepared_pages"][0]["id"])
        path = backend.app.DATA / "files" / page.digest
    if failure == "missing":
        path.unlink()
    elif failure == "corrupt":
        path.write_bytes(b"corrupt")
    else:
        monkeypatch.setattr(musicxml, "MAX_OMR_PAGES", 0)
    monkeypatch.setattr(musicxml, "convert", lambda *args: pytest.fail("Must not run OMR"))
    assert convert(client, doc).status_code == (409 if failure == "missing" else 422)


@pytest.mark.parametrize("change", ["delete", "reprocess"])
def test_document_retirement_cleans_musicxml(client, converter, change):
    import backend.app
    doc = upload(client)
    result = convert(client, doc).json()
    score = result["musicxml_scores"][0]
    content = client.get(f"/api/musicxml/{score['id']}").content
    digest = hashlib.sha256(content).hexdigest()
    path = backend.app.DATA / "files" / digest
    assert path.is_file()
    if change == "delete":
        assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
    else:
        assert client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 200
    assert client.get(f"/api/musicxml/{score['id']}").status_code == 404
    assert not path.exists()


def mxl(tmp_path, content=SCORE, name="score.xml"):
    path = tmp_path / "score.mxl"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", f'<container><rootfiles><rootfile full-path="{name}"/></rootfiles></container>')
        archive.writestr(name, content)
    return path


def test_compressed_exports_and_standard_doctypes_are_supported(tmp_path):
    doctype = b'<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" "http://www.musicxml.org/dtds/partwise.dtd">'
    content = SCORE.replace(b'<score-partwise', doctype + b'<score-partwise', 1)
    normalized = musicxml.read_export(mxl(tmp_path, content))
    assert b"DOCTYPE" not in normalized
    assert normalized == musicxml.normalize_musicxml(SCORE)


@pytest.mark.parametrize("content", [
    b"<invalid/>", b"<score-partwise><part-list/></score-partwise>",
    b'<!DOCTYPE score-partwise [<!ENTITY x SYSTEM "file:///etc/passwd">]><score-partwise>&x;</score-partwise>',
    b'<!DOCTYPE score-partwise [<!ENTITY x "boom">]><score-partwise>&x;</score-partwise>',
])
def test_invalid_or_entity_based_exports_are_rejected(content):
    with pytest.raises(musicxml.ConversionError):
        musicxml.normalize_musicxml(content)


@pytest.mark.parametrize("name", ["../score.xml", "/score.xml", r"..\score.xml"])
def test_mxl_paths_cannot_escape_or_read_local_files(tmp_path, name):
    with pytest.raises(musicxml.ConversionError):
        musicxml.read_export(mxl(tmp_path, name=name))


def test_external_render_resources_are_removed():
    content = SCORE.replace(b"<work>", b'<credit-image source="https://invalid/image.png"/><work>')
    assert b"credit-image" not in musicxml.normalize_musicxml(content)


def test_xml_and_compressed_container_size_limits_are_checked_before_parsing(tmp_path, monkeypatch):
    monkeypatch.setattr(musicxml, "MAX_XML", 100)
    with pytest.raises(musicxml.ConversionError, match="10 MB"):
        musicxml.normalize_musicxml(b"x" * 101)
    path = tmp_path / "large.musicxml"
    path.write_bytes(b"x" * 101)
    with pytest.raises(musicxml.ConversionError, match="10 MB"):
        musicxml.read_export(path)


def test_excessive_archive_members_and_missing_roots_are_rejected(tmp_path):
    path = tmp_path / "score.mxl"
    with zipfile.ZipFile(path, "w") as archive:
        for i in range(65):
            archive.writestr(f"unused-{i}", b"")
    with pytest.raises(musicxml.ConversionError):
        musicxml.read_export(path)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", "<container><rootfiles/></container>")
    with pytest.raises(musicxml.ConversionError):
        musicxml.read_export(path)


@pytest.mark.parametrize("dpi", [72, 96, 300, 600])
def test_pdf_book_rasterizes_to_prepared_pixels_independent_of_png_dpi(tmp_path, dpi):
    path = tmp_path / "prepared.png"
    Image.new("L", (2042, 2705), "white").save(path, dpi=(dpi, dpi))
    destination = tmp_path / "book.pdf"
    original = path.read_bytes()
    musicxml._write_book([path], destination)
    with pymupdf.open(destination) as pdf:
        pixmap = pdf[0].get_pixmap(dpi=musicxml.PDF_DPI)
        assert pixmap.width == pytest.approx(2042, abs=1)
        assert pixmap.height == pytest.approx(2705, abs=1)
        assert pixmap.width * pixmap.height < 20_000_000
    assert path.read_bytes() == original


def test_oversized_prepared_pages_are_bounded_without_rewriting_images(tmp_path):
    path = tmp_path / "large.png"
    Image.new("L", (6000, 4000), "white").save(path)
    original = path.read_bytes()
    destination = tmp_path / "book.pdf"
    musicxml._write_book([path], destination)
    with pymupdf.open(destination) as pdf:
        width = pdf[0].rect.width * musicxml.PDF_DPI / 72
        height = pdf[0].rect.height * musicxml.PDF_DPI / 72
        assert width * height == pytest.approx(musicxml.MAX_RENDER_PIXELS, rel=.0001)
        assert width / height == pytest.approx(1.5)
    assert path.read_bytes() == original


def test_runner_builds_a_single_ordered_book_and_reads_mxl(tmp_path, monkeypatch):
    monkeypatch.setattr(musicxml, "executable", lambda: "/audiveris")
    monkeypatch.setenv("TESSDATA_PREFIX", "/metadata-ocr-data")
    monkeypatch.setenv("OMR_TESSDATA_PREFIX", "/audiveris-legacy-data")
    paths = []
    for i, size in enumerate([(300, 400), (500, 600)]):
        path = tmp_path / f"page-{i}.png"
        Image.new("RGB", size, "white").save(path)
        paths.append(path)

    class Process:
        def __init__(self, args, **kwargs):
            assert args[:4] == ["/audiveris", "-batch", "-transcribe", "-export"]
            assert "org.audiveris.omr.text.Language.defaultSpecification=eng+ces" in args
            assert "org.audiveris.omr.image.AdaptiveDescriptor.meanCoeff=0.8" in args
            assert kwargs["start_new_session"] and kwargs["stdin"] == musicxml.subprocess.DEVNULL
            assert kwargs["env"]["TESSDATA_PREFIX"] == "/audiveris-legacy-data"
            with pymupdf.open(args[-1]) as pdf:
                assert len(pdf) == 2
                assert pdf[0].rect.width < pdf[1].rect.width
            output = Path(args[args.index("-output") + 1])
            mxl(output)

        def wait(self, **kwargs):
            assert kwargs["timeout"] == 600
            return 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(musicxml.subprocess, "Popen", Process)
    assert musicxml.convert(paths, tmp_path) == [musicxml.normalize_musicxml(SCORE)]
    assert musicxml.os.environ["TESSDATA_PREFIX"] == "/metadata-ocr-data"
    assert not list(tmp_path.glob("musicxml-*"))


@pytest.mark.parametrize("failure", ["timeout", "exit", "no_export"])
def test_runner_failure_removes_scratch_and_kills_timed_out_group(tmp_path, monkeypatch, failure):
    path = tmp_path / "page.png"
    Image.new("RGB", (100, 200), "white").save(path)
    monkeypatch.setattr(musicxml, "executable", lambda: "/audiveris")
    killed = []
    monkeypatch.setattr(musicxml.os, "killpg", lambda *args: killed.append(args))

    class Process:
        pid = 12345

        def __init__(self, *args, **kwargs):
            pass

        def wait(self, **kwargs):
            if failure == "timeout" and kwargs:
                raise musicxml.subprocess.TimeoutExpired("audiveris", 600)
            return 1 if failure == "exit" else 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(musicxml.subprocess, "Popen", Process)
    with pytest.raises(musicxml.ConversionError):
        musicxml.convert([path], tmp_path)
    assert bool(killed) == (failure == "timeout")
    assert not list(tmp_path.glob("musicxml-*"))


@pytest.mark.parametrize(("diagnostic", "message"), [
    ("java.lang.OutOfMemoryError: Java heap space", "ran out of memory"),
    ("With a too low interline value of 8 pixels", "Staff lines are too small"),
    ("No regularly spaced lines found", "could not detect regular staff lines"),
    ("java.lang.NullPointerException", "failed while recognizing notation"),
    ("Denominator is zero", "failed while recognizing notation"),
])
def test_runner_logs_bounded_engine_diagnostics_and_identifies_errors(tmp_path, monkeypatch, caplog, diagnostic, message):
    path = tmp_path / "page.png"
    Image.new("L", (100, 200), "white").save(path)
    monkeypatch.setattr(musicxml, "executable", lambda: "/audiveris")

    class Process:
        def __init__(self, *args, **kwargs):
            kwargs["stdout"].write(b"discarded-prefix" + b"x" * 20_000 + b"\n" + diagnostic.encode())
            kwargs["stdout"].flush()
            assert kwargs["stderr"] == musicxml.subprocess.STDOUT

        def wait(self, **kwargs):
            return 1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(musicxml.subprocess, "Popen", Process)
    with pytest.raises(musicxml.ConversionError, match=message):
        musicxml.convert([path], tmp_path)
    assert diagnostic in caplog.text
    assert "discarded-prefix" not in caplog.text
    assert not list(tmp_path.glob("musicxml-*"))
