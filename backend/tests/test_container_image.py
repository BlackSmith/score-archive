"""Verify the bundled engine assembly without fetching external artifacts."""

import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess

import pytest

SPEC = importlib.util.spec_from_file_location(
    "fetch_audiveris", Path(__file__).resolve().parents[2] / "docker/fetch-audiveris.py",
)
installer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(installer)


def test_artifact_download_verifies_checksum_and_timeout(tmp_path, monkeypatch):
    def open_url(url, timeout):
        assert url == "https://example.invalid/release" and timeout == 120
        return io.BytesIO(b"verified release")

    monkeypatch.setattr(installer.urllib.request, "urlopen", open_url)
    target = tmp_path / "artifact"
    installer.download("https://example.invalid/release", target, hashlib.sha256(b"verified release").hexdigest())
    assert target.read_bytes() == b"verified release"
    with pytest.raises(ValueError, match="Checksum mismatch"):
        installer.download("https://example.invalid/release", target, "0" * 64)


@pytest.mark.parametrize("missing", [None, "linux-arm64", "linux-x86_64"])
def test_bundle_retains_both_native_platforms_models_and_notices_only(tmp_path, monkeypatch, missing):
    downloads = []

    def download(url, destination, expected):
        downloads.append((url, destination.name, expected))
        destination.write_bytes(b"fixture")

    def extract(args, check):
        assert args[:2] == ["dpkg-deb", "--extract"] and check
        root = Path(args[-1]) / "opt/audiveris"
        jars = root / "lib/app"
        jars.mkdir(parents=True)
        (jars / "audiveris.jar").write_bytes(b"fixture")
        for architecture in ("linux-arm64", "linux-x86_64"):
            for library in ("tesseract", "leptonica"):
                if architecture != missing:
                    (jars / f"{library}-1.0-{architecture}.jar").write_bytes(b"fixture")
        (root / "share/doc").mkdir(parents=True)
        (root / "share/doc/copyright").write_text("Upstream license")
        (root / "lib/runtime").mkdir()
        (root / "lib/runtime/x86-java").write_bytes(b"must not ship")
        (root / "bin").mkdir()
        (root / "bin/Audiveris").write_bytes(b"must not ship")

    monkeypatch.setattr(installer, "download", download)
    monkeypatch.setattr(installer.subprocess, "run", extract)
    target = tmp_path / "audiveris"
    if missing:
        with pytest.raises(ValueError, match="Missing native library"):
            installer.install(target)
        return
    installer.install(target)
    assert not (target / "lib/runtime").exists()
    assert not (target / "bin").exists()
    assert (target / "share/doc/copyright").read_text() == "Upstream license"
    assert "https://github.com/Audiveris/audiveris/tree/5.11.0" in (target / "share/doc/SOURCE.txt").read_text()
    assert {file.name for file in (target / "tessdata").iterdir()} == {"eng.traineddata", "ces.traineddata"}
    assert len(downloads) == 3
    assert all(len(checksum) == 64 for _, _, checksum in downloads)


def test_unpack_failure_stops_bundle_assembly(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "download", lambda *args: None)

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0])

    monkeypatch.setattr(installer.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError):
        installer.install(tmp_path / "audiveris")


def test_launcher_uses_selected_jvm_and_preserves_arguments_and_exit_status(tmp_path):
    java = tmp_path / "bin/java"
    java.parent.mkdir()
    java.write_text("#!/bin/sh\nprintf '%s\\n' \"$@\"\nexit 7\n")
    java.chmod(0o755)
    wrapper = Path(__file__).resolve().parents[2] / "docker/audiveris"
    result = subprocess.run(
        ["sh", str(wrapper), "-batch", "--", "/tmp/page with spaces.pdf"],
        env={**os.environ, "JAVA_HOME": str(tmp_path)}, capture_output=True, text=True,
    )
    assert result.returncode == 7
    arguments = result.stdout.splitlines()
    assert "-Djava.awt.headless=true" in arguments
    assert "-Dsun.java2d.uiScale=1" in arguments
    assert "org.audiveris.omr.Main" in arguments
    assert arguments[-3:] == ["-batch", "--", "/tmp/page with spaces.pdf"]
