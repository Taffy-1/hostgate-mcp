from __future__ import annotations

from pathlib import Path

import pytest

from core.file_operations import FileOperationService
from core.operation_result import OperationResult


class DummyPermissions:
    def check_read(self, path):
        return True

    def check_write(self, path):
        return True


@pytest.fixture
def service(tmp_path):
    return FileOperationService(
        permissions=DummyPermissions(),
        trash_root=tmp_path / "trash",
    )


def test_create_directory(service, tmp_path):
    result = service.create_directory(str(tmp_path / "new_dir"))
    assert result["ok"] is True
    assert result["operation"] == "create_directory"


def test_append_text_file(service, tmp_path):
    target = tmp_path / "append.txt"
    target.write_text("hello\n", encoding="utf-8", newline="")

    result = service.append_text_file(str(target), "world\n")

    assert result["ok"] is True
    assert result["operation"] == "append_text_file"
    assert result["bytes_written"] == len("world\n".encode("utf-8"))
    assert result["sha256_before"] != result["sha256_after"]
    assert target.read_bytes() == b"hello\nworld\n"


def test_copy_and_move(service, tmp_path):
    source = tmp_path / "source.txt"
    copy = tmp_path / "copy.txt"
    moved = tmp_path / "moved.txt"
    source.write_text("data", encoding="utf-8", newline="")

    copy_result = service.copy_file(str(source), str(copy))
    assert copy_result["ok"]
    assert copy_result["bytes_written"] == 4
    assert copy_result["sha256_before"] == copy_result["sha256_after"]

    move_result = service.move_file(str(copy), str(moved))
    assert move_result["ok"]
    assert move_result["bytes_written"] == 4
    assert move_result["sha256_before"] == move_result["sha256_after"]
    assert moved.exists()


def test_trash_and_restore(service, tmp_path):
    source = tmp_path / "trash.txt"
    restored = tmp_path / "restored.txt"
    source.write_text("trash", encoding="utf-8", newline="")

    trash_result = service.trash_file(str(source))
    assert trash_result["ok"]
    assert trash_result["bytes_written"] == 5
    assert trash_result["sha256_before"] == trash_result["sha256_after"]

    restore_result = service.restore_file_revision(
        trash_result["target"],
        str(restored),
    )

    assert restore_result["ok"]
    assert restore_result["bytes_written"] == 5
    assert restore_result["sha256_before"] == restore_result["sha256_after"]
    assert restored.exists()


def test_delete_with_hash(service, tmp_path):
    target = tmp_path / "delete.txt"
    target.write_text("delete", encoding="utf-8")

    sha256 = service._hash(target)
    result = service.delete_file(str(target), sha256)

    assert result["ok"]
    assert not target.exists()


def test_operation_result_shape():
    result = OperationResult(
        ok=True,
        operation="test",
        path="test.txt",
    ).to_dict()

    assert result["ok"]
    assert result["operation"] == "test"
    assert result["path"] == "test.txt"


def test_audit_query(service):
    history = service.mutation_history(limit=10)
    assert isinstance(history, list)
