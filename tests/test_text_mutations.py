from __future__ import annotations

import hashlib
import json

import pytest

from core.audit import (
    MutationAuditLogger,
)
from core.file_mutations import (
    MutationTooLargeError,
    WriteConflictError,
)
from core.mutation_service import (
    MutationService,
)
from core.permissions import PermissionManager
from core.text_mutations import (
    TextMatchCountError,
    TextNoChangeError,
    preview_text_replacement,
)


def sha256_bytes(
    value: bytes,
) -> str:
    return hashlib.sha256(
        value
    ).hexdigest()


def sha256_text(
    value: str,
) -> str:
    return sha256_bytes(
        value.encode("utf-8")
    )


def read_records(
    path,
):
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

    log = (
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
        log,
        trusted_root=audit_root,
    )

    service = MutationService(
        permissions=permissions,
        audit=audit,
    )

    return (
        service,
        write_root,
        log,
    )


def test_preview_single_exact_match(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.py"
    content = (
        "alpha\n"
        "target = 1\n"
        "omega\n"
    )

    target.write_text(
        content,
        encoding="utf-8",
        newline=""
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    plan = preview_text_replacement(
        permissions,
        str(target),
        "target = 1",
        "target = 2",
        expected_sha256=sha256_text(
            content
        ),
    )

    assert plan.match_count == 1
    assert plan.sha256_before == sha256_text(
        content
    )
    assert plan.sha256_after == sha256_text(
        content.replace(
            "target = 1",
            "target = 2",
        )
    )
    assert len(plan.previews) == 1
    assert "target = 1" in plan.previews[0].before
    assert "target = 2" in plan.previews[0].after


def test_exact_match_count_zero_is_rejected(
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
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    with pytest.raises(
        TextMatchCountError
    ) as exc_info:
        preview_text_replacement(
            permissions,
            str(target),
            "missing",
            "new",
            expected_sha256=sha256_text(
                "alpha"
            ),
        )

    assert exc_info.value.actual_count == 0


def test_multiple_matches_require_explicit_count(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    content = "x x x"

    target.write_text(
        content,
        encoding="utf-8",
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    with pytest.raises(
        TextMatchCountError
    ) as exc_info:
        preview_text_replacement(
            permissions,
            str(target),
            "x",
            "y",
            expected_sha256=sha256_text(
                content
            ),
            expected_count=1,
        )

    assert exc_info.value.actual_count == 3

    plan = preview_text_replacement(
        permissions,
        str(target),
        "x",
        "y",
        expected_sha256=sha256_text(
            content
        ),
        expected_count=3,
    )

    assert plan.match_count == 3


def test_stale_sha256_is_rejected(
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
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    with pytest.raises(
        WriteConflictError
    ):
        preview_text_replacement(
            permissions,
            str(target),
            "current",
            "new",
            expected_sha256=sha256_text(
                "stale"
            ),
        )


def test_replace_text_requires_read_and_write_permission(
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
        read_roots=[],
        write_roots=[str(root)],
    )

    with pytest.raises(
        PermissionError
    ):
        preview_text_replacement(
            permissions,
            str(target),
            "before",
            "after",
            expected_sha256=sha256_text(
                "before"
            ),
        )


def test_dry_run_does_not_write_file_or_audit(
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

    result = service.replace_text(
        str(target),
        "before",
        "after",
        expected_sha256=sha256_text(
            "before"
        ),
        dry_run=True,
    )

    assert result.ok is True
    assert result.dry_run is True
    assert result.committed is False
    assert result.bytes_written == 0

    assert target.read_text(
        encoding="utf-8"
    ) == "before"

    assert read_records(
        log
    ) == []


def test_replace_text_commits_and_audits(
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

    result = service.replace_text(
        str(target),
        "before",
        "after",
        expected_sha256=sha256_text(
            "before"
        ),
    )

    assert result.ok is True
    assert result.operation == "replace_text"
    assert result.dry_run is False
    assert result.committed is True
    assert result.match_count == 1
    assert result.sha256_after == sha256_text(
        "after"
    )

    assert target.read_text(
        encoding="utf-8"
    ) == "after"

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

    assert records[0]["operation"] == "replace_text"
    assert records[1]["operation"] == "replace_text"
    assert (
        records[0]["event_id"]
        == records[1]["event_id"]
    )


def test_replace_text_conflict_is_audited(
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
        service.replace_text(
            str(target),
            "current",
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

    assert records[1]["operation"] == "replace_text"
    assert records[1]["error_type"] == "WriteConflictError"

    assert target.read_text(
        encoding="utf-8"
    ) == "current"


def test_replace_text_detects_change_between_plan_and_commit(
    tmp_path,
    monkeypatch,
):
    service, root, log = build_service(
        tmp_path
    )

    target = root / "file.txt"
    target.write_text(
        "before",
        encoding="utf-8",
    )

    from core import mutation_service as module

    real_atomic_replace = (
        module.atomic_replace_text_file
    )

    def mutate_then_replace(
        permissions,
        path,
        content,
        **kwargs,
    ):
        target.write_text(
            "external-change",
            encoding="utf-8",
        )

        return real_atomic_replace(
            permissions,
            path,
            content,
            **kwargs,
        )

    monkeypatch.setattr(
        module,
        "atomic_replace_text_file",
        mutate_then_replace,
    )

    with pytest.raises(
        WriteConflictError
    ):
        service.replace_text(
            str(target),
            "before",
            "after",
            expected_sha256=sha256_text(
                "before"
            ),
        )

    assert target.read_text(
        encoding="utf-8"
    ) == "external-change"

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


def test_crlf_line_endings_are_preserved(
    tmp_path
):
    service, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    original = (
        b"line1\r\n"
        b"target=1\r\n"
        b"line3\r\n"
    )

    target.write_bytes(
        original
    )

    result = service.replace_text(
        str(target),
        "target=1",
        "target=2",
        expected_sha256=sha256_bytes(
            original
        ),
    )

    expected = (
        b"line1\r\n"
        b"target=2\r\n"
        b"line3\r\n"
    )

    assert target.read_bytes() == expected
    assert result.sha256_after == sha256_bytes(
        expected
    )


def test_no_change_is_rejected(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "same",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    with pytest.raises(
        TextNoChangeError
    ):
        preview_text_replacement(
            permissions,
            str(target),
            "same",
            "same",
            expected_sha256=sha256_text(
                "same"
            ),
        )


def test_replacement_output_size_limit(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    target.write_text(
        "x",
        encoding="utf-8",
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    with pytest.raises(
        MutationTooLargeError
    ):
        preview_text_replacement(
            permissions,
            str(target),
            "x",
            "y" * 100,
            expected_sha256=sha256_text(
                "x"
            ),
            max_bytes=50,
        )


def test_preview_is_bounded(
    tmp_path
):
    root = tmp_path / "root"
    root.mkdir()

    target = root / "file.txt"
    content = (
        "A" * 500
        + "TARGET"
        + "B" * 500
    )

    target.write_text(
        content,
        encoding="utf-8",
    )

    permissions = PermissionManager(
        read_roots=[str(root)],
        write_roots=[str(root)],
    )

    plan = preview_text_replacement(
        permissions,
        str(target),
        "TARGET",
        "C" * 500,
        expected_sha256=sha256_text(
            content
        ),
        preview_context_chars=400,
        max_preview_chars=100,
    )

    assert plan.preview_truncated is True
    assert len(plan.previews[0].before) <= 100
    assert len(plan.previews[0].after) <= 100


def test_delete_exact_text_is_supported(
    tmp_path
):
    service, root, _ = build_service(
        tmp_path
    )

    target = root / "file.txt"
    content = "alpha REMOVE omega"

    target.write_text(
        content,
        encoding="utf-8",
    )

    result = service.replace_text(
        str(target),
        " REMOVE",
        "",
        expected_sha256=sha256_text(
            content
        ),
    )

    assert result.committed is True
    assert target.read_text(
        encoding="utf-8"
    ) == "alpha omega"
