import importlib
import io
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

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


def test_packaged_tablet_cors(client):
    origin = "https://offline.scorearchive.invalid"
    response = client.get("/api/documents", headers={"Origin": origin})
    assert response.headers["access-control-allow-origin"] == origin
    response = client.options("/api/documents/example", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "content-type",
    })
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    response = client.get("/api/documents", headers={"Origin": "https://untrusted.example"})
    assert "access-control-allow-origin" not in response.headers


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
