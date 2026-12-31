# Changelog

## [Unreleased]

### Added

- Include Audiveris 5.11.0, a platform-native Java 25 runtime and checksum-pinned
  Czech/English legacy OCR models in standard AMD64 and ARM64 images. Verify
  headless startup during image builds and offline in CI; require OMR availability
  in the container API smoke test. Separate OMR images are no longer required.
- Queue photo reprocessing and MusicXML conversion as durable FIFO tasks. Return
  immediately, serialize processing across app workers, and publish WebSocket
  status updates with reconnecting HTTP fallback and dismissible result notices.
- Preserve waiting tasks across restarts, report interrupted tasks, deduplicate
  submission retries and commit successful task status atomically with outputs.
- Allow the NAS updater to select a commit-specific published image and verify
  its revision before replacing the running application.
- Add opt-in local Audiveris transcription of prepared scores to MusicXML, with
  confirmed conversion, bounded processing, safe XML/MXL import, atomic export
  replacement and concurrent document-change protection.
- Render successful MusicXML exports as a third reader version using bundled
  OpenSheetMusicDisplay; support multiple movements, web downloads, renderer-error
  fallback and Android offline snapshots. Reprocessing invalidates old server exports.
- Document optional Audiveris installation and an amd64 Docker image extension;
  keep the standard image and image-only workflows independent of OMR.
- Make the headless OMR image installable in a slim container by creating required
  XDG menu/MIME directories. Add a NAS update script that extends a verified GHCR
  image digest, preserves deployment credentials/mounts, and recreates only the app.

- Recheck each retained prepared page after fragment removal, correct confident
  upside-down text, apply bounded fine deskew, and rerun automatic cropping with
  rotation-fill exclusion and safety margins. Keep originals and existing explicit
  manual recipes unchanged; leave uncertain rotations unchanged.

### Fixed

- Prevent OMR PDF rasterization from enlarging prepared images past Audiveris'
  pixel limit; use explicit 300-DPI page dimensions and an 18-megapixel ceiling.
- Preserve faint photographed staff lines in OMR thresholding and supply the
  legacy-compatible Czech/English OCR data required by Audiveris 5.11.0.
- Log a bounded OMR failure diagnostic and distinguish Java heap exhaustion
  without exposing internal engine traces to clients.

## [0.4.3] - 2026-12-28

### Fixed

- Replace the sidebar's font-dependent treble clef with a fixed-size SVG so music
  font metrics cannot clip the menu logo across web and tablet layouts.
- Gently sharpen automatically prepared photographs without resizing or removing
  small notation marks; leave originals and explicit manual recipes unchanged.
- Trim narrow edge-clipped neighboring sheets along detected slanted gutters,
  preserving retained page pixels and leaving ambiguous fragments untouched.

## [0.4.2] - 2026-12-28

### Added

- Add confirmed reprocessing of existing image scores from immutable originals,
  with atomic page replacement, stale-document conflict checks, preserved manual
  metadata and tablet snapshots, and safe blob publication/cleanup.
- Add confirmed server-side score deletion from score details in card/table
  libraries, with a keyboard-accessible confirmation dialog, offline safeguards
  and clear separation from removing tablet downloads.
- Remove deleted documents, unused work records and unreferenced original/prepared
  files; preserve shared blobs and upload acknowledgements, with serialized blob
  publication/removal and deletion/concurrent-upload regression coverage.

### Fixed

- Detect shaded paper before orientation OCR, use adaptive contrast/notation
  evidence, and split rows of multiple photographed sheets instead of only spreads.
- Exclude decorative logo noise and clipped author fragments from metadata;
  report missing composer metadata rather than accepting a truncated name.

## [0.4.1] - 2026-12-28

### Fixed

- Use an explicit conditional for Android signing-secret validation so the
  release workflow passes actionlint with ShellCheck enabled.

## [0.4.0] - 2026-12-28

### Fixed

- Recognize Android camera placeholder titles with their eight-character UUID
  suffix so OCR can replace them, while preserving manual titles and retry responses.
- Retry Android CI dependency downloads after HTTP 429 rate limits with bounded
  backoff, retain build logs, and test retry limits and failure propagation.
- Request raw Android instrumentation output so CI can read the completion code
  instead of rejecting successful runs; add shell-wrapper regression tests.

### Added

- Add Android GitHub Releases update checks, manual checking in Settings, bounded
  HTTPS APK downloads with checksum/package/version/signing-identity checks, and
  user-confirmed system installation without deleting application data.
- Publish signed Android APKs and version manifests after successful version-tag
  CI runs using a private persistent keystore, draft-first release publication,
  release-packaging tests, and documented debug-key migration requirements.
- Add an optional Android system-camera action alongside continuous CameraX
  capture, using private full-resolution output, temporary URI grants, shared
  draft/upload handling, and safe cancelled/interrupted retakes.
- Automatically prepare camera/image uploads on the server: EXIF-aware orientation,
  header-based quarter-turn detection, conservative crops and two-page spread
  splitting, lossless prepared pages, and title/composer OCR with failure warnings.
  Preserve manual web settings, original files, and idempotent camera retries.
- Deploy the application from a configurable GHCR image in Docker Compose instead
  of building locally; document pulling, version pinning and updates.
- Automatically publish tested amd64/arm64 application images to GHCR on pushes
  to `master` and version tags; align the CI branch trigger with the repository
  and update `stable` and `latest` on successful master publications.
- Screenshot-led README with feature overview, architecture and desktop/tablet examples.
- GitHub Actions for backend tests, frontend builds, Android lint/emulator tests,
  and Docker/PostgreSQL smoke tests including persistence after app restart.
- Downloadable CI artifacts and opt-in multi-platform GHCR publishing with SBOM
  and provenance, pinned actions and restricted job permissions.
- Compact score cards and accessible icon-only local-download actions, with
  Settings and non-interactive upload status at the bottom of the tablet sidebar.
- Space-efficient photo preview with a bounded action strip and camera action icons.
- Unified tablet library with automatic server availability, per-score download
  indicators, local-storage actions, availability filters and sidebar navigation.
- Integrated camera with continuous page capture, a thumbnail strip, page
  preview/removal/retakes and explicit score boundaries without metadata prompts.
- Packaged-tablet API transport with restricted-origin CORS and upload-photo counts.
- Android offline score snapshots with bundled reading UI, original/prepared
  pages, server-isolated storage and explicit local-copy removal.
- Persistent camera drafts with page preview, removal and retakes, plus a durable
  server-bound upload queue and foreground/background connection retries.
- Backend upload receipts for idempotent retries after interrupted connections.
- Android APK client with a configurable archive server, native document picker,
  and immersive reading mode with foreground screen-awake support.
- Reproducible Gradle Android build and instructions for USB installation and
  switching to a network server.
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
