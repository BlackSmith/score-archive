# MusicXML transcription and reading

MusicXML is an additional, optional level after **Original** and **Prepared**.
It is a symbolic transcription, not a restored image or a guarantee of correct
notes. The original and prepared images remain the reference.

## Use

1. Prepare/import the score, or run **Score details → Reprocess photographs…**.
2. Save pending metadata edits, then choose **Convert to MusicXML…** in score
   details and confirm. This is a separate, explicit server operation: uploads
   and reprocessing do not automatically start an expensive OMR job.
3. Confirmation queues a server task immediately. The **Server tasks** bar shows
   its queue position, processing, completion or a failure reason. You can close
   the dialog or browser; processing continues. After successful conversion,
   open the score and select **MusicXML** in the
   version selector. Original and Prepared remain available. Notation is rendered
   locally with bundled OpenSheetMusicDisplay; no CDN or remote score service is used.
4. Scroll through an exported score. If Audiveris detected several movements,
   Previous/Next selects their individual MusicXML files; these are not original
   image page numbers, and no page-to-measure mapping is claimed.
5. On the web, **Download MusicXML** saves the current export for editing in
   MuseScore Studio or another MusicXML editor. This feature does not add an
   in-app notation editor, MIDI export, or audio playback. The existing
   **Start playing** control still means fullscreen reading / keeping the screen awake.

Check pitches, durations, voices, ties, lyrics and repeats against the source.
Structural validation only confirms that readable partwise MusicXML containing
notation was exported, not that every source page/measure was recognized.
Unsuccessful conversions create no MusicXML choice and preserve earlier successful
exports. Renderer errors offer a way back to image versions.

Reprocessing prepared images invalidates/removes the corresponding server
MusicXML so stale transcriptions are not shown against new preparation. Convert
again afterward. Server deletion removes the score's MusicXML and unused blobs.

Android snapshots include MusicXML available at download time and render it
offline using the bundled renderer. Old snapshots remain unchanged: remove and
download the local copy again after conversion. Local-only/offline scores cannot
run server conversion. Downloading MusicXML to another notation app is currently
provided by the web UI, not the Android WebView.

## Configure Audiveris

### Background processing and proxy configuration

Reprocessing and conversion share a database-backed FIFO queue. A single worker
per shared archive directory processes one task at a time; all application
processes must use the same database and `DATA_DIR`. A filesystem election lock
prevents concurrent queue workers. Waiting tasks survive restart; an interrupted
running task is marked failed rather than silently retried. Outputs and successful
task status are committed together. Existing synchronous conversion/reprocess
endpoints remain available for older clients.

The UI submits `POST /api/documents/{id}/jobs` with `kind` (`reprocess` or
`musicxml`), a UUID `request_id`, and the currently displayed `expected_pages`.
Retries must reuse the request ID. HTTP 202 returns the job. Inspect
`GET /api/jobs` (all active and the latest 50 finished tasks) or `GET /api/jobs/{id}`.
At most 200 tasks may be active. A changed/deleted score fails safely; tasks
submitted behind another task for the same score use its successful output state.
A failed predecessor blocks its dependents. Task history survives score deletion.

`/api/jobs/ws` publishes full `{"type":"jobs","jobs":[...]}` snapshots when
status changes and periodic heartbeat frames. Configure your reverse proxy to
forward WebSocket upgrades, preserve the original Host, and allow heartbeat traffic:

```nginx
location /api/jobs/ws {
    proxy_pass http://host.docker.internal:55000;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 75s;
}
```

Use the actual upstream address of your deployment. No production proxy changes
are automatic. Without WebSocket forwarding, short HTTP status requests every
10 seconds still deliver results; recognition never holds the submission request
open. Notifications are shared across clients, not account-specific (the archive
currently has no authentication). Dismissal is local to that browser and server.
Rebuild the Android app to include its WebSocket CSP allowance and the new UI;
downloaded offline snapshots still need explicit refresh after server conversion.

For a deployment pinned to a completed CI run, set
`SCORE_ARCHIVE_BASE_IMAGE=ghcr.io/blacksmith/score-archive:sha-<full-commit>` and
`EXPECTED_REVISION=<full-commit>` when invoking `scripts/deploy/update-omr.sh`.
The updater verifies the image revision before changing the running application.

### Engine installation

The standard multi-architecture app image includes Audiveris 5.11.0, a native
Java 25 runtime and legacy-compatible Czech/English OCR data on both AMD64 and
ARM64. Normal image updates retain conversion support; no local OMR extension
is needed. CI verifies headless startup without network access and requires
`omr_available` in the container API smoke test.

The checksum-verified official release package supplies unmodified Java resources
and native OCR JARs for both architectures. Its AMD64 launcher and bundled JVM are
not used: `docker/audiveris` launches the application with the target platform's
Temurin JVM. The release's classes require Java 25, not Java 17 or 21.
The image retains upstream copyright information and a corresponding-source link
under `/opt/audiveris/share/doc`.

For Docker, use the normal update procedure:

```sh
docker compose pull app
docker compose up -d --no-deps app
```

If `.env` still selects a legacy local `score-archive:omr-*` image through
`SCORE_ARCHIVE_IMAGE`, change only that value to
`ghcr.io/blacksmith/score-archive:latest` first. Preserve credentials and archive
mounts; do not remove volumes. Allow several GB of RAM and sufficient temporary
disk space. The 2 GB Java heap is not a total container-memory limit.

For a non-Docker Python installation, Audiveris remains an external prerequisite.
Without it, the conversion action is disabled; existing MusicXML can still be read.

Install [Audiveris from its official repository](https://github.com/Audiveris/audiveris)
in the same environment as the backend, then set:

```sh
export AUDIVERIS_PATH=/opt/audiveris/bin/Audiveris
export OMR_JAVA_OPTIONS="-Xmx2g -Djava.awt.headless=true -Dsun.java2d.uiScale=1"
export TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata
export OMR_TESSDATA_PREFIX=/opt/audiveris/tessdata
```

`AUDIVERIS_PATH` must be a single executable path (or `audiveris` on PATH), not a
shell command. A trusted executable wrapper can supply installation-specific
settings. `OMR_JAVA_OPTIONS` is passed as `JAVA_TOOL_OPTIONS` to the child only.
Keep the headless/uiScale settings: Audiveris 5.11.0 otherwise attempts GTK monitor
discovery even in batch mode. Its bundled Linux installer includes a JRE; the
backend must also have the installer's native dependencies and writable home/cache
directories. The backend runs:

```text
Audiveris -batch -transcribe -export -output <temporary-output> -- <ordered-prepared-book.pdf>
```

The invocation also sets Audiveris' `org.audiveris.omr.text.Language.defaultSpecification`
to `eng+ces`, matching the archive's English/Czech text OCR. Audiveris 5.11.0
explicitly uses Tesseract's legacy engine: Debian's LSTM-only language packages
are insufficient for its text recognition. Install the full `eng` and `ces`
models from official `tesseract-ocr/tessdata` 4.1.0 in `OMR_TESSDATA_PREFIX`.
The standard Docker build downloads/checksums them into `/opt/audiveris/tessdata`.
That prefix is applied only to the OMR child process, leaving the archive's normal
metadata OCR data unchanged.
For photographed faint staff lines, the temporary OMR input uses an adaptive
mean coefficient of 0.8 instead of Audiveris' 0.7 default; stored images are unchanged.
Recognition is local. Configure OCR language data locally if the installation
would otherwise download it on first use. Check Audiveris licensing (AGPL-3.0)
and retain its notices/source availability when redistributing an OMR image.

### Legacy amd64 Docker extension

`Dockerfile.omr` is retained for older application images that lack Audiveris.
It is no longer needed for the current standard image. It uses the official Audiveris 5.11.0
Ubuntu 22.04 amd64 installer and its SHA-256. It is not built/published by the
regular multi-architecture release CI. The optional Docker build and headless
startup have been verified on the amd64 NAS; they are not covered by that CI.
A complete two-page photographed-score conversion was also verified there with
network disabled and the source archive mounted read-only.
The installer needs writable system XDG menu/MIME directories even for a
headless image; the Dockerfile creates them before package configuration.

Build both images from this matching checkout:

```sh
docker build -t score-archive:local .
docker build -f Dockerfile.omr --build-arg APP_IMAGE=score-archive:local \
  -t score-archive:omr .
docker run --rm --entrypoint /opt/audiveris/bin/Audiveris \
  -e JAVA_TOOL_OPTIONS="-Djava.awt.headless=true -Dsun.java2d.uiScale=1" \
  score-archive:omr -batch -version
```

Select it by setting `SCORE_ARCHIVE_IMAGE=score-archive:omr` in the Compose `.env`,
then run `docker compose up -d --pull never`. Do not remove archive volumes.
This optional installer is **amd64-only**. ARM64 installations require a
compatible separately installed/built Audiveris and JRE, not this Docker extension.
Allow several GB of RAM and sufficient temporary disk space. The 2 GB Java heap
is a cap for Java's heap, not a cap on total container memory.

### Updating the OMR-enabled NAS deployment

The NAS uses the existing Compose file, data/database bind mounts and host port.
Copy the matching `Dockerfile.omr` and `scripts/deploy/update-omr.sh` into its
Compose directory. Then run:

```sh
ssh root@tvserver 'sh /volume1/Docker/score_archiv/update-omr.sh'
```

The script defaults to `/volume1/Docker/score_archiv` (or accepts another directory
as its first argument). It pulls GHCR `latest`, builds the OMR extension against
that image's immutable digest, verifies headless Audiveris startup without network,
and selects a revision-tagged local image through `SCORE_ARCHIVE_IMAGE` in `.env`.
Existing credentials/comments and `.env` permissions are preserved.
Only the app is recreated; the database service and archive mounts are unchanged.
No database backup, archive reprocessing or transcription is run by this script.
Check `/api/health` and the public frontend after it completes.
If the running image is marked with a local repair, the script refuses to replace
it with the same upstream revision. Publish the repair first, then update from the
new revision so a local fix is not silently discarded.

For legacy OMR images, use this script rather than plain `docker compose pull`:
the selected OMR image is locally built and is not published to GHCR.
For current standard images, use the normal update procedure above instead.
Regular app images remain available
under their original GHCR tags; the script never retags an extended image as a
GHCR image or changes the upstream `latest` tag.

## Limits and failure handling

- One OMR subprocess at a time across workers sharing `DATA_DIR`; other requests
  receive 409 and can retry later. Reading/uploading images remains independent.
- 1–50 ordered prepared pages, at most 250 MB of input. PDFs are supported through
  their explicitly prepared pages, never by bypassing preparation.
- PDF book dimensions explicitly target Audiveris' 300-DPI rasterization rather
  than inheriting PNG DPI metadata. Ordinary pages retain their pixel dimensions;
  larger pages are bounded to 18 megapixels, below the engine's 20-megapixel limit.
  This affects only the temporary OMR input, never stored originals/prepared PNGs.
- Ten-minute subprocess timeout, then kill the child process group.
- Failed or timed-out subprocesses log a bounded diagnostic tail to backend logs.
  Java heap exhaustion is reported separately; raw engine traces are not sent to clients.
- Up to 20 exported scores, 10 MB per XML and 20 MB combined. Compressed `.mxl`
  is read with bounded entries/uncompressed sizes and no disk extraction.
- Validate partwise XML without external entities; remove DTDs and external
  image/linked-score resources before storing uncompressed UTF-8 `.musicxml`.
- Recognition happens before any archive replacement. Document/page snapshots
  and existing export IDs are checked again under a document lock. Concurrent
  deletion/reprocessing cannot recreate a document or publish outdated results.
- Blob publication and cleanup share the archive lock/atomic writer. Originals,
  prepared pages, saved metadata and immutable upload receipts are not rewritten.

Processing is synchronous and may exceed a reverse-proxy timeout. Configure the
proxy accordingly. If a browser loses the response, refresh the document before
retrying; the server may have completed the conversion.

## API

- `POST /api/documents/{id}/musicxml`: optional
  `{"expected_pages": ["current-prepared-page-uuid", "..."]}` for optimistic checks.
  Returns the updated document only after complete successful publication.
- Document descriptions include `omr_available` and ordered `musicxml_scores`
  with IDs, filenames, positions and creation times.
- `GET /api/musicxml/{id}`: MusicXML attachment. Missing/deleted outputs return 404.

The `musicxml_scores` database table is additive and created at startup.
Include it and its immutable blobs in normal archive backups.
