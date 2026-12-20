# Score Archive

A personal sheet-music library for desktop and tablet. This first milestone includes
PDF/image uploads, duplicate detection, metadata editing, search, instrument filters,
and a fullscreen reader with tap/keyboard page turning and screen wake lock.
Imports support non-destructive page preparation and local OCR metadata suggestions.

## Run on your NAS

Create `.env` with `POSTGRES_PASSWORD=<a strong password>`, then run:

```sh
docker compose up --build -d
```

Open `http://<server>:5000`. This milestone has **no authentication**: use only on
a trusted private network, and do not expose port 5000 to the Internet. Device
fullscreen support varies. Wake lock requires a supported browser and a secure
context (HTTPS or localhost). For actual tablet use, terminate trusted HTTPS at
your NAS reverse proxy; plain LAN HTTP cannot keep the screen awake reliably.

Original files live in `archive-files`; metadata lives in PostgreSQL in
`archive-db`. Back up both together. Synchronization is not a backup.
The database schema is created on first startup; versioned migrations are not
implemented yet.

## Development

Python 3.13, Node.js 22+, and Tesseract with English and Czech language data:

```sh
sudo apt-get install tesseract-ocr tesseract-ocr-eng tesseract-ocr-ces
python -m venv .venv
.venv/bin/pip install -r backend/requirements.txt
cd frontend
npm ci
npm run build
cd ..
.venv/bin/uvicorn backend.app:app --host 0.0.0.0 --port 5000
```

Local development defaults to SQLite in `data/archive.db`. Set `DATABASE_URL` to
use PostgreSQL. Set `DATA_DIR` to change the original-file and SQLite location.
For frontend hot reload, run `npm run dev` in `frontend`; Vite proxies `/api` to
port 5000.

Run API tests with `.venv/bin/python -m pytest backend/tests`.

## Import behavior

- One document per file by default.
- Select "Combine images" to create a multi-page document. Images are sorted
  naturally by filename before upload; PDFs cannot be combined this way.
- Exact file duplicates reject the whole upload with HTTP 409.
- Originals are content-addressed and kept unchanged.
- Composer fields suggest existing names from the library, while allowing new names.
- Tags suggest existing values and appear as consistently colored chips. Use
  Enter or comma to add a tag, or select a suggestion; remove a chip with its × button.
- Works, documents, and files are separate records, leaving room for multiple
  editions/parts and future OMR derivatives. Edition management is not exposed yet.

## Page preparation and OCR

1. Select the originals in **Add scores**. Image EXIF orientation is respected.
2. Choose a source/page. Rotate by quarter-turns, drag crop corners (or enter
   percentages), and select a single page or a two-page spread. The split divider
   can be dragged or adjusted with its slider; output order is left, then right.
3. Optionally apply grayscale and gentle contrast. No despeckling is performed,
   because small marks may be musical notation. Expand **Result preview** to
   check the selected half/page.
4. OCR automatically reads the first prepared page's header and fills title and
   composer when found. It will not overwrite either field after a manual edit.
   Existing composer names are reused on a case-insensitive exact match.
5. Review the fields and press **Add files**. This is the only archive-creation
   step; previews and OCR do not create database records or retained source files.
6. In the reader, switch between **Original** and **Prepared**. Logical prepared
   pages retain their source-file/page mapping, even after a spread is split.

Preparation is enabled by default for images and optional for PDFs. PDF recipes
are per source page; the whole PDF is prepared on final import (up to 200 source
pages per file). Imports are limited to 400 output pages and 250 MB of prepared
images. Preparation input images are limited to 40 megapixels. Prepared pages
are stored as lossless PNGs alongside byte-identical originals, so allow additional
storage and include both the file volume and database in backups.

All OCR runs locally using Tesseract; no document is sent to an external service.
If Tesseract is unavailable, times out, or cannot identify a header, manual entry
remains available. Metadata extraction is heuristic, not guaranteed recognition.
One set of metadata applies to an upload batch; import unrelated works separately.
Preparation is currently configured during import, not on existing archive items.
Perspective correction, arbitrary-angle deskewing, and automatic stain removal
are not implemented.

## Next milestones

Collections/setlists, offline downloads/PWA, archive export and backup tooling,
authentication, advanced photography enhancements, and background OMR to MusicXML/MIDI
are not implemented in this first milestone.

The UI is currently English. Test material in `tmp/` is not bundled into the image.
