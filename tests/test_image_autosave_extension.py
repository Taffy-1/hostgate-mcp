from __future__ import annotations

import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "browser_extension" / "wallerpapper_autosave"


def test_manifest_uses_service_worker_and_storage_permission():
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["version"] == "0.4.0"
    assert manifest["background"]["service_worker"] == "background.js"
    assert "storage" in manifest["permissions"]
    assert manifest["action"]["default_popup"] == "popup.html"


def test_content_script_does_not_hold_bridge_secret_or_call_localhost():
    source = (EXTENSION / "content.js").read_text(encoding="utf-8")
    assert "X-WallerPapper-Token" not in source
    assert "127.0.0.1" not in source
    assert 'type: "capture-image"' in source
    assert "MutationObserver" in source


def test_background_uses_only_wallerpaper_desktop_bridge():
    source = (EXTENSION / "background.js").read_text(encoding="utf-8")
    manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
    assert 'const BRIDGE_BASE = "http://127.0.0.1:43127/v1"' in source
    assert "17891" not in source
    assert "X-WallerPapper-Token" not in source
    assert "http://127.0.0.1:17891/*" not in manifest["host_permissions"]
    assert "X-WallerPaper-Protocol" in source
    assert '"/heartbeat"' in source
    assert '"/image"' in source


def test_popup_requires_no_pairing_token():
    html = (EXTENSION / "popup.html").read_text(encoding="utf-8")
    assert 'id="token"' not in html
    assert 'id="save"' not in html
    assert 'id="test"' in html
    assert 'id="connection"' in html
    assert "MCP" not in html


def test_generation_monitor_message_contract_is_aligned():
    background = (EXTENSION / "background.js").read_text(encoding="utf-8")
    content = (EXTENSION / "content.js").read_text(encoding="utf-8")
    assert 'type: "monitor-generation-attempt"' in background
    assert 'message?.type === "monitor-generation-attempt"' in content
    assert 'type: "generation-attempt-failed"' in content
    assert 'message?.type === "generation-attempt-failed"' in background
