import hashlib
import json
import uuid

import pymupdf
import pytest

from backend.tests.test_api import client, image
from backend.preparation import PageRecipe


def upload(client, *, title="Captured score 2026-12-28 15:11:20 67f208ff", composer="", prepared=True):
    return client.post("/api/documents", files={"files": ("photo-1.jpg", image("white"))},
                       data={"title": title, "composer": composer,
                             "preparation": json.dumps([{"enabled": prepared}]),
                             "client_upload_id": str(uuid.uuid4())})


@pytest.fixture
def processing(monkeypatch):
    import backend.app
    monkeypatch.setattr(backend.app, "automatic_recipe", lambda *args:
                        PageRecipe(page=0, splits=[.25, .5, .75], clean=True))
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda *args, **kwargs: {
        "title": "Recognized title", "composer": "Recognized author", "warning": "",
    })


def test_reprocess_replaces_pages_updates_generated_metadata_and_preserves_original(client, processing):
    import backend.app
    response = upload(client)
    doc = response.json()[0]
    original = client.get(f"/api/files/{doc['files'][0]['id']}").content
    previous = doc["prepared_pages"][0]
    old_png = client.get(f"/api/prepared-pages/{previous['id']}").content
    result = client.post(f"/api/documents/{doc['id']}/reprocess",
                         json={"expected_pages": [previous["id"]]})
    assert result.status_code == 200
    updated = result.json()
    assert updated["id"] == doc["id"]
    assert updated["files"] == doc["files"]
    assert updated["created_at"].removesuffix("+00:00") == doc["created_at"].removesuffix("+00:00")
    assert updated["title"] == updated["document_title"] == "Recognized title"
    assert updated["composer"] == "Recognized author"
    assert [page["side"] for page in updated["prepared_pages"]] == ["part-1", "part-2", "part-3", "part-4"]
    assert all(page["source_file_id"] == doc["files"][0]["id"] for page in updated["prepared_pages"])
    assert client.get(f"/api/files/{doc['files'][0]['id']}").content == original
    assert client.get(f"/api/prepared-pages/{previous['id']}").status_code == 404
    assert not (backend.app.DATA / "files" / hashlib.sha256(old_png).hexdigest()).exists()
    # Original upload acknowledgement is immutable, even after reprocessing.
    with backend.app.Session(backend.app.engine) as db:
        receipt = db.query(backend.app.UploadReceipt).one()
        assert json.loads(receipt.response) == response.json()
        assert [page.position for page in db.get(backend.app.Document, doc["id"]).prepared_pages] == [0, 1, 2, 3]


def test_reprocess_preserves_saved_manual_metadata(client, processing):
    doc = upload(client, title="Manual title", composer="Manual composer").json()[0]
    patched = {"title": "Manual title", "composer": "Manual composer", "instrument": "Piano",
               "tags": "Keep", "notes": "Personal note."}
    client.patch(f"/api/documents/{doc['id']}", json=patched)
    response = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert response.status_code == 200
    for key, value in patched.items():
        assert response.json()[key] == value


def test_reprocess_preserves_manual_edits_saved_during_ocr(client, monkeypatch, processing):
    import backend.app
    doc = upload(client).json()[0]

    def recognize(*args, **kwargs):
        with backend.app.Session(backend.app.engine) as other:
            work = other.get(backend.app.Work, doc["work_id"])
            work.title = "Concurrent manual title"
            work.composer = "Concurrent manual composer"
            other.commit()
        return {"title": "Recognized title", "composer": "Recognized author", "warning": ""}

    monkeypatch.setattr(backend.app, "recognize_metadata", recognize)
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 200
    assert result.json()["title"] == "Concurrent manual title"
    assert result.json()["composer"] == "Concurrent manual composer"


def test_reprocess_updates_only_machine_warning_and_keeps_user_notes(client, monkeypatch, processing):
    import backend.app
    doc = upload(client).json()[0]
    client.patch(f"/api/documents/{doc['id']}", json={
        "title": doc["title"], "notes": "Personal note.\nAutomatic import: Old failure.",
    })
    monkeypatch.setattr(backend.app, "recognize_metadata", lambda *args, **kwargs: {
        "title": "Recognized title", "composer": "", "warning": "Composer could not be confidently read.",
    })
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 200
    assert result.json()["notes"] == "Personal note.\nAutomatic import: Composer could not be confidently read."


def test_reprocess_conflict_keeps_previous_pages(client, processing):
    doc = upload(client).json()[0]
    result = client.post(f"/api/documents/{doc['id']}/reprocess", json={"expected_pages": [str(uuid.uuid4())]})
    assert result.status_code == 409
    assert client.get("/api/documents").json()[0]["prepared_pages"] == doc["prepared_pages"]


def test_reprocess_rejects_newer_page_set_created_during_processing(client, monkeypatch, processing):
    import backend.app
    doc = upload(client).json()[0]
    page_id = doc["prepared_pages"][0]["id"]

    def recognize(*args, **kwargs):
        with backend.app.Session(backend.app.engine) as other:
            other.get(backend.app.PreparedPage, page_id).id = str(uuid.uuid4())
            other.commit()
        return {"title": "Recognized title", "composer": "", "warning": ""}

    monkeypatch.setattr(backend.app, "recognize_metadata", recognize)
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 409
    assert len(client.get("/api/documents").json()[0]["prepared_pages"]) == 1


@pytest.mark.parametrize("failure", ["geometry", "limit", "missing", "corrupt", "write", "commit"])
def test_failed_reprocess_retains_previous_page_set(client, monkeypatch, processing, failure):
    import backend.app
    doc = upload(client).json()[0]
    old_page = doc["prepared_pages"][0]["id"]
    original_path = backend.app.DATA / "files" / hashlib.sha256(image("white")).hexdigest()
    if failure == "geometry":
        def fail(*args):
            raise ValueError("Invalid geometry.")
        monkeypatch.setattr(backend.app, "automatic_recipe", fail)
        expected = 422
    elif failure == "limit":
        monkeypatch.setattr(backend.app, "MAX_BATCH", 1)
        expected = 413
    elif failure == "missing":
        original_path.unlink()
        expected = 409
    elif failure == "corrupt":
        original_path.write_bytes(b"corrupt fixture")
        expected = 422
    elif failure == "write":
        def fail(*args):
            raise OSError("Simulated storage failure.")
        monkeypatch.setattr(backend.app, "write_blobs", fail)
        with pytest.raises(OSError, match="Simulated storage failure"):
            client.post(f"/api/documents/{doc['id']}/reprocess")
        expected = None
    else:
        def fail(*args):
            raise RuntimeError("Simulated commit failure.")
        monkeypatch.setattr(backend.app.Session, "commit", fail)
        with pytest.raises(RuntimeError, match="Simulated commit failure"):
            client.post(f"/api/documents/{doc['id']}/reprocess")
        expected = None
    if expected:
        result = client.post(f"/api/documents/{doc['id']}/reprocess")
        assert result.status_code == expected
    assert client.get("/api/documents").json()[0]["prepared_pages"] == doc["prepared_pages"]
    assert client.get(f"/api/prepared-pages/{old_page}").status_code == 200


def test_reprocess_existing_unprepared_image_document(client, processing):
    doc = upload(client, prepared=False).json()[0]
    result = client.post(f"/api/documents/{doc['id']}/reprocess", json={"expected_pages": []})
    assert result.status_code == 200
    assert len(result.json()["prepared_pages"]) == 4
    assert client.get("/api/documents").json()[0]["id"] == doc["id"]


def test_reprocess_missing_document_and_pdf_are_rejected(client):
    assert client.post("/api/documents/missing/reprocess").status_code == 404
    with pymupdf.open() as pdf:
        pdf.new_page()
        content = pdf.tobytes()
    doc = client.post("/api/documents", files={"files": ("score.pdf", content)}).json()[0]
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 422
    assert client.get("/api/documents").json()[0]["prepared_pages"] == []


def test_reprocess_does_not_remove_a_prepared_blob_used_by_another_original(client, processing):
    doc = upload(client).json()[0]
    page_id = doc["prepared_pages"][0]["id"]
    png = client.get(f"/api/prepared-pages/{page_id}").content
    other = client.post("/api/documents", files={"files": ("shared.png", png)},
                        data={"title": "Keep", "preparation": json.dumps([{"enabled": False}])}).json()[0]
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 200
    assert client.get(f"/api/files/{other['files'][0]['id']}").content == png


def test_document_deleted_during_reprocessing_is_not_recreated(client, monkeypatch, processing):
    import backend.app
    doc = upload(client).json()[0]

    def recognize(*args, **kwargs):
        assert client.delete(f"/api/documents/{doc['id']}").status_code == 200
        return {"title": "Recognized title", "composer": "", "warning": ""}

    monkeypatch.setattr(backend.app, "recognize_metadata", recognize)
    result = client.post(f"/api/documents/{doc['id']}/reprocess")
    assert result.status_code == 404
    assert client.get("/api/documents").json() == []


def test_failed_blob_publication_leaves_no_partial_digest_file(client, monkeypatch):
    import backend.app
    from pathlib import Path
    content = b"synthetic immutable blob"
    digest = hashlib.sha256(content).hexdigest()

    def fail(*args):
        raise OSError("Simulated rename failure.")

    monkeypatch.setattr(Path, "replace", fail)
    with backend.app.archive_files(), pytest.raises(OSError, match="Simulated rename failure"):
        backend.app.write_blobs({digest: content})
    assert list((backend.app.DATA / "files").iterdir()) == []
