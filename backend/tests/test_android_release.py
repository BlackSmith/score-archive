"""Release packaging tests use synthetic APK bytes and mocked Android tooling."""

import base64
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import textwrap
from types import SimpleNamespace

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/ci/android_release.py"
spec = importlib.util.spec_from_file_location("android_release", SCRIPT)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.fixture
def package(tmp_path, monkeypatch):
    apk = tmp_path / "input.apk"
    apk.write_bytes(b"synthetic release fixture, not an actual APK")

    def run(badging, tag="v0.4.0", size=None):
        if size is not None:
            with apk.open("wb") as stream:
                stream.truncate(size)
        monkeypatch.setattr(release.subprocess, "run", lambda *args, **kwargs:
                            SimpleNamespace(stdout=badging))
        output = tmp_path / "assets"
        result = release.prepare(apk, tag, output, "fixture-aapt")
        return result, output, apk

    return run


BADGING = "package: name='org.scorearchive.app' versionCode='5' versionName='0.4.0'\nsdkVersion:'26'\n"


def test_release_assets_match_apk_and_version(package):
    metadata, output, apk = package(BADGING)
    assert metadata == {"versionCode": 5, "versionName": "0.4.0",
                        "sha256": hashlib.sha256(apk.read_bytes()).hexdigest()}
    assert (output / release.APK_NAME).read_bytes() == apk.read_bytes()
    assert json.loads((output / release.MANIFEST_NAME).read_text()) == metadata


@pytest.mark.parametrize("badging,tag", [
    (BADGING, "v0.4.1"),
    (BADGING, "v0.4.0-rc1"),
    (BADGING + "application-debuggable\n", "v0.4.0"),
    (BADGING.replace("org.scorearchive.app", "org.other.app"), "v0.4.0"),
    (BADGING.replace("versionCode='5'", "versionCode='0'"), "v0.4.0"),
    (BADGING.replace("versionCode='5'", "versionCode='2147483648'"), "v0.4.0"),
    ("invalid badging", "v0.4.0"),
])
def test_invalid_release_is_not_packaged(package, badging, tag):
    with pytest.raises(ValueError):
        package(badging, tag)


@pytest.mark.parametrize("size", [0, 200 * 1024 * 1024 + 1])
def test_release_apk_size_is_bounded(package, size):
    with pytest.raises(ValueError):
        package(BADGING, size=size)


@pytest.fixture
def restore_signing_key(tmp_path):
    if any(shutil.which(command) is None for command in ("bash", "base64")):
        pytest.skip("Signing-key restoration requires Bash and base64.")
    workflow = (SCRIPT.parents[2] / ".github/workflows/ci.yml").read_text()
    step = workflow.split("      - name: Restore private signing key\n", 1)[1]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1].split("      - name:", 1)[0])

    def run(missing=None, encoded=None):
        variables = {
            "KEYSTORE_BASE64": base64.b64encode(b"fixture-keystore").decode() if encoded is None else encoded,
            "STORE_PASSWORD": "fixture-password",
            "KEY_ALIAS": "fixture-alias",
            "KEY_PASSWORD": "fixture-password",
        }
        if missing:
            variables[missing] = ""
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-e", "-u", "-o", "pipefail", "-c", script],
            env={**os.environ, **variables, "RUNNER_TEMP": str(tmp_path)},
            capture_output=True, text=True, timeout=10,
        )
        return result, tmp_path / "android-release.jks"

    return run


def test_signing_key_is_restored_privately(restore_signing_key):
    result, keystore = restore_signing_key()
    assert result.returncode == 0, result.stderr
    assert keystore.read_bytes() == b"fixture-keystore"
    assert keystore.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("missing", ["KEYSTORE_BASE64", "STORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD"])
def test_signing_key_requires_every_secret(restore_signing_key, missing):
    result, keystore = restore_signing_key(missing=missing)
    assert result.returncode != 0
    assert "Configure all four ANDROID signing secrets" in result.stdout
    assert not keystore.exists()
    assert "fixture-password" not in result.stdout + result.stderr


def test_signing_key_rejects_invalid_base64(restore_signing_key):
    result, _ = restore_signing_key(encoded="not valid base64!")
    assert result.returncode != 0
