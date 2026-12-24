"""Verify bounded rate-limit retries without Gradle, network access or delays."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/android-build.sh"
pytestmark = pytest.mark.skipif(
    any(shutil.which(command) is None for command in ("bash", "tee", "grep")),
    reason="The CI wrapper requires Bash and command-line tools.",
)
RATE_LIMIT = "Received status code 429 from server: Too Many Requests"


@pytest.fixture
def build(tmp_path):
    scripts = tmp_path / "scripts/ci"
    scripts.mkdir(parents=True)
    shutil.copyfile(SCRIPT, scripts / "android-build.sh")
    android = tmp_path / "android"
    android.mkdir()
    gradlew = android / "gradlew"
    gradlew.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        "state = pathlib.Path('calls.json')\n"
        "calls = json.loads(state.read_text()) if state.exists() else []\n"
        "calls.append(sys.argv[1:])\n"
        "state.write_text(json.dumps(calls))\n"
        "results = json.loads(os.environ['FAKE_RESULTS'])\n"
        "code, output = results[min(len(calls), len(results)) - 1]\n"
        "print(output, file=sys.stderr)\n"
        "sys.exit(code)\n",
        encoding="utf-8",
    )
    gradlew.chmod(0o755)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sleep = bin_dir / "sleep"
    sleep.write_text(
        '#!/usr/bin/env bash\nprintf "%s\\n" "$1" >> "$FAKE_DELAYS"\n',
        encoding="utf-8",
    )
    sleep.chmod(0o755)

    def run(results):
        result = subprocess.run(
            ["bash", str(scripts / "android-build.sh")],
            cwd=tmp_path,
            env={
                **os.environ,
                "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
                "FAKE_RESULTS": json.dumps(results),
                "FAKE_DELAYS": str(tmp_path / "delays.txt"),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        calls = json.loads((android / "calls.json").read_text())
        delay_file = tmp_path / "delays.txt"
        delays = delay_file.read_text().splitlines() if delay_file.exists() else []
        return result, calls, delays

    return run, tmp_path


def test_success_does_not_retry(build):
    run, _ = build
    result, calls, delays = run([(0, "BUILD SUCCESSFUL")])
    assert result.returncode == 0
    assert len(calls) == 1
    assert calls[0] == [
        "--no-daemon", "--console=plain", "--stacktrace",
        "assembleDebug", "lintDebug", "assembleRelease", "lintRelease",
        "assembleDebugAndroidTest",
    ]
    assert delays == []


def test_rate_limit_retries_and_keeps_each_report(build):
    run, root = build
    result, calls, delays = run([(1, RATE_LIMIT), (0, "BUILD SUCCESSFUL")])
    assert result.returncode == 0
    assert len(calls) == 2
    assert delays == ["60"]
    assert RATE_LIMIT in (root / "ci-reports/android-build-1.txt").read_text()
    assert "BUILD SUCCESSFUL" in (root / "ci-reports/android-build-2.txt").read_text()


def test_rate_limit_retries_are_bounded(build):
    run, _ = build
    result, calls, delays = run([(7, RATE_LIMIT)])
    assert result.returncode == 7
    assert len(calls) == 3
    assert delays == ["60", "120"]


@pytest.mark.parametrize("output", [
    "Compilation failed",
    "Lint found errors",
    "Received status code 403 from server: Forbidden",
])
def test_other_failures_are_not_retried(build, output):
    run, _ = build
    result, calls, delays = run([(4, output)])
    assert result.returncode == 4
    assert len(calls) == 1
    assert delays == []


def test_compilation_failure_after_rate_limit_stops_retries(build):
    run, _ = build
    result, calls, delays = run([(1, RATE_LIMIT), (2, "Compilation failed")])
    assert result.returncode == 2
    assert len(calls) == 2
    assert delays == ["60"]
