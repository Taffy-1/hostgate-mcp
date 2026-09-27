from __future__ import annotations

from datetime import datetime, timezone
import os
import subprocess
from pathlib import Path

import pytest

from agent_runtime.enums import CapabilityStatus, TaskStatus, WorkspaceStatus
from agent_runtime.models import TaskBudget, TaskRecord
from agent_runtime.workspace import (
    TaskCapability,
    WorkspaceIdentity,
    WorkspaceSecurity,
    WorkspaceSecurityError,
)
from agent_runtime.workspace_config import (
    AgentRuntimeConfigError,
    load_agent_runtime_config,
)
from core.permission_config import load_permission_manager
from core.permissions import PermissionManager


def _task(status: TaskStatus, *, task_id: str = "task_test") -> TaskRecord:
    now = datetime.now(timezone.utc)
    return TaskRecord(
        task_id=task_id,
        objective="test workspace boundary",
        status=status,
        clarification_policy="autonomous",  # type: ignore[arg-type]
        state_version=1,
        budget=TaskBudget(),
        created_at=now,
        updated_at=now,
    )


def _identity(
    root: Path,
    source: Path,
    workspace: Path,
    *,
    task_id: str = "task_test",
    status: WorkspaceStatus = WorkspaceStatus.ACTIVE,
) -> WorkspaceIdentity:
    now = datetime.now(timezone.utc)
    return WorkspaceIdentity(
        workspace_id="workspace_test",
        task_id=task_id,
        provider=WorkspaceSecurity.PROVIDER_GIT_WORKTREE,
        managed_root=root.resolve(),
        source_repo_root=source.resolve(),
        workspace_path=workspace.resolve(),
        status=status,
        created_at=now,
        updated_at=now,
    )


def _write_runtime_config(path: Path, workspace_root: Path, *, extra: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[agent_runtime]",
                f"workspace_root = '{workspace_root.resolve().as_posix()}'",
                extra,
                "",
            ]
        ),
        encoding="utf-8",
    )


def _write_permissions(path: Path, root: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[permissions]",
                f"read_roots = ['{root.resolve().as_posix()}']",
                f"write_roots = ['{root.resolve().as_posix()}']",
                "denied_paths = []",
                "reject_symlink_writes = true",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_agent_runtime_config_loads_absolute_existing_workspace_root(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    config = project / "config" / "agent_runtime.toml"
    _write_runtime_config(config, workspace_root)

    loaded = load_agent_runtime_config(
        config,
        control_plane_root=project,
    )

    assert loaded.version == 1
    assert loaded.workspace_root == workspace_root.resolve()


def test_agent_runtime_config_rejects_unknown_field(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    config = project / "config" / "agent_runtime.toml"
    _write_runtime_config(config, workspace_root, extra="unexpected = true")

    with pytest.raises(AgentRuntimeConfigError, match="Unknown"):
        load_agent_runtime_config(config, control_plane_root=project)


def test_agent_runtime_config_rejects_control_plane_overlap(tmp_path):
    project = tmp_path / "project"
    (project / "config").mkdir(parents=True)
    workspace_root = project / "data"
    workspace_root.mkdir()
    config = project / "config" / "agent_runtime.toml"
    _write_runtime_config(config, workspace_root)

    with pytest.raises(AgentRuntimeConfigError, match="protected"):
        load_agent_runtime_config(config, control_plane_root=project)


def test_permission_manager_auto_denies_agent_runtime_data(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    config = project / "config" / "permissions.toml"
    _write_permissions(config, project)

    manager = load_permission_manager(
        config,
        control_plane_root=project,
    )

    agent_data = (project / "data" / "agent_runtime").resolve()
    assert agent_data in manager.denied_paths
    assert manager.can_read(str(agent_data / "state.db")) is False
    assert manager.can_write(str(agent_data / "state.db")) is False


def test_source_repository_requires_persistent_read_permission(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    security = WorkspaceSecurity(workspace_root)
    manager = PermissionManager(read_roots=(), write_roots=())

    with pytest.raises(WorkspaceSecurityError, match="persistent read"):
        security.validate_source_repository_root(
            source,
            persistent_permissions=manager,
        )


def test_source_repository_and_workspace_root_cannot_overlap(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    workspace_root = source / "managed"
    workspace_root.mkdir()
    security = WorkspaceSecurity(workspace_root)
    manager = PermissionManager(read_roots=(str(source),))

    with pytest.raises(WorkspaceSecurityError, match="must not overlap"):
        security.validate_source_repository_root(
            source,
            persistent_permissions=manager,
        )


def test_allocated_workspace_path_is_runtime_generated_and_contained(tmp_path):
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    security = WorkspaceSecurity(workspace_root)

    path = security.allocate_workspace_path("task:alpha/unsafe")

    assert path.parent == workspace_root.resolve()
    assert "task-alpha-unsafe" in path.name
    assert not path.exists()


def test_allocated_workspace_path_keeps_long_task_ids_bounded(tmp_path):
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    security = WorkspaceSecurity(workspace_root)

    path = security.allocate_workspace_path("task_" + "x" * 180)

    assert path.parent == workspace_root.resolve()
    assert len(path.name) <= 29
    assert not path.exists()


def test_workspace_allocation_rejects_escape(tmp_path):
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    security = WorkspaceSecurity(workspace_root)

    with pytest.raises(WorkspaceSecurityError, match="outside"):
        security.validate_allocated_workspace_path(
            tmp_path / "outside" / "task",
        )


def test_active_running_task_gets_read_write_exec_capability(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)

    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    assert cap.status is CapabilityStatus.ACTIVE
    assert cap.can_read is True
    assert cap.can_write is True
    assert cap.can_exec is True


def test_needs_user_and_terminal_tasks_are_read_only(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)
    identity = _identity(workspace_root, source, workspace)

    for status in (
        TaskStatus.NEEDS_USER,
        TaskStatus.BLOCKED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.COMPLETED,
    ):
        cap = security.build_capability(task=_task(status), workspace=identity)
        assert cap.status is CapabilityStatus.READ_ONLY
        assert cap.can_read is True
        assert cap.can_write is False
        assert cap.can_exec is False


def test_removed_or_orphaned_workspace_revokes_capability(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)

    for status in (WorkspaceStatus.REMOVED, WorkspaceStatus.ORPHANED):
        cap = security.build_capability(
            task=_task(TaskStatus.RUNNING),
            workspace=_identity(
                workspace_root,
                source,
                workspace,
                status=status,
            ),
        )
        assert cap.status is CapabilityStatus.REVOKED
        assert cap.can_read is False
        assert cap.can_write is False
        assert cap.can_exec is False


def test_wrong_task_cannot_reuse_workspace_capability(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)

    with pytest.raises(WorkspaceSecurityError, match="does not belong"):
        security.build_capability(
            task=_task(TaskStatus.RUNNING, task_id="task_other"),
            workspace=_identity(workspace_root, source, workspace),
        )


def test_workspace_write_cannot_escape_or_touch_git_metadata(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    (workspace / "src").mkdir()
    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    assert security.require_workspace_write(
        cap,
        workspace / "src" / "model.py",
    ) == (workspace / "src" / "model.py").resolve()

    with pytest.raises(WorkspaceSecurityError, match="escapes"):
        security.require_workspace_write(cap, tmp_path / "outside.py")

    with pytest.raises(WorkspaceSecurityError, match="Git metadata"):
        security.require_workspace_write(cap, workspace / ".git" / "config")


def test_read_only_capability_rejects_write_and_exec(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    source.mkdir()
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.COMPLETED),
        workspace=_identity(
            workspace_root,
            source,
            workspace,
            status=WorkspaceStatus.READ_ONLY_REVIEW,
        ),
    )

    assert security.require_workspace_read(cap, workspace / "result.txt")
    with pytest.raises(WorkspaceSecurityError, match="does not permit"):
        security.require_workspace_write(cap, workspace / "result.txt")
    with pytest.raises(WorkspaceSecurityError, match="does not permit"):
        security.require_exec_cwd(cap, workspace)


def test_workspace_read_rejects_symlink_escape_when_supported(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    outside = tmp_path / "outside"
    source.mkdir()
    workspace.mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = workspace / "escape"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable in this Windows environment")

    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    with pytest.raises(WorkspaceSecurityError, match="escapes"):
        security.require_workspace_read(cap, link / "secret.txt")


def test_workspace_write_rejects_symlink_even_when_target_stays_inside(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    real = workspace / "real"
    source.mkdir()
    real.mkdir(parents=True)
    link = workspace / "link"
    try:
        os.symlink(real, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are unavailable in this Windows environment")

    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    with pytest.raises(WorkspaceSecurityError, match="symbolic link or junction"):
        security.require_workspace_write(cap, link / "file.txt")


def test_source_read_rejects_git_metadata(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    (source / ".git").mkdir(parents=True)
    workspace.mkdir(parents=True)
    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    with pytest.raises(WorkspaceSecurityError, match="Git metadata"):
        security.require_source_read(cap, source / ".git" / "config")


def _create_windows_junction(link: Path, target: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows junction test")
    command = os.environ.get("ComSpec", r"C:\\Windows\\System32\\cmd.exe")
    result = subprocess.run(
        [command, "/d", "/c", "mklink", "/J", str(link), str(target)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        timeout=10,
    )
    if result.returncode != 0:
        pytest.skip("NTFS junction creation unavailable: " + result.stderr.strip())
    assert link.exists()
    is_junction = getattr(link, "is_junction", None)
    if is_junction is not None:
        assert is_junction() is True


def test_workspace_read_rejects_junction_escape(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    outside = tmp_path / "outside"
    source.mkdir()
    workspace.mkdir(parents=True)
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    junction = workspace / "escape-junction"
    _create_windows_junction(junction, outside)

    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    with pytest.raises(WorkspaceSecurityError, match="escapes"):
        security.require_workspace_read(cap, junction / "secret.txt")


def test_workspace_write_rejects_junction_even_when_target_stays_inside(tmp_path):
    source = tmp_path / "source"
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / "task"
    real = workspace / "real"
    source.mkdir()
    real.mkdir(parents=True)
    junction = workspace / "inside-junction"
    _create_windows_junction(junction, real)

    security = WorkspaceSecurity(workspace_root)
    cap = security.build_capability(
        task=_task(TaskStatus.RUNNING),
        workspace=_identity(workspace_root, source, workspace),
    )

    with pytest.raises(WorkspaceSecurityError, match="symbolic link or junction"):
        security.require_workspace_write(cap, junction / "file.txt")
