from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import threading

import pytest

from agent_runtime import AgentRuntimeEngine, AgentRuntimeStore, StepSpec, TaskStatus
from agent_runtime.enums import OperationStatus, WorkspaceStatus
from agent_runtime.errors import OperationInProgressError
from agent_runtime.git_backend import ControlledGitBackend
from agent_runtime.workspace import WorkspaceSecurity
from agent_runtime.workspace_provider import GitWorktreeProvider
from core.permissions import PermissionManager


def _git() -> str:
    value = shutil.which("git") or shutil.which("git.exe")
    if not value:
        pytest.skip("git is not installed")
    return value


def _run_git(repo: Path, *args: str) -> None:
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
        raise AssertionError(result.stderr or result.stdout)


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


def _state(tmp_path: Path):
    db = tmp_path / "state.db"
    store = AgentRuntimeStore(db)
    engine = AgentRuntimeEngine(store)
    task = store.create_task(
        objective="workspace recovery",
        operation_id="create",
    ).task
    task = engine.set_plan(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="plan",
        steps=(
            StepSpec(
                step_id="S1",
                title="work",
                acceptance_criteria=("done",),
            ),
        ),
    ).task
    return db, store, engine, task


def _provider(
    db: Path,
    managed: Path,
):
    store = AgentRuntimeStore(db)
    engine = AgentRuntimeEngine(store)
    security = WorkspaceSecurity(managed)
    git = ControlledGitBackend((_git(),), timeout=20)
    return store, engine, GitWorktreeProvider(
        engine,
        security,
        git,
        PermissionManager(read_roots=(str(managed.parent / "source"),)),
    )


def _operation_status(store: AgentRuntimeStore, operation_id: str) -> str:
    with store._connection() as db:
        row = db.execute(
            "SELECT status FROM operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
    assert row is not None
    return str(row[0])


def test_recovery_prepare_interrupted_before_side_effect_marks_operation_failed(
    tmp_path,
    monkeypatch,
):
    source = _repo(tmp_path)
    db, store, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    permissions = PermissionManager(read_roots=(str(source),))

    def crash_before(**_kwargs):
        raise SystemExit("synthetic crash")

    monkeypatch.setattr(provider.git, "worktree_add", crash_before)
    with pytest.raises(SystemExit):
        provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare",
            source_root=source,
        )

    assert _operation_status(store, "prepare") == OperationStatus.IN_PROGRESS.value
    _, recovered_engine, recovered = _provider(db, managed)
    recovery = recovered.recover_runtime()

    assert len(recovery.workspace_actions) == 1
    assert recovery.workspace_actions[0].action == "prepare_marked_failed"
    assert recovery.task_actions == ()
    assert recovered_engine.store.get_task(task.task_id).status is TaskStatus.READY
    assert _operation_status(recovered_engine.store, "prepare") == OperationStatus.FAILED.value
    assert list(managed.iterdir()) == []


def test_recovery_prepare_after_worktree_side_effect_orphans_and_blocks(
    tmp_path,
    monkeypatch,
):
    source = _repo(tmp_path)
    db, store, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    permissions = PermissionManager(read_roots=(str(source),))
    original = provider.git.worktree_add

    def create_then_crash(**kwargs):
        original(**kwargs)
        raise SystemExit("synthetic crash after git")

    monkeypatch.setattr(provider.git, "worktree_add", create_then_crash)
    with pytest.raises(SystemExit):
        provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare",
            source_root=source,
        )

    assert _operation_status(store, "prepare") == OperationStatus.IN_PROGRESS.value
    _, recovered_engine, recovered = _provider(db, managed)
    actions = recovered.recover_workspaces()

    assert any(action.action == "workspace_orphaned" for action in actions)
    workspace = recovered.get_workspace(task.task_id)
    assert workspace.status is WorkspaceStatus.ORPHANED
    assert workspace.workspace_path.exists()
    assert recovered_engine.store.get_task(task.task_id).status is TaskStatus.BLOCKED
    assert _operation_status(recovered_engine.store, "prepare") == OperationStatus.FAILED.value


def test_recovery_cleanup_after_remove_side_effect_finishes_removed(
    tmp_path,
    monkeypatch,
):
    source = _repo(tmp_path)
    db, store, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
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
    original = provider.git.worktree_remove

    def remove_then_crash(**kwargs):
        original(**kwargs)
        raise SystemExit("synthetic crash after remove")

    monkeypatch.setattr(provider.git, "worktree_remove", remove_then_crash)
    with pytest.raises(SystemExit):
        provider.cleanup(task_id=task.task_id, operation_id="cleanup")

    assert prepared.workspace.workspace_path.exists() is False
    assert _operation_status(store, "cleanup") == OperationStatus.IN_PROGRESS.value
    _, _, recovered = _provider(db, managed)
    actions = recovered.recover_workspaces()

    assert any(action.action == "cleanup_completed" for action in actions)
    workspace = recovered.get_workspace(task.task_id)
    assert workspace.status is WorkspaceStatus.REMOVED
    assert _operation_status(recovered.store, "cleanup") == OperationStatus.COMPLETED.value


def test_recovery_cleanup_before_remove_retains_review_workspace(
    tmp_path,
    monkeypatch,
):
    source = _repo(tmp_path)
    db, store, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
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

    def crash_before(**_kwargs):
        raise SystemExit("synthetic crash before remove")

    monkeypatch.setattr(provider.git, "worktree_remove", crash_before)
    with pytest.raises(SystemExit):
        provider.cleanup(task_id=task.task_id, operation_id="cleanup")

    _, _, recovered = _provider(db, managed)
    actions = recovered.recover_workspaces()

    assert any(action.action == "cleanup_requires_review" for action in actions)
    workspace = recovered.get_workspace(task.task_id)
    assert workspace.status is WorkspaceStatus.READ_ONLY_REVIEW
    assert workspace.workspace_path.exists()
    assert _operation_status(recovered.store, "cleanup") == OperationStatus.FAILED.value


def test_identity_drift_marks_workspace_orphaned_and_blocks_active_task(tmp_path):
    source = _repo(tmp_path)
    db, _, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    permissions = PermissionManager(read_roots=(str(source),))
    prepared = provider.prepare(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="prepare",
        source_root=source,
    )
    shutil.rmtree(prepared.workspace.workspace_path)

    _, recovered_engine, recovered = _provider(db, managed)
    actions = recovered.recover_workspaces()

    assert any(action.reason_code == "workspace_identity_drift" for action in actions)
    assert recovered.get_workspace(task.task_id).status is WorkspaceStatus.ORPHANED
    assert recovered_engine.store.get_task(task.task_id).status is TaskStatus.BLOCKED


def test_terminal_workspace_is_persisted_as_read_only_review(tmp_path):
    source = _repo(tmp_path)
    db, store, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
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

    capability = provider.capability(task.task_id)

    assert capability.can_write is False
    assert provider.get_workspace(task.task_id).status is WorkspaceStatus.READ_ONLY_REVIEW


def test_two_different_prepare_operations_cannot_run_for_same_task(
    tmp_path,
    monkeypatch,
):
    source = _repo(tmp_path)
    _, _, engine, task = _state(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    permissions = PermissionManager(read_roots=(str(source),))
    entered = threading.Event()
    release = threading.Event()
    original = provider.git.worktree_add

    def blocking_add(**kwargs):
        entered.set()
        assert release.wait(timeout=10)
        return original(**kwargs)

    monkeypatch.setattr(provider.git, "worktree_add", blocking_add)

    def first_prepare():
        return provider.prepare(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare-a",
            source_root=source,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(first_prepare)
        assert entered.wait(timeout=10)
        second = pool.submit(
            provider.prepare,
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="prepare-b",
            source_root=source,
        )
        with pytest.raises(OperationInProgressError):
            second.result(timeout=10)
        release.set()
        result = first.result(timeout=30)

    assert result.workspace.status is WorkspaceStatus.ACTIVE
    assert len([path for path in managed.iterdir() if path.is_dir()]) == 1
