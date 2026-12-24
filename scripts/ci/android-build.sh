#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
mkdir -p "$root/ci-reports"
cd "$root/android"

# Retry only repository rate limiting, not compilation or lint failures.
# Keep the normal Gradle cache and repositories across attempts.
for attempt in 1 2 3; do
  report="$root/ci-reports/android-build-${attempt}.txt"
  set +e
  ./gradlew --no-daemon --console=plain --stacktrace \
    assembleDebug lintDebug assembleRelease lintRelease assembleDebugAndroidTest \
    2>&1 | tee "$report"
  statuses=("${PIPESTATUS[@]}")
  set -e
  if (( statuses[1] != 0 )); then
    exit "${statuses[1]}"
  fi
  if (( statuses[0] == 0 )); then
    exit 0
  fi
  if (( attempt == 3 )) || ! grep -Eq 'Received status code 429 from server: Too Many Requests' "$report"; then
    exit "${statuses[0]}"
  fi
  delay=$((attempt * 60))
  echo "Repository rate limit (HTTP 429); retrying in ${delay}s (attempt $((attempt + 1))/3)." >&2
  sleep "$delay"
done
