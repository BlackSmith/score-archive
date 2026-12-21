#!/usr/bin/env bash
set -euo pipefail

# The custom runner returns a result code, not JUnit test notifications.
# adb itself can exit successfully even when instrumentation failed.
mkdir -p ci-reports
adb install -r android/app/build/outputs/apk/debug/app-debug.apk
adb install -r android/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
timeout 300s adb shell am instrument -w \
  org.scorearchive.app.test/org.scorearchive.app.OfflineStoreInstrumentation \
  | tr -d '\r' | tee ci-reports/android-instrumentation.txt
if ! grep -qx 'INSTRUMENTATION_CODE: -1' ci-reports/android-instrumentation.txt; then
  echo "Android instrumentation did not report success." >&2
  exit 1
fi
