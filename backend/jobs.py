"""Durable FIFO processing with a single elected worker per archive."""

import fcntl
import json
import logging
import threading
import uuid
from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

ACTIVE = ("queued", "running")
LIMIT = 200


def now():
    return datetime.now(timezone.utc)


def timestamp(value):
    return value.replace(tzinfo=timezone.utc).isoformat() if value is not None else None


def describe(job, position=None):
    return {
        "id": job.id, "document_id": job.document_id, "title": job.title,
        "kind": job.kind, "status": job.status, "error": job.error,
        "created_at": timestamp(job.created_at), "started_at": timestamp(job.started_at),
        "finished_at": timestamp(job.finished_at), "queue_position": position,
    }


class JobQueue:
    def __init__(self, engine, directory, model, state, validate, execute):
        self.engine, self.directory, self.model = engine, directory, model
        self.state, self.validate, self.execute = state, validate, execute
        self.stopping = threading.Event()
        self.wake = threading.Event()
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._serve, name="archive-job-worker", daemon=True)
        self.thread.start()

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join()

    def submit(self, document_id, kind, expected_pages, request_id):
        options = json.dumps(expected_pages, separators=(",", ":"))
        # Serialize submissions across processes, without an existing DB transaction.
        with (self.directory / ".jobs.enqueue.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with Session(self.engine) as db:
                previous = db.scalar(select(self.model).where(self.model.request_id == request_id))
                if previous:
                    if (previous.document_id != document_id or previous.kind != kind
                            or previous.request_options != options):
                        raise HTTPException(409, "This request ID was already used for another task.")
                    return self.get(previous.id)
                pending = list(db.scalars(select(self.model).where(
                    self.model.status.in_(ACTIVE)).order_by(self.model.sequence)))
                if len(pending) >= LIMIT:
                    raise HTTPException(503, "The processing queue is full. Try again later.")
                predecessor = next((job for job in reversed(pending) if job.document_id == document_id), None)
                title, state = self.validate(db, document_id, kind, expected_pages, predecessor)
                job = self.model(
                    id=str(uuid.uuid4()), request_id=request_id, document_id=document_id,
                    title=title, kind=kind, status="queued", error="", created_at=now(),
                    request_options=options, input_state=json.dumps(state),
                    depends_on=predecessor.id if predecessor else None,
                )
                db.add(job)
                db.commit()
                job_id = job.id
        self.wake.set()
        return self.get(job_id)

    def list(self):
        with Session(self.engine) as db:
            active = list(db.scalars(select(self.model).where(
                self.model.status.in_(ACTIVE)).order_by(self.model.sequence)))
            completed = list(db.scalars(select(self.model).where(
                ~self.model.status.in_(ACTIVE)).order_by(self.model.sequence.desc()).limit(50)))
            position = 0
            result = []
            for job in active:
                if job.status == "queued":
                    position += 1
                result.append(describe(job, position if job.status == "queued" else None))
            return result + [describe(job) for job in completed]

    def get(self, job_id):
        for job in self.list():
            if job["id"] == job_id:
                return job
        with Session(self.engine) as db:
            job = db.scalar(select(self.model).where(self.model.id == job_id))
            if not job:
                raise HTTPException(404, "Task not found.")
            return describe(job)

    def _fail(self, job_id, message):
        with Session(self.engine) as db:
            job = db.scalar(select(self.model).where(self.model.id == job_id).with_for_update())
            # A post-commit cleanup failure must not overwrite committed success.
            if job and job.status == "running":
                job.status, job.error, job.finished_at = "failed", message[:2000], now()
                db.commit()

    def recover(self):
        """Only the elected worker calls this, after the previous worker is gone."""
        with Session(self.engine) as db:
            for job in db.scalars(select(self.model).where(self.model.status == "running")):
                job.status = "failed"
                job.error = "Processing was interrupted by a server restart. Please submit the task again."
                job.finished_at = now()
            db.commit()

    def process_one(self):
        with Session(self.engine) as db:
            job = db.scalar(select(self.model).where(self.model.status == "queued")
                            .order_by(self.model.sequence).limit(1).with_for_update())
            if job is None:
                return False
            job.status, job.started_at = "running", now()
            job_id, document_id, kind = job.id, job.document_id, job.kind
            expected = json.loads(job.input_state)
            dependency = job.depends_on
            db.commit()
        try:
            if dependency:
                with Session(self.engine) as db:
                    prior = db.scalar(select(self.model).where(self.model.id == dependency))
                    if prior is None or prior.status != "succeeded":
                        raise HTTPException(409, "A preceding task for this score failed. Review it before retrying.")
                    expected = json.loads(prior.result_state)

            def complete(db):
                job = db.scalar(select(self.model).where(self.model.id == job_id).with_for_update())
                job.status, job.finished_at = "succeeded", now()
                job.result_state = json.dumps(self.state(db, document_id))
                # The operation commits this status together with its new outputs.

            self.execute(kind, document_id, expected, complete)
        except HTTPException as exc:
            self._fail(job_id, str(exc.detail))
        except Exception:
            logging.getLogger(__name__).exception("Background task %s failed", job_id)
            self._fail(job_id, "An unexpected processing error occurred. Existing outputs were kept.")
        return True

    def _serve(self):
        while not self.stopping.is_set():
            try:
                with (self.directory / ".jobs.worker.lock").open("a") as lock:
                    try:
                        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        self.stopping.wait(1)
                        continue
                    self.recover()
                    while not self.stopping.is_set():
                        self.wake.clear()
                        if not self.process_one():
                            self.wake.wait(1)
            except Exception:
                logging.getLogger(__name__).exception("Background worker error; retrying")
                self.stopping.wait(1)
