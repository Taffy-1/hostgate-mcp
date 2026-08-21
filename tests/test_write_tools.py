from __future__ import annotations

import hashlib
import json
from pathlib import Path

from core.audit import (
    AuditError,
    MutationAuditLogger,
)
from core.mutation_service import (
    MutationService,
)
from core.permissions import (
    PermissionManager,
)
from tools.write import (
    create_text_file,
    inspect_file_revision,
    preview_replace_text,
    replace_text,
)


def sha256_text(
    value: str,
) -> str:
    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()


def read_audit(
    path: Path,
) -> list[dict]:
    if not path.exists():
        return []

    return [
        json.loads(line)
        for line in path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def build_service(
    tmp_path
):
    write_root = tmp_path / "write"
    audit_root = tmp_path / "security"

    write_root.mkdir()
    audit_root.mkdir()

    audit_log = (
        audit_root
        / "audit"
        / "mutations.jsonl"
    )

    permissions = PermissionManager(
        read_roots=[
            str(write_root)
        ],
        write_roots=[
            str(write_root)
        ],
    )

    audit = MutationAuditLogger(
        audit_log,
        trusted_root=audit_root,
    )

    service = MutationService(
        permissions=permissions,
        audit=audit,
    )

    return (
        permissions,
        service,
        write_root,
        audit_log,
    )


def test_inspect_file_revision_returns_sha256(
    tmp_path
):
    permissions, _, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "alpha",
        encoding="utf-8",
        newline="",
    )

    result = inspect_file_revision(
        permissions,
        str(target),
    )

    assert result["ok"] is True
    assert result["exists"] is True
    assert result["sha256"] == sha256_text(
        "alpha"
    )


def test_revision_requires_read_and_write_permission(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "alpha",
        encoding="utf-8",
        newline="",
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[],
    )

    result = inspect_file_revision(
        permissions,
        str(target),
    )

    assert result["ok"] is False
    assert result["error_code"] == "WRITE_DENIED"


def test_preview_replace_text_does_not_mutate_or_audit(
    tmp_path
):
    permissions, service, root, audit_log = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
        newline="",
    )

    revision = inspect_file_revision(
        permissions,
        str(target),
    )

    result = preview_replace_text(
        service,
        str(target),
        "before",
        "after",
        revision["sha256"],
    )

    assert result["ok"] is True
    assert result["dry_run"] is True
    assert result["committed"] is False

    assert target.read_text(
        encoding="utf-8"
    ) == "before"

    assert read_audit(
        audit_log
    ) == []


def test_replace_text_commits_and_audits(
    tmp_path
):
    permissions, service, root, audit_log = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
        newline="",
    )

    revision = inspect_file_revision(
        permissions,
        str(target),
    )

    result = replace_text(
        service,
        str(target),
        "before",
        "after",
        revision["sha256"],
    )

    assert result["ok"] is True
    assert result["committed"] is True

    assert target.read_text(
        encoding="utf-8"
    ) == "after"

    records = read_audit(
        audit_log
    )

    assert [
        item["phase"]
        for item in records
    ] == [
        "attempt",
        "success",
    ]


def test_create_text_file_success(
    tmp_path
):
    _, service, root, audit_log = build_service(
        tmp_path
    )

    target = root / "new.txt"

    result = create_text_file(
        service,
        str(target),
        "hello",
    )

    assert result["ok"] is True

    assert target.read_text(
        encoding="utf-8"
    ) == "hello"

    assert [
        item["phase"]
        for item in read_audit(
            audit_log
        )
    ] == [
        "attempt",
        "success",
    ]


def test_create_existing_file_returns_write_conflict(
    tmp_path
):
    _, service, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "original",
        encoding="utf-8",
        newline="",
    )

    result = create_text_file(
        service,
        str(target),
        "replacement",
    )

    assert result["ok"] is False
    assert result["error_code"] == "WRITE_CONFLICT"

    assert target.read_text(
        encoding="utf-8"
    ) == "original"


def test_replace_match_count_error_is_structured(
    tmp_path
):
    permissions, service, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "x x",
        encoding="utf-8",
        newline="",
    )

    revision = inspect_file_revision(
        permissions,
        str(target),
    )

    result = replace_text(
        service,
        str(target),
        "x",
        "y",
        revision["sha256"],
        expected_count=1,
    )

    assert result["ok"] is False
    assert (
        result["error_code"]
        == "MATCH_COUNT_MISMATCH"
    )
    assert result["expected_count"] == 1
    assert result["actual_count"] == 2


def test_stale_revision_returns_write_conflict(
    tmp_path
):
    _, service, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "current",
        encoding="utf-8",
        newline="",
    )

    result = replace_text(
        service,
        str(target),
        "current",
        "new",
        sha256_text(
            "stale"
        ),
    )

    assert result["ok"] is False
    assert result["error_code"] == "WRITE_CONFLICT"

    assert target.read_text(
        encoding="utf-8"
    ) == "current"


def test_write_outside_root_returns_write_denied(
    tmp_path
):
    _, service, _, _ = build_service(
        tmp_path
    )

    outside = tmp_path / "outside"
    outside.mkdir()

    result = create_text_file(
        service,
        str(outside / "file.txt"),
        "data",
    )

    assert result["ok"] is False
    assert result["error_code"] == "WRITE_DENIED"


def test_audit_completion_failure_marks_committed(
    tmp_path,
    monkeypatch,
):
    _, service, root, _ = build_service(
        tmp_path
    )

    target = root / "new.txt"

    def fail_success(
        **kwargs
    ):
        raise AuditError(
            "simulated audit completion failure"
        )

    monkeypatch.setattr(
        service.audit,
        "record_success",
        fail_success,
    )

    result = create_text_file(
        service,
        str(target),
        "committed",
    )

    assert result["ok"] is False
    assert (
        result["error_code"]
        == "AUDIT_COMPLETION_FAILURE"
    )
    assert result["mutation_committed"] is True
    assert result["result"]["ok"] is True

    assert target.read_text(
        encoding="utf-8"
    ) == "committed"
