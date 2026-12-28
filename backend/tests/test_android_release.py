"""Release packaging tests use synthetic APK bytes and mocked Android tooling."""

import hashlib
import importlib.util
import json
from pathlib import Path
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
