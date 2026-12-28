import hashlib
import io
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel, Field
from sqlalchemy import DateTime, ForeignKey, String, Text, create_engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship
from pydantic import TypeAdapter, ValidationError

from backend.preparation import FileRecipe, PageRecipe, automatic_recipe, prepare_page, recognize_metadata, source_image

DATA = Path(os.environ.get("DATA_DIR", "data")).resolve()
DATA.mkdir(parents=True, exist_ok=True)
(DATA / "files").mkdir(exist_ok=True)
engine = create_engine(
    os.environ.get("DATABASE_URL", f"sqlite:///{DATA / 'archive.db'}")
)
MAX_FILE = 100 * 1024 * 1024
MAX_BATCH = 250 * 1024 * 1024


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


def session():
    with Session(engine) as db:
        yield db


@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(engine)
    yield


app = FastAPI(title="Score Archive", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://offline.scorearchive.invalid"],
    allow_methods=["GET", "POST", "PATCH"],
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
    }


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
        overrides = {recipe.page: recipe for recipe in settings.pages} if settings.enabled else {}
        generated = []
        try:
            for page_number in range(count):
                image = source_image(content, media, page_number)
                recipe = (automatic_recipe(image, page_number) if automatic
                          else overrides.get(page_number, PageRecipe(page=page_number)))
                for side, png in prepare_page(image, recipe):
                    derivative_size += len(png)
                    output_pages += 1
                    if derivative_size > MAX_BATCH or output_pages > 400:
                        raise HTTPException(413, "Prepared import exceeds 250 MB or 400 output pages.")
                    generated.append((page_number, recipe.model_dump_json(), side, png))
        except (ValueError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, str(exc)) from exc
        derivatives[digest] = generated
    batches = [prepared] if group else [[item] for item in prepared]
    created = []
    # Content-addressed originals are immutable and can be safely reused.
    for filename, content, media, pages, digest in prepared:
        path = DATA / "files" / digest
        if not path.exists():
            path.write_bytes(content)
    for batch in batches:
        name = title.strip() or Path(batch[0][0]).stem
        author = composer.strip()
        notes = ""
        if batch[0][4] in automatic_sources:
            # Existing camera clients send this generated title, not a user edit.
            placeholder = (client_upload_id is not None and group and re.fullmatch(
                r"Captured score \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?: [0-9a-f]{8})?", title.strip()
            ))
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
                path = DATA / "files" / page_digest
                if not path.exists():
                    path.write_bytes(png)
                doc.prepared_pages.append(PreparedPage(
                    id=str(uuid.uuid4()), source_file=source, source_page=number,
                    position=len(doc.prepared_pages), digest=page_digest,
                    recipe=recipe_json, side=side,
                ))
        created.append(doc)
    if receipt is not None:
        db.flush()
        response = [describe(doc) for doc in created]
        receipt.response = json.dumps(response)
        db.commit()
        return response
    db.commit()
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


@app.get("/api/files/{file_id}")
def original(file_id: str, db: Session = Depends(session)):
    file = db.get(SourceFile, file_id)
    if not file:
        raise HTTPException(404, "File not found.")
    return FileResponse(DATA / "files" / file.digest, media_type=file.media_type,
                        filename=file.filename, content_disposition_type="inline")


@app.get("/api/prepared-pages/{page_id}")
def prepared_page(page_id: str, db: Session = Depends(session)):
    page = db.get(PreparedPage, page_id)
    if not page:
        raise HTTPException(404, "Prepared page not found.")
    return FileResponse(DATA / "files" / page.digest, media_type="image/png")


DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True), name="frontend")
