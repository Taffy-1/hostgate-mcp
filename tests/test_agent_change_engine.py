from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from agent_runtime import (
    AgentRuntimeEngine,
    AgentRuntimeStore,
    StepSpec,
    TaskStatus,
)
from agent_runtime.change_engine import (
    PatchAction,
    PatchValidationError,
    TextPatch,
    WorkspaceChangeEngine,
    WorkspaceChangeError,
)
from agent_runtime.enums import EvidenceType, OperationStatus, StepStatus
from agent_runtime.git_backend import ControlledGitBackend
from agent_runtime.workspace import WorkspaceSecurity
from agent_runtime.workspace_provider import GitWorktreeProvider
from core.permissions import PermissionManager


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


def _sha(value: bytes | str) -> str:
    data = value.encode("utf-8") if isinstance(value, str) else value
    return hashlib.sha256(data).hexdigest()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "hostgate@example.invalid")
    _run_git(repo, "config", "user.name", "HostGate Test")
    _run_git(repo, "config", "core.autocrlf", "false")
    (repo / "file.txt").write_text("alpha\nbeta\n", encoding="utf-8")
    (repo / "second.txt").write_text("one\ntwo\n", encoding="utf-8")
    (repo / "notes.md").write_text("Alpha note\nneedle here\n", encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _runtime(tmp_path: Path):
    source = _repo(tmp_path)
    store = AgentRuntimeStore(tmp_path / "state.db")
    engine = AgentRuntimeEngine(store)
    created = store.create_task(
        objective="Modify code in isolated workspace",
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
                acceptance_criteria=("change applied",),
            ),
        ),
    ).task
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    prepared = provider.prepare(
        task_id=planned.task_id,
        expected_state_version=planned.state_version,
        operation_id="workspace-prepare",
        source_root=source,
    )
    started = engine.start_next_step(
        task_id=planned.task_id,
        expected_state_version=prepared.task.state_version,
        operation_id="start-step",
    )
    assert started.step.status is StepStatus.EXECUTING
    return source, store, engine, provider, WorkspaceChangeEngine(provider), started.task


def test_workspace_read_uses_relative_capability_and_digest(tmp_path):
    _, _, _, provider, changes, task = _runtime(tmp_path)
    result = changes.read(task_id=task.task_id, relative_path="file.txt")

    workspace_bytes = (
        provider.get_workspace(task.task_id).workspace_path / "file.txt"
    ).read_bytes()
    assert result.content == workspace_bytes.decode("utf-8")
    assert result.sha256 == _sha(workspace_bytes)
    assert result.relative_path == "file.txt"
    assert result.workspace_id == provider.get_workspace(task.task_id).workspace_id

    with pytest.raises(WorkspaceChangeError, match="relative"):
        changes.read(task_id=task.task_id, relative_path="../source/file.txt")


def test_workspace_search_is_bounded_and_case_aware(tmp_path):
    _, _, _, _, changes, task = _runtime(tmp_path)
    result = changes.search(
        task_id=task.task_id,
        query="NEEDLE",
        case_sensitive=True,
    )
    assert result.matches == ()

    result = changes.search(
        task_id=task.task_id,
        query="NEEDLE",
        case_sensitive=False,
    )
    assert len(result.matches) == 1
    assert result.matches[0].relative_path == "notes.md"
    assert result.matches[0].line == 2


def test_workspace_diff_reports_real_git_change(tmp_path):
    _, _, _, provider, changes, task = _runtime(tmp_path)
    workspace = provider.get_workspace(task.task_id)
    (workspace.workspace_path / "file.txt").write_text(
        "alpha\nchanged\n",
        encoding="utf-8",
    )

    result = changes.diff(task_id=task.task_id)
    assert "-beta" in result.diff
    assert "+changed" in result.diff
    assert result.tracked_changes_count == 1
    assert result.diff_sha256 == _sha(result.diff)


def test_replace_patch_records_evidence_and_never_modifies_source(tmp_path):
    source, store, engine, provider, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")

    result = changes.apply_patch(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="patch-1",
        patches=(
            TextPatch(
                relative_path="file.txt",
                action=PatchAction.REPLACE,
                expected_sha256=before.sha256,
                old_text="beta",
                new_text="gamma",
            ),
        ),
    )

    workspace = provider.get_workspace(task.task_id)
    assert (workspace.workspace_path / "file.txt").read_text(encoding="utf-8") == (
        "alpha\ngamma\n"
    )
    assert (source / "file.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert result.task.state_version == task.state_version + 1
    assert result.changes[0].before_sha256 == before.sha256
    assert result.changes[0].after_sha256 == _sha(
        (workspace.workspace_path / "file.txt").read_bytes()
    )

    evidence = engine.list_evidence(task.task_id, step_id="S1")
    patch_evidence = [item for item in evidence if item.evidence_type is EvidenceType.PATCH_APPLIED]
    assert len(patch_evidence) == 1
    assert patch_evidence[0].evidence_id == result.evidence_id
    assert store.list_events(task.task_id)[-1].event_type.value == "PATCH_APPLIED"


def test_multi_file_create_replace_delete_is_one_logical_patch(tmp_path):
    _, _, _, provider, changes, task = _runtime(tmp_path)
    first = changes.read(task_id=task.task_id, relative_path="file.txt")
    second = changes.read(task_id=task.task_id, relative_path="second.txt")

    result = changes.apply_patch(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="patch-multi",
        patches=(
            TextPatch(
                "file.txt",
                PatchAction.REPLACE,
                expected_sha256=first.sha256,
                old_text="beta",
                new_text="three",
            ),
            TextPatch(
                "new.txt",
                PatchAction.CREATE,
                new_text="created\n",
            ),
            TextPatch(
                "second.txt",
                PatchAction.DELETE,
                expected_sha256=second.sha256,
            ),
        ),
    )

    workspace = provider.get_workspace(task.task_id).workspace_path
    assert (workspace / "file.txt").read_text(encoding="utf-8") == "alpha\nthree\n"
    assert (workspace / "new.txt").read_text(encoding="utf-8") == "created\n"
    assert not (workspace / "second.txt").exists()
    assert len(result.changes) == 3


def test_preflight_failure_causes_zero_partial_change(tmp_path):
    _, _, _, provider, changes, task = _runtime(tmp_path)
    first = changes.read(task_id=task.task_id, relative_path="file.txt")
    workspace = provider.get_workspace(task.task_id).workspace_path

    with pytest.raises(PatchValidationError, match="SHA-256 mismatch"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="patch-invalid",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=first.sha256,
                    old_text="beta",
                    new_text="changed",
                ),
                TextPatch(
                    "second.txt",
                    PatchAction.REPLACE,
                    expected_sha256="0" * 64,
                    old_text="two",
                    new_text="changed",
                ),
            ),
        )

    assert (workspace / "file.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert (workspace / "second.txt").read_text(encoding="utf-8") == "one\ntwo\n"


def test_commit_failure_rolls_back_files(tmp_path, monkeypatch):
    _, _, _, provider, changes, task = _runtime(tmp_path)
    first = changes.read(task_id=task.task_id, relative_path="file.txt")
    second = changes.read(task_id=task.task_id, relative_path="second.txt")
    workspace = provider.get_workspace(task.task_id).workspace_path

    original_commit = changes._commit_files

    def fail_after_first(capability, prepared):
        original_commit(capability, prepared[:1])
        raise RuntimeError("synthetic mid-commit failure")

    monkeypatch.setattr(changes, "_commit_files", fail_after_first)

    with pytest.raises(RuntimeError, match="synthetic mid-commit"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="patch-rollback",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=first.sha256,
                    old_text="beta",
                    new_text="changed",
                ),
                TextPatch(
                    "second.txt",
                    PatchAction.REPLACE,
                    expected_sha256=second.sha256,
                    old_text="two",
                    new_text="changed",
                ),
            ),
        )

    assert (workspace / "file.txt").read_text(encoding="utf-8") == "alpha\nbeta\n"
    assert (workspace / "second.txt").read_text(encoding="utf-8") == "one\ntwo\n"


def test_patch_replay_is_idempotent_after_state_advances(tmp_path):
    _, store, _, _, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    request = dict(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="patch-replay",
        patches=(
            TextPatch(
                "file.txt",
                PatchAction.REPLACE,
                expected_sha256=before.sha256,
                old_text="beta",
                new_text="gamma",
            ),
        ),
    )
    first = changes.apply_patch(**request)
    second = changes.apply_patch(**request)

    assert first.replayed is False
    assert second.replayed is True
    assert second.evidence_id == first.evidence_id
    assert store.get_task(task.task_id).state_version == first.task.state_version


def test_patch_rejected_outside_executing_step(tmp_path):
    _, _, engine, _, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    verifying = engine.begin_verification(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify",
    ).task

    with pytest.raises(WorkspaceChangeError, match="EXECUTING"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=verifying.state_version,
            operation_id="patch-too-late",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=before.sha256,
                    old_text="beta",
                    new_text="gamma",
                ),
            ),
        )


def test_patch_rejects_git_metadata_and_duplicate_paths(tmp_path):
    _, _, _, _, changes, task = _runtime(tmp_path)
    with pytest.raises(Exception, match="Git metadata"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="patch-git",
            patches=(TextPatch(".git/config", PatchAction.CREATE, new_text="x"),),
        )

    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    with pytest.raises(PatchValidationError, match="Duplicate"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="patch-duplicate",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=before.sha256,
                    old_text="beta",
                    new_text="x",
                ),
                TextPatch(
                    "file.txt",
                    PatchAction.DELETE,
                    expected_sha256=before.sha256,
                ),
            ),
        )


def test_crash_recovery_finalizes_fully_applied_patch(tmp_path):
    _, store, _, provider, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    patch = TextPatch(
        "file.txt",
        PatchAction.REPLACE,
        expected_sha256=before.sha256,
        old_text="beta",
        new_text="recovered",
    )
    workspace, capability = changes._workspace_access(task.task_id, require_write=True)
    prepared = changes._prepare_patch_files(workspace, capability, (patch,))
    tx = changes._create_transaction_dir(task.task_id, "crash-full")
    changes._stage_transaction(tx, prepared)
    digest = store._request_digest(
        {
            "operation_type": "workspace_apply_patch",
            "task_id": task.task_id,
            "expected_state_version": task.state_version,
            "patches": [changes._patch_dict(patch)],
        }
    )
    manifest = changes._manifest(
        task=task,
        workspace=workspace,
        step_id="S1",
        transaction_dir=tx,
        prepared=prepared,
        request_digest=digest,
    )
    changes._begin_patch_operation(
        task=task,
        operation_id="crash-full",
        request_digest=digest,
        manifest=manifest,
    )
    changes._commit_files(capability, prepared)

    restarted = WorkspaceChangeEngine(provider)
    recovered = restarted.recover_patch_operations()

    assert len(recovered) == 1
    assert recovered[0].action == "finalized"
    assert (workspace.workspace_path / "file.txt").read_text(encoding="utf-8") == (
        "alpha\nrecovered\n"
    )
    with store._connection() as db:
        row = db.execute(
            "SELECT status FROM operations WHERE operation_id = 'crash-full'"
        ).fetchone()
    assert row is not None and str(row[0]) == OperationStatus.COMPLETED.value


def test_crash_recovery_rolls_back_partial_multi_file_patch(tmp_path):
    _, store, _, provider, changes, task = _runtime(tmp_path)
    first = changes.read(task_id=task.task_id, relative_path="file.txt")
    second = changes.read(task_id=task.task_id, relative_path="second.txt")
    patches = (
        TextPatch(
            "file.txt",
            PatchAction.REPLACE,
            expected_sha256=first.sha256,
            old_text="beta",
            new_text="partial",
        ),
        TextPatch(
            "second.txt",
            PatchAction.REPLACE,
            expected_sha256=second.sha256,
            old_text="two",
            new_text="partial",
        ),
    )
    workspace, capability = changes._workspace_access(task.task_id, require_write=True)
    prepared = changes._prepare_patch_files(workspace, capability, patches)
    tx = changes._create_transaction_dir(task.task_id, "crash-partial")
    changes._stage_transaction(tx, prepared)
    digest = store._request_digest(
        {
            "operation_type": "workspace_apply_patch",
            "task_id": task.task_id,
            "expected_state_version": task.state_version,
            "patches": [changes._patch_dict(item) for item in patches],
        }
    )
    manifest = changes._manifest(
        task=task,
        workspace=workspace,
        step_id="S1",
        transaction_dir=tx,
        prepared=prepared,
        request_digest=digest,
    )
    changes._begin_patch_operation(
        task=task,
        operation_id="crash-partial",
        request_digest=digest,
        manifest=manifest,
    )
    changes._commit_files(capability, prepared[:1])

    restarted = WorkspaceChangeEngine(provider)
    recovered = restarted.recover_patch_operations()

    assert len(recovered) == 1
    assert recovered[0].action == "rolled_back"
    assert (workspace.workspace_path / "file.txt").read_text(encoding="utf-8") == (
        "alpha\nbeta\n"
    )
    assert (workspace.workspace_path / "second.txt").read_text(encoding="utf-8") == (
        "one\ntwo\n"
    )


def test_unknown_recovery_state_blocks_task_instead_of_guessing(tmp_path):
    _, store, _, provider, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    patch = TextPatch(
        "file.txt",
        PatchAction.REPLACE,
        expected_sha256=before.sha256,
        old_text="beta",
        new_text="expected",
    )
    workspace, capability = changes._workspace_access(task.task_id, require_write=True)
    prepared = changes._prepare_patch_files(workspace, capability, (patch,))
    tx = changes._create_transaction_dir(task.task_id, "crash-unknown")
    changes._stage_transaction(tx, prepared)
    digest = store._request_digest(
        {
            "operation_type": "workspace_apply_patch",
            "task_id": task.task_id,
            "expected_state_version": task.state_version,
            "patches": [changes._patch_dict(patch)],
        }
    )
    manifest = changes._manifest(
        task=task,
        workspace=workspace,
        step_id="S1",
        transaction_dir=tx,
        prepared=prepared,
        request_digest=digest,
    )
    changes._begin_patch_operation(
        task=task,
        operation_id="crash-unknown",
        request_digest=digest,
        manifest=manifest,
    )
    (workspace.workspace_path / "file.txt").write_text(
        "external unexpected content\n",
        encoding="utf-8",
    )

    recovered = changes.recover_patch_operations()
    assert recovered[0].action == "blocked"
    assert store.get_task(task.task_id).status is TaskStatus.BLOCKED


def test_diff_includes_untracked_create_content_and_status(tmp_path):
    _, _, _, _, changes, task = _runtime(tmp_path)
    result = changes.apply_patch(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="patch-untracked-diff",
        patches=(
            TextPatch(
                "created.txt",
                PatchAction.CREATE,
                new_text="new line\n",
            ),
        ),
    )

    diff = changes.diff(task_id=task.task_id)
    assert "b/created.txt" in diff.diff
    assert "+new line" in diff.diff
    assert diff.untracked_count == 1
    assert any(
        item.relative_path == "created.txt" and item.status == "untracked"
        for item in diff.changed_files
    )
    assert result.diff_sha256 == diff.diff_sha256


def test_operation_id_conflict_rejected_before_second_patch(tmp_path):
    from agent_runtime.errors import IdempotencyConflictError

    _, _, _, _, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    changes.apply_patch(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="same-op",
        patches=(
            TextPatch(
                "file.txt",
                PatchAction.REPLACE,
                expected_sha256=before.sha256,
                old_text="beta",
                new_text="first",
            ),
        ),
    )

    with pytest.raises(IdempotencyConflictError):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="same-op",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=before.sha256,
                    old_text="beta",
                    new_text="different",
                ),
            ),
        )


def test_rollback_failure_preserves_transaction_artifacts_and_blocks(tmp_path, monkeypatch):
    from agent_runtime.change_engine import PatchRecoveryRequiredError

    _, store, _, provider, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")

    def fail_commit(_capability, _prepared):
        raise RuntimeError("synthetic commit failure")

    def fail_rollback(_capability, _prepared):
        return RuntimeError("synthetic rollback failure")

    monkeypatch.setattr(changes, "_commit_files", fail_commit)
    monkeypatch.setattr(changes, "_rollback_files", fail_rollback)

    with pytest.raises(PatchRecoveryRequiredError, match="rollback"):
        changes.apply_patch(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="patch-preserve-backup",
            patches=(
                TextPatch(
                    "file.txt",
                    PatchAction.REPLACE,
                    expected_sha256=before.sha256,
                    old_text="beta",
                    new_text="changed",
                ),
            ),
        )

    tx_root = (
        provider.security.workspace_root
        / ".hostgate-transactions"
        / task.task_id
    )
    assert tx_root.exists()
    assert any(tx_root.iterdir())
    assert store.get_task(task.task_id).status is TaskStatus.BLOCKED


def test_recover_runtime_orders_patch_before_generic_task_recovery(tmp_path):
    _, store, _, provider, changes, task = _runtime(tmp_path)
    before = changes.read(task_id=task.task_id, relative_path="file.txt")
    patch = TextPatch(
        "file.txt",
        PatchAction.REPLACE,
        expected_sha256=before.sha256,
        old_text="beta",
        new_text="recovered-runtime",
    )
    workspace, capability = changes._workspace_access(task.task_id, require_write=True)
    prepared = changes._prepare_patch_files(workspace, capability, (patch,))
    tx = changes._create_transaction_dir(task.task_id, "runtime-recovery")
    changes._stage_transaction(tx, prepared)
    digest = store._request_digest(
        {
            "operation_type": "workspace_apply_patch",
            "task_id": task.task_id,
            "expected_state_version": task.state_version,
            "patches": [changes._patch_dict(patch)],
        }
    )
    manifest = changes._manifest(
        task=task,
        workspace=workspace,
        step_id="S1",
        transaction_dir=tx,
        prepared=prepared,
        request_digest=digest,
    )
    changes._begin_patch_operation(
        task=task,
        operation_id="runtime-recovery",
        request_digest=digest,
        manifest=manifest,
    )
    changes._commit_files(capability, prepared)

    recovery = changes.recover_runtime()
    assert recovery.patch_actions[0].action == "finalized"
    # Once the patch journal is reconciled, generic V1.5-A recovery still
    # conservatively blocks the interrupted EXECUTING Step.
    assert recovery.workspace_runtime.task_actions
    assert store.get_task(task.task_id).status is TaskStatus.BLOCKED
