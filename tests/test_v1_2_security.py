from __future__ import annotations

import pytest

from core.file_operations import FileOperationService


class DenyPermissions:
    def check_read(self, path):
        raise PermissionError("read denied")

    def check_write(self, path):
        raise PermissionError("write denied")


class AllowPermissions:
    def check_read(self, path):
        return True

    def check_write(self, path):
        return True


@pytest.fixture
def allow_service(tmp_path):
    return FileOperationService(
        permissions=AllowPermissions(),
        trash_root=tmp_path / "trash",
    )


@pytest.fixture
def deny_service(tmp_path):
    return FileOperationService(
        permissions=DenyPermissions(),
        trash_root=tmp_path / "trash",
    )


def test_permission_denied_mutation(deny_service, tmp_path):
    result = deny_service.create_directory(
        str(tmp_path / "blocked")
    )

    assert result["ok"] is False
    assert result["error_code"]


def test_sha256_conflict_protection(allow_service, tmp_path):
    target = tmp_path / "hash.txt"
    target.write_text("original", encoding="utf-8")

    result = allow_service.delete_file(
        str(target),
        "invalid_sha256",
    )

    assert result["ok"] is False
    assert target.exists()


def test_overwrite_protection(allow_service, tmp_path):
    source = tmp_path / "source.txt"
    target = tmp_path / "target.txt"

    source.write_text("source", encoding="utf-8")
    target.write_text("target", encoding="utf-8")

    result = allow_service.copy_file(
        str(source),
        str(target),
    )

    assert result["ok"] is False
    assert target.read_text(encoding="utf-8") == "target"


def test_audit_failure_record(deny_service, tmp_path):
    result = deny_service.append_text_file(
        str(tmp_path / "audit_fail.txt"),
        "data",
    )

    assert result["ok"] is False

    history = deny_service.mutation_history(limit=20)
    assert isinstance(history, list)

    assert any(
        item.get("phase") == "failure"
        for item in history
    )


def test_operation_failure_schema(deny_service, tmp_path):
    result = deny_service.delete_file(
        str(tmp_path / "missing.txt"),
        "sha",
    )

    assert result["ok"] is False
    assert "operation" in result
    assert "path" in result
    assert "error_code" in result
