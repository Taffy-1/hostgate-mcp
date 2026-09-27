from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from agent_runtime import (
    AgentRuntimeConfig,
    AgentRuntimeEngine,
    AgentRuntimeStore,
    GitWorktreeProvider as PublicGitWorktreeProvider,
    StepSpec,
    TaskStatus,
    build_git_worktree_provider,
)
from agent_runtime.enums import CapabilityStatus, WorkspaceStatus
from agent_runtime.git_backend import ControlledGitBackend, GitSecurityError
from agent_runtime.workspace import WorkspaceSecurity
from agent_runtime.workspace_provider import (
    GitWorktreeProvider,
    WorkspaceProviderError,
)
from core.execution_config import ExecutionConfig
from core.permissions import PermissionManager
from agent_runtime.errors import StaleStateError


def _git() -> str:
    value = shutil.which("git") or shutil.which("git.exe")
    if not value:
        pytest.skip("git is not installed")
    return value


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [_git(), *args],
        cwd=str(repo),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"git setup failed: {args!r}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "hostgate@example.invalid")
    _run_git(repo, "config", "user.name", "HostGate Test")
    _run_git(repo, "config", "core.autocrlf", "false")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    _run_git(repo, "add", "file.txt")
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _runtime(tmp_path: Path):
    store = AgentRuntimeStore(tmp_path / "state.db")
    engine = AgentRuntimeEngine(store)
    created = store.create_task(
        objective="Implement in isolated workspace",
        operation_id="create",
    ).task
    planned = engine.set_plan(
        task_id=created.task_id,
        expected_state_version=created.state_version,
        operation_id="plan",
        steps=(
            StepSpec(
                step_id="S1",
                title="Implement",
                acceptance_criteria=("implementation exists",),
            ),
        ),
    ).task
    assert planned.status is TaskStatus.READY
    return store, engine, planned


def _provider(
    tmp_path: Path,
    engine: AgentRuntimeEngine,
    permissions: PermissionManager | None = None,
):
    managed = tmp_path / "managed"
    managed.mkdir()
    security = WorkspaceSecurity(managed)
    backend = ControlledGitBackend((_git(),), timeout=20)
    provider = GitWorktreeProvider(
        engine,
        security,
        backend,
        permissions or PermissionManager(read_roots=(str(tmp_path / "source"),)),
    )
    return provider, security, managed


def test_prepare_creates_detached_workspace_and_starts_task(tmp_path):
    source = _repo(tmp_path)
    store, engine, task = _runtime(tmp_path)
    provider, _, managed = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))

    result = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )

    assert result.replayed is False
    assert result.task.status is TaskStatus.RUNNING
    assert result.task.state_version == task.state_version + 1
    assert result.workspace.status is WorkspaceStatus.ACTIVE
    assert result.workspace.workspace_path.parent == managed.resolve()
    assert result.workspace.base_commit == result.workspace.current_head
    assert result.workspace.detached is True
    assert result.capability.status is CapabilityStatus.ACTIVE
    assert (result.workspace.workspace_path / "file.txt").read_text(
        encoding="utf-8"
    ) == "base\n"
    assert provider.get_workspace(task.task_id) == result.workspace
    assert store.get_task(task.task_id).status is TaskStatus.RUNNING


def test_ephemeral_capability_does_not_expand_persistent_permissions(tmp_path):
    source = _repo(tmp_path)
    _, engine, task = _runtime(tmp_path)
    provider, security, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))

    result = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    workspace_file = result.workspace.workspace_path / "new.txt"

    assert permissions.can_read(str(workspace_file)) is False
    assert permissions.can_write(str(workspace_file)) is False
    assert security.require_workspace_write(
        result.capability,
        workspace_file,
    ) == workspace_file.resolve()


def test_source_dirty_state_is_recorded_but_not_copied(tmp_path):
    source = _repo(tmp_path)
    (source / "file.txt").write_text("dirty source\n", encoding="utf-8")
    (source / "untracked.txt").write_text("source-only\n", encoding="utf-8")
    _, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))

    result = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )

    assert result.workspace.source_dirty is True
    assert result.workspace.tracked_changes_count == 1
    assert result.workspace.untracked_count == 1
    assert (result.workspace.workspace_path / "file.txt").read_text(
        encoding="utf-8"
    ) == "base\n"
    assert not (result.workspace.workspace_path / "untracked.txt").exists()
    assert (source / "file.txt").read_text(encoding="utf-8") == "dirty source\n"


def test_prepare_replay_returns_same_workspace_without_second_worktree(tmp_path):
    source = _repo(tmp_path)
    _, engine, task = _runtime(tmp_path)
    provider, _, managed = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))

    first = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    second = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )

    assert second.replayed is True
    assert second.workspace.workspace_id == first.workspace.workspace_id
    assert second.workspace.workspace_path == first.workspace.workspace_path
    assert len([path for path in managed.iterdir() if path.is_dir()]) == 1


def test_prepare_rejects_source_without_persistent_read_root(tmp_path):
    source = _repo(tmp_path)
    _, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(
        tmp_path,
        engine,
        permissions=PermissionManager(),
    )

    with pytest.raises(Exception, match="persistent read"):
        provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare",
            source_root=source,
        )


def test_dangerous_git_config_rejected_before_workspace_side_effect(tmp_path):
    source = _repo(tmp_path)
    _run_git(source, "config", "filter.evil.smudge", "python evil.py")
    _, engine, task = _runtime(tmp_path)
    provider, _, managed = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))

    with pytest.raises(GitSecurityError):
        provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare",
            source_root=source,
            )

    assert list(managed.iterdir()) == []
    assert provider.store.get_task(task.task_id).status is TaskStatus.READY


def test_state_change_during_external_prepare_persists_orphan(tmp_path, monkeypatch):
    source = _repo(tmp_path)
    store, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))
    original = provider.git.worktree_add

    def add_then_cancel(**kwargs):
        result = original(**kwargs)
        store.transition_task(
            task_id=task.task_id,
            target_status=TaskStatus.CANCELLED,
            expected_state_version=task.state_version,
            operation_id="cancel-during-prepare",
        )
        return result

    monkeypatch.setattr(provider.git, "worktree_add", add_then_cancel)

    with pytest.raises(StaleStateError):
        provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare",
            source_root=source,
            )

    workspace = provider.get_workspace(task.task_id)
    assert workspace.status is WorkspaceStatus.ORPHANED
    assert workspace.workspace_path.exists()
    assert store.get_task(task.task_id).status is TaskStatus.CANCELLED


def test_terminal_task_capability_becomes_read_only(tmp_path):
    source = _repo(tmp_path)
    store, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))
    prepared = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    cancelled = store.transition_task(
        task_id=task.task_id,
        target_status=TaskStatus.CANCELLED,
        expected_state_version=prepared.task.state_version,
        operation_id="cancel",
    ).task

    capability = provider.capability(task.task_id)

    assert cancelled.status is TaskStatus.CANCELLED
    assert capability.status is CapabilityStatus.READ_ONLY
    assert capability.can_write is False
    assert capability.can_exec is False


def test_cleanup_removes_clean_terminal_workspace_and_revokes_capability(tmp_path):
    source = _repo(tmp_path)
    store, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))
    prepared = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    store.transition_task(
        task_id=task.task_id,
        target_status=TaskStatus.CANCELLED,
        expected_state_version=prepared.task.state_version,
        operation_id="cancel",
    )

    cleaned = provider.cleanup(task_id=task.task_id, operation_id="cleanup")

    assert cleaned.workspace.status is WorkspaceStatus.REMOVED
    assert cleaned.workspace.workspace_path.exists() is False
    assert cleaned.capability.status is CapabilityStatus.REVOKED


def test_dirty_cleanup_removes_terminal_workspace_and_revokes_capability(tmp_path):
    source = _repo(tmp_path)
    store, engine, task = _runtime(tmp_path)
    provider, _, _ = _provider(tmp_path, engine)
    permissions = PermissionManager(read_roots=(str(source),))
    prepared = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    (prepared.workspace.workspace_path / "file.txt").write_text(
        "workspace edit\n",
        encoding="utf-8",
    )
    (prepared.workspace.workspace_path / "untracked.txt").write_text(
        "probe\n",
        encoding="utf-8",
    )
    store.transition_task(
        task_id=task.task_id,
        target_status=TaskStatus.CANCELLED,
        expected_state_version=prepared.task.state_version,
        operation_id="cancel",
    )

    cleaned = provider.cleanup(task_id=task.task_id, operation_id="cleanup")

    assert cleaned.workspace.status is WorkspaceStatus.REMOVED
    assert cleaned.workspace.workspace_path.exists() is False
    assert cleaned.capability.status is CapabilityStatus.REVOKED


def test_public_factory_builds_provider_from_validated_policies(tmp_path):
    _, engine, _ = _runtime(tmp_path)
    managed = tmp_path / "managed-factory"
    managed.mkdir()
    source = tmp_path / "source-factory"
    source.mkdir()
    permissions = PermissionManager(read_roots=(str(source),))
    runtime_config = AgentRuntimeConfig(
        version=1,
        config_path=tmp_path / "agent_runtime.toml",
        workspace_root=managed.resolve(),
    )
    execution_config = ExecutionConfig(
        version=1,
        config_path=tmp_path / "execution.toml",
        allowed_executables=(_git(),),
    )

    provider = build_git_worktree_provider(
        engine,
        runtime_config,
        execution_config,
        permissions,
    )

    assert isinstance(provider, PublicGitWorktreeProvider)
    assert provider.security.workspace_root == managed.resolve()
    assert provider.persistent_permissions is permissions
