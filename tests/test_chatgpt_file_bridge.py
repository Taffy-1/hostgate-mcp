from __future__ import annotations

import asyncio

import pytest

from core.file_operations import FileOperationService
from core.permissions import PermissionManager
from server import create_mcp
from tools import file_ops as file_ops_module


def _service(tmp_path, write_root=None):
    root = write_root or tmp_path
    return FileOperationService(
        permissions=PermissionManager(
            read_roots=[str(tmp_path)],
            write_roots=[str(root)],
        ),
        trash_root=str(tmp_path / "trash"),
    )


def test_save_external_file_writes_exact_bytes_and_hash(tmp_path):
    service = _service(tmp_path)
    target = tmp_path / "image.png"
    payload = b"\x89PNG\r\n\x1a\nbridge-test"
    result = service.save_external_file(str(target), payload)
    assert result["ok"] is True
    assert target.read_bytes() == payload
    assert result["bytes_written"] == len(payload)
    assert len(result["sha256_after"]) == 64


def test_save_external_file_rejects_existing_target(tmp_path):
    service = _service(tmp_path)
    target = tmp_path / "existing.bin"
    target.write_bytes(b"original")
    result = service.save_external_file(str(target), b"replacement")
    assert result["ok"] is False
    assert target.read_bytes() == b"original"


def test_save_external_file_respects_write_policy(tmp_path):
    allowed = tmp_path / "allowed"
    blocked = tmp_path / "blocked"
    allowed.mkdir()
    blocked.mkdir()
    service = _service(tmp_path, allowed)
    result = service.save_external_file(str(blocked / "file.bin"), b"data")
    assert result["ok"] is False
    assert not (blocked / "file.bin").exists()


def test_download_bridge_rejects_non_https_without_network():
    with pytest.raises(ValueError, match="https"):
        file_ops_module._download_https_payload("http://example.invalid/image.png")


def test_download_bridge_rejects_oversized_limit_without_network():
    with pytest.raises(ValueError, match="max_bytes"):
        file_ops_module._download_https_payload(
            "https://example.invalid/image.png",
            101 * 1024 * 1024,
        )


def test_widget_download_url_uses_existing_file_service(tmp_path, monkeypatch):
    service = _service(tmp_path)
    target = tmp_path / "widget.png"
    payload = b"\x89PNG\r\n\x1a\nwidget-bridge"
    monkeypatch.setattr(
        file_ops_module,
        "_download_https_payload",
        lambda download_url, max_bytes: (payload, "image/png"),
    )

    result = file_ops_module._save_download_url(
        service,
        "https://example.invalid/generated.png",
        str(target),
        artifact_id="file_test123",
    )

    assert result["ok"] is True
    assert target.read_bytes() == payload
    assert result["source_file_id"] == "file_test123"
    assert result["source_mime_type"] == "image/png"
    assert result["source_via"] == "widget_download_url"
    assert len(result["sha256_after"]) == 64


def test_file_param_schema_is_reference_object():
    server = create_mcp()
    tools = asyncio.run(server.list_tools())
    save_tool = next(t for t in tools if t.name == "save_chatgpt_file_ref")
    assert save_tool.meta["openai/fileParams"] == ["source_file"]
    source_schema = save_tool.input_schema["properties"]["source_file"]
    ref = source_schema["$ref"]
    model_name = ref.rsplit("/", 1)[-1]
    model_schema = save_tool.input_schema["$defs"][model_name]
    assert model_schema["type"] == "object"
    assert set(model_schema["required"]) == {"download_url", "file_id"}
    assert {"download_url", "file_id", "mime_type", "file_name"} <= set(model_schema["properties"])
