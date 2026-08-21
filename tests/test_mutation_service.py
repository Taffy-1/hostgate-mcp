from __future__ import annotations

import hashlib
import json

import pytest

from core.audit import (
    AuditError,
    MutationAuditLogger,
)
from core.file_mutations import (
    WriteConflictError,
)
from core.mutation_service import (
    MutationAuditCompletionError,
    MutationService,
)
from core.permissions import PermissionManager


def sha256_text(
    value: str,
) -> str:
    return hashlib.sha256(
        value.encode("utf-8")
    ).hexdigest()


def read_records(
    path,
):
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
        write_roots=[
            str(write_root)
        ]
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
        service,
        write_root,
        audit_log,
    )


def test_create_has_attempt_and_success_audit(
    tmp_path
):
    service, root, log = build_service(
        tmp_path
    )

    target = root / "new.txt"

    result = service.create_text_file(
        str(target),
        "hello",
    )

    assert result.ok is True
    assert target.read_text(
        encoding="utf-8"
    ) == "hello"

    records = read_records(
        log
    )

    assert [
        item["phase"]
        for item in records
    ] == [
        "attempt",
        "success",
    ]

    assert (
        records[0]["event_id"]
        == records[1]["event_id"]
    )

    assert (
        records[1]["sha256_after"]
        == sha256_text("hello")
    )


def test_replace_has_attempt_and_success_audit(
    tmp_path
):
    service, root, log = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
    )

    expected = sha256_text(
        "before"
    )

    service.replace_text_file(
        str(target),
        "after",
        expected_sha256=expected,
    )

    records = read_records(
        log
    )

    assert [
        item["phase"]
        for item in records
    ] == [
        "attempt",
        "success",
    ]

    assert records[0]["sha256_before"] == expected
    assert records[1]["sha256_before"] == expected
    assert records[1]["sha256_after"] == sha256_text(
        "after"
    )


def test_conflict_has_attempt_and_failure_audit(
    tmp_path
):
    service, root, log = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "current",
        encoding="utf-8",
    )

    with pytest.raises(
        WriteConflictError
    ):
        service.replace_text_file(
            str(target),
            "new",
            expected_sha256=sha256_text(
                "stale"
            ),
        )

    records = read_records(
        log
    )

    assert [
        item["phase"]
        for item in records
    ] == [
        "attempt",
        "failure",
    ]

    assert (
        records[1]["error_type"]
        == "WriteConflictError"
    )

    assert target.read_text(
        encoding="utf-8"
    ) == "current"


def test_no_mutation_when_attempt_audit_cannot_start(
    tmp_path
):
    write_root = tmp_path / "write"
    write_root.mkdir()

    blocked_parent = (
        tmp_path
        / "not-a-directory"
    )
    blocked_parent.write_text(
        "file",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        write_roots=[
            str(write_root)
        ]
    )

    audit = MutationAuditLogger(
        blocked_parent / "audit.jsonl",
        trusted_root=tmp_path,
    )

    service = MutationService(
        permissions=permissions,
        audit=audit,
    )

    target = write_root / "new.txt"

    with pytest.raises(
        AuditError
    ):
        service.create_text_file(
            str(target),
            "content",
        )

    assert target.exists() is False


def test_success_audit_failure_reports_committed_state(
    tmp_path,
    monkeypatch,
):
    service, root, _ = build_service(
        tmp_path
    )

    target = root / "new.txt"

    def fail_success(
        **kwargs
    ):
        raise AuditError(
            "simulated audit failure"
        )

    monkeypatch.setattr(
        service.audit,
        "record_success",
        fail_success,
    )

    with pytest.raises(
        MutationAuditCompletionError
    ) as exc_info:
        service.create_text_file(
            str(target),
            "committed",
        )

    assert exc_info.value.mutation_committed is True
    assert exc_info.value.result.sha256_after == sha256_text(
        "committed"
    )
    assert target.read_text(
        encoding="utf-8"
    ) == "committed"


def test_audit_path_is_not_under_write_root(
    tmp_path
):
    service, write_root, audit_log = build_service(
        tmp_path
    )

    assert (
        write_root.resolve()
        not in audit_log.resolve().parents
    )
