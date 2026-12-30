#!/bin/sh
# Update the NAS application from GHCR while retaining the optional OMR runtime.
set -eu

cd "${1:-/volume1/Docker/score_archiv}"
DOCKER="${DOCKER:-/usr/local/bin/docker}"
BASE="${SCORE_ARCHIVE_BASE_IMAGE:-ghcr.io/blacksmith/score-archive:latest}"

"$DOCKER" pull "$BASE"
revision=$("$DOCKER" image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$BASE")
case "$revision" in
    ""|*[!0-9a-f]*) echo "Missing or invalid application revision." >&2; exit 1 ;;
esac
[ "${#revision}" -eq 40 ] || { echo "Expected a full application revision." >&2; exit 1; }
if [ -n "${EXPECTED_REVISION:-}" ] && [ "$revision" != "$EXPECTED_REVISION" ]; then
    echo "The downloaded image does not match the requested application revision." >&2
    exit 1
fi
# Do not silently replace a locally repaired runtime with the same unpatched base.
current=$("$DOCKER" compose ps -q app)
if [ -n "$current" ]; then
    patch=$("$DOCKER" inspect --format '{{index .Config.Labels "org.scorearchive.local-patch"}}' "$current")
    current_revision=$("$DOCKER" inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$current")
    case "$patch" in
        ""|"<no value>") ;;
        *)
            if [ "$current_revision" = "$revision" ]; then
                echo "The running application has a local repair not yet published in latest. Publish it before updating." >&2
                exit 1
            fi
            ;;
    esac
fi
base_digest=$("$DOCKER" image inspect --format '{{index .RepoDigests 0}}' "$BASE")
image="score-archive:omr-$revision"

# Reading only a Dockerfile from stdin excludes archive data and .env from context.
"$DOCKER" build --build-arg "APP_IMAGE=$base_digest" --tag "$image" - < Dockerfile.omr
"$DOCKER" run --rm --network none --entrypoint /opt/audiveris/bin/Audiveris \
    -e JAVA_TOOL_OPTIONS="-Djava.awt.headless=true -Dsun.java2d.uiScale=1" \
    "$image" -batch -version
SCORE_ARCHIVE_IMAGE="$image" "$DOCKER" compose config --quiet

# Preserve credentials/comments and file permissions; do not source or print .env.
python3 - "$image" <<'PY'
import os
import stat
import sys
import tempfile
from pathlib import Path

path = Path(".env")
content = path.read_text()
lines = [line for line in content.splitlines() if not line.strip().startswith("SCORE_ARCHIVE_IMAGE=")]
lines.append("SCORE_ARCHIVE_IMAGE=" + sys.argv[1])
temporary = None
try:
    with tempfile.NamedTemporaryFile(mode="w", dir=".", prefix=".env-", delete=False) as output:
        temporary = Path(output.name)
        os.fchmod(output.fileno(), stat.S_IMODE(path.stat().st_mode))
        output.write("\n".join(lines) + "\n")
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)
finally:
    if temporary is not None:
        temporary.unlink(missing_ok=True)
PY

"$DOCKER" compose up -d --no-deps --no-build --pull never app
printf 'Application image selected: %s\n' "$image"
