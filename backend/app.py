import fcntl
import asyncio
import hashlib
import io
import json
import logging
import os
import re
import uuid
from typing import Literal
from urllib.parse import urlsplit
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, String, Text, create_engine, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from pydantic import TypeAdapter, ValidationError

from backend.preparation import FileRecipe, PageRecipe, automatic_recipe, prepare_page, recognize_metadata, source_image
from backend import musicxml
from backend.jobs import JobQueue

DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
(DATA / "files").mkdir(exist_ok=True)
engine = create_engine(
    os.environ.get("DATABASE_URL", f"sqlite:///{DATA / 'archive.db'}")
)
MAX_FILE = 100 * 1024 * 1024
MAX_BATCH = 250 * 1024 * 1024
CAMERA_TITLE = re.compile(r"Captured score \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?: [0-9a-f]{8})?")


class Base(DeclarativeBase):
    pass


class Work(Base):
    __tablename__ = "works"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    title: Mapped[str] = mapped_column(String(300))
    composer: Mapped[str] = mapped_column(String(300), default="")
    instrument: Mapped[str] = mapped_column(String(300), default="")
    tags: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    documents: Mapped[list["Document"]] = relationship(back_populates="work")


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    work_id: Mapped[str] = mapped_column(ForeignKey("works.id"))
    title: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    work: Mapped[Work] = relationship(back_populates="documents")
    files: Mapped[list["SourceFile"]] = relationship(order_by="SourceFile.position")
    prepared_pages: Mapped[list["PreparedPage"]] = relationship(order_by="PreparedPage.position")
    musicxml_scores: Mapped[list["MusicXMLScore"]] = relationship(order_by="MusicXMLScore.position")


class SourceFile(Base):
    __tablename__ = "source_files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"))
    filename: Mapped[str] = mapped_column(String(500))
    digest: Mapped[str] = mapped_column(String(64), index=True)
    media_type: Mapped[str] = mapped_column(String(80))
    size: Mapped[int]
    pages: Mapped[int]
    position: Mapped[int]


class PreparedPage(Base):
    __tablename__ = "prepared_pages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"))
    source_file_id: Mapped[str] = mapped_column(ForeignKey("source_files.id"))
    source_file: Mapped[SourceFile] = relationship()
    source_page: Mapped[int]
    position: Mapped[int]
    digest: Mapped[str] = mapped_column(String(64))
    recipe: Mapped[str] = mapped_column(Text)
    side: Mapped[str] = mapped_column(String(8))


class UploadReceipt(Base):
    __tablename__ = "upload_receipts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    response: Mapped[str] = mapped_column(Text)


class MusicXMLScore(Base):
    __tablename__ = "musicxml_scores"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    document_id: Mapped[str] = mapped_column(ForeignKey("documents.id"), index=True)
    position: Mapped[int]
    digest: Mapped[str] = mapped_column(String(64), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BackgroundJob(Base):
    __tablename__ = "background_jobs"
    sequence: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    id: Mapped[str] = mapped_column(String(36), unique=True)
    request_id: Mapped[str] = mapped_column(String(36), unique=True)
    # No document FK: task history survives document deletion.
    document_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), index=True)
    error: Mapped[str] = mapped_column(Text, default="")
    request_options: Mapped[str] = mapped_column(Text)
    input_state: Mapped[str] = mapped_column(Text)
    result_state: Mapped[str | None] = mapped_column(Text)
    depends_on: Mapped[str | None] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


def session():
    with Session(engine) as db:
        yield db


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    app.state.jobs = JobQueue(engine, DATA, BackgroundJob, job_state, validate_job, execute_job)
    if os.environ.get("JOB_WORKER_ENABLED", "1") != "0":
        app.state.jobs.start()
    try:
        yield
    finally:
        await asyncio.to_thread(app.state.jobs.stop)


app = FastAPI(title="Score Archive", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://offline.scorearchive.invalid"],
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)


def describe(doc):
    work = doc.work
    return {
        "id": doc.id,
        "work_id": work.id,
        "title": work.title,
        "document_title": doc.title,
        "composer": work.composer,
        "instrument": work.instrument,
        "tags": work.tags,
        "notes": work.notes,
        "created_at": doc.created_at.isoformat(),
        "pages": sum(f.pages for f in doc.files),
        "size": sum(f.size for f in doc.files),
        "files": [
            {"id": f.id, "filename": f.filename, "media_type": f.media_type,
             "pages": f.pages, "size": f.size}
            for f in doc.files
        ],
        "prepared_pages": [
            {"id": page.id, "source_file_id": page.source_file_id,
             "source_page": page.source_page, "side": page.side,
             "recipe": json.loads(page.recipe)}
            for page in doc.prepared_pages
        ],
        "musicxml_scores": [
            {"id": score.id, "position": score.position,
             "created_at": score.created_at.isoformat(),
             "filename": f"score-{score.position + 1}.musicxml"}
            for score in doc.musicxml_scores
        ],
        "omr_available": bool(musicxml.executable()),
    }


@contextmanager
def archive_files():
    """Serialize blob publication/removal across threads and Linux server workers.

    Flush database writes before acquiring this lock to avoid reversing lock order.
    """
    with (DATA / ".files.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def remove_unreferenced_blobs(db: Session, digests: set[str]):
    """Caller holds archive_files() after committing document changes."""
    for digest in digests:
        if (db.scalar(select(SourceFile.id).where(SourceFile.digest == digest))
                or db.scalar(select(PreparedPage.id).where(PreparedPage.digest == digest))
                or db.scalar(select(MusicXMLScore.id).where(MusicXMLScore.digest == digest))):
            continue
        try:
            (DATA / "files" / digest).unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).exception("Could not remove unreferenced archive blob %s", digest)


def write_blobs(blobs: dict[str, bytes]):
    """Publish complete immutable blobs atomically while holding archive_files()."""
    for digest, content in blobs.items():
        path = DATA / "files" / digest
        if path.exists():
            continue
        temporary = path.with_name(f".{digest}.{uuid.uuid4()}.tmp")
        try:
            with temporary.open("xb") as output:
                output.write(content)
                output.flush()
                os.fsync(output.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def prepared_images(content, media, count, settings, automatic):
    overrides = {recipe.page: recipe for recipe in settings.pages} if settings.enabled else {}
    for page_number in range(count):
        image = source_image(content, media, page_number)
        recipe = (automatic_recipe(image, page_number) if automatic
                  else overrides.get(page_number, PageRecipe(page=page_number)))
        for side, png in prepare_page(image, recipe):
            yield page_number, recipe.model_dump_json(), side, png


@app.get("/api/health")
def health(db: Session = Depends(session)):
    db.execute(select(1))
    return {"status": "ok"}


@app.get("/api/documents")
def documents(db: Session = Depends(session)):
    return [describe(d) for d in db.scalars(
        select(Document).order_by(Document.created_at.desc())
    )]


def inspect_file(content):
    if content.startswith(b"%PDF-"):
        try:
            with pymupdf.open(stream=content, filetype="pdf") as pdf:
                if pdf.needs_pass or pdf.page_count == 0:
                    raise ValueError()
                return "application/pdf", pdf.page_count
        except Exception as exc:
            raise HTTPException(422, "Invalid, empty, or password-protected PDF.") from exc
    try:
        with Image.open(io.BytesIO(content)) as image:
            if image.format not in ("JPEG", "PNG", "WEBP"):
                raise ValueError()
            image.verify()
            return Image.MIME[image.format], 1
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Supported files: PDF, JPEG, PNG, and WebP.") from exc


@app.post("/api/documents", status_code=201)
def upload(
    files: list[UploadFile] = File(...),
    title: str = Form(""),
    composer: str = Form(""),
    instrument: str = Form(""),
    tags: str = Form(""),
    group: bool = Form(False),
    preparation: str = Form(""),
    client_upload_id: str | None = Form(None),
    db: Session = Depends(session),
):
    receipt = None
    if client_upload_id is not None:
        try:
            if len(client_upload_id) != 36:
                raise ValueError()
            client_upload_id = str(uuid.UUID(client_upload_id))
        except ValueError as exc:
            raise HTTPException(422, "Client upload ID must be a UUID.") from exc
        receipt = db.get(UploadReceipt, client_upload_id)
        if receipt:
            return json.loads(receipt.response)
        # Claim the ID in the creation transaction. A concurrent claimant waits
        # for this transaction, then replays its committed response on conflict.
        receipt = UploadReceipt(id=client_upload_id, response="[]")
        db.add(receipt)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            existing = db.get(UploadReceipt, client_upload_id)
            if existing:
                return json.loads(existing.response)
            raise
    if not 1 <= len(files) <= 100:
        raise HTTPException(422, "Upload between 1 and 100 files.")
    if any(len(v) > 300 for v in (title, composer, instrument)) or len(tags) > 2000:
        raise HTTPException(422, "Metadata is too long.")
    try:
        if len(preparation) > 200_000:
            raise ValueError()
        recipes = TypeAdapter(list[FileRecipe]).validate_json(preparation) if preparation else [FileRecipe() for _ in files]
        if len(recipes) != len(files):
            raise ValueError()
    except (ValidationError, ValueError) as exc:
        raise HTTPException(422, "Invalid page preparation settings.") from exc
    prepared = []
    total = 0
    seen = set()
    for file in files:
        content = file.file.read(MAX_FILE + 1)
        total += len(content)
        if len(content) > MAX_FILE or total > MAX_BATCH:
            raise HTTPException(413, "Maximum: 100 MB per file and 250 MB per upload.")
        media, pages = inspect_file(content)
        digest = hashlib.sha256(content).hexdigest()
        if digest in seen or db.scalar(select(SourceFile.id).where(SourceFile.digest == digest)):
            raise HTTPException(409, f"Duplicate file: {file.filename}")
        seen.add(digest)
        prepared.append((file.filename or "Untitled", content, media, pages, digest))
    if group and any(item[2] == "application/pdf" for item in prepared):
        raise HTTPException(422, "Only images can be combined into one document.")
    derivatives = {}
    derivative_size = 0
    output_pages = 0
    automatic_sources = set()
    for index, (_, content, media, count, digest) in enumerate(prepared):
        settings = recipes[index]
        automatic = not preparation and media != "application/pdf"
        if automatic:
            automatic_sources.add(digest)
        if not automatic and not settings.enabled and not (group and any(recipe.enabled for recipe in recipes)):
            continue
        if count > 200 or any(recipe.page >= count for recipe in settings.pages):
            raise HTTPException(422, "Preparation supports at most 200 source pages per file; page numbers must exist.")
        generated = []
        try:
            for output in prepared_images(content, media, count, settings, automatic):
                derivative_size += len(output[3])
                output_pages += 1
                if derivative_size > MAX_BATCH or output_pages > 400:
                    raise HTTPException(413, "Prepared import exceeds 250 MB or 400 output pages.")
                generated.append(output)
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, str(exc)) from exc
        derivatives[digest] = generated
    batches = [prepared] if group else [[item] for item in prepared]
    created = []
    blobs = {digest: content for _, content, _, _, digest in prepared}
    for batch in batches:
        name = title.strip() or Path(batch[0][0]).stem
        author = composer.strip()
        notes = ""
        if batch[0][4] in automatic_sources:
            # Existing camera clients send this generated title, not a user edit.
            placeholder = client_upload_id is not None and group and CAMERA_TITLE.fullmatch(title.strip())
            if not title.strip() or placeholder or not author:
                metadata = recognize_metadata(derivatives[batch[0][4]][0][3], wait=True)
                if (not title.strip() or placeholder) and metadata["title"]:
                    name = metadata["title"]
                if not author:
                    author = metadata["composer"]
                if metadata["warning"]:
                    notes = "Automatic import: " + metadata["warning"]
        work = Work(id=str(uuid.uuid4()), title=name, composer=author,
                    instrument=instrument.strip(), tags=tags.strip(), notes=notes)
        doc = Document(id=str(uuid.uuid4()), work=work, title=name,
                       created_at=datetime.now(timezone.utc))
        db.add(doc)
        for position, (filename, content, media, pages, digest) in enumerate(batch):
            source = SourceFile(
                id=str(uuid.uuid4()), filename=filename[:500], digest=digest,
                media_type=media, size=len(content), pages=pages, position=position
            )
            doc.files.append(source)
            generated = derivatives.get(digest)
            for number, recipe_json, side, png in generated or []:
                page_digest = hashlib.sha256(png).hexdigest()
                blobs[page_digest] = png
                doc.prepared_pages.append(PreparedPage(
                    id=str(uuid.uuid4()), source_file=source, source_page=number,
                    position=len(doc.prepared_pages), digest=page_digest,
                    recipe=recipe_json, side=side,
                ))
        created.append(doc)
    # Database writes precede the filesystem lock in both upload and deletion.
    db.flush()
    with archive_files():
        write_blobs(blobs)
        if receipt is not None:
            response = [describe(doc) for doc in created]
            receipt.response = json.dumps(response)
        db.commit()
    if receipt is not None:
        return response
    return [describe(doc) for doc in created]


@app.post("/api/ocr")
def ocr(file: UploadFile = File(...)):
    content = file.file.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise HTTPException(413, "OCR preview exceeds 100 MB.")
    media, _ = inspect_file(content)
    if media == "application/pdf":
        raise HTTPException(422, "Send an image of the prepared first page for OCR.")
    try:
        return recognize_metadata(content)
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, str(exc)) from exc


class Metadata(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    composer: str = Field(default="", max_length=300)
    instrument: str = Field(default="", max_length=300)
    tags: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=10000)


@app.patch("/api/documents/{document_id}")
def update(document_id: str, values: Metadata, db: Session = Depends(session)):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(404, "Document not found.")
    if not values.title.strip():
        raise HTTPException(422, "Title is required.")
    for key, value in values.model_dump().items():
        setattr(doc.work, key, value.strip())
    db.commit()
    return describe(doc)


class ReprocessOptions(BaseModel):
    expected_pages: list[uuid.UUID] | None = Field(default=None, max_length=400)


@app.post("/api/documents/{document_id}/reprocess")
def reprocess_document(document_id: str, options: ReprocessOptions | None = None, db: Session = Depends(session)):
    return _reprocess_document(document_id, options, db)


def _reprocess_document(document_id, options, db, on_success=None):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(404, "Document not found.")
    sources = [(file.id, file.digest, file.media_type, file.pages) for file in doc.files]
    previous_pages = [page.id for page in doc.prepared_pages]
    if not sources or len(sources) > 100 or any(media == "application/pdf" for _, _, media, _ in sources):
        raise HTTPException(422, "Automatic reprocessing supports image-only documents.")
    if options and options.expected_pages is not None and previous_pages != [str(id) for id in options.expected_pages]:
        raise HTTPException(409, "Prepared pages changed. Refresh the score before reprocessing.")
    needs_metadata = bool(CAMERA_TITLE.fullmatch(doc.work.title.strip())) or not doc.work.composer.strip()
    # Do expensive work without holding database row/write locks or changing the archive.
    db.rollback()
    outputs = []
    derivative_size = 0
    original_size = 0
    try:
        for source_id, digest, media, count in sources:
            with (DATA / "files" / digest).open("rb") as source:
                content = source.read(MAX_FILE + 1)
            original_size += len(content)
            if len(content) > MAX_FILE or original_size > MAX_BATCH:
                raise HTTPException(413, "Originals exceed the reprocessing size limit.")
            if hashlib.sha256(content).hexdigest() != digest:
                raise HTTPException(422, "An original file failed its integrity check. Existing pages were kept.")
            for number, recipe, side, png in prepared_images(content, media, count, FileRecipe(), True):
                derivative_size += len(png)
                if derivative_size > MAX_BATCH or len(outputs) >= 400:
                    raise HTTPException(413, "Prepared import exceeds 250 MB or 400 output pages.")
                outputs.append((source_id, number, recipe, side, png))
        metadata = recognize_metadata(outputs[0][4], wait=True) if needs_metadata else None
    except FileNotFoundError as exc:
        raise HTTPException(409, "An original file is no longer available. Refresh the score.") from exc
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, str(exc)) from exc
    doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if not doc:
        raise HTTPException(404, "Document was deleted while reprocessing.")
    db.refresh(doc, ["files", "prepared_pages"])
    if (previous_pages != [page.id for page in doc.prepared_pages]
            or sources != [(file.id, file.digest, file.media_type, file.pages) for file in doc.files]):
        raise HTTPException(409, "The document changed while reprocessing. Existing pages were kept.")
    work = db.scalar(select(Work).where(Work.id == doc.work_id).with_for_update())
    # Re-read metadata after OCR so concurrent manual edits cannot be overwritten.
    db.refresh(work)
    if metadata:
        if CAMERA_TITLE.fullmatch(work.title.strip()) and metadata["title"]:
            work.title = doc.title = metadata["title"]
        if not work.composer.strip() and metadata["composer"]:
            work.composer = metadata["composer"]
    notes = "".join(line for line in work.notes.splitlines(keepends=True) if not line.startswith("Automatic import: "))
    if metadata and metadata["warning"] and (CAMERA_TITLE.fullmatch(work.title.strip()) or not work.composer.strip()):
        notes += ("" if not notes or notes.endswith("\n") else "\n") + "Automatic import: " + metadata["warning"]
    work.notes = notes[:10000]
    old_digests = {page.digest for page in doc.prepared_pages}
    old_digests.update(score.digest for score in doc.musicxml_scores)
    db.execute(delete(MusicXMLScore).where(MusicXMLScore.document_id == document_id))
    db.expire(doc, ["musicxml_scores"])
    db.execute(delete(PreparedPage).where(PreparedPage.document_id == document_id))
    db.expire(doc, ["prepared_pages"])
    blobs = {}
    for position, (source_id, number, recipe, side, png) in enumerate(outputs):
        digest = hashlib.sha256(png).hexdigest()
        blobs[digest] = png
        db.add(PreparedPage(id=str(uuid.uuid4()), document_id=document_id, source_file_id=source_id,
                            source_page=number, position=position,
                            digest=digest, recipe=recipe, side=side))
    db.flush()
    db.expire(doc, ["prepared_pages"])
    response = describe(doc)
    if on_success:
        on_success(db)
        db.flush()
    with archive_files():
        write_blobs(blobs)
        db.commit()
        remove_unreferenced_blobs(db, old_digests)
    return response


@app.post("/api/documents/{document_id}/musicxml")
def convert_musicxml(document_id: str, options: ReprocessOptions | None = None, db: Session = Depends(session)):
    return _convert_musicxml(document_id, options, db)


def _convert_musicxml(document_id, options, db, on_success=None):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(404, "Document not found.")
    snapshot = [(page.id, page.digest) for page in doc.prepared_pages]
    previous = [score.id for score in doc.musicxml_scores]
    if not snapshot or len(snapshot) > musicxml.MAX_OMR_PAGES:
        raise HTTPException(422, "Prepare 1–50 pages before converting to MusicXML.")
    if options and options.expected_pages is not None and [p[0] for p in snapshot] != [str(id) for id in options.expected_pages]:
        raise HTTPException(409, "Prepared pages changed. Refresh before converting.")
    if not musicxml.executable():
        raise HTTPException(503, "MusicXML conversion requires Audiveris on the server. See the OMR setup guide.")
    db.rollback()
    # One expensive OMR process across all server workers; do not hold archive/DB
    # locks during recognition. Existing MusicXML stays available until success.
    with (DATA / ".omr.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise HTTPException(409, "Another MusicXML conversion is running. Try again later.") from exc
        try:
            paths = []
            total = 0
            for _, digest in snapshot:
                path = DATA / "files" / digest
                with path.open("rb") as source:
                    content = source.read(MAX_BATCH + 1)
                total += len(content)
                if total > MAX_BATCH:
                    raise HTTPException(413, "Prepared pages exceed the conversion size limit.")
                if hashlib.sha256(content).hexdigest() != digest:
                    raise HTTPException(422, "A prepared page failed its integrity check.")
                paths.append(path)
            scores = musicxml.convert(paths, DATA)
            if not 1 <= len(scores) <= musicxml.MAX_SCORES or sum(map(len, scores)) > musicxml.MAX_XML * 2:
                raise musicxml.ConversionError("The converter returned an unsupported output size.")
            # Validate even custom/updated engine adapters before publication.
            scores = [musicxml.normalize_musicxml(score) for score in scores]
        except FileNotFoundError as exc:
            raise HTTPException(409, "Prepared pages are no longer available. Refresh the score.") from exc
        except (musicxml.ConversionError, OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
        if not doc:
            raise HTTPException(404, "Document was deleted while converting.")
        db.refresh(doc, ["prepared_pages", "musicxml_scores"])
        if (snapshot != [(page.id, page.digest) for page in doc.prepared_pages]
                or previous != [score.id for score in doc.musicxml_scores]):
            raise HTTPException(409, "Document changed while converting. Existing outputs were kept.")
        old_digests = {score.digest for score in doc.musicxml_scores}
        db.execute(delete(MusicXMLScore).where(MusicXMLScore.document_id == document_id))
        db.expire(doc, ["musicxml_scores"])
        blobs = {}
        for position, content in enumerate(scores):
            digest = hashlib.sha256(content).hexdigest()
            blobs[digest] = content
            db.add(MusicXMLScore(id=str(uuid.uuid4()), document_id=document_id, position=position,
                                digest=digest, created_at=datetime.now(timezone.utc)))
        db.flush()
        db.expire(doc, ["musicxml_scores"])
        response = describe(doc)
        if on_success:
            on_success(db)
            db.flush()
        with archive_files():
            write_blobs(blobs)
            db.commit()
            remove_unreferenced_blobs(db, old_digests)
        return response


def job_state(db, document_id):
    doc = db.get(Document, document_id)
    if not doc:
        raise HTTPException(404, "The score was deleted before processing could finish.")
    db.refresh(doc, ["files", "prepared_pages", "musicxml_scores"])
    return {
        "files": [[f.id, f.digest, f.media_type, f.pages] for f in doc.files],
        "prepared": [[p.id, p.digest] for p in doc.prepared_pages],
        "musicxml": [[s.id, s.digest] for s in doc.musicxml_scores],
    }


def validate_job(db, document_id, kind, expected_pages, predecessor):
    state = job_state(db, document_id)
    doc = db.get(Document, document_id)
    if expected_pages is not None and expected_pages != [p[0] for p in state["prepared"]]:
        raise HTTPException(409, "Prepared pages changed. Refresh the score before submitting a task.")
    if kind == "reprocess":
        if not state["files"] or any(f[2] == "application/pdf" for f in state["files"]):
            raise HTTPException(422, "Automatic reprocessing supports image-only documents.")
    else:
        if not musicxml.executable():
            raise HTTPException(503, "MusicXML conversion requires Audiveris on the server.")
        if not state["prepared"] and not (predecessor and predecessor.kind == "reprocess"):
            raise HTTPException(422, "Prepare pages before converting to MusicXML.")
        if len(state["prepared"]) > musicxml.MAX_OMR_PAGES:
            raise HTTPException(422, "MusicXML conversion supports at most 50 prepared pages.")
    return doc.work.title, state


def execute_job(kind, document_id, expected_state, complete):
    with Session(engine) as db:
        if job_state(db, document_id) != expected_state:
            raise HTTPException(409, "The score changed after this task was queued. Refresh and submit it again.")
        options = ReprocessOptions(expected_pages=[p[0] for p in expected_state["prepared"]])
        operation = _reprocess_document if kind == "reprocess" else _convert_musicxml
        operation(document_id, options, db, on_success=complete)


class JobOptions(ReprocessOptions):
    kind: Literal["reprocess", "musicxml"]
    request_id: uuid.UUID = Field(default_factory=uuid.uuid4)


@app.post("/api/documents/{document_id}/jobs", status_code=202)
def enqueue_job(document_id: uuid.UUID, options: JobOptions):
    return app.state.jobs.submit(str(document_id), options.kind,
                                 [str(id) for id in options.expected_pages] if options.expected_pages is not None else None,
                                 str(options.request_id))


@app.get("/api/jobs")
def background_jobs():
    return {"jobs": app.state.jobs.list()}


@app.get("/api/jobs/{job_id}")
def background_job(job_id: uuid.UUID):
    return app.state.jobs.get(str(job_id))


@app.websocket("/api/jobs/ws")
async def job_updates(websocket: WebSocket):
    origin = websocket.headers.get("origin")
    if origin and origin != "https://offline.scorearchive.invalid":
        try:
            parsed = urlsplit(origin)
            allowed = parsed.scheme in ("http", "https") and parsed.netloc == websocket.headers.get("host")
        except ValueError:
            allowed = False
        if not allowed:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    previous, heartbeat = None, 0
    try:
        while True:
            snapshot = await asyncio.to_thread(app.state.jobs.list)
            serialized = json.dumps(snapshot)
            if serialized != previous:
                await websocket.send_json({"type": "jobs", "jobs": snapshot})
                previous, heartbeat = serialized, 0
            elif heartbeat >= 15:
                await websocket.send_json({"type": "ping"})
                heartbeat = 0
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=1)
            except TimeoutError:
                heartbeat += 1
    except WebSocketDisconnect:
        pass


@app.get("/api/musicxml/{score_id}")
def musicxml_score(score_id: str, db: Session = Depends(session)):
    score = db.get(MusicXMLScore, score_id)
    if not score:
        raise HTTPException(404, "MusicXML score not found.")
    return FileResponse(DATA / "files" / score.digest, media_type="application/vnd.recordare.musicxml+xml",
                        filename=f"score-{score.position + 1}.musicxml", content_disposition_type="attachment",
                        headers={"X-Content-Type-Options": "nosniff"})


@app.get("/api/files/{file_id}")
def original(file_id: str, db: Session = Depends(session)):
    file = db.get(SourceFile, file_id)
    if not file:
        raise HTTPException(404, "File not found.")
    return FileResponse(DATA / "files" / file.digest, media_type=file.media_type,
                        filename=file.filename, content_disposition_type="inline")


@app.delete("/api/documents/{document_id}")
def delete_document(document_id: str, db: Session = Depends(session)):
    doc = db.scalar(select(Document).where(Document.id == document_id).with_for_update())
    if not doc:
        raise HTTPException(404, "Document not found.")
    work_id = doc.work_id
    digests = set(db.scalars(select(SourceFile.digest).where(SourceFile.document_id == document_id)))
    digests.update(db.scalars(select(PreparedPage.digest).where(PreparedPage.document_id == document_id)))
    digests.update(db.scalars(select(MusicXMLScore.digest).where(MusicXMLScore.document_id == document_id)))
    db.execute(delete(MusicXMLScore).where(MusicXMLScore.document_id == document_id))
    db.execute(delete(PreparedPage).where(PreparedPage.document_id == document_id))
    db.execute(delete(SourceFile).where(SourceFile.document_id == document_id))
    db.execute(delete(Document).where(Document.id == document_id))
    if not db.scalar(select(Document.id).where(Document.work_id == work_id)):
        db.execute(delete(Work).where(Work.id == work_id))
    db.flush()
    with archive_files():
        db.commit()
        remove_unreferenced_blobs(db, digests)
    # Immutable upload receipts remain valid acknowledgements and never recreate data.
    return {"deleted": document_id}


@app.get("/api/prepared-pages/{page_id}")
def prepared_page(page_id: str, db: Session = Depends(session)):
    page = db.get(PreparedPage, page_id)
    if not page:
        raise HTTPException(404, "Prepared page not found.")
    return FileResponse(DATA / "files" / page.digest, media_type="image/png")


DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
