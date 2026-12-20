# Changelog

## [Unreleased]

### Added

- Switch between score cards and a table with title, composer, instrument, tags,
  page count, and editing actions. Both views share search and instrument filters.
- Remember the selected library view in the browser, with horizontal table
  scrolling on narrow screens.

## [0.1.0] - 2026-12-20

### Added

- Personal sheet-music library with PDF and image uploads, metadata editing,
  search, instrument filters, and exact-file duplicate detection.
- Existing-composer suggestions and reusable, consistently colored tag chips.
- Fullscreen reader with tap and keyboard page turning and screen wake lock
  where supported.
- Non-destructive import preparation: EXIF orientation, quarter-turn rotation,
  adjustable cropping, two-page spread splitting, and gentle grayscale contrast.
- Original/prepared reader versions with source-page mapping and restored
  reading position when switching versions.
- Local Tesseract OCR suggestions for title and composer, including spread-header
  handling and protection of manually edited fields before final import.
- FastAPI backend, React/TypeScript frontend, PostgreSQL Docker Compose deployment,
  SQLite development support, and automated API/preparation tests.

### Limitations

- No authentication yet; deployment is intended for trusted private networks.
- Offline/PWA, collections, archive export, advanced photo correction, and music
  recognition (OMR) to MusicXML/MIDI are not implemented.
