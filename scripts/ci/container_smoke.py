"""HTTP smoke tests that mutate only an explicitly selected disposable CI archive."""

import argparse
import base64
import json
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from pathlib import Path


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def request(base_url, path, *, method="GET", body=None, headers=None, status=200):
    message = urllib.request.Request(
        base_url + path, data=body, headers=headers or {}, method=method
    )
    try:
        with urllib.request.urlopen(message, timeout=10) as response:
            code, content = response.status, response.read()
    except urllib.error.HTTPError as error:
        code, content = error.code, error.read()
    require(code == status, f"{method} {path}: expected {status}, got {code}: {content[:500]!r}")
    return content


def wait_for_health(base_url):
    deadline = time.monotonic() + 90
    last_error = None
    while time.monotonic() < deadline:
        try:
            require(
                json.loads(request(base_url, "/api/health")) == {"status": "ok"},
                "Unexpected health response.",
            )
            return
        except (OSError, RuntimeError, ValueError) as error:
            last_error = error
            time.sleep(2)
    raise RuntimeError(f"Application did not become healthy: {last_error}")


def fixture_png():
    """Create a small, unique RGB PNG using only the standard library."""
    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    color = uuid.uuid4().bytes[:3]
    pixels = (b"\x00" + color * 32) * 48
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 32, 48, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def multipart(original, upload_id):
    boundary = "ScoreArchiveCI" + uuid.uuid4().hex
    parts = []
    fields = {
        "title": "CI smoke test",
        "client_upload_id": upload_id,
        "preparation": json.dumps([{
            "enabled": True,
            "pages": [{"page": 0, "rotation": 90}],
        }]),
    }
    for name, value in fields.items():
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    parts.extend([
        f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
        'filename="ci-fixture.png"\r\nContent-Type: image/png\r\n\r\n'.encode(),
        original,
        f"\r\n--{boundary}--\r\n".encode(),
    ])
    return b"".join(parts), {"Content-Type": f"multipart/form-data; boundary={boundary}"}


def verify(base_url, state):
    documents = json.loads(request(base_url, "/api/documents"))
    require(len(documents) == 1, "The disposable archive should contain exactly one fixture.")
    matches = [doc for doc in documents if doc["id"] == state["document_id"]]
    require(len(matches) == 1, "The fixture document is missing or duplicated.")
    require(matches[0]["title"] == state["title"], "Edited metadata was not persisted.")
    original = base64.b64decode(state["original"], validate=True)
    require(
        request(base_url, f'/api/files/{state["file_id"]}') == original,
        "The original bytes changed or were not persisted.",
    )
    prepared = request(base_url, f'/api/prepared-pages/{state["prepared_id"]}')
    require(prepared.startswith(b"\x89PNG\r\n\x1a\n"), "Prepared page is not a PNG.")
    require(
        base64.b64encode(prepared).decode() == state["prepared"],
        "The prepared page changed or was not persisted.",
    )


def seed(base_url, state_file):
    require(
        json.loads(request(base_url, "/api/documents")) == [],
        "Refusing to seed a non-empty archive. Use a disposable CI stack.",
    )
    html = request(base_url, "/").decode()
    asset = re.search(r'<script[^>]+src="(/assets/[^"]+\.js)"', html)
    require(asset is not None, "Built frontend entry point is missing.")
    require(len(request(base_url, asset.group(1))) > 0, "Frontend JavaScript is empty.")
    origin = "https://offline.scorearchive.invalid"
    preflight = urllib.request.Request(
        base_url + "/api/documents",
        method="OPTIONS",
        headers={"Origin": origin, "Access-Control-Request-Method": "POST"},
    )
    with urllib.request.urlopen(preflight, timeout=10) as response:
        require(
            response.headers.get("Access-Control-Allow-Origin") == origin,
            "Packaged tablet CORS support is missing.",
        )

    original = fixture_png()
    body, headers = multipart(original, str(uuid.uuid4()))
    first = json.loads(request(
        base_url, "/api/documents", method="POST", body=body, headers=headers, status=201
    ))
    retry = json.loads(request(
        base_url, "/api/documents", method="POST", body=body, headers=headers, status=201
    ))
    require(first == retry and len(first) == 1, "Upload replay is not idempotent.")
    document = first[0]
    require(len(document["prepared_pages"]) == 1, "Page preparation was not applied.")
    title = "CI smoke test - persisted"
    request(
        base_url, f'/api/documents/{document["id"]}', method="PATCH",
        body=json.dumps({"title": title}).encode(),
        headers={"Content-Type": "application/json"},
    )
    previous_prepared_id = document["prepared_pages"][0]["id"]
    reprocessed = json.loads(request(
        base_url, f'/api/documents/{document["id"]}/reprocess', method="POST",
        body=json.dumps({"expected_pages": [previous_prepared_id]}).encode(),
        headers={"Content-Type": "application/json"},
    ))
    require(reprocessed["id"] == document["id"] and reprocessed["files"] == document["files"],
            "Reprocessing changed the document/original identities.")
    require(reprocessed["title"] == title, "Reprocessing overwrote manually saved metadata.")
    require(len(reprocessed["prepared_pages"]) == 1, "Reprocessing did not create prepared output.")
    require(reprocessed["musicxml_scores"] == [], "Unconverted scores must not expose MusicXML outputs.")
    require(isinstance(reprocessed["omr_available"], bool), "OMR availability is missing from score metadata.")
    if not reprocessed["omr_available"]:
        request(base_url, f'/api/documents/{document["id"]}/musicxml', method="POST", status=503)
    request(base_url, f"/api/prepared-pages/{previous_prepared_id}", status=404)
    document = reprocessed
    prepared_id = document["prepared_pages"][0]["id"]
    state = {
        "document_id": document["id"],
        "file_id": document["files"][0]["id"],
        "prepared_id": prepared_id,
        "title": title,
        "original": base64.b64encode(original).decode(),
        "prepared": base64.b64encode(request(base_url, f"/api/prepared-pages/{prepared_id}")).decode(),
    }
    removable = fixture_png()
    remove_body, remove_headers = multipart(removable, str(uuid.uuid4()))
    removable_doc = json.loads(request(
        base_url, "/api/documents", method="POST", body=remove_body, headers=remove_headers, status=201
    ))[0]
    removed = json.loads(request(base_url, f'/api/documents/{removable_doc["id"]}', method="DELETE"))
    require(removed == {"deleted": removable_doc["id"]}, "Server deletion was not acknowledged.")
    request(base_url, f'/api/files/{removable_doc["files"][0]["id"]}', status=404)
    request(base_url, f'/api/prepared-pages/{removable_doc["prepared_pages"][0]["id"]}', status=404)
    replay = json.loads(request(
        base_url, "/api/documents", method="POST", body=remove_body, headers=remove_headers, status=201
    ))
    require(replay[0]["id"] == removable_doc["id"], "Deleted upload receipt was not preserved.")
    verify(base_url, state)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Disposable CI archive root URL")
    parser.add_argument("--state-file", required=True, type=Path)
    parser.add_argument("--verify", action="store_true", help="Verify existing state after restart")
    args = parser.parse_args()
    uri = urllib.parse.urlsplit(args.base_url)
    require(
        uri.scheme in ("http", "https") and uri.hostname
        and uri.path in ("", "/") and not uri.query and not uri.fragment
        and uri.username is None and uri.password is None,
        "Use an HTTP(S) archive root URL without credentials.",
    )
    base_url = args.base_url.rstrip("/")
    wait_for_health(base_url)
    if args.verify:
        verify(base_url, json.loads(args.state_file.read_text(encoding="utf-8")))
    else:
        seed(base_url, args.state_file)
    print("PASS container HTTP smoke test" + (" after restart" if args.verify else ""))


if __name__ == "__main__":
    main()
