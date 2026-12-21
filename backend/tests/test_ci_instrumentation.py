"""Exercise the CI shell wrapper without a device or Android SDK."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/android-instrumentation.sh"
pytestmark = pytest.mark.skipif(
    any(shutil.which(command) is None for command in ("bash", "timeout", "tr", "tee", "grep")),
    reason="The CI wrapper requires Bash and GNU/Linux command-line tools.",
)


@pytest.fixture
def cli(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    adb = bin_dir / "adb"
    adb.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "with open(os.environ['FAKE_ADB_LOG'], 'a') as log:\n"
        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == 'install':\n"
        "    print('Success')\n"
        "    sys.exit(int(os.environ.get('FAKE_INSTALL_EXIT', '0')))\n"
        "if sys.argv[1:4] != ['shell', 'am', 'instrument']:\n"
        "    sys.exit(99)\n"
        "# Android's pretty printer suppresses the result code when stream exists.\n"
        "output = os.environ['FAKE_REPORT'] if '-r' in sys.argv[4:] else 'PASS fixtures\\n'\n"
        "sys.stdout.buffer.write(output.encode())\n"
        "sys.exit(int(os.environ.get('FAKE_ADB_EXIT', '0')))\n",
        encoding="utf-8",
    )
    adb.chmod(0o755)
    env = {
        **os.environ,
        "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
        "FAKE_ADB_LOG": str(tmp_path / "adb.jsonl"),
        "FAKE_REPORT": "INSTRUMENTATION_RESULT: stream=\nPASS fixtures\nINSTRUMENTATION_CODE: -1\n",
        "FAKE_INSTALL_EXIT": "0",
        "FAKE_ADB_EXIT": "0",
    }

    def run(**overrides):
        return subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=tmp_path,
            env={**env, **overrides},
            text=True,
            capture_output=True,
            timeout=10,
        )

    return run, tmp_path, bin_dir


def test_success_requests_raw_result_code(cli):
    run, directory, _ = cli
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    calls = [
        json.loads(line)
        for line in (directory / "adb.jsonl").read_text().splitlines()
    ]
    assert len(calls) == 3
    assert "-w" in calls[-1] and "-r" in calls[-1]
    report = (directory / "ci-reports/android-instrumentation.txt").read_text()
    assert "PASS fixtures" in report
    assert "INSTRUMENTATION_CODE: -1\n" in report


@pytest.mark.parametrize("report", [
    "INSTRUMENTATION_RESULT: stream=\nPASS fixtures\nCleanup failed\nINSTRUMENTATION_CODE: 0\n",
    "INSTRUMENTATION_RESULT: stream=\nFAIL fixtures\nINSTRUMENTATION_CODE: -2\n",
    "PASS fixtures\n",
    "INSTRUMENTATION_FAILED: Process crashed.\n",
])
def test_failed_or_missing_completion_is_rejected(cli, report):
    run, _, _ = cli
    result = run(FAKE_REPORT=report)
    assert result.returncode != 0
    assert "Android instrumentation did not report success." in result.stderr


def test_windows_line_endings_are_normalized(cli):
    run, directory, _ = cli
    result = run(FAKE_REPORT="INSTRUMENTATION_RESULT: stream=\r\nPASS fixtures\r\nINSTRUMENTATION_CODE: -1\r\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert b"\r" not in (directory / "ci-reports/android-instrumentation.txt").read_bytes()


def test_adb_failure_is_not_hidden_by_success_text(cli):
    run, _, _ = cli
    assert run(FAKE_ADB_EXIT="7").returncode == 7


def test_install_failure_stops_before_instrumentation(cli):
    run, directory, _ = cli
    assert run(FAKE_INSTALL_EXIT="11").returncode == 11
    calls = (directory / "adb.jsonl").read_text().splitlines()
    assert len(calls) == 1
    assert json.loads(calls[0])[0] == "install"


def test_timeout_is_not_reported_as_success(cli):
    run, _, bin_dir = cli
    timeout = bin_dir / "timeout"
    timeout.write_text("#!/usr/bin/env bash\nexit 124\n", encoding="utf-8")
    timeout.chmod(0o755)
    assert run().returncode == 124
