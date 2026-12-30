import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from starlette.websockets import WebSocketDisconnect

from backend.jobs import JobQueue
from backend.preparation import PageRecipe
from backend.tests.test_api import client, image
from backend.tests.test_musicxml import SCORE


@pytest.fixture
def queued_client(monkeypatch, request):
    monkeypatch.setenv("JOB_WORKER_ENABLED", "0")
    current = request.getfixturevalue("client")
    import backend.app
    from backend import musicxml
    monkeypatch.setattr(musicxml, "executable", lambda: "/test/audiveris")
    monkeypatch.setattr(musicxml, "convert", lambda *args: [SCORE])
    monkeypatch.setattr(backend.app, "automatic_recipe", lambda *args: PageRecipe(page=0, clean=True))
    return current


def upload(client, color="white"):
    response = client.post("/api/documents", files={"files": ("test.jpg", image(color))},
                           data={"title": "Saved score", "composer": "Saved composer",
                                 "preparation": json.dumps([{"enabled": True}])})
    assert response.status_code == 201
    return response.json()[0]


def submit(client, doc, kind="reprocess", request_id=None):
    return client.post(f"/api/documents/{doc['id']}/jobs", json={
        "kind": kind, "request_id": request_id or str(uuid.uuid4()),
        "expected_pages": [page["id"] for page in doc["prepared_pages"]],
    })


def service():
    import backend.app
    return backend.app.app.state.jobs


def test_submission_returns_immediately_without_processing(queued_client, monkeypatch):
    doc = upload(queued_client)
    from backend import musicxml
    monkeypatch.setattr(musicxml, "convert", lambda *args: pytest.fail("Recognition ran inside submission"))
    response = submit(queued_client, doc, "musicxml")
    assert response.status_code == 202
    job = response.json()
    assert job["status"] == "queued" and job["queue_position"] == 1
    assert queued_client.get("/api/jobs").json()["jobs"] == [job]
    assert queued_client.get(f"/api/jobs/{job['id']}").json() == job
    assert queued_client.get("/api/documents").json()[0]["musicxml_scores"] == []


def test_fifo_jobs_and_per_document_dependency_use_new_prepared_pages(queued_client):
    doc = upload(queued_client)
    first = submit(queued_client, doc).json()
    second = submit(queued_client, doc, "musicxml").json()
    assert [first["queue_position"], second["queue_position"]] == [1, 2]
    assert service().process_one()
    changed = queued_client.get("/api/documents").json()[0]
    assert changed["prepared_pages"][0]["id"] != doc["prepared_pages"][0]["id"]
    assert service().get(first["id"])["status"] == "succeeded"
    assert service().get(second["id"])["status"] == "queued"
    assert service().process_one()
    assert service().get(second["id"])["status"] == "succeeded"
    assert len(queued_client.get("/api/documents").json()[0]["musicxml_scores"]) == 1
    assert not service().process_one()


def test_retry_request_id_returns_same_job_even_after_success(queued_client):
    doc = upload(queued_client)
    request_id = str(uuid.uuid4())
    first = submit(queued_client, doc, request_id=request_id).json()
    assert submit(queued_client, doc, request_id=request_id).json()["id"] == first["id"]
    service().process_one()
    retry = submit(queued_client, doc, request_id=request_id)
    assert retry.status_code == 202 and retry.json()["status"] == "succeeded"
    assert len(service().list()) == 1
    assert submit(queued_client, doc, "musicxml", request_id).status_code == 409


def test_concurrent_network_retries_submit_only_one_durable_job(queued_client):
    doc = upload(queued_client)
    request_id = str(uuid.uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(submit, queued_client, doc, "reprocess", request_id) for _ in range(2)]
        results = [future.result(timeout=10) for future in futures]
    assert all(result.status_code == 202 for result in results)
    assert results[0].json()["id"] == results[1].json()["id"]
    assert len(service().list()) == 1


def test_queue_capacity_is_released_after_completion(queued_client, monkeypatch):
    from backend import jobs
    monkeypatch.setattr(jobs, "LIMIT", 1)
    doc = upload(queued_client)
    assert submit(queued_client, doc).status_code == 202
    assert submit(queued_client, doc).status_code == 503
    service().process_one()
    current = queued_client.get("/api/documents").json()[0]
    assert submit(queued_client, current).status_code == 202


def test_stale_page_submission_is_rejected_without_adding_job(queued_client):
    doc = upload(queued_client)
    doc["prepared_pages"] = []
    assert submit(queued_client, doc).status_code == 409
    assert service().list() == []


def test_changed_or_deleted_scores_fail_without_recreating_them(queued_client):
    doc = upload(queued_client)
    job = submit(queued_client, doc).json()
    assert queued_client.post(f"/api/documents/{doc['id']}/reprocess").status_code == 200
    service().process_one()
    assert service().get(job["id"])["status"] == "failed"
    assert "changed" in service().get(job["id"])["error"]
    current = queued_client.get("/api/documents").json()[0]
    job = submit(queued_client, current).json()
    assert queued_client.delete(f"/api/documents/{doc['id']}").status_code == 200
    service().process_one()
    assert service().get(job["id"])["status"] == "failed"
    assert "deleted" in service().get(job["id"])["error"]
    assert queued_client.get("/api/documents").json() == []
    assert len(service().list()) == 2  # History deliberately has no document FK.


def test_failure_reason_and_failed_dependencies_are_persisted(queued_client, monkeypatch):
    from backend import musicxml
    doc = upload(queued_client)
    first = submit(queued_client, doc, "musicxml").json()
    second = submit(queued_client, doc).json()

    def fail(*args):
        raise musicxml.ConversionError("Staff lines are too small.")

    monkeypatch.setattr(musicxml, "convert", fail)
    service().process_one()
    service().process_one()
    assert service().get(first["id"])["error"] == "Staff lines are too small."
    assert "preceding task" in service().get(second["id"])["error"]
    assert all(job["status"] == "failed" for job in service().list())
    assert queued_client.get("/api/documents").json()[0]["prepared_pages"] == doc["prepared_pages"]


def test_task_and_output_success_are_committed_in_one_transaction(queued_client, monkeypatch):
    import backend.app
    doc = upload(queued_client)
    job = submit(queued_client, doc).json()

    def fail(*args):
        raise OSError("Storage failure.")

    monkeypatch.setattr(backend.app, "write_blobs", fail)
    service().process_one()
    assert service().get(job["id"])["status"] == "failed"
    assert queued_client.get("/api/documents").json()[0]["prepared_pages"] == doc["prepared_pages"]
    with backend.app.Session(backend.app.engine) as db:
        row = db.query(backend.app.BackgroundJob).one()
        assert row.result_state is None


def test_commit_failure_cannot_publish_false_job_success(queued_client, monkeypatch):
    import backend.app
    doc = upload(queued_client)
    job = submit(queued_client, doc).json()
    original_write = backend.app.write_blobs
    original_commit = backend.app.Session.commit

    def write_then_fail_commit(blobs):
        original_write(blobs)

        def fail_once(db):
            monkeypatch.setattr(backend.app.Session, "commit", original_commit)
            raise RuntimeError("Simulated commit failure.")

        monkeypatch.setattr(backend.app.Session, "commit", fail_once)

    monkeypatch.setattr(backend.app, "write_blobs", write_then_fail_commit)
    service().process_one()
    assert service().get(job["id"])["status"] == "failed"
    assert queued_client.get("/api/documents").json()[0]["prepared_pages"] == doc["prepared_pages"]


def test_restart_recovery_retains_waiting_jobs_and_marks_interrupted_job(queued_client):
    import backend.app
    doc = upload(queued_client)
    first = submit(queued_client, doc).json()
    second = submit(queued_client, upload(queued_client, "blue")).json()
    with backend.app.Session(backend.app.engine) as db:
        row = db.query(backend.app.BackgroundJob).filter_by(id=first["id"]).one()
        row.status = "running"
        db.commit()
    replacement = JobQueue(service().engine, service().directory, service().model,
                           service().state, service().validate, service().execute)
    replacement.recover()
    assert replacement.get(first["id"])["status"] == "failed"
    assert "restart" in replacement.get(first["id"])["error"]
    assert replacement.get(second["id"])["status"] == "queued"
    replacement.process_one()
    assert replacement.get(second["id"])["status"] == "succeeded"


def test_multiple_worker_instances_elect_only_one_fifo_executor(queued_client):
    import backend.app
    first = submit(queued_client, upload(queued_client)).json()
    second = submit(queued_client, upload(queued_client, "blue")).json()
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def execute(kind, document_id, state, complete):
        calls.append(document_id)
        if len(calls) == 1:
            entered.set()
            assert release.wait(5)
        with backend.app.Session(backend.app.engine) as db:
            complete(db)
            db.commit()
        if len(calls) == 2:
            finished.set()

    primary = service()
    primary.execute = execute
    other = JobQueue(primary.engine, primary.directory, primary.model,
                     primary.state, primary.validate, execute)
    primary.start()
    other.start()
    try:
        assert entered.wait(5)
        assert len(calls) == 1
        assert primary.get(first["id"])["status"] == "running"
        assert primary.get(second["id"])["status"] == "queued"
        release.set()
        assert finished.wait(5)
    finally:
        release.set()
        primary.stop()
        other.stop()
    assert calls == [first["document_id"], second["document_id"]]


@pytest.mark.parametrize("origin", [None, "http://testserver", "https://offline.scorearchive.invalid"])
def test_websocket_sends_snapshot_and_finished_status(queued_client, origin):
    doc = upload(queued_client)
    job = submit(queued_client, doc).json()
    headers = {"origin": origin} if origin else {}
    with queued_client.websocket_connect("/api/jobs/ws", headers=headers) as socket:
        initial = socket.receive_json()
        assert initial["type"] == "jobs" and initial["jobs"][0]["status"] == "queued"
        service().process_one()
        updated = socket.receive_json()
        assert updated["jobs"][0]["id"] == job["id"] and updated["jobs"][0]["status"] == "succeeded"


def test_websocket_rejects_cross_origin_subscription(queued_client):
    with pytest.raises(WebSocketDisconnect) as error:
        with queued_client.websocket_connect("/api/jobs/ws", headers={"origin": "https://untrusted.invalid"}):
            pytest.fail("Cross-origin connection accepted")
    assert error.value.code == 1008
