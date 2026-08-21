from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.audit import (
    AuditRecordTooLargeError,
    MutationAuditLogger,
    UnsafeAuditPathError,
)
from core.constants import (
    AUDIT_DATA_DIR,
    AUTH_DATA_DIR,
    MUTATION_AUDIT_LOG,
)


def read_records(
    path: Path,
) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(
            encoding="utf-8"
        ).splitlines()
        if line.strip()
    ]


def test_default_audit_location_is_inside_protected_auth_data():
    assert AUDIT_DATA_DIR.parent == AUTH_DATA_DIR
    assert MUTATION_AUDIT_LOG.parent == AUDIT_DATA_DIR


def test_audit_writes_jsonl_record(
    tmp_path
):
    root = tmp_path / "security"
    log = root / "audit" / "mutations.jsonl"

    audit = MutationAuditLogger(
        log,
        trusted_root=root,
    )

    event_id = audit.new_event_id()

    audit.record_attempt(
        event_id=event_id,
        operation="create",
        path=r"D:\Model\file.txt",
    )

    records = read_records(
        log
    )

    assert len(records) == 1
    assert records[0]["event_id"] == event_id
    assert records[0]["phase"] == "attempt"
    assert records[0]["operation"] == "create"
    assert records[0]["path"] == r"D:\Model\file.txt"
    assert records[0]["schema_version"] == 1
    assert records[0]["timestamp"].endswith("Z")


def test_audit_never_records_file_content(
    tmp_path
):
    root = tmp_path / "security"
    log = root / "audit.jsonl"

    audit = MutationAuditLogger(
        log,
        trusted_root=root,
    )

    secret_content = "THIS-CONTENT-MUST-NOT-BE-AUDITED"

    audit.record_success(
        event_id=audit.new_event_id(),
        operation="replace",
        path="file.txt",
        bytes_written=len(secret_content),
        sha256_before="a" * 64,
        sha256_after="b" * 64,
    )

    raw = log.read_text(
        encoding="utf-8"
    )

    assert secret_content not in raw


def test_failure_message_is_bounded(
    tmp_path
):
    root = tmp_path / "security"
    log = root / "audit.jsonl"

    audit = MutationAuditLogger(
        log,
        trusted_root=root,
        max_error_chars=20,
    )

    audit.record_failure(
        event_id=audit.new_event_id(),
        operation="replace",
        path="file.txt",
        error=RuntimeError(
            "x" * 200
        ),
    )

    record = read_records(
        log
    )[0]

    assert record["error"].endswith(
        "...[truncated]"
    )
    assert len(record["error"]) < 50


def test_audit_rejects_escape_from_trusted_root(
    tmp_path
):
    trusted = tmp_path / "trusted"
    outside = tmp_path / "outside"

    trusted.mkdir()
    outside.mkdir()

    audit = MutationAuditLogger(
        outside / "audit.jsonl",
        trusted_root=trusted,
    )

    with pytest.raises(
        UnsafeAuditPathError
    ):
        audit.ensure_ready()


def test_audit_rejects_symlink_path(
    tmp_path
):
    root = tmp_path / "root"
    real = root / "real"
    link = root / "link"

    real.mkdir(parents=True)

    try:
        link.symlink_to(
            real,
            target_is_directory=True,
        )
    except (
        OSError,
        NotImplementedError,
    ):
        pytest.skip(
            "Symlink creation unavailable."
        )

    audit = MutationAuditLogger(
        link / "audit.jsonl",
        trusted_root=root,
    )

    with pytest.raises(
        UnsafeAuditPathError
    ):
        audit.ensure_ready()


def test_audit_record_size_limit(
    tmp_path
):
    root = tmp_path / "security"
    log = root / "audit.jsonl"

    audit = MutationAuditLogger(
        log,
        trusted_root=root,
        max_record_bytes=200,
    )

    with pytest.raises(
        AuditRecordTooLargeError
    ):
        audit.record_failure(
            event_id=audit.new_event_id(),
            operation="replace",
            path="p" * 500,
            error=RuntimeError(
                "failure"
            ),
        )
