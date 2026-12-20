# Project knowledge

## Architecture

- FastAPI + SQLAlchemy, PostgreSQL in Docker Compose; SQLite for local development.
- React + TypeScript + Vite; PDF.js renders PDFs client-side, canvas renders images.
- Originals are immutable, SHA-256-addressed files outside the database.
- Work -> document -> ordered source files. Keep originals separate from future OMR outputs.
- Initial milestone intentionally excludes offline/PWA, collections, and authentication.
- Prepared pages are an additive `prepared_pages` table, not replacements for source
  files. Each stores the source file/page, normalized crop after quarter-turn rotation,
  split side, recipe, and a content-addressed PNG. Existing archives remain compatible.
- The import form holds originals only in browser memory until final Add files;
  `/api/ocr` is stateless and reads only the first prepared page's header. Tesseract
  uses local `eng+ces` language data, included in Docker. Manually edited metadata
  fields must never be overwritten by later OCR responses.
- All project text is English unless explicitly requested otherwise.

## Environment

- Dev Container service hostname is `dev`; intended application port is 5000.
- Shared Chromium service is `chromium4devcontainer:9223`.
- Test scores live in `/workspace/tmp`; do not modify or bundle them.
- Molfino's JPEG has EXIF Orientation 6: respect EXIF rather than adding an
  unconditional 90-degree rotation. Morley's JPEG is an actual two-page spread.
- No Docker CLI or Node.js was preinstalled in the initial development container.

## Browser testing

- Verified browser-visible application URL: `http://dev:5000` (2026-12-19).
- URL source: `.devcontainer/devcontainer.json`, service `dev`; FastAPI listens on port 5000.
- Wake lock needs trusted HTTPS on tablets; LAN HTTP is deliberately a fallback-only test.
- In this environment Chromium HTTP discovery advertises WebSocket URLs at
  `127.0.0.1:9222`, which is unreachable from the dev container. Browser tests
  used a temporary copy of the skill wrapper under `/tmp/opencode` that rewrites
  only that WebSocket authority to `chromium4devcontainer:9223`. Do not change
  shared browser state or the global skill to work around it.
