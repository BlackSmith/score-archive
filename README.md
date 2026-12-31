# Score Archive

A personal sheet-music archive for desktop and Android tablets. Keep your original
PDFs and scans, prepare readable pages, and take your selected scores offline.

[Quick start](#run-on-your-nas) · [Android app](#android-apk) ·
[Development](#development) · [CI and images](#github-actions)

## Features

- **Organize your library:** cards or a table, title/composer search, instrument
  filters, reusable colored tags and duplicate detection.
- **Delete from the server:** open a score's details and choose **Delete from server…**,
  then confirm permanent deletion. Downloaded tablet copies remain separate.
- **Preserve originals:** imported files remain byte-for-byte unchanged; rotations,
  crops, spread splits and cleaned pages are stored separately.
- **Read comfortably:** tap to turn pages, switch between original/prepared
  versions, and enter fullscreen with supported screen-awake behavior.
- **Prepare scans:** respect EXIF orientation, rotate, crop, split photographed
  spreads or side-by-side sheets, and suggest title/composer with local Tesseract OCR.
- **Use Android online or offline:** one library combines server and downloaded
  scores automatically, with availability indicators and local-copy controls.
- **Capture without interruptions:** continuous camera preview, page thumbnails,
  removal/retakes and explicit score boundaries without metadata prompts.
- **Upload later:** app-private drafts and a persistent, server-bound queue retain
  photos across restarts and retry interrupted transfers without duplicate imports.
- **Update the Android app:** checks for stable GitHub Releases and offers a
  verified APK download followed by Android's confirmation-based installer.

> **Private-network application:** authentication is not implemented. Do not expose
> the server directly to the Internet. Use a trusted network and trusted HTTPS.

## Screenshots

### Desktop library

Compact score cards with shared search and filtering; a table view is also available.

![Desktop score library with compact cards and search](docs/screenshots/desktop-library.png)

### Sheet reader

Original/prepared versions, page navigation and fullscreen reading.

![Prepared sheet music in the reader with page controls](docs/screenshots/score-reader.png)

### Android library

Downloaded/online-only indicators, icon-only local-copy actions and sidebar status.
Captured on a Lenovo tablet running Android app 0.3.1.

<img src="docs/screenshots/tablet-library.png" alt="Android tablet library with downloaded scores, Settings and connection status" width="560">

Screenshots show the development library; its scores are not bundled with the app.

## Stack

| Component | Technology |
| --- | --- |
| Web UI | React, TypeScript, Vite and PDF.js |
| Server | FastAPI, SQLAlchemy and local Tesseract OCR |
| Storage | PostgreSQL in Docker; SQLite for development; originals stored outside the database |
| Android | Java, WebView, CameraX and app-private offline snapshots |

Build and deployment checks are described in [CI documentation](docs/ci.md).

## Run on your NAS

Create `.env` with `POSTGRES_PASSWORD=<a strong password>`, then run:

```sh
docker compose pull
docker compose up -d
```

The application image includes the server and web frontend. Compose pulls it
from GitHub Container Registry; no local build or source dependencies are needed.
To pin a published version, add
`SCORE_ARCHIVE_IMAGE=ghcr.io/blacksmith/score-archive:v0.3.1` to `.env`.
Use only a tag that has successfully been published by CI. If the package is
private, authenticate first with `docker login ghcr.io` using a token with
`read:packages` access.

To update, run `docker compose pull` followed by `docker compose up -d` again.
Do not use `docker compose down --volumes` when updating: it deletes archive data.

Open `http://<server>:5000`. The server has **no authentication**: use only on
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
sudo apt-get install tesseract-ocr tesseract-ocr-eng tesseract-ocr-ces tesseract-ocr-osd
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

## GitHub Actions

The [CI workflow](.github/workflows/ci.yml) runs backend tests, frontend typecheck
and build, Android build/lint/emulator tests, and a Docker/PostgreSQL smoke test.
Build artifacts include debug APKs, test reports and a loadable Docker image.
Successful pushes to `master` and `v*` tags automatically publish amd64/arm64 images
to `ghcr.io/blacksmith/score-archive`; pull requests never publish.
Each successful `master` publication updates both `stable` and `latest` and
also provides a `sha-<full-commit-SHA>` tag.
See [CI documentation](docs/ci.md) for setup, image tags and signing limits.

## Android APK

An Android client is available in [`android/`](android/README.md), with build,
USB installation, and server-connection instructions. It uses the same server
and archive as the web app. It includes a native multi-file picker, configurable
server address, and fullscreen reading mode that keeps the screen awake.
One library automatically combines online and downloaded scores, with per-score
download indicators and availability filters. Connection settings, continuous
camera capture are in the sidebar, with Settings and photo-counted upload status
at the bottom.
Camera thumbnails can be reviewed, removed or retaken offline; **Next score**
separates works without requiring metadata before capture. Queued pages upload
when their server becomes reachable. See the Android guide for storage and retry behavior.
**Settings → Check for updates** checks public GitHub Releases manually; the
library also checks periodically while open. Updates require a matching signing
key and user confirmation. See [Android update setup](android/README.md#application-updates-through-github-releases)
before publishing or transitioning an existing debug installation.

## Import behavior

- One document per file by default.
- Select "Combine images" to create a multi-page document. Images are sorted
  naturally by filename before upload; PDFs cannot be combined this way.
- Exact file duplicates reject the whole upload with HTTP 409.
- Originals are content-addressed and kept unchanged.
- In a score's details, **Delete from server…** opens a confirmation dialog naming
  the score. Confirming removes its server document, originals and prepared pages,
  except file bytes still referenced by another score. Existing tablet downloads
  are not deleted or revoked; remove those separately with **Remove local copy**.
  Server deletion is unavailable for offline/local-only scores.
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

### Automatic camera imports

Image uploads without explicit `preparation` settings (including the existing
Android camera queue) are processed on the server before the upload completes:

1. Apply EXIF orientation once, then detect quarter-turn rotation with Tesseract
   orientation detection, header readability, and a conservative staff-direction fallback.
2. Detect shaded paper against its background with adaptive brightness separation.
   Split rows of up to eight side-by-side sheets only at detected gutters with
   horizontal notation in every resulting part; retain safety margins.
3. Remove a narrow clipped neighbor only when a clear (possibly slanted) gutter,
   notation on both sides, and ink cut off at the outside image edge agree.
   Trimming does not warp the retained page; discarded slanted edges are filled white.
4. Recheck each retained page's text for an upside-down orientation, then estimate
   fine deskew within ±5° from repeated horizontal line peaks. Require agreement
   between page regions and a clear improvement; leave uncertain cases unchanged.
   Apply at most one fine rotation at full resolution with an expanded white canvas,
   then detect paper/content bounds again with safety margins. Artificial rotation
   corners are excluded from paper detection.
5. Store grayscale, gently contrast-adjusted and mildly sharpened PNG pages in
   reading order, retaining source mappings and the preparation recipe.
   Sharpening does not resize the image or remove tiny dots. Originals remain unchanged.
6. Read title/composer from the first resulting page of each document. Recognized
   titles replace Android's generated `Captured score YYYY-MM-DD HH:mm:ss xxxxxxxx`
   title (including the eight-character UUID suffix; legacy timestamp-only titles
   are also recognized);
   explicitly supplied metadata is otherwise preserved. OCR failures keep the
   fallback title and add a warning to the document's notes.

Orientation checks first isolate paper from the background and compare readable
text in the upper half, so dark desks do not hide the header from the detector.
Local contrast and directional projection peaks distinguish notation from shadows.
Decorative low-confidence symbols are excluded from metadata lines; clipped
author text is not guessed and missing authors produce a review warning.
Sharpening improves existing soft edges, but cannot recover detail lost to motion,
severe blur, glare, or insufficient resolution. Explicit manual recipes keep their
existing cleanup behavior unless `sharpen`, `trim_fragments`, or `refine_geometry`
is requested.

Manual web preparation settings always take precedence, including disabling
preparation. PDFs keep their existing opt-in preparation behavior. Existing
archive entries are not reprocessed merely by deploying a new version. Processing is synchronous;
large camera batches can take longer than a proxy/client timeout. Android's
upload UUID receipts allow retries to recover the completed response without
creating or processing the same import twice.

Detection is heuristic: ambiguous rotation/layout is left unchanged. Perspective
correction, page-curvature correction, arbitrary multi-row grids, and automatic removal
of overlaps between photographs are not supported. Ambiguous, wide, or overlapping
fragments may remain attached to a detected sheet; always review prepared output. Missing
notes outside the photographed area are never reconstructed.

### Reprocessing existing photographs

Open **Score details → Reprocess photographs…** for an image-only server document,
then confirm. The server re-reads immutable originals, retries automatic geometry
and OCR, and replaces the prepared pages only after all processing succeeds.
Original bytes/IDs, document identity and creation time remain unchanged. Saved
manual metadata is kept; only generated camera titles and empty composer fields
may be filled. Existing `Automatic import:` warnings are replaced without removing
personal notes. Save unsaved form edits before reprocessing.

The API is `POST /api/documents/{id}/reprocess`, optionally with
`{"expected_pages": ["current-prepared-page-uuid"]}` (or an empty list for an
unprepared document). Stale/conflicting page sets return 409 rather than replacing
newer work. Missing/corrupt originals, processing/size failures, or transaction
failures leave the previous prepared pages intact. Deleted documents are not
recreated and upload receipts remain immutable acknowledgements.

Reprocessing is unavailable offline, for local-only downloads, or for PDFs.
Tablet downloads are independent snapshots: remove and download a local copy
again to obtain newly prepared pages. Long requests may outlive client/proxy
timeouts; refresh the server document before retrying.
One set of metadata applies to an upload batch; import unrelated works separately.
Manual geometry is configured during import; existing image documents support
automatic reprocessing.
Perspective correction, rotations beyond the bounded fine-deskew range (apart
from quarter-turn orientation), and automatic stain removal are not implemented.

## MusicXML

An optional third level transcribes prepared pages with local Audiveris.
Use **Score details → Convert to MusicXML…**; after success choose **MusicXML**
alongside Original/Prepared in the reader, or download the export on the web for
editing in a notation editor. Recognition errors require review. The standard
AMD64 and ARM64 images include Audiveris and Czech/English OCR data; no separate
OMR image is required. See [setup, usage and limits](docs/musicxml.md).
Existing Android downloads must be refreshed to include new transcriptions.

## Next milestones

Collections/setlists, browser offline/PWA, archive export and backup tooling,
authentication, advanced photography enhancements, background OMR, and MIDI export/playback
are not implemented. Offline downloads and queued camera uploads are currently
available only in the Android app.

The UI is currently English. Test material in `tmp/` is not bundled into the image.
