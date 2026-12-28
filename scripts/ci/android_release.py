"""Prepare public Android release assets from an already signed, verified APK."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess


APK_NAME = "score-archive-android.apk"
MANIFEST_NAME = "score-archive-android.json"


def prepare(apk: Path, tag: str, output: Path, aapt: str):
    result = subprocess.run(
        [aapt, "dump", "badging", str(apk)], check=True, capture_output=True, text=True,
    )
    package = re.search(
        r"^package: name='([^']+)' versionCode='([0-9]+)' versionName='([^']+)'",
        result.stdout, re.MULTILINE,
    )
    if not package or package[1] != "org.scorearchive.app":
        raise ValueError("The APK must use the Score Archive application ID.")
    code = int(package[2])
    version = package[3]
    if not 1 <= code <= 2_147_483_647 or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid Android versionCode/versionName.")
    if tag != f"v{version}":
        raise ValueError("The release tag must match the APK versionName exactly.")
    if re.search(r"^application-debuggable(?:\s|$)", result.stdout, re.MULTILINE):
        raise ValueError("Debuggable APKs must not be published as application updates.")
    if not 0 < apk.stat().st_size <= 200 * 1024 * 1024:
        raise ValueError("The release APK must not exceed 200 MB.")
    with apk.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(apk, output / APK_NAME)
    metadata = {"versionCode": code, "versionName": version, "sha256": digest}
    (output / MANIFEST_NAME).write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apk", required=True, type=Path)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--aapt", required=True)
    args = parser.parse_args()
    metadata = prepare(args.apk, args.tag, args.output, args.aapt)
    print(f"Prepared Android {metadata['versionName']} ({metadata['versionCode']}).")


if __name__ == "__main__":
    main()
