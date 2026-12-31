# Continuous integration and container images

The [`CI` workflow](../.github/workflows/ci.yml) runs for pull requests, pushes to
`master`, version tags matching `v*`, and manual **Run workflow** requests.
Feature-branch pushes without a pull request do not trigger duplicate builds.

## Required checks

| Job | Checks |
| --- | --- |
| Workflow validation | actionlint, embedded shell checks and instrumentation script syntax |
| Backend tests | Python 3.13, pinned dependencies, `pip check`, pytest and JUnit report |
| Frontend typecheck and build | Node.js 22, `npm ci`, TypeScript and Vite production build |
| Android build, lint and device tests | JDK 17, SDK 35, debug/release builds, lint and custom instrumentation on an Android 35 x86_64 emulator |
| Docker build and PostgreSQL smoke test | Production Dockerfile, Linux amd64 image, production Compose stack with PostgreSQL 17 and a CI-only override |
| CI result | Fails unless every required job succeeded; use this check for branch protection |

The Android job uses the frontend build artifact, so the APK contains the tested
UI. The custom instrumentation runner is invoked explicitly: a successful `adb`
exit alone is insufficient; the script requires `INSTRUMENTATION_CODE: -1`.
It requests raw output with `am instrument -w -r`: Android's default pretty
printer otherwise prints only the runner's `stream` text and omits the result code.
Storage, interrupted handoffs, camera JPEG recovery and capture during upload are
covered. Real camera quality and tablet-specific fullscreen behavior still need
physical-device testing.

The Android build retries HTTP 429 repository rate limits at most twice, waiting
60 and 120 seconds. Other failures stop immediately. Each attempt's combined
Gradle output is included in `android-reports`, including dependency failures
that occur before APK or lint reports exist. Gradle's existing dependency cache
is reused; repository URLs and dependency versions are unchanged.

The container smoke test verifies the built web entry point, tablet CORS,
imports, prepared pages, unchanged original bytes, idempotent upload retries,
metadata editing, image reprocessing, bundled-OMR availability and deletion without upload resurrection.
It restarts the app and then verifies PostgreSQL metadata and
files again. It also checks the non-root runtime user and English/Czech Tesseract
languages. The standard image must include Audiveris and its Czech/English legacy
models. Headless startup is checked offline as the non-root runtime user; each
platform's Docker build also runs the bundled engine's version check.

Tests use a uniquely named disposable Compose project. Containers and its named
volumes are removed even after failure. The CI database password is a public
test-only value, not a deployment credential. Never use `.github/compose.ci.yml`
as a deployment configuration.

## Build outputs

Open the workflow run's **Artifacts** section:

- `backend-test-report`: pytest JUnit report, retained for 14 days.
- `frontend-dist`: compiled frontend, retained for 7 days.
- `android-debug-apks`: application and instrumentation APKs, retained for 14 days.
- `android-reports`: lint reports and instrumentation output, retained for 14 days.
- `container-reports`: container logs and synthetic smoke-test state, retained for 14 days.
- `docker-image-amd64`: tested image archive, retained for 7 days; generated for
  pushes/manual runs, not pull requests.

After extracting the Docker image artifact, load it with:

```sh
docker load --input score-archive-image.tar.gz
```

Its local image tag is `score-archive-ci:<full-commit-SHA>`.

Debug APKs are not production releases. CI generates an ephemeral debug signing
key, which can differ between runs and from the key on your tablet. Do not
uninstall an existing app with unsynchronized photos merely to install a CI
artifact: uninstalling deletes its private data. Stable update signing requires
a separately configured, privately managed keystore.

## Publishing Android application updates

After the required checks pass, pushes of `v*` tags also run a separate
**Publish signed Android release** job. Unlike the GHCR job, it has narrowly
scoped `contents: write` permission and requires these repository secrets:

- `ANDROID_KEYSTORE_BASE64`
- `ANDROID_STORE_PASSWORD`
- `ANDROID_KEY_ALIAS`
- `ANDROID_KEY_PASSWORD`

The keystore is decoded to a private temporary file, used only to sign the release
APK, and removed in an always-run cleanup step. The regular CI debug/release
checks do not receive signing secrets. Pull requests and branch pushes cannot
publish Android releases.

Increase Android's `versionCode` monotonically and make the pushed tag match
`versionName` exactly (`v0.4.0` for `0.4.0`). The release job verifies the signed
APK using `apksigner`; `scripts/ci/android_release.py` reads its actual package
metadata using `aapt`, rejects debuggable/wrong-package/version-mismatched APKs,
and creates:

- `score-archive-android.apk`: signed APK.
- `score-archive-android.json`: `versionCode`, `versionName`, and APK `sha256`.

The job uploads both assets to a draft release before publishing it as latest.
A partial draft can be retried, but published assets are never overwritten.
Missing secrets or an invalid APK fail release publishing without exposing an
incomplete update. Publishing the container image and Android release are
separate jobs after the shared test gate.

Use the **same signing key as existing tablet installations**, including when
transitioning from a locally built debug APK. Do not generate a replacement key
or uninstall an app containing unuploaded photos just to resolve a mismatch.
The updater checks package, version, checksum and signer before asking Android
to install; users still confirm installation and may need to allow installs from
Score Archive. See [the Android guide](../android/README.md#application-updates-through-github-releases)
for setup and first-install requirements.

## Publishing to GitHub Container Registry

After all required checks pass, pushes to `master` and version tags matching `v*`
automatically publish the application image to **`ghcr.io/blacksmith/score-archive`**.
The image appears under the repository's **Packages**, not as a file in Git.
Enable GitHub Actions and allow the workflow to create packages according to
your organization policy.

To publish manually, select **Actions → CI → Run workflow** on `master` or a
`v*` tag and check **Publish tested images to GHCR**. Manual runs without that
option only test and build artifacts.

No personal access token or registry password needs to be added: the publishing
job uses `GITHUB_TOKEN` with `packages: write`. Other jobs have only repository
read permission. Pull-request runs cannot enter the publishing job.

The image name is the lowercase `ghcr.io/<owner>/<repository>`. Publishing builds
Linux **amd64 and arm64**, includes SBOM/provenance attestations, and applies:

- `sha-<full-commit-SHA>` on every publication;
- `stable` and `latest` only when publishing `master` (both refer to the same image);
- the version tag, such as `v0.3.1`, when publishing that tag.

For example:

```sh
docker pull ghcr.io/blacksmith/score-archive:latest
docker pull ghcr.io/blacksmith/score-archive:stable
docker pull ghcr.io/blacksmith/score-archive:v0.3.1
```

Version images exist only after a successful publishing run for that tag;
existing tags are not republished automatically by a workflow change.

Every push to `master` triggers CI for the pushed branch tip, including pushes
without a pull request or version tag. A multi-commit push builds the final
commit, not each intermediate commit. Only successful checks and publication
update `stable` and `latest`; failed runs leave the existing images unchanged.
`stable` is a moving deployment tag, not a separately incremented release number.

The runtime smoke test runs on amd64; arm64 is cross-built, not runtime-tested.
Package visibility is controlled separately in GitHub Packages; public
repositories do not necessarily imply anonymously pullable packages.

Container publishing does not deploy to a NAS or change database contents.
The separate Android tag job creates a signed GitHub Release as described above;
it does not install updates on devices or configure signing secrets automatically.

## Maintenance and local checks

Third-party actions are pinned to full commit SHAs, with version comments.
Review and update these pins deliberately. The actionlint download also has a
pinned version and checksum. Pip, npm, Gradle and BuildKit caches reduce repeated
downloads; superseded pull-request runs are cancelled.

Common local checks:

```sh
.venv/bin/python -m pytest backend/tests -q
bash -n scripts/ci/android-instrumentation.sh
actionlint
CI_IMAGE=score-archive:ci POSTGRES_PASSWORD=ci-only \
  docker compose -f compose.yml -f .github/compose.ci.yml config --quiet
```

The override requires Docker Compose 2.24.4 or newer for `!override`.
The HTTP smoke script deliberately refuses to seed a non-empty archive. Use it
only against a disposable test stack, never a personal archive.
