# Android app

Score Archive's Android app connects to the existing server and includes a bundled
reader for downloaded scores. It does not bundle the Python backend or OCR engine.
Android 8.0 (API 26) or newer and an up-to-date Android System WebView are required.

## Build

Install JDK 17 and the Android SDK, including platform 35 and build-tools 35.0.0.
Set `JAVA_HOME` and `ANDROID_HOME` to their installation directories, then run:

```sh
cd frontend
npm ci
npm run build
cd ..
cd android
./gradlew assembleDebug lintDebug
```

The Android build copies `frontend/dist` into APK assets. Rebuild the frontend
before building the APK whenever its source changes.

The installable, debug-signed APK is
`app/build/outputs/apk/debug/app-debug.apk`. The application ID is
`org.scorearchive.app`. The Gradle wrapper downloads Gradle 8.11.1 on first use.
Build artifacts, the local SDK path, and SDK tools are not committed.

The debug APK is a test build, not a Play Store release. Signed release builds
use a privately managed keystore configured through the environment variables
below. Keep the same signing key for future updates; do not commit signing keys.
WebView debugging is enabled only in debug builds.

## Application updates through GitHub Releases

The app checks public stable releases of `BlackSmith/score-archive` while the
library is open, at most once every six hours. It does not check while in Reading
mode or run a background notification service. **Settings → Check for updates**
checks immediately. Automatic offers appear once per version; manual checks can
offer a previously dismissed version again.

After you accept an offer, the app downloads the full APK over HTTPS into its
private update cache. Before installation it checks the published SHA-256 and
size, application ID, higher `versionCode`, Android compatibility, and exact
signing identity against the installed package. The app does not support signing
key rotation. Metadata/APKs are restricted to this repository's release paths;
redirects are restricted to known HTTPS GitHub asset hosts. No GitHub token or
archive-server credentials are bundled or sent.

Android may first ask you to allow **Install unknown apps** for Score Archive.
After returning from that setting, Android's package installer asks you to
confirm the update. Installation is not silent. The app keeps its existing
photos, upload queue, settings and downloaded scores. Cancelling leaves the
installed app unchanged. Keep the library open during downloads; if you leave
for the camera, installer launch waits until you return to the library.

### First installation and existing debug APKs

Install the first update-capable version manually, using `adb install -r` or by
opening the APK on the tablet. Versions older than `0.4.0` cannot discover updates.
Every later APK must use the **exact same private signing key** as the installed
app, not merely the same key alias, password or certificate subject.

CI debug keys are ephemeral and are not suitable for stable distribution. A
tablet using a debug APK requires its original signing keystore for an in-place
transition. A newly generated release key cannot update that installation.
Do not uninstall the app to bypass a signature mismatch: doing so deletes
unsynchronized photos and other private data. Back up the original keystore
securely before configuring release publishing.

### Local signed release builds

Set these variables in the build environment (keep passwords out of scripts,
shell history and repository files):

| Environment variable | Value |
| --- | --- |
| `SCORE_ARCHIVE_KEYSTORE_FILE` | Absolute path to the existing private signing keystore |
| `SCORE_ARCHIVE_STORE_PASSWORD` | Keystore password |
| `SCORE_ARCHIVE_KEY_ALIAS` | Existing signing-key alias |
| `SCORE_ARCHIVE_KEY_PASSWORD` | Signing-key password |

Build the frontend, then run `./gradlew assembleRelease` from `android/`. The
signed APK is `app/build/outputs/apk/release/app-release.apk`. Without a configured
keystore, release builds stay unsigned and cannot be distributed as updates.
Debug builds continue using their normal debug key.

### Publishing a new version

1. Configure the repository's GitHub Actions secrets:
   `ANDROID_KEYSTORE_BASE64`, `ANDROID_STORE_PASSWORD`, `ANDROID_KEY_ALIAS`,
   `ANDROID_KEY_PASSWORD`. The first secret contains the base64-encoded keystore;
   never publish or commit it.
2. Increase **both** `versionCode` and `versionName` in `android/app/build.gradle`.
   Use a stable numeric version such as `0.4.0`; every published `versionCode`
   must be higher than all previously distributed versions.
3. Commit the version change and push its matching tag, for example `v0.4.0`.
   Branch pushes alone do not publish an Android release.
4. After all CI checks pass, the release job builds/signs an APK, verifies its
   signature, and creates a GitHub Release with `score-archive-android.apk` and
   `score-archive-android.json`. The tag must match the APK's `versionName`.
   Assets upload to a draft before it is published as the latest stable release.
   Missing secrets fail publication; pull requests cannot access this job.

Published releases are not overwritten on rerun. A failed draft upload may be
retried; an already published version requires a new version/tag. The updater
uses the latest public stable release, not CI debug artifacts, prereleases,
drafts, or every push to `master`. Keep Android assets on each latest stable
release. Private repositories are not supported by this token-free updater.

## Install and test over USB

Enable USB debugging and authorize the computer on the unlocked tablet.
Build and run the web frontend/backend as described in the root README, then:

```sh
adb devices
adb reverse tcp:5000 tcp:5000
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
adb shell am start -n org.scorearchive.app/.MainActivity
```

The initial server address is `http://127.0.0.1:5000`. It reaches the computer
only while the USB connection and ADB reverse mapping are active. Run these
commands from the repository root; the server must listen on port 5000.

## Use without USB

Open **Settings** in the left menu and enter your server's root URL, for example
`https://scores.example.com` or `http://192.168.1.50:5000`. Connect the tablet to
a network that can reach that server. The address is remembered on the device.
Subdirectory deployments are not supported because the web client uses
root-relative API paths.

HTTPS with a trusted certificate is recommended. HTTP is allowed for USB testing
and trusted private networks only. Certificate validation is not bypassed. The
server currently has no authentication; do not expose it directly to the Internet.
Changing the server address does not move or synchronize archives.

## Controls

- **Settings** in the left menu configures the archive server.
- There are no Online/Offline mode buttons: the single library automatically
  combines server and downloaded scores when connected, and shows downloaded
  scores alone when the server is unavailable.
- **Photograph scores** opens the camera. **Settings** is at the bottom of the
  sidebar, above the connection and upload information.
- **Upload queue** is a non-interactive status showing the number of individual
  photos ready to upload, including photos queued for another server.
- On narrow screens, **Menu** exposes the same navigation.
- Library search, Cards/Table, metadata, preparation, and the reader are the same
  UI as on desktop. The tablet always loads its packaged UI; online API calls
  require the matching backend's restricted tablet-origin CORS support.
- The import control opens Android's document picker and supports multiple PDFs
  or images. Grant access only to the documents you want to import.
- **Start playing** hides the system bars and keeps the screen awake while the
  reader is in the foreground. **End playing** or Android **Back** leaves
  fullscreen. The app does not force the screen awake in the background.
- Original-file downloads are handed to an installed browser. That browser must
  also be able to reach the configured server.
- Server availability is checked automatically, not inferred merely from Wi-Fi
  connectivity. Reinstalling cannot repair an unavailable server.

## Offline reading

1. While connected, tap the download-arrow icon on a score card or table row.
2. Its **Downloaded** icon confirms that the local copy is available. The same
   library works without USB, a network connection, or a running server,
   including after an app restart.
3. Use search, Cards/Table, original/prepared versions, page turning and fullscreen
   as usual. Offline metadata editing and existing-score preparation are disabled.

Downloads include every original file and prepared page from the selected score.
They are snapshots, not automatically refreshed mirrors. To refresh one, remove
its local copy and download it again. Each snapshot is limited to 500 MB.
The trash icon (**Remove local copy**) frees local storage without deleting anything from the
server. The score remains in the online library and is hidden when disconnected.
Availability filters select all scores, downloaded scores, or server-only scores.

To delete a score from the server, connect and open its **Score details** using
the card's menu or the table's **Edit** button. Choose **Delete from server…**
and confirm the named score. This permanently deletes the server document and
its unshared original/prepared files, not downloaded copies on this or other
tablets. Use **Remove local copy** separately to remove a tablet snapshot.
Server deletion is unavailable offline or for a score that exists only locally.
Deploy the matching backend and rebuild/install the APK's bundled frontend to
make the action available on tablets.

For an image-only server score, **Score details → Reprocess photographs…** retries
rotation, adaptive paper cropping, side-by-side sheet splitting and metadata OCR
from the stored originals. Confirm replacement of the prepared pages; save any
unsaved edits first. Saved manual metadata and original images are preserved.
Automatic preparation also applies mild sharpening and removes narrow edge-clipped
neighboring fragments when gutter and notation evidence agree, including slanted
boundaries. It does not reconstruct missing notes or remove ambiguous overlaps.
Each retained page is then checked for upside-down text, gently deskewed within
±5° when line evidence is confident, and cropped again. This is not perspective
or page-curvature correction; uncertain cases remain unchanged.
Review the output, especially clipped pages and overlapping shots. Missing author
text produces a warning instead of a guessed name. Reprocessing does not update
existing tablet downloads: remove and download a snapshot again for the new pages.
The action requires a connection and the matching backend/APK version.

With Audiveris configured on the backend, score details also offers **Convert to
MusicXML…** for prepared scores. Confirm a separate transcription request; after
success the reader offers **MusicXML** alongside Original/Prepared. Review notation
against the images: automatic transcription can be wrong or incomplete. This is
a reader, not an editor/MIDI player. New offline downloads include MusicXML;
existing snapshots require removal and re-download. Native offline storage keeps
these resources in the same atomic snapshot as originals/prepared pages.
See [MusicXML setup and limitations](../docs/musicxml.md).

Downloads belong to their exact configured server URL. Switching servers does
not mix their libraries. Using another address for the same server creates a
separate local library.

## Photographing scores and uploading later

- Tap **Photograph scores** to open the integrated CameraX camera immediately.
  Grant camera access when first prompted. No title, author or connection is
  required before taking pictures.
- Each shutter press adds another full-resolution page without a confirmation
  dialog. A horizontal thumbnail strip stays below the live preview.
- **System camera** optionally opens an installed camera application instead.
  CameraX releases the camera first; after confirming a photo, you return to the
  same score and thumbnail strip. Tap **System camera** again for another page.
  The existing **Capture page** button remains available for continuous capture.
  The system camera can also complete a selected **Retake**; cancelling preserves
  the previous page. Modes and image processing depend on the installed camera.
- System-camera output is a full-resolution JPEG in app-private storage, shared
  through a single temporary content-URI grant, not a thumbnail from result data.
  The grant is revoked after return. Output is accepted only after a successful
  camera result and complete-JPEG validation; an interrupted external capture
  without a restored activity result does not replace saved pages. Camera
  permission is still required because the app also declares and uses CameraX.
  No broad storage permission is requested. Camera apps may keep their own copies.
- Tap a thumbnail to preview, remove or retake that page; cancelling a retake
  preserves the previous image. Original image bytes are not transformed.
- Pages belong to one score until **Next score** queues them and starts a new
  score without leaving the camera. **Finish** queues the current score and
  returns to the library. Names are generated from the capture time and can be
  edited online later; automatic musical-work boundary detection is not assumed.
- Android **Back** keeps the unfinished draft across restarts. Open
  **Photograph scores** again to resume it.
- The sidebar's **Upload queue** status counts queued photographs, not scores.
  Review, remove or retake unwanted pages in the camera before finishing a score.
- A queued score keeps its original server address even if **Settings** changes.
  Photos are retained until a valid server success response. Network/server
  errors keep the whole job for retry.
- The open library retries every 10 seconds. Android's network-constrained job
  scheduler also retries in the background and after reboot; Android battery,
  network and force-stop restrictions can delay execution. Reopening the library
  restarts foreground retry checks. Connectivity must reach the
  destination backend, not merely the Internet.
- Upload retry IDs are durably recorded by the backend to prevent a lost response
  from creating a second score. Deploy the matching backend version with this APK.
  Other file-duplicate errors remain visible for review.

Limits are 100 photos, 100 MB per photo and 250 MB per upload. Drafts, pending
photos and downloads are private app data, not Android Gallery items. Uninstalling
or clearing app storage deletes them; they are not an external backup.

## Device storage tests

```sh
./gradlew assembleDebugAndroidTest
adb install -r app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
adb shell am instrument -w -r org.scorearchive.app.test/org.scorearchive.app.OfflineStoreInstrumentation
```

The instrumentation uses an isolated private directory and a local HTTP fixture,
never the real archive. It also checks the system-camera intent/URI grants and
confirmed versus cancelled/interrupted capture recovery. Actual camera-app
launch, device rotation while the camera is open, and full-resolution capture
should additionally be verified on each target device.
