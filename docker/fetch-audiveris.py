"""Assemble the platform-neutral Audiveris payload from its verified release."""

import hashlib
import shutil
import subprocess
import tempfile
import urllib.request
from pathlib import Path

RELEASE = "https://github.com/Audiveris/audiveris/releases/download/5.11.0"
PACKAGE = "Audiveris-5.11.0-ubuntu22.04-x86_64.deb"
PACKAGE_SHA256 = "ae714594f40e54b1a4951fc3f914f08ae38fe5d07b7f2283b1a904fdb6e0a318"
MODELS = {
    "eng": "daa0c97d651c19fba3b25e81317cd697e9908c8208090c94c3905381c23fc047",
    "ces": "ce861ed1dc20e74db449c4636d44a83042cd2aeb8cd95c9008293b5d0f79023a",
}


def download(url, destination, expected):
    with urllib.request.urlopen(url, timeout=120) as source, destination.open("wb") as target:
        shutil.copyfileobj(source, target)
    with destination.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"Checksum mismatch: {destination.name}")


def install(destination):
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        root = Path(temporary)
        package = root / PACKAGE
        download(f"{RELEASE}/{PACKAGE}", package, PACKAGE_SHA256)
        subprocess.run(["dpkg-deb", "--extract", str(package), str(root / "unpacked")], check=True)
        application = root / "unpacked/opt/audiveris"
        # The release includes both native OCR architectures. Never copy its x86 JRE/launcher.
        jars = application / "lib/app"
        for architecture in ("linux-x86_64", "linux-arm64"):
            for library in ("leptonica", "tesseract"):
                if not list(jars.glob(f"{library}-*-{architecture}.jar")):
                    raise ValueError(f"Missing native library: {library} {architecture}")
        shutil.copytree(jars, destination / "lib/app")
        shutil.copytree(application / "share", destination / "share")
    models = destination / "tessdata"
    models.mkdir()
    for language, digest in MODELS.items():
        download(
            f"https://raw.githubusercontent.com/tesseract-ocr/tessdata/4.1.0/{language}.traineddata",
            models / f"{language}.traineddata", digest,
        )
    (destination / "share/doc/SOURCE.txt").write_text(
        "Audiveris 5.11.0, GNU AGPL version 3 or later.\n"
        "Unmodified upstream application and dependencies from the official release.\n"
        "Corresponding source: https://github.com/Audiveris/audiveris/tree/5.11.0\n"
        "OCR models: https://github.com/tesseract-ocr/tessdata/tree/4.1.0\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    install(Path("/opt/audiveris"))
