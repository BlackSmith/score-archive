# Project knowledge

## Architecture

- Background processing: `backend/jobs.py` elects a single FIFO worker using
  DATA_DIR/.jobs.worker.lock; enqueue is serialized with .jobs.enqueue.lock.
  `background_jobs` is additive (no document FK), UUID request IDs deduplicate
  network retries. Queued work survives restart; interrupted running work fails.
  Success and output replacement commit together, before blob cleanup.
  Per-document dependencies use the predecessor's committed result snapshot.
  Legacy synchronous endpoints remain; the UI uses HTTP202 `/documents/{id}/jobs`.
  `/api/jobs/ws` publishes snapshots/heartbeats; the client reconnects and polls
  every10s as fallback. Proxy upgrades must preserve Host. UI notices are shared,
  dismissed locally per server, and portalled into the fullscreen reader.
- FastAPI + SQLAlchemy, PostgreSQL in Docker Compose; SQLite for local development.
- React + TypeScript + Vite; PDF.js renders PDFs client-side, canvas renders images.
- Originals are immutable, SHA-256-addressed files outside the database.
- DELETE `/api/documents/{id}` removes prepared/source records, the document and
  its work only when no other document uses it. Unreferenced blobs are removed
  after commit; checks cover both source/prepared digests. Linux `flock` on
  DATA_DIR/.files.lock serializes blob publication/removal across server workers.
  Always flush DB writes before acquiring that lock (including non-receipt uploads)
  to avoid database/filesystem lock-order deadlocks. Uploads publish all blobs
  before committing. Upload receipts survive deletion to acknowledge retries
  without resurrecting deleted documents; physical cleanup failures log orphans.
- Work -> document -> ordered source files. Keep originals separate from future OMR outputs.
- Initial milestone intentionally excludes offline/PWA, collections, and authentication.
- Prepared pages are an additive `prepared_pages` table, not replacements for source
  files. Each stores the source file/page, normalized crop after quarter-turn rotation,
  split side, recipe, and a content-addressed PNG. Existing archives remain compatible.
- The import form holds originals only in browser memory until final Add files;
  `/api/ocr` is stateless and reads only the first prepared page's header. Tesseract
  uses local `eng+ces` language data, included in Docker. Manually edited metadata
  fields must never be overwritten by later OCR responses.
- Image uploads without explicit `preparation` run automatic server preparation
  before their receipt is committed: EXIF, confident OSD/header-readability rotation,
  conservative paper/content crop, gutter/staff-based spread split, gentle grayscale,
  then metadata OCR on the first logical page of each document. Existing Android
  queue titles match `Captured score YYYY-MM-DD HH:mm:ss xxxxxxxx` (eight lowercase
  hex UUID characters); the backend also accepts the legacy timestamp-only form.
  Initial uploads replace these exact placeholders only for grouped UUID camera imports.
  Other explicit metadata is preserved.
  Manual web recipes (even disabled ones) and PDF opt-in behavior take precedence.
  OCR warnings are stored in work notes; originals stay immutable. Large synchronous
  imports may exceed client timeouts; UUID retries recover the committed receipt.
  Server imports wait for OCR slots; interactive `/api/ocr` previews remain nonblocking.
  No perspective correction, page-curvature correction, arbitrary multi-row grids or overlap
  deduplication is implemented. Prepared-page presence confirms execution, not
  guaranteed geometry recognition.
- Photo detection uses adaptive paper brightness separation, paper-first OSD/text
  voting on the upper half, local-contrast ink and row/column variance evidence.
  The earlier fixed whiteness/top-20% approach failed on sideways shaded sheets
  on a dark desk. Up to eight side-by-side parts use PageRecipe.splits; legacy
  split stays compatible. Saved parts are left-to-right (`part-1`, etc.; legacy
  left/right for two). No missing music is reconstructed; clipped fragments and
  overlaps may remain and need review. OCR filters low-confidence oversized logo
  tokens and rejects edge-clipped authors instead of guessing; partial metadata
  creates a review warning.
- Automatic recipes enable `sharpen` and `trim_fragments`; both default false for
  backward-compatible explicit/manual recipes. Sharpening is a mild Pillow unsharp
  mask (radius 1, 70%, threshold 3) after grayscale/contrast, without resizing or
  despeckling. Fragment trimming runs per split output: a preview-only slanted
  projection search requires a quiet gutter, horizontal notation on both sides,
  a narrow neighbor, and ink clipped at the outside edge (not a complete page's
  blank margin). Whiten the discarded polygon and crop its bounding rectangle;
  trimming itself does not warp retained pixels. Ambiguous fragments remain, and overlaps are
  not deduplicated. Last Christmas's final two pages previously retained narrow
  right/left neighbors because ordinary splitting rejects tiny parts/portrait
  layouts and cannot follow slanted gutters.
- Automatic recipes also enable `refine_geometry` (default false for existing
  explicit/manual recipes). After splitting/fragment trimming, each part rechecks
  readable text at 0/180 degrees under the OCR semaphore, then estimates fine
  deskew from preview ink row variance over ±5° (0.25° coarse, 0.05° refinement).
  Require at least two agreeing vertical regions, repeated narrow row peaks, and
  a clear score gain; blank/noisy/ambiguous/out-of-range inputs are not deskewed.
  At most one full-resolution bicubic fine rotation expands the canvas in white;
  final paper/content detection excludes that synthetic fill with a validity mask
  and rounds crops outward with safety margins. Cleanup/sharpening run afterward.
  This improves global skew but does not rectify perspective or bent staff lines.
  OSD can suggest 180° even on upright Czech lyrics (observed on RYBA page 2);
  low-confidence OSD must not override strong text readability. Notation direction
  alone cannot distinguish upright from upside-down pages.
- POST `/api/documents/{id}/reprocess` supports existing image-only documents.
  Generate from checksum-verified originals before modifying any rows, then lock
  Document followed by Work, verify source/page snapshots and replace prepared
  pages atomically. Optional expected_pages UUIDs provide optimistic conflict
  protection. Preserve IDs/originals/creation time and saved manual fields; only
  generated camera titles/empty composers and reserved Automatic import notes may
  change. Concurrent manual edits are re-read; deleted documents are not recreated.
  Receipts stay immutable. Blob writes use temporary files, fsync and atomic rename
  under the archive lock; failed publication cannot leave a partial digest file.
  Existing tablet snapshots do not refresh automatically.
- All project text is English unless explicitly requested otherwise.
- MusicXML is an optional third level: explicit confirmed POST
  `/api/documents/{id}/musicxml` uses all ordered prepared PNGs as one PDF book for
  local Audiveris. No automatic OMR on upload/reprocess. Configure AUDIVERIS_PATH;
  standard AMD64/ARM64 images bundle it. `docker/fetch-audiveris.py` extracts
  unmodified app resources and both native OCR architectures from the checksum-
  pinned official 5.11.0 package; discard its x86 launcher/JRE. The Java classes
  are version 69 and require Java 25. Copy a target-platform Temurin 25 JRE and
  launch through `docker/audiveris`. Retain upstream copyright/source notices.
  Headless startup is checked during each platform build and offline in CI;
  container HTTP smoke requires omr_available=true. Dockerfile.omr/update-omr.sh
  remain legacy helpers, unnecessary for current standard-image updates.
  The standard AMD64 build and offline non-root runtime/API availability were
  verified in an isolated container without archive mounts. NAS BuildKit cannot
  execute ARM64; ARM64 runtime validation relies on the multi-platform CI build.
  Headless Java also needs `-Dsun.java2d.uiScale=1` to avoid GTK discovery even in
  batch mode. Pass Language.defaultSpecification=eng+ces; install both traineddata
  files locally via TESSDATA_PREFIX. One DATA_DIR/.omr.lock across workers, 50 pages/250 MB input, 600s
  timeout killing the subprocess group, 20 scores/10 MB each/20 MB combined.
  Validate partwise XML with defusedxml, bounded MXL reads without extraction,
  no external entities/images/linked scores. XML structural validity is not OMR
  accuracy/completeness; multiple exported movements are preserved in natural order.
- Additive musicxml_scores rows/blobs are atomically replaced only after OMR,
  document lock and source-page/previous-export snapshot checks. Failed retries
  keep successful outputs; deletion cleans them; successful reprocessing removes
  stale server exports in the same transaction. Blob reference checks include XML.
  Native Android snapshots download/intercept/check MusicXML as musicxml-<id>;
  old snapshots stay independent. Backend receipt responses remain immutable.
- MusicXML reader lazily loads bundled OpenSheetMusicDisplay 3.0.0 (no CDN).
  MusicXML is offered only for saved successful exports, with transcription warning
  and image-version fallback. Continuous scrolling within one exported score;
  Prev/Next chooses movements, not image pages. Download on web for external
  editing; no built-in editor or MIDI playback/export. Existing Start playing
  remains fullscreen reading/wake-lock, not audio.
- OMR PDF pages must use explicit pixel-to-point conversion at 300 DPI, independent
  of PNG DPI metadata. PyMuPDF image[0].rect with 96-DPI PNGs inflated 2042x2705
  pixels to 6381x8453 in Audiveris, exceeding its hard 20 MP limit. Cap temporary
  rendering at 18 MP; never rewrite prepared images. Set adaptive meanCoeff=0.8:
  the 0.7 default erased faint staves on RYBA's second photograph. Audiveris 5.11
  hardcodes OEM_TESSERACT_ONLY; Debian LSTM-only eng/ces data fail initialization.
  Dockerfile.omr installs checksum-pinned full tessdata 4.1.0 eng/ces separately;
  OMR_TESSDATA_PREFIX overrides TESSDATA_PREFIX for the child only. Keep metadata
  OCR on existing language data. Log a bounded 16 KiB tail on failed/timed-out OMR.
- A successful engine run is not sufficient to validate the user-visible workflow:
  exercise the complete conversion API, validation and persistence on exact
  prepared-page copies. Audiveris also rejects very small staff spacing (observed
  6–9 px on Last Christmas) after the maximum-pixel issue is corrected; OMR input
  normalization needs a lower-resolution policy as well as an upper pixel bound.
  Simply doubling Last Christmas's temporary input bypassed the low-spacing check
  but still failed full-document transcription in Audiveris 5.11.0 (zero-denominator
  and null-staff/stem exceptions on several sheets). Do not present upscaling alone
  as a verified fix or publish partial exports as complete transcription.
- NAS HTTPS score traffic passes through the `nginx` container's
  `/etc/nginx/conf.d/score.conf`, proxying to host.docker.internal:55000. Its default
  upstream read timeout can return a client error after 60s while synchronous OMR
  continues and later stores successful MusicXML. Confirm with nginx's "upstream
  timed out" logs and refresh document exports before retrying. This is separate
  from an actual Audiveris recognition failure; async conversion jobs would avoid
  relying on a long-held browser/proxy request.
- `android/` is a native Java WebView client with app-private offline snapshots,
  not a bundled backend. It loads a user-configured server (default `http://127.0.0.1:5000`
  for `adb reverse tcp:5000 tcp:5000`). Application ID: `org.scorearchive.app`.
- Android bundles `frontend/dist` under generated assets; rebuild the frontend
  before Gradle. The tablet always serves packaged UI at
  `https://offline.scorearchive.invalid`, not a real host. Native `ScoreTablet`
  messages drive settings, capture, queue, downloads and merged `tablet-state`.
  Local reader resources use `/tablet/files/` and `/tablet/prepared-pages/`.
  Remote API calls use the configured server with restricted-origin backend CORS.
  WebView permits HTTP for private backends, but blocks network resources outside
  the configured server's `/api/`; packaged CSP forbids frames/remote scripts and
  restricts network origins to that server. GET API resources stream through native
  HTTP without redirects; browser API mutations use `redirect: "error"`.
- Tablet availability is probed automatically. Merge by document ID; online shows
  the union of server/local snapshots and offline only snapshots. Local file/page
  IDs are retained for offline reading, while online metadata can be fresher.
- Tablet sidebar keeps Settings near the bottom; upload-photo count is plain
  status information alongside connection state, not a navigation item.
  Cards are compact and local-download actions are icon-only with accessible labels.
- Sidebar brand uses a fixed-size decorative inline SVG, not Unicode `𝄞`.
  The glyph falls back to platform music fonts with ink far taller than its CSS
  font size (Noto Music: about 76 px at 43 px); Android metrics can clip it.
  Keep the SVG viewBox/stroke inside explicit bounds and prevent flex shrinking.
- Server deletion is a separate text action in Score details (card menu/table Edit).
  It uses a native HTML modal dialog, Cancel focused by default, with explicit
  confirmation and error/retry feedback. Do not use window.confirm: Android's
  WebChromeClient does not currently implement JS confirmation dialogs.
  Offline/local-only scores cannot be server-deleted. Tablet downloads remain
  independent after server deletion and can be removed separately. Pending
  confirmations close on offline/server changes; DELETE CORS is allowed for the
  packaged tablet origin. Test destructive UI actions only on isolated fixtures.
- Score details also offers confirmed Reprocess photographs for image-only server
  records. It sends current prepared IDs, blocks other mutations during processing,
  closes prompts on offline/server changes, and never invokes tablet remove/download.
- `OfflineStore` commits complete original/prepared snapshots via atomic manifest
  pointers, partitioned by exact server URL. Camera drafts survive activity
  recreation; pending multipart uploads keep their original destination and UUID.
  Backend `upload_receipts` records the successful response in the creation
  transaction, before duplicate detection on retries. Deploy backend with APK.
- Foreground upload retry is 10 seconds; `UploadService` uses network-constrained
  persistent Android JobScheduler jobs for background retry (OS-delayed). No
  service wake lock or permanent screen-awake setting is used.
- JobScheduler connectivity constraints require `ACCESS_NETWORK_STATE` on the
  tested Android 15 tablet. Integrated CameraX capture requires runtime CAMERA
  permission, but no broad storage permission. Draft photos stay app-private.
- Draft/queue handoffs use `offline-store/handoff.json` and recovery before sync.
  Draft preferences use Android's `MainActivity` preference file; keep that name
  consistent with `OfflineStore` if the activity is ever renamed.
- CameraX `CaptureActivity` keeps continuous preview and a thumbnail strip.
  Next score/Finish queue the current work with an automatic temporary title;
  Back preserves the unfinished work. Complete-JPEG checks prevent interrupted
  retakes from replacing saved pages. Upload networking must not hold `queueLock`;
  active uploads reject edit/delete while other drafts remain usable.
- Photo previews use a bounded custom Dialog with a weighted image and a compact
  action row, not fixed-height AlertDialog panels that can leave a large blank area.
- CaptureActivity's optional System camera action uses a TakePicture contract
  with EXTRA_OUTPUT, ClipData and read/write grants for one CaptureProvider URI.
  CameraX unbinds before launch and resumes afterward. Both cameras share the draft
  and queue. `cameraExternal` marks unconfirmed output; saved activity state waits
  for its result without reading/deleting a still-writing JPEG. Only RESULT_OK
  durably clears the marker for normal recovery. Cancelled/orphaned external output
  is discarded without replacing the old page; URI grants are revoked on return
  or orphan recovery. Declaring CAMERA still requires its runtime permission.
- Android builds use JDK 17, Gradle wrapper 8.11.1, AGP 8.9.3, SDK 35, min SDK 26.
  Native Reading mode keeps the foreground screen awake independently of web
  wake-lock support; Back restores the system bars.
- Physical Lenovo TB372FC (Android 15/API 35) supports the reader's web
  fullscreen and wake lock over USB-forwarded localhost, as well as native
  Reading mode. This does not establish wake-lock support over plain LAN HTTP.
- AppUpdater checks public `BlackSmith/score-archive` stable GitHub Releases in the
  open library every six hours (not during reading); native Settings offers manual
  checks. It consumes exact `score-archive-android.apk`/`.json` release assets; the
  JSON carries versionCode, versionName and SHA-256. Token-free GitHub HTTPS only,
  bounded redirects/downloads, package/version/min-SDK and exact current-signer
  checks precede a read-only FileProvider grant and user-confirmed Android installer.
  Unknown-source permission returns through MainActivity request code 3. Downloads
  are in private `cache/updates`; installer launch waits for the library foreground.
  No silent installation, background update notification service or key rotation.
- Android release signing is optional locally via `SCORE_ARCHIVE_KEYSTORE_FILE`,
  `SCORE_ARCHIVE_STORE_PASSWORD`, `SCORE_ARCHIVE_KEY_ALIAS`, `SCORE_ARCHIVE_KEY_PASSWORD`.
  Without these, normal CI release builds are unsigned; CI debug keys are ephemeral.
  An existing tablet's original signing key is required for in-place upgrades,
  including the first manual installation of the update-capable app.

## Environment

- Local actionlint checks require ShellCheck on PATH: without it, embedded shell
  checks are silently skipped, so a local pass may still fail GitHub's validation.
- User-provided deployed test server URL: `https://score.home.blackserver.cz/`.
- Test NAS access: `root@tvserver` (hostname NAS); actual Compose directory is
  `/volume1/Docker/score_archiv`, not `score_archive`. App container:
  `score_archiv-app-1`; host port 55000 maps to container port 5000.
- NAS OMR deployment keeps `docker-compose.yml` and existing `data`/`db` bind mounts.
  `Dockerfile.omr` plus `update-omr.sh` live in that directory. The script (source:
  scripts/deploy/update-omr.sh) pulls GHCR latest, builds against its immutable
  digest with stdin-only Dockerfile context (no secrets/archive build context),
  checks Audiveris headless startup, writes only SCORE_ARCHIVE_IMAGE in .env to a
  local `score-archive:omr-<full-revision>` image and recreates app only. Use it for
  updates, not plain compose pull of the local extended image. Docker executable:
  /usr/local/bin/docker. Audiveris 5.11.0 amd64 installer requires /usr/share/applications,
  /usr/share/desktop-directories, /usr/share/mime/packages and /etc/xdg/menus before
  apt configuration; otherwise xdg-desktop-menu postinst exits 3 in slim images.
  The Docker build/startup has been verified on the NAS, not in regular multiarch CI.
  Running images may carry org.scorearchive.local-patch when a tested repair is
  overlaid on a published app image. The updater refuses the same upstream revision
  in that case, preventing an unpublished repair from being silently reverted.
  After publishing the repair, the newer revision can replace the local overlay.
- `.github/workflows/ci.yml` gates publication on backend/frontend, Android custom
  instrumentation, workflow validation and a Docker/PostgreSQL smoke test. GHCR
  publishing runs automatically after successful pushes to master/version tags,
  or by manual opt-in on those refs; pull requests never publish.
  Successful master publications update both `stable` and `latest`, plus the
  full commit SHA tag. A push builds its branch tip, not intermediate commits.
- Successful v* tag pushes additionally publish signed Android GitHub Releases
  using four ANDROID_* signing secrets (see android/README.md). The release tag
  must match the APK versionName; versionCode must increase for each release.
  `scripts/ci/android_release.py` packages verified non-debuggable APKs. Assets
  upload to a draft before publication; already published releases are not replaced.
  Branch pushes do not publish Android releases. Secret setup and actual release
  creation are separate user operations, not performed by implementing this flow.
- The custom Android instrumentation runner uses finish code `-1` for success;
  `adb` exit status alone is not a test result. CI must use `am instrument -w -r`:
  without raw mode, Android prints only the runner's `stream` and suppresses the
  completion-code line. Keep the explicit code check; PASS text alone is insufficient.
- Android CI can fail during AGP classpath resolution when Maven Central returns
  HTTP 429; Gradle Plugin Portal may redirect to the same Maven Central endpoint.
  `scripts/ci/android-build.sh` retries this error only, at most three attempts
  with 60/120-second delays, preserving per-attempt logs in `android-reports`.
- `.github/compose.ci.yml` overrides production Compose for a disposable project;
  `scripts/ci/container_smoke.py` refuses non-empty archives before seeding fixtures.
- Production Compose pulls `${SCORE_ARCHIVE_IMAGE}` (default
  `ghcr.io/blacksmith/score-archive:latest`); the CI override still selects its
  locally built `${CI_IMAGE}` for smoke tests. Keep archive volume names stable.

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
