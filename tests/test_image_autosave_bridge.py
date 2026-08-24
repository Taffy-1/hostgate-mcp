from __future__ import annotations

import http.client
import io
import json
from pathlib import Path
import threading

from PIL import Image

from image_autosave.config import BridgeSettings, SettingsStore, TokenStore
from image_autosave.server import build_server
from image_autosave.store import AutosaveStore

TOKEN = "test-token-abcdefghijklmnopqrstuvwxyz-123456"


def _png_bytes(width: int = 8, height: int = 6) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (20, 40, 60)).save(buffer, format="PNG")
    return buffer.getvalue()


def _request(server, method: str, path: str, body: bytes = b"", headers=None):
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        data = response.read()
        payload = json.loads(data.decode("utf-8")) if data else {}
        return response.status, dict(response.getheaders()), payload
    finally:
        connection.close()


def _start_server(tmp_path: Path, **setting_overrides):
    output_dir = tmp_path / "result"
    settings = BridgeSettings(
        output_dir=str(output_dir),
        **setting_overrides,
    ).validate()
    store = AutosaveStore(tmp_path / "events.sqlite3")
    server = build_server(settings=settings, token=TOKEN, store=store, bind_port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, store, output_dir


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=3)


def _auth_headers(data: bytes, *, origin: str = "chrome-extension://abc123"):
    return {
        "Origin": origin,
        "Content-Type": "image/png",
        "Content-Length": str(len(data)),
        "X-WallerPapper-Token": TOKEN,
        "X-WallerPapper-File-Id": "file_abc123",
    }


def test_health_is_public_but_status_requires_authentication(tmp_path: Path):
    server, thread, _, _ = _start_server(tmp_path)
    try:
        status, _, payload = _request(server, "GET", "/health")
        assert status == 200
        assert payload["ok"] is True
        assert payload["authentication"] == "required"
        assert "output_dir" not in payload

        status2, _, payload2 = _request(server, "GET", "/status")
        assert status2 == 401
        assert payload2["error"] == "authentication_required"
    finally:
        _stop_server(server, thread)


def test_authenticated_post_saves_validated_image_and_deduplicates(tmp_path: Path):
    data = _png_bytes()
    server, thread, store, output_dir = _start_server(tmp_path)
    try:
        status, headers, payload = _request(
            server, "POST", "/image", data, _auth_headers(data)
        )
        assert status == 200
        assert payload["ok"] is True
        assert payload["already_saved"] is False
        assert payload["width"] == 8
        assert payload["height"] == 6
        assert headers["Access-Control-Allow-Origin"] == "chrome-extension://abc123"
        target = Path(payload["saved_path"])
        assert target.parent == output_dir.resolve()
        assert target.read_bytes() == data

        status2, _, payload2 = _request(
            server, "POST", "/image", data, _auth_headers(data)
        )
        assert status2 == 200
        assert payload2["already_saved"] is True
        assert len(list(output_dir.iterdir())) == 1
        counts = store.counts()
        assert counts["saved"] == 1
        assert counts["duplicate"] == 1
    finally:
        _stop_server(server, thread)


def test_rejects_wrong_token_and_untrusted_web_origin(tmp_path: Path):
    data = _png_bytes()
    server, thread, store, output_dir = _start_server(tmp_path)
    try:
        wrong = _auth_headers(data)
        wrong["X-WallerPapper-Token"] = "wrong"
        status, _, payload = _request(server, "POST", "/image", data, wrong)
        assert status == 401
        assert payload["error"] == "authentication_required"

        untrusted = _auth_headers(data, origin="https://example.com")
        status2, _, payload2 = _request(server, "POST", "/image", data, untrusted)
        assert status2 == 403
        assert payload2["error"] == "origin_not_allowed"
        assert not output_dir.exists()
        assert store.counts()["rejected"] == 2
    finally:
        _stop_server(server, thread)


def test_rejects_fake_image_and_pixel_limit(tmp_path: Path):
    server, thread, store, _ = _start_server(tmp_path, max_pixels=1_000_000)
    try:
        fake = b"not-an-image"
        status, _, payload = _request(
            server,
            "POST",
            "/image",
            fake,
            _auth_headers(fake),
        )
        assert status == 415
        assert payload["error"] == "invalid_image"

        # Use a separate server whose configured pixel ceiling is below the test image.
    finally:
        _stop_server(server, thread)

    data = _png_bytes(1200, 1000)
    settings = BridgeSettings(output_dir=str(tmp_path / "pixel-result"), max_pixels=1_000_000)
    store2 = AutosaveStore(tmp_path / "events2.sqlite3")
    server2 = build_server(settings=settings, token=TOKEN, store=store2, bind_port=0)
    thread2 = threading.Thread(target=server2.serve_forever, daemon=True)
    thread2.start()
    try:
        status2, _, payload2 = _request(
            server2, "POST", "/image", data, _auth_headers(data)
        )
        assert status2 == 415
        assert payload2["error"] == "invalid_image"
        assert "pixel limit" in payload2["detail"]
    finally:
        _stop_server(server2, thread2)


def test_heartbeat_updates_extension_state_and_status(tmp_path: Path):
    server, thread, store, _ = _start_server(tmp_path)
    headers = {
        "Origin": "chrome-extension://abc123",
        "Content-Type": "application/json",
        "Content-Length": "2",
        "X-WallerPapper-Token": TOKEN,
        "X-WallerPapper-Extension-Version": "0.2.0",
        "X-WallerPapper-Page-Url": "https://chatgpt.com/c/test",
    }
    try:
        status, _, payload = _request(server, "POST", "/heartbeat", b"{}", headers)
        assert status == 200
        assert payload["ok"] is True
        state = store.extension_state()
        assert state["extension_version"] == "0.2.0"
        assert state["page_url"] == "https://chatgpt.com/c/test"

        status2, _, payload2 = _request(
            server,
            "GET",
            "/status",
            headers={
                "Origin": "chrome-extension://abc123",
                "X-WallerPapper-Token": TOKEN,
            },
        )
        assert status2 == 200
        assert payload2["extension"]["extension_version"] == "0.2.0"
    finally:
        _stop_server(server, thread)


def test_rate_limit_rejects_excess_requests(tmp_path: Path):
    data = _png_bytes()
    server, thread, store, _ = _start_server(tmp_path, rate_limit_per_minute=1)
    try:
        first, _, _ = _request(server, "POST", "/image", data, _auth_headers(data))
        second, _, payload = _request(server, "POST", "/image", data, _auth_headers(data))
        assert first == 200
        assert second == 429
        assert payload["error"] == "rate_limited"
        assert store.counts()["rejected"] >= 1
    finally:
        _stop_server(server, thread)


def test_settings_and_token_store_are_persistent(tmp_path: Path):
    settings_path = tmp_path / "settings.json"
    store = SettingsStore(settings_path)
    settings = BridgeSettings(output_dir=str(tmp_path / "result"), rate_limit_per_minute=12)
    store.save(settings)
    assert store.load().rate_limit_per_minute == 12

    tokens = TokenStore(tmp_path / "bridge.token")
    first = tokens.get_or_create()
    assert len(first) >= 43
    assert tokens.get_or_create() == first
    second = tokens.rotate()
    assert second != first
    assert tokens.get_or_create() == second
