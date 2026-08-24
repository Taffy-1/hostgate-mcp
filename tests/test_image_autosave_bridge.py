from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

from image_autosave_bridge import build_server

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"test-payload"


def _request(server, method: str, path: str, body: bytes = b"", headers=None):
    host, port = server.server_address[:2]
    conn = http.client.HTTPConnection(host, port, timeout=3)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        data = response.read()
        payload = json.loads(data.decode("utf-8")) if data else {}
        return response.status, dict(response.getheaders()), payload
    finally:
        conn.close()


def _start_server(tmp_path: Path):
    server = build_server(port=0, output_dir=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def test_health_endpoint(tmp_path: Path):
    server, thread = _start_server(tmp_path)
    try:
        status, _, payload = _request(server, "GET", "/health")
        assert status == 200
        assert payload["ok"] is True
        assert payload["service"] == "wallerpapper-chatgpt-image-autosave"
        assert Path(payload["output_dir"]) == tmp_path.resolve()
    finally:
        _stop_server(server, thread)


def test_post_image_saves_exact_bytes_and_deduplicates(tmp_path: Path):
    server, thread = _start_server(tmp_path)
    headers = {
        "Origin": "https://chatgpt.com",
        "Content-Type": "image/png",
        "Content-Length": str(len(PNG_BYTES)),
        "X-WallerPapper-File-Id": "file_abc123",
    }
    try:
        status, response_headers, payload = _request(
            server, "POST", "/image", PNG_BYTES, headers
        )
        assert status == 200
        assert payload["ok"] is True
        assert payload["already_saved"] is False
        assert payload["bytes_written"] == len(PNG_BYTES)
        assert response_headers["Access-Control-Allow-Origin"] == "https://chatgpt.com"

        target = Path(payload["saved_path"])
        assert target.parent == tmp_path.resolve()
        assert target.name.startswith("chatgpt_file_abc123_")
        assert target.suffix == ".png"
        assert target.read_bytes() == PNG_BYTES

        status2, _, payload2 = _request(server, "POST", "/image", PNG_BYTES, headers)
        assert status2 == 200
        assert payload2["already_saved"] is True
        assert payload2["bytes_written"] == 0
        assert payload2["saved_path"] == payload["saved_path"]
        assert len(list(tmp_path.iterdir())) == 1
    finally:
        _stop_server(server, thread)


def test_rejects_untrusted_browser_origin(tmp_path: Path):
    server, thread = _start_server(tmp_path)
    headers = {
        "Origin": "https://example.com",
        "Content-Type": "image/png",
        "Content-Length": str(len(PNG_BYTES)),
    }
    try:
        status, _, payload = _request(server, "POST", "/image", PNG_BYTES, headers)
        assert status == 403
        assert payload == {"ok": False, "error": "origin_not_allowed"}
        assert list(tmp_path.iterdir()) == []
    finally:
        _stop_server(server, thread)


def test_rejects_non_image_bytes(tmp_path: Path):
    server, thread = _start_server(tmp_path)
    body = b"not-an-image"
    headers = {
        "Origin": "https://chatgpt.com",
        "Content-Type": "application/octet-stream",
        "Content-Length": str(len(body)),
    }
    try:
        status, _, payload = _request(server, "POST", "/image", body, headers)
        assert status == 415
        assert payload == {"ok": False, "error": "unsupported_image"}
        assert list(tmp_path.iterdir()) == []
    finally:
        _stop_server(server, thread)


def test_options_allows_chatgpt_origin(tmp_path: Path):
    server, thread = _start_server(tmp_path)
    headers = {"Origin": "https://chatgpt.com"}
    try:
        status, response_headers, payload = _request(server, "OPTIONS", "/image", headers=headers)
        assert status == 204
        assert payload == {}
        assert response_headers["Access-Control-Allow-Origin"] == "https://chatgpt.com"
        assert response_headers["Access-Control-Allow-Methods"] == "POST, OPTIONS"
    finally:
        _stop_server(server, thread)
