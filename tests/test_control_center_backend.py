from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

from control_center.agent_management import (
    AgentControlManager,
    AgentManagementError,
    derive_project_name,
)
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


class _FakeAgentProtocol:
    def __init__(self):
        self.cleaned: list[str] = []
        self.contexts = {
            "task-1": {
                "task": {
                    "task_id": "task-1",
                    "objective": "V1.6 self-iteration #2: add a first-class Agent Tasks page to the existing Control Center.",
                    "status": "COMPLETED",
                    "state_version": 12,
                    "status_summary": "Task completion gate passed.",
                    "updated_at": "2026-08-22T04:00:00+00:00",
                },
                "steps": [{"title": "Add Agent task management"}],
                "current_step": None,
                "workspace": {
                    "exists": True,
                    "status": "READ_ONLY_REVIEW",
                    "workspace_path": "D:/managed/task-1",
                },
                "next_actions": [{"tool": "agent_workspace_cleanup"}],
            },
            "task-2": {
                "task": {
                    "task_id": "task-2",
                    "objective": "Investigate a blocked workspace before changing anything.",
                    "status": "RUNNING",
                    "state_version": 3,
                    "status_summary": None,
                    "updated_at": "2026-08-22T03:00:00+00:00",
                },
                "steps": [{"title": "Inspect workspace"}],
                "current_step": {"title": "Inspect workspace", "status": "EXECUTING"},
                "workspace": {
                    "exists": True,
                    "status": "ACTIVE",
                    "workspace_path": "D:/managed/task-2",
                },
                "next_actions": [{"tool": "agent_workspace_diff"}],
            },
        }

    def list_tasks(self, *, include_terminal: bool, limit: int):
        assert include_terminal is True
        return {"tasks": [{"task_id": key} for key in list(self.contexts)[:limit]]}

    def context(self, task_id: str):
        return self.contexts[task_id]

    def workspace_cleanup(self, *, task_id: str, operation_id: str):
        assert operation_id.startswith("control-center-cleanup-")
        self.cleaned.append(task_id)
        context = self.contexts[task_id]
        context["workspace"] = {
            "exists": False,
            "status": "REMOVED",
            "workspace_path": "D:/managed/task-1",
        }
        context["next_actions"] = []
        return {"context": context}


def test_agent_project_name_is_deterministic_and_concise():
    value = derive_project_name(
        "V1.6 self-iteration #2: add a first-class Agent Tasks page to the existing Control Center. More detail follows."
    )
    assert value == "first-class Agent Tasks page to the existing Control Center"
    assert derive_project_name("Build x", ("Meaningful plan title",)) == "Meaningful plan title"
    assert derive_project_name("V1.6 自我迭代 #3：增加任务 GUI 和正式清理管理。") == "任务 GUI 和正式清理管理"
    assert len(derive_project_name("Implement " + "very long project name " * 8)) <= 64


def test_backend_projects_agent_tasks_and_cleanup_gate(tmp_path):
    protocol = _FakeAgentProtocol()
    manager = AgentControlManager(protocol)  # type: ignore[arg-type]
    backend = ControlCenterBackend(tmp_path, agent_manager=manager)

    tasks = backend.agent_tasks()
    assert [task.task_id for task in tasks] == ["task-1", "task-2"]
    assert tasks[0].project_name.startswith("first-class Agent Tasks page")
    assert tasks[0].cleanup_allowed is True
    assert tasks[0].workspace_status == "READ_ONLY_REVIEW"
    assert tasks[1].current_step_title == "Inspect workspace"
    assert tasks[1].cleanup_allowed is False

    refreshed = backend.cleanup_agent_workspace("task-1")
    assert protocol.cleaned == ["task-1"]
    assert refreshed.workspace_status == "REMOVED"
    assert refreshed.cleanup_allowed is False

    with pytest.raises(AgentManagementError, match="not currently allowed"):
        backend.cleanup_agent_workspace("task-2")
    assert protocol.cleaned == ["task-1"]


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
