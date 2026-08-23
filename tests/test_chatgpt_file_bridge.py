from __future__ import annotations

from core.file_operations import FileOperationService
from core.permissions import PermissionManager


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
