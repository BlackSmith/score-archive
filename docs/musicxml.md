# MusicXML transcription and reading

MusicXML is an additional, optional level after **Original** and **Prepared**.
It is a symbolic transcription, not a restored image or a guarantee of correct
notes. The original and prepared images remain the reference.

## Use

1. Prepare/import the score, or run **Score details → Reprocess photographs…**.
2. Save pending metadata edits, then choose **Convert to MusicXML…** in score
   details and confirm. This is a separate, explicit server operation: uploads
   and reprocessing do not automatically start an expensive OMR job.
3. After successful conversion, open the score and select **MusicXML** in the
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

The standard multi-architecture app image does **not** bundle Audiveris. Without
it, details show a disabled conversion action and a configuration hint; existing
MusicXML can still be displayed. Installing a new frontend alone does not enable OMR.

Install [Audiveris from its official repository](https://github.com/Audiveris/audiveris)
in the same environment as the backend, then set:

```sh
export AUDIVERIS_PATH=/opt/audiveris/bin/Audiveris
export OMR_JAVA_OPTIONS="-Xmx2g -Djava.awt.headless=true -Dsun.java2d.uiScale=1"
export TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata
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
to `eng+ces`, matching the archive's English/Czech text OCR. Install both language
data files in `TESSDATA_PREFIX`.
Recognition is local. Configure OCR language data locally if the installation
would otherwise download it on first use. Check Audiveris licensing (AGPL-3.0)
and retain its notices/source availability when redistributing an OMR image.

### Optional amd64 Docker extension

`Dockerfile.omr` provides an opt-in extension using the official Audiveris 5.11.0
Ubuntu 22.04 amd64 installer and its SHA-256. It is not built/published by the
regular multi-architecture release CI. The optional Docker build has not been
validated by that CI; test it on the target NAS before adopting it.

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

## Limits and failure handling

- One OMR subprocess at a time across workers sharing `DATA_DIR`; other requests
  receive 409 and can retry later. Reading/uploading images remains independent.
- 1–50 ordered prepared pages, at most 250 MB of input. PDFs are supported through
  their explicitly prepared pages, never by bypassing preparation.
- Ten-minute subprocess timeout, then kill the child process group.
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
