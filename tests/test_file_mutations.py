from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from core.file_mutations import (
    MutationError,
    MutationTooLargeError,
    UnsafeMutationError,
    WriteConflictError,
    create_text_file,
    inspect_file_revision,
    replace_text_file,
)
from core.permissions import PermissionManager


def sha256_text(
    value: str,
) -> str:
    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()


def mutation_temp_files(
    directory: Path,
) -> list[Path]:
    return list(
        directory.glob(
            "*.mcp-tmp"
        )
    )


def test_inspect_missing_target(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    revision = inspect_file_revision(
        permissions,
        str(root / "new.txt"),
    )

    assert revision.exists is False
    assert revision.sha256 is None


def test_inspect_existing_target(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "alpha",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    revision = inspect_file_revision(
        permissions,
        str(target),
    )

    assert revision.exists is True
    assert revision.size == 5
    assert revision.sha256 == sha256_text(
        "alpha"
    )


def test_create_text_file_success(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "new.txt"

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    result = create_text_file(
        permissions,
        str(target),
        "hello",
    )

    assert result.ok is True
    assert result.operation == "create"
    assert result.sha256_before is None
    assert result.sha256_after == sha256_text(
        "hello"
    )
    assert target.read_text(
        encoding="utf-8"
    ) == "hello"
    assert mutation_temp_files(root) == []


def test_create_never_overwrites_existing_file(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "original",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        WriteConflictError
    ):
        create_text_file(
            permissions,
            str(target),
            "replacement",
        )

    assert target.read_text(
        encoding="utf-8"
    ) == "original"
    assert mutation_temp_files(root) == []


def test_create_outside_write_root_is_denied(
    tmp_path
):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    permissions = PermissionManager(
        write_roots=[str(allowed)]
    )

    with pytest.raises(
        PermissionError
    ):
        create_text_file(
            permissions,
            str(outside / "file.txt"),
            "data",
        )


def test_create_denied_path_is_blocked(
    tmp_path
):
    root = tmp_path / "root"
    denied = root / "private"

    denied.mkdir(parents=True)

    permissions = PermissionManager(
        write_roots=[str(root)],
        denied_paths=[str(denied)],
    )

    with pytest.raises(
        PermissionError
    ):
        create_text_file(
            permissions,
            str(denied / "file.txt"),
            "data",
        )


def test_create_requires_existing_parent(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        UnsafeMutationError
    ):
        create_text_file(
            permissions,
            str(root / "missing" / "file.txt"),
            "data",
        )


def test_create_enforces_byte_limit(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        MutationTooLargeError
    ):
        create_text_file(
            permissions,
            str(root / "file.txt"),
            "12345",
            max_bytes=4,
        )


def test_replace_text_file_success(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    expected = sha256_text(
        "before"
    )

    result = replace_text_file(
        permissions,
        str(target),
        "after",
        expected_sha256=expected,
    )

    assert result.ok is True
    assert result.operation == "replace"
    assert result.sha256_before == expected
    assert result.sha256_after == sha256_text(
        "after"
    )
    assert target.read_text(
        encoding="utf-8"
    ) == "after"
    assert mutation_temp_files(root) == []


def test_replace_requires_expected_revision(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "current",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        WriteConflictError
    ):
        replace_text_file(
            permissions,
            str(target),
            "new",
            expected_sha256=sha256_text(
                "stale"
            ),
        )

    assert target.read_text(
        encoding="utf-8"
    ) == "current"
    assert mutation_temp_files(root) == []


def test_replace_missing_target_is_conflict(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        WriteConflictError
    ):
        replace_text_file(
            permissions,
            str(root / "missing.txt"),
            "new",
            expected_sha256=sha256_text(
                "old"
            ),
        )


def test_replace_directory_is_rejected(
    tmp_path
):
    root = tmp_path / "root"
    target = root / "directory"

    target.mkdir(parents=True)

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        UnsafeMutationError
    ):
        inspect_file_revision(
            permissions,
            str(target),
        )


def test_replace_failure_keeps_original(
    tmp_path,
    monkeypatch,
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "original",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    expected = sha256_text(
        "original"
    )

    def fail_replace(
        source,
        destination,
    ):
        raise OSError(
            "simulated replace failure"
        )

    monkeypatch.setattr(
        os,
        "replace",
        fail_replace,
    )

    with pytest.raises(
        MutationError
    ):
        replace_text_file(
            permissions,
            str(target),
            "new-data",
            expected_sha256=expected,
        )

    assert target.read_text(
        encoding="utf-8"
    ) == "original"
    assert mutation_temp_files(root) == []


def test_replace_outside_write_root_is_denied(
    tmp_path
):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    target = outside / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(allowed)]
    )

    with pytest.raises(
        PermissionError
    ):
        replace_text_file(
            permissions,
            str(target),
            "after",
            expected_sha256=sha256_text(
                "before"
            ),
        )


def test_expected_sha256_must_be_valid(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[str(root)]
    )

    with pytest.raises(
        ValueError
    ):
        replace_text_file(
            permissions,
            str(target),
            "after",
            expected_sha256="not-a-sha256",
        )


def test_write_through_symlink_is_rejected(
    tmp_path
):
    root = tmp_path / "root"
    target_dir = root / "target"
    link = root / "link"

    target_dir.mkdir(parents=True)

    try:
        link.symlink_to(
            target_dir,
            target_is_directory=True,
        )
    except (
        OSError,
        NotImplementedError,
    ):
        pytest.skip(
            "Symlink creation unavailable."
        )

    permissions = PermissionManager(
        write_roots=[str(root)],
        reject_symlink_writes=True,
    )

    with pytest.raises(
        PermissionError
    ):
        create_text_file(
            permissions,
            str(link / "file.txt"),
            "data",
        )
