import importlib
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier, Event

import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    import backend.app
    module = importlib.reload(backend.app)
    @event.listens_for(module.engine, "connect")
    def enforce_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    with TestClient(module.app) as client:
        yield client
    module.engine.dispose()


def image(color):
    stream = io.BytesIO()
    Image.new("RGB", (50, 80), color).save(stream, "JPEG")
    return stream.getvalue()


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_packaged_tablet_cors(client, method):
    origin = "https://offline.scorearchive.invalid"
    response = client.get("/api/documents", headers={"Origin": origin})
    assert response.headers["access-control-allow-origin"] == origin
    response = client.options("/api/documents/example", headers={
        "Origin": origin,
        "Access-Control-Request-Method": method,
        "Access-Control-Request-Headers": "content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    response = client.get("/api/documents", headers={"Origin": "https://untrusted.example"})
    assert "access-control-allow-origin" not in response.headers


def test_delete_removes_document_metadata_and_unreferenced_blobs(client):
    import backend.app
    content = image("yellow")
    response = client.post("/api/documents", files={"files": ("scan.jpg", content)},
                           data={"preparation": json.dumps([{"enabled": True, "pages": [
                               {"page": 0, "split": .5}
                           ]}])})
    doc = response.json()[0]
    with backend.app.Session(backend.app.engine) as db:
        digests = {item.digest for item in db.query(backend.app.SourceFile).all()}
        digests.update(item.digest for item in db.query(backend.app.PreparedPage).all())
    assert all((backend.app.DATA / "files" / digest).exists() for digest in digests)
    deleted = client.delete(f"/api/documents/{doc['id']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": doc["id"]}
    assert client.get("/api/documents").json() == []
    for file in doc["files"]:
        assert client.get(f"/api/files/{file['id']}").status_code == 404
    for page in doc["prepared_pages"]:
        assert client.get(f"/api/prepared-pages/{page['id']}").status_code == 404
    assert not any((backend.app.DATA / "files" / digest).exists() for digest in digests)
    with backend.app.Session(backend.app.engine) as db:
        for model in (backend.app.Work, backend.app.Document, backend.app.SourceFile, backend.app.PreparedPage):
            assert db.query(model).count() == 0
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 404
    assert client.delete("/api/documents/missing").status_code == 404
    assert client.post("/api/documents", files={"files": ("scan.jpg", content)},
                       data={"preparation": json.dumps([{"enabled": False}])}).status_code == 201


def test_delete_keeps_blob_shared_between_original_and_prepared_pages(client):
    import backend.app
    first = client.post("/api/documents", files={"files": ("first.jpg", image("white"))},
                        data={"preparation": json.dumps([{"enabled": True}])}).json()[0]
    png = client.get(f"/api/prepared-pages/{first['prepared_pages'][0]['id']}").content
    second = client.post("/api/documents", files={"files": ("second.png", png)},
                         data={"preparation": json.dumps([{"enabled": True}])}).json()[0]
    assert client.delete(f"/api/documents/{first['id']}").status_code == 200
    assert client.get(f"/api/files/{second['files'][0]['id']}").content == png
    assert client.get(f"/api/prepared-pages/{second['prepared_pages'][0]['id']}").content == png
    assert len(client.get("/api/documents").json()) == 1
    assert client.delete(f"/api/documents/{second['id']}").status_code == 200
    assert list((backend.app.DATA / "files").iterdir()) == []


def test_delete_retains_work_used_by_another_document(client):
    import backend.app
    doc = client.post("/api/documents", files={"files": ("first.jpg", image("white"))},
                      data={"preparation": json.dumps([{"enabled": False}])}).json()[0]
    with backend.app.Session(backend.app.engine) as db:
        original = db.get(backend.app.Document, doc["id"])
        other_id = str(uuid.uuid4())
        db.add(backend.app.Document(id=other_id, work_id=original.work_id,
                                   title="Other edition", created_at=original.created_at))
        db.commit()
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
    with backend.app.Session(backend.app.engine) as db:
        assert db.get(backend.app.Work, doc["work_id"]) is not None
        assert db.get(backend.app.Document, other_id) is not None
    assert client.delete(f"/api/documents/{other_id}").status_code == 200
    with backend.app.Session(backend.app.engine) as db:
        assert db.get(backend.app.Work, doc["work_id"]) is None


def test_deleted_camera_upload_receipt_acknowledges_retry_without_resurrection(client):
    import backend.app
    files = {"files": ("camera.jpg", image("white"))}
    data = {"client_upload_id": str(uuid.uuid4()), "preparation": json.dumps([{"enabled": False}])}
    response = client.post("/api/documents", files=files, data=data)
    assert response.status_code == 201
    doc = response.json()[0]
    assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
    retry = client.post("/api/documents", files=files, data=data)
    assert retry.status_code == 201
    assert retry.json() == response.json()
    assert client.get("/api/documents").json() == []
    assert list((backend.app.DATA / "files").iterdir()) == []


def test_failed_delete_commit_preserves_records_and_files(client, monkeypatch):
    import backend.app
    doc = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))},
                      data={"preparation": json.dumps([{"enabled": True}])}).json()[0]
    paths = list((backend.app.DATA / "files").iterdir())
    original_commit = backend.app.Session.commit

    def fail(_):
        raise RuntimeError("Simulated commit failure.")

    monkeypatch.setattr(backend.app.Session, "commit", fail)
    with pytest.raises(RuntimeError, match="Simulated commit failure"):
        client.delete(f"/api/documents/{doc['id']}")
    monkeypatch.setattr(backend.app.Session, "commit", original_commit)
    assert client.get("/api/documents").json()[0]["id"] == doc["id"]
    assert all(path.exists() for path in paths)
    assert client.get(f"/api/files/{doc['files'][0]['id']}").status_code == 200


@pytest.mark.parametrize("first_operation", ["upload", "delete"])
def test_delete_during_upload_keeps_referenced_blob(client, monkeypatch, first_operation):
    import backend.app
    first = client.post("/api/documents", files={"files": ("first.jpg", image("white"))},
                        data={"preparation": json.dumps([{"enabled": True}])}).json()[0]
    png = client.get(f"/api/prepared-pages/{first['prepared_pages'][0]['id']}").content
    acquired = Event()
    release = Event()
    archive_files = backend.app.archive_files

    @contextmanager
    def paused():
        with archive_files():
            if not acquired.is_set():
                acquired.set()
                assert release.wait(timeout=5)
            yield

    monkeypatch.setattr(backend.app, "archive_files", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            if first_operation == "upload":
                upload = pool.submit(client.post, "/api/documents", files={"files": ("second.png", png)},
                                     data={"preparation": json.dumps([{"enabled": False}])})
            else:
                deletion = pool.submit(client.delete, f"/api/documents/{first['id']}")
            assert acquired.wait(timeout=5)
            if first_operation == "upload":
                deletion = pool.submit(client.delete, f"/api/documents/{first['id']}")
            else:
                upload = pool.submit(client.post, "/api/documents", files={"files": ("second.png", png)},
                                     data={"preparation": json.dumps([{"enabled": False}])})
        finally:
            release.set()
        second = upload.result(timeout=10)
        assert second.status_code == 201
        assert deletion.result(timeout=10).status_code == 200
    assert client.get(f"/api/files/{second.json()[0]['files'][0]['id']}").content == png


def test_upload_edit_and_original(client):
    original = image("white")
    result = client.post("/api/documents", files={"files": ("score.jpg", original)},
                         data={"title": "My score", "composer": "Composer"})
    assert result.status_code == 201
    score = result.json()[0]
    assert score["pages"] == 1
    file_id = score["files"][0]["id"]
    assert client.get(f"/api/files/{file_id}").content == original
    assert client.get("/api/documents").json()[0]["title"] == "My score"
    result = client.patch(f"/api/documents/{score['id']}",
                          json={"title": "Edited", "tags": "Choir"})
    assert result.status_code == 200
    assert result.json()["tags"] == "Choir"
    assert client.post("/api/documents", files={"files": ("copy.jpg", original)}).status_code == 409


def test_group_and_atomic_validation(client):
    files = [("files", ("1.jpg", image("white"))), ("files", ("2.jpg", image("black")))]
    response = client.post("/api/documents", files=files, data={"group": "true"})
    assert response.status_code == 201
    assert len(response.json()) == 1
    assert response.json()[0]["pages"] == 2
    assert [f["filename"] for f in response.json()[0]["files"]] == ["1.jpg", "2.jpg"]
    invalid = [("files", ("good.jpg", image("red"))), ("files", ("bad.pdf", b"invalid"))]
    assert client.post("/api/documents", files=invalid).status_code == 422
    assert len(client.get("/api/documents").json()) == 1


def test_pdf_and_missing_records(client):
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        content = pdf.tobytes()
    response = client.post("/api/documents", files={"files": ("music.pdf", content)})
    assert response.status_code == 201
    assert response.json()[0]["pages"] == 2
    assert client.get("/api/files/missing").status_code == 404
    assert client.patch("/api/documents/missing", json={"title": "Test"}).status_code == 404
    assert client.patch(f"/api/documents/{response.json()[0]['id']}", json={"title": " "}).status_code == 422


def test_duplicate_batch_is_not_partially_imported(client):
    content = image("blue")
    response = client.post("/api/documents", files=[
        ("files", ("one.jpg", content)), ("files", ("two.jpg", content))
    ])
    assert response.status_code == 409
    assert client.get("/api/documents").json() == []


def test_reject_unsupported_and_encrypted_documents(client):
    assert client.post("/api/documents", files={"files": ("script.jpg", b"<script>bad</script>")}).status_code == 422
    with pymupdf.open() as pdf:
        pdf.new_page()
        content = pdf.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                              owner_pw="owner", user_pw="secret")
    assert client.post("/api/documents", files={"files": ("locked.pdf", content)}).status_code == 422
    assert client.get("/api/documents").json() == []


def test_pdf_cannot_be_grouped_and_titles_have_limits(client):
    with pymupdf.open() as pdf:
        pdf.new_page()
        content = pdf.tobytes()
    assert client.post("/api/documents", files={"files": ("score.pdf", content)},
                       data={"group": "true"}).status_code == 422
    assert client.post("/api/documents", files={"files": ("score.jpg", image("white"))},
                       data={"title": "x" * 301}).status_code == 422
    assert client.get("/api/documents").json() == []


def test_prepared_spread_preserves_original_and_recipe(client):
    original = image("yellow")
    recipe = [{"enabled": True, "pages": [
        {"page": 0, "rotation": 90, "crop": [.1, 0, 1, 1], "split": .5, "clean": True}
    ]}]
    response = client.post("/api/documents", files={"files": ("spread.jpg", original)},
                           data={"preparation": json.dumps(recipe)})
    assert response.status_code == 201
    doc = response.json()[0]
    pages = doc["prepared_pages"]
    assert [page["side"] for page in pages] == ["left", "right"]
    assert pages[0]["recipe"]["rotation"] == 90
    assert pages[0]["source_file_id"] == doc["files"][0]["id"]
    assert client.get(f"/api/files/{doc['files'][0]['id']}").content == original
    with Image.open(io.BytesIO(client.get(f"/api/prepared-pages/{pages[0]['id']}").content)) as left:
        assert left.size == (36, 50)
        assert left.mode == "L"
    assert client.get("/api/documents").json()[0]["prepared_pages"] == pages
    edited = client.patch(f"/api/documents/{doc['id']}", json={"title": "Updated title"})
    assert edited.json()["prepared_pages"] == pages
    assert client.get("/api/prepared-pages/missing").status_code == 404


@pytest.mark.parametrize("settings", [
    [{"enabled": True, "pages": [{"page": 0, "rotation": 10}]}],
    [{"enabled": True, "pages": [{"page": 2}]}],
    [{"enabled": True, "pages": [{"page": 0}, {"page": 0}]}],
    [],
])
def test_preparation_validation_is_atomic(client, settings):
    response = client.post("/api/documents", files={"files": ("invalid.jpg", image("white"))},
                           data={"preparation": json.dumps(settings)})
    assert response.status_code == 422
    assert client.get("/api/documents").json() == []


def test_group_can_mix_prepared_and_unchanged_sources(client):
    response = client.post("/api/documents",
                           files=[("files", ("1.jpg", image("red"))), ("files", ("2.jpg", image("blue")))],
                           data={"group": "true", "preparation": json.dumps([
                               {"enabled": True, "pages": [{"page": 0, "split": .5}]},
                               {"enabled": False, "pages": []}
                           ])})
    assert response.status_code == 201
    assert [page["side"] for page in response.json()[0]["prepared_pages"]] == ["left", "right", "whole"]


def test_ocr_does_not_create_archive_records(client, monkeypatch):
    import backend.app
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda content: {
        "title": "Recognized title", "composer": "Composer", "warning": ""
    })
    response = client.post("/api/ocr", files={"file": ("header.png", image("white"))})
    assert response.status_code == 200
    assert response.json()["title"] == "Recognized title"
    assert client.get("/api/documents").json() == []


def test_pdf_preparation_maps_all_source_pages(client):
    with pymupdf.open() as pdf:
        pdf.new_page(width=100, height=200)
        pdf.new_page(width=200, height=100)
        content = pdf.tobytes()
    response = client.post("/api/documents", files={"files": ("scan.pdf", content)},
                           data={"preparation": json.dumps([{"enabled": True, "pages": [
                               {"page": 1, "rotation": 90, "split": .4}
                           ]}])})
    assert response.status_code == 201
    doc = response.json()[0]
    assert [page["source_page"] for page in doc["prepared_pages"]] == [0, 1, 1]
    assert [page["side"] for page in doc["prepared_pages"]] == ["whole", "left", "right"]
    assert client.get(f"/api/files/{doc['files'][0]['id']}").content == content
    with Image.open(io.BytesIO(client.get(f"/api/prepared-pages/{doc['prepared_pages'][1]['id']}").content)) as left:
        assert left.size == (120, 600)


def test_original_duplicate_still_rejected_with_different_recipe(client):
    content = image("white")
    assert client.post("/api/documents", files={"files": ("first.jpg", content)}).status_code == 201
    response = client.post("/api/documents", files={"files": ("rotated.jpg", content)},
                           data={"preparation": json.dumps([{"enabled": True, "pages": [{"page": 0, "rotation": 90}]}])})
    assert response.status_code == 409
    assert len(client.get("/api/documents").json()) == 1


def test_upload_receipt_replays_original_response(client):
    upload_id = str(uuid.uuid4())
    files = [("files", ("one.jpg", image("white"))),
             ("files", ("two.jpg", image("black")))]
    data = {"client_upload_id": upload_id, "title": "Original title"}
    first = client.post("/api/documents", files=files, data=data)
    assert first.status_code == 201
    assert len(first.json()) == 2
    assert client.patch(f"/api/documents/{first.json()[0]['id']}",
                        json={"title": "Edited"}).status_code == 200
    # Retry precedes duplicate checks and returns the original, immutable receipt.
    retry = client.post("/api/documents", files=files, data=data)
    assert retry.status_code == 201
    assert retry.json() == first.json()
    # The UUID, not payload identity, defines the receipt scope.
    changed = client.post("/api/documents",
                          files={"files": ("changed.jpg", image("red"))},
                          data={"client_upload_id": upload_id, "title": "Changed"})
    assert changed.status_code == 201
    assert changed.json() == first.json()
    assert len(client.get("/api/documents").json()) == 2


@pytest.mark.parametrize("upload_id", ["invalid", "x" * 1000, "0" * 36])
def test_invalid_upload_id_is_rejected(client, upload_id):
    result = client.post("/api/documents", files={"files": ("score.jpg", image("white"))},
                         data={"client_upload_id": upload_id})
    assert result.status_code == 422
    assert client.get("/api/documents").json() == []


def test_failed_upload_does_not_claim_receipt(client):
    upload_id = str(uuid.uuid4())
    result = client.post("/api/documents", files=[
        ("files", ("good.jpg", image("white"))), ("files", ("bad.jpg", b"invalid"))
    ], data={"client_upload_id": upload_id})
    assert result.status_code == 422
    import backend.app
    with backend.app.Session(backend.app.engine) as db:
        assert db.get(backend.app.UploadReceipt, upload_id) is None
    result = client.post("/api/documents", files={"files": ("good.jpg", image("white"))},
                         data={"client_upload_id": upload_id})
    assert result.status_code == 201
    assert len(client.get("/api/documents").json()) == 1


def test_concurrent_upload_retries_create_one_document(client, monkeypatch):
    import backend.app
    barrier = Barrier(2)
    original_get = backend.app.Session.get

    def synchronized_get(self, entity, ident, **kwargs):
        result = original_get(self, entity, ident, **kwargs)
        if entity is backend.app.UploadReceipt and result is None:
            barrier.wait(timeout=10)
        return result

    monkeypatch.setattr(backend.app.Session, "get", synchronized_get)
    upload_id = str(uuid.uuid4())
    content = image("blue")

    def submit(_):
        return client.post("/api/documents", files={"files": ("score.jpg", content)},
                           data={"client_upload_id": upload_id})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert [result.status_code for result in results] == [201, 201]
    assert results[0].json() == results[1].json()
    assert len(client.get("/api/documents").json()) == 1


@pytest.mark.parametrize("suffix", ["", " a1b2c3d4"])
def test_camera_import_prepares_then_reads_first_logical_page_and_replays(client, monkeypatch, suffix):
    import backend.app
    from backend.preparation import PageRecipe

    calls = []

    def detect(image, page):
        calls.append(("prepare", image.size, page))
        return PageRecipe(page=page, rotation=90, crop=(.1, 0, 1, 1), split=.5)

    def recognize(content, *, wait):
        assert wait is True
        with Image.open(io.BytesIO(content)) as page:
            calls.append(("ocr", page.size))
        return {"title": "Detected title", "composer": "Detected composer", "warning": ""}

    monkeypatch.setattr(backend.app, "automatic_recipe", detect)
    monkeypatch.setattr(backend.app, "recognize_metadata", recognize)
    original = image("yellow")
    files = [("files", ("photo-1.jpg", original)),
             ("files", ("photo-2.jpg", image("blue")))]
    data = {"group": "true", "title": "Captured score 2026-12-28 12:34:56" + suffix,
            "client_upload_id": str(uuid.uuid4())}
    result = client.post("/api/documents", files=files, data=data)
    assert result.status_code == 201
    doc = result.json()[0]
    assert doc["title"] == doc["document_title"] == "Detected title"
    assert doc["composer"] == "Detected composer"
    assert doc["notes"] == ""
    assert [page["side"] for page in doc["prepared_pages"]] == ["left", "right", "left", "right"]
    assert [page["source_file_id"] for page in doc["prepared_pages"]] == [
        doc["files"][0]["id"], doc["files"][0]["id"],
        doc["files"][1]["id"], doc["files"][1]["id"],
    ]
    assert calls == [("prepare", (50, 80), 0), ("prepare", (50, 80), 0), ("ocr", (36, 50))]
    assert client.get(f"/api/files/{doc['files'][0]['id']}").content == original
    persisted = client.get("/api/documents").json()[0]
    for field in ("title", "composer", "prepared_pages"):
        assert persisted[field] == doc[field]
    assert client.post("/api/documents", files=files, data=data).json() == result.json()
    assert len(calls) == 3


@pytest.mark.parametrize("title,group,has_upload_id", [
    ("Manual title", True, True),
    ("Captured score 2026-12-28 12:34:56 edited", True, True),
    ("Captured score 2026-12-28 12:34:56 a1b2c3d", True, True),
    ("Captured score 2026-12-28 12:34:56 a1b2c3d45", True, True),
    ("Captured score 2026-12-28 12:34:56 z1b2c3d4", True, True),
    ("Captured score 2026-12-28 12:34:56 a1b2c3d4 revised", True, True),
    ("Captured score 2026-12-28 12:34:56 a1b2c3d4", False, True),
    ("Captured score 2026-12-28 12:34:56 a1b2c3d4", True, False),
])
def test_camera_ocr_preserves_titles_outside_generated_placeholder_scope(
        client, monkeypatch, title, group, has_upload_id):
    import backend.app
    from backend.preparation import PageRecipe

    monkeypatch.setattr(backend.app, "automatic_recipe", lambda *args: PageRecipe(page=0))
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda *args, **kwargs: {
        "title": "Detected title", "composer": "Detected composer", "warning": ""
    })
    data = {"title": title, "group": str(group).lower()}
    if has_upload_id:
        data["client_upload_id"] = str(uuid.uuid4())
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))}, data=data)
    assert response.status_code == 201
    doc = response.json()[0]
    assert doc["title"] == doc["document_title"] == title
    assert doc["composer"] == "Detected composer"


def test_camera_ocr_keeps_suffixed_placeholder_when_title_is_not_recognized(client, monkeypatch):
    import backend.app
    from backend.preparation import PageRecipe

    monkeypatch.setattr(backend.app, "automatic_recipe", lambda *args: PageRecipe(page=0))
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda *args, **kwargs: {
        "title": "", "composer": "Detected composer", "warning": ""
    })
    title = "Captured score 2026-12-28 12:34:56 a1b2c3d4"
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))},
                           data={"title": title, "group": "true", "client_upload_id": str(uuid.uuid4())})
    assert response.status_code == 201
    assert response.json()[0]["title"] == title
    assert response.json()[0]["composer"] == "Detected composer"


@pytest.mark.parametrize("metadata", [
    {"title": "Read title", "composer": "Read composer", "warning": ""},
    {"title": "", "composer": "", "warning": "OCR is unavailable."},
])
def test_automatic_import_fills_missing_metadata_or_keeps_fallback(client, monkeypatch, metadata):
    import backend.app
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda _, **kwargs: metadata)
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))})
    assert response.status_code == 201
    doc = response.json()[0]
    assert doc["title"] == (metadata["title"] or "scan")
    assert doc["composer"] == metadata["composer"]
    assert bool(doc["notes"]) == bool(metadata["warning"])
    assert len(doc["prepared_pages"]) == 1


def test_automatic_import_preserves_explicit_metadata(client, monkeypatch):
    import backend.app

    def unexpected(*_, **kwargs):
        pytest.fail("Explicit title and composer must not be sent through metadata OCR.")

    monkeypatch.setattr(backend.app, "recognize_metadata", unexpected)
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))},
                           data={"title": "Manual title", "composer": "Manual composer"})
    assert response.status_code == 201
    assert response.json()[0]["title"] == "Manual title"
    assert response.json()[0]["composer"] == "Manual composer"
    assert len(response.json()[0]["prepared_pages"]) == 1


def test_manual_preparation_never_runs_automatic_detection_or_metadata(client, monkeypatch):
    import backend.app

    def unexpected(*_, **kwargs):
        pytest.fail("Manual preparation must not be replaced by automatic processing.")

    monkeypatch.setattr(backend.app, "recognize_metadata", unexpected)
    monkeypatch.setattr(backend.app, "automatic_recipe", unexpected)
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))},
                           data={"preparation": json.dumps([{"enabled": False}])})
    assert response.status_code == 201
    assert response.json()[0]["prepared_pages"] == []


def test_automatic_import_ocr_is_per_document_not_per_upload(client, monkeypatch):
    import backend.app
    calls = []

    def recognize(content, *, wait):
        assert wait is True
        calls.append(content)
        return {"title": f"Title {len(calls)}", "composer": "", "warning": ""}

    monkeypatch.setattr(backend.app, "recognize_metadata", recognize)
    response = client.post("/api/documents", files=[
        ("files", ("one.jpg", image("white"))), ("files", ("two.jpg", image("black")))
    ])
    assert response.status_code == 201
    assert [doc["title"] for doc in response.json()] == ["Title 1", "Title 2"]


def test_automatic_preparation_failure_is_atomic_and_receipt_can_retry(client, monkeypatch):
    import backend.app
    original = backend.app.automatic_recipe

    def fail(*_):
        raise ValueError("Preparation failed.")

    monkeypatch.setattr(backend.app, "automatic_recipe", fail)
    data = {"client_upload_id": str(uuid.uuid4())}
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))}, data=data)
    assert response.status_code == 422
    assert client.get("/api/documents").json() == []
    monkeypatch.setattr(backend.app, "automatic_recipe", original)
    response = client.post("/api/documents", files={"files": ("scan.jpg", image("white"))}, data=data)
    assert response.status_code == 201


@pytest.mark.parametrize("limit", ["size", "pages"])
def test_automatic_preparation_enforces_derivative_limits(client, monkeypatch, limit):
    import backend.app
    from backend.preparation import PageRecipe

    original = image("white")
    monkeypatch.setattr(backend.app, "automatic_recipe", lambda *args: PageRecipe(page=0))
    monkeypatch.setattr(backend.app, "MAX_BATCH", len(original) + 1)
    outputs = [b"x" * (len(original) + 2)] if limit == "size" else [b"x"] * 401
    monkeypatch.setattr(backend.app, "prepare_page", lambda *args: (
        ("whole", content) for content in outputs
    ))
    response = client.post("/api/documents", files={"files": ("scan.jpg", original)})
    assert response.status_code == 413
    assert client.get("/api/documents").json() == []


def test_pdf_without_explicit_preparation_does_not_run_photo_pipeline(client, monkeypatch):
    import backend.app

    def unexpected(*args, **kwargs):
        pytest.fail("PDF imports must keep their opt-in preparation behavior.")

    monkeypatch.setattr(backend.app, "automatic_recipe", unexpected)
    monkeypatch.setattr(backend.app, "recognize_metadata", unexpected)
    with pymupdf.open() as pdf:
        pdf.new_page()
        content = pdf.tobytes()
    response = client.post("/api/documents", files={"files": ("scan.pdf", content)})
    assert response.status_code == 201
    assert response.json()[0]["prepared_pages"] == []
