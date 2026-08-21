from __future__ import annotations

import json
from pathlib import Path
import sys

from control_center.backend import ControlCenterBackend, ServiceStatus
from control_center.config_transactions import prepare_permission_update
from control_center.diagnostics import render_diagnostic_report


def _write_permissions(path: Path, root: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[permissions]",
                "read_roots = [",
                f"    {root.as_posix()!r},",
                "]",
                "write_roots = [",
                f"    {root.as_posix()!r},",
                "]",
                "denied_paths = []",
                "reject_symlink_writes = true",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _write_execution(path: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[execution]",
                "allowed_executables = [",
                f"    {Path(sys.executable).resolve().as_posix()!r},",
                "]",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _backend(tmp_path: Path) -> ControlCenterBackend:
    config = tmp_path / "config"
    config.mkdir()
    permission_path = config / "permissions.toml"
    execution_path = config / "execution.toml"
    root = tmp_path / "root"
    root.mkdir()
    _write_permissions(permission_path, root)
    _write_execution(execution_path)
    return ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_path,
        execution_config_path=execution_path,
        audit_path=tmp_path / "audit" / "mutations.jsonl",
        revision_dir=tmp_path / "control-center" / "revisions",
    )


def test_diagnostics_snapshot_reports_clean_state(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    monkeypatch.setattr(
        backend,
        "service_status",
        lambda: ServiceStatus("Running", 1234, "2026-08-21 13:00:00", True, "hidden"),
    )

    snapshot = backend.diagnostics_snapshot()

    assert snapshot.healthy is True
    assert snapshot.service_pid == 1234
    assert snapshot.permission_read_roots == 1
    assert snapshot.permission_write_roots == 1
    assert snapshot.execution_entries == 1
    assert snapshot.revision_stats.invalid_files == 0
    assert all(check.ok for check in snapshot.checks)


def test_exported_report_is_redacted(tmp_path, monkeypatch):
    backend = _backend(tmp_path)
    monkeypatch.setattr(
        backend,
        "service_status",
        lambda: ServiceStatus("Running", 1234, "2026-08-21 13:00:00", True, "SECRET COMMAND"),
    )
    output = tmp_path / "report.json"
    backend.export_diagnostic_report(output)

    text = output.read_text(encoding="utf-8")
    payload = json.loads(text)

    assert payload["overall_healthy"] is True
    assert "SECRET COMMAND" not in text
    assert str(tmp_path / "root") not in text
    assert str(Path(sys.executable).resolve()) not in text
    assert "allowed_executables" not in text
    assert payload["redaction"]["oauth_and_secrets"] == "excluded"
    assert payload["config_fingerprints"]["permissions_sha256"]
    assert payload["config_fingerprints"]["execution_sha256"]


def test_revision_cleanup_keeps_latest_valid_and_preserves_invalid(tmp_path):
    backend = _backend(tmp_path)
    current = backend.load_permissions()

    for index in range(3):
        candidate_root = tmp_path / f"candidate-{index}"
        candidate_root.mkdir()
        preview = prepare_permission_update(
            backend.permission_config_path,
            read_roots=(*current.read_roots, str(candidate_root)),
            write_roots=current.write_roots,
            denied_paths=current.denied_paths,
        )
        backend.revision_store.capture(preview)

    invalid = backend.revision_store.root / "invalid.permissions.json"
    invalid.write_text("not json", encoding="utf-8")

    assert len(backend.config_revisions(100)) == 3
    removed = backend.revision_store.cleanup(1)

    assert len(removed) == 2
    assert len(backend.config_revisions(100)) == 1
    assert invalid.exists()


def test_rendered_report_does_not_include_check_detail():
    from control_center.diagnostics import (
        DiagnosticCheck,
        DiagnosticsSnapshot,
        RevisionStats,
    )

    snapshot = DiagnosticsSnapshot(
        generated_at="2026-08-21T05:00:00Z",
        service_task_state="Running",
        service_pid=1,
        service_started="x",
        service_healthy=True,
        permission_read_roots=1,
        permission_write_roots=1,
        permission_denied_paths=1,
        execution_entries=1,
        revision_stats=RevisionStats(0, 0, 0),
        audit_events_sampled=0,
        audit_failures_sampled=0,
        checks=(DiagnosticCheck("x", True, "safe", "D:/private/secret"),),
    )
    report = render_diagnostic_report(
        snapshot,
        project_version="test",
        permission_sha256=None,
        execution_sha256=None,
    )

    assert "D:/private/secret" not in report
    assert '"summary": "safe"' in report
