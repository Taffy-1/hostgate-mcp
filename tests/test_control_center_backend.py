from __future__ import annotations

import json
from pathlib import Path
import sys

from control_center.backend import ControlCenterBackend


def _write_permission_config(path: Path, read_root: Path, write_root: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[permissions]",
                "read_roots = [",
                f"    {read_root.as_posix()!r},",
                "]",
                "write_roots = [",
                f"    {write_root.as_posix()!r},",
                "]",
                "denied_paths = [",
                f"    {(write_root / 'denied').as_posix()!r},",
                "]",
                "reject_symlink_writes = true",
                "",
            ]
        ),
        encoding="utf-8",
    )


def _write_execution_config(path: Path) -> None:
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


def test_loads_permission_and_execution_snapshots(tmp_path):
    read_root = tmp_path / "read"
    write_root = tmp_path / "write"
    read_root.mkdir()
    write_root.mkdir()

    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"
    _write_permission_config(permission_config, read_root, write_root)
    _write_execution_config(execution_config)

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )

    permissions = backend.load_permissions()
    execution = backend.load_execution()

    assert str(read_root.resolve()) in permissions.read_roots
    assert str(write_root.resolve()) in permissions.write_roots
    assert permissions.reject_symlink_writes is True
    assert execution.allowed_executables == (Path(sys.executable).resolve().as_posix(),)


def test_recent_audit_returns_newest_first(tmp_path):
    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"

    events = [
        {
            "timestamp": "2026-08-21T01:00:00Z",
            "phase": "attempt",
            "operation": "exec_command:python.exe",
            "path": "D:\\MCP",
            "error_type": None,
            "error": None,
            "event_id": "one",
        },
        {
            "timestamp": "2026-08-21T01:00:01Z",
            "phase": "success",
            "operation": "exec_command:python.exe",
            "path": "D:\\MCP",
            "error_type": None,
            "error": None,
            "event_id": "two",
        },
    ]
    audit_path.write_text(
        "\n".join(json.dumps(event) for event in events) + "\n",
        encoding="utf-8",
    )

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )

    result = backend.recent_audit(10)
    assert [event.event_id for event in result] == ["two", "one"]


def test_powershell_quote_escapes_single_quotes():
    assert ControlCenterBackend._ps_quote("a'b") == "'a''b'"


def test_permission_transaction_previews_commits_and_audits(tmp_path):
    from core.permission_config import load_permission_config

    read_root = tmp_path / "read"
    write_root = tmp_path / "write"
    added_root = tmp_path / "added"
    read_root.mkdir()
    write_root.mkdir()
    added_root.mkdir()

    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"
    _write_permission_config(permission_config, read_root, write_root)
    _write_execution_config(execution_config)

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )

    preview = backend.preview_permission_additions(
        read_additions=(str(added_root),),
    )
    assert preview.changed is True
    assert preview.restart_required is False
    assert added_root.name in preview.diff

    result = backend.apply_permission_preview(preview)
    assert result.changed is True
    config = load_permission_config(permission_config)
    assert added_root.resolve() in config.read_roots

    events = backend.recent_audit(10)
    assert any(
        event.operation == "control_center:permissions" and event.phase == "success"
        for event in events
    )


def test_permission_transaction_rejects_stale_preview(tmp_path):
    import pytest
    from control_center.config_transactions import ConfigTransactionError

    read_root = tmp_path / "read"
    write_root = tmp_path / "write"
    added_root = tmp_path / "added"
    read_root.mkdir()
    write_root.mkdir()
    added_root.mkdir()

    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"
    _write_permission_config(permission_config, read_root, write_root)
    _write_execution_config(execution_config)

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )
    preview = backend.preview_permission_additions(
        write_additions=(str(added_root),),
    )
    permission_config.write_text(
        permission_config.read_text(encoding="utf-8") + "# concurrent edit\n",
        encoding="utf-8",
    )

    with pytest.raises(ConfigTransactionError, match="changed after preview"):
        backend.apply_permission_preview(preview)


def test_execution_transaction_commits_then_restarts(tmp_path, monkeypatch):
    from core.execution_config import load_execution_config
    from control_center.backend import ServiceStatus

    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"
    root = tmp_path / "root"
    root.mkdir()
    _write_permission_config(permission_config, root, root)
    execution_config.write_text(
        "version = 1\n\n[execution]\nallowed_executables = [\n    'python',\n]\n",
        encoding="utf-8",
    )

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )
    expected_status = ServiceStatus("Running", 1234, "now", True, "server_http.py")
    monkeypatch.setattr(backend, "restart_service", lambda **_kwargs: expected_status)

    executable = str(Path(sys.executable).resolve())
    preview = backend.preview_execution_additions(
        executable_additions=(executable,),
    )
    result, status = backend.apply_execution_preview(preview)

    assert result.changed is True
    assert result.restart_required is True
    assert status == expected_status
    config = load_execution_config(execution_config)
    assert executable in config.allowed_executables


def test_execution_restart_failure_rolls_back_config(tmp_path, monkeypatch):
    import pytest
    from control_center.backend import ControlCenterError, ServiceStatus

    permission_config = tmp_path / "permissions.toml"
    execution_config = tmp_path / "execution.toml"
    audit_path = tmp_path / "audit.jsonl"
    root = tmp_path / "root"
    root.mkdir()
    _write_permission_config(permission_config, root, root)
    execution_config.write_text(
        "version = 1\n\n[execution]\nallowed_executables = [\n    'python',\n]\n",
        encoding="utf-8",
    )
    original = execution_config.read_text(encoding="utf-8")

    backend = ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
    )

    def fail_restart(**_kwargs):
        raise ControlCenterError("restart failed")

    monkeypatch.setattr(backend, "restart_service", fail_restart)
    monkeypatch.setattr(
        backend,
        "stop_service",
        lambda **_kwargs: ServiceStatus("Ready", None, None, False, None),
    )
    monkeypatch.setattr(
        backend,
        "start_service",
        lambda **_kwargs: ServiceStatus("Running", 999, "recovered", True, "server_http.py"),
    )

    preview = backend.preview_execution_additions(
        executable_additions=(str(Path(sys.executable).resolve()),),
    )
    with pytest.raises(ControlCenterError, match="restart failed"):
        backend.apply_execution_preview(preview)

    assert execution_config.read_text(encoding="utf-8") == original
    events = backend.recent_audit(10)
    assert any(
        event.operation == "control_center:execution" and event.phase == "failure"
        for event in events
    )


def test_backend_default_paths_are_anchored_to_project_root(tmp_path):
    read_root = tmp_path / "read"
    write_root = tmp_path / "write"
    read_root.mkdir()
    write_root.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    _write_permission_config(config_dir / "permissions.toml", read_root, write_root)
    _write_execution_config(config_dir / "execution.toml")

    backend = ControlCenterBackend(tmp_path)

    assert backend.permission_config_path == tmp_path / "config" / "permissions.toml"
    assert backend.execution_config_path == tmp_path / "config" / "execution.toml"
    assert backend.audit_path == tmp_path / "data" / "auth" / "audit" / "mutations.jsonl"
    assert backend.revision_store.root == tmp_path / "data" / "control_center" / "revisions"
    assert str(read_root.resolve()) in backend.load_permissions().read_roots
