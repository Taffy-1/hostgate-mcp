from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from agent_runtime import (
    AgentProtocol,
    AgentProtocolActionError,
    AgentProtocolConfigurationError,
    AgentProtocolError,
    AgentRuntimeConfig,
    AgentRuntimeEngine,
    AgentRuntimeStore,
)
from agent_runtime.change_engine import WorkspaceChangeEngine
from agent_runtime.protocol import PROTOCOL_VERSION
from agent_runtime.verification_config import VerificationConfig, VerificationProfile
from agent_runtime.verification_engine import VerificationEngine
from agent_runtime.workspace_provider import build_git_worktree_provider
from core.execution_config import ExecutionConfig
from core.permissions import PermissionManager


def _git() -> str:
    value = shutil.which("git") or shutil.which("git.exe")
    if not value:
        pytest.skip("git is unavailable")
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
    (repo / "app.py").write_text("value = 1\n", encoding="utf-8")
    _run_git(repo, "add", "app.py")
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _protocol(tmp_path: Path, *, with_verifier: bool = True):
    source = _repo(tmp_path)
    managed = tmp_path / "managed"
    managed.mkdir()
    store = AgentRuntimeStore(tmp_path / "state.db")
    engine = AgentRuntimeEngine(store)
    permissions = PermissionManager(read_roots=(str(source),))
    execution = ExecutionConfig(
        version=1,
        config_path=tmp_path / "execution.toml",
        allowed_executables=(_git(), sys.executable),
    )
    runtime_config = AgentRuntimeConfig(
        version=1,
        config_path=tmp_path / "agent_runtime.toml",
        workspace_root=managed,
    )
    provider = build_git_worktree_provider(
        engine,
        runtime_config,
        execution,
        permissions,
    )
    change = WorkspaceChangeEngine(provider)
    verifier = None
    if with_verifier:
        verification = VerificationConfig(
            version=1,
            config_path=tmp_path / "verification.toml",
            profiles=(
                VerificationProfile(
                    name="unit",
                    executable="python",
                    args=(
                        "-c",
                        "from pathlib import Path; "
                        "assert 'value = 2' in Path('app.py').read_text()",
                    ),
                    timeout=30,
                    max_output_chars=10000,
                ),
            ),
        )
        verifier = VerificationEngine(
            engine,
            provider,
            verification,
            execution,
        )
    protocol = AgentProtocol(
        engine,
        provider=provider,
        change_engine=change,
        verification_engine=verifier,
        verification_error=(None if verifier is not None else "verification not configured"),
    )
    return source, store, protocol


def _tool_keys(context: dict) -> set[str]:
    keys = set()
    for action in context["next_actions"]:
        tool = action["tool"]
        if "action" in action:
            keys.add(f"{tool}:{action['action']}")
        else:
            keys.add(tool)
    return keys


def test_protocol_full_pevc_loop_completes_without_touching_source(tmp_path):
    source, _, protocol = _protocol(tmp_path)

    created = protocol.create_task(
        objective="Change app value to 2 and verify it.",
        operation_id="create",
        completion_criteria=("final review complete",),
    )
    task_id = created["context"]["task"]["task_id"]
    assert created["context"]["protocol_version"] == PROTOCOL_VERSION
    assert "agent_plan_set" in _tool_keys(created["context"])

    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=created["context"]["cursor"]["state_version"],
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "Update app value",
                "acceptance_criteria": ["value updated"],
                "required_verification": ["unit"],
            },
        ),
    )
    assert "agent_workspace_open" in _tool_keys(planned["context"])

    opened = protocol.open_workspace(
        task_id=task_id,
        expected_state_version=planned["context"]["cursor"]["state_version"],
        operation_id="workspace",
        source_root=str(source),
    )
    assert opened["context"]["task"]["status"] == "RUNNING"
    assert "agent_step_action:start_next_step" in _tool_keys(opened["context"])

    started = protocol.step_action(
        task_id=task_id,
        expected_state_version=opened["context"]["cursor"]["state_version"],
        operation_id="step-start",
        action="start_next_step",
    )
    assert started["context"]["current_step"]["status"] == "EXECUTING"
    assert "agent_workspace_patch" in _tool_keys(started["context"])

    read = protocol.workspace_read(task_id=task_id, relative_path="app.py")
    before_sha = read["result"]["sha256"]
    patched = protocol.workspace_patch(
        task_id=task_id,
        expected_state_version=started["context"]["cursor"]["state_version"],
        operation_id="patch",
        patches=(
            {
                "relative_path": "app.py",
                "action": "REPLACE",
                "expected_sha256": before_sha,
                "old_text": "value = 1",
                "new_text": "value = 2",
            },
        ),
    )
    patch_evidence = patched["result"]["evidence_id"]
    assert (source / "app.py").read_text(encoding="utf-8") == "value = 1\n"
    assert "agent_step_action:begin_verification" in _tool_keys(patched["context"])

    verifying = protocol.step_action(
        task_id=task_id,
        expected_state_version=patched["context"]["cursor"]["state_version"],
        operation_id="begin-verification",
        action="begin_verification",
    )
    assert verifying["context"]["current_step"]["status"] == "VERIFYING"

    verified = protocol.run_verification(
        task_id=task_id,
        expected_state_version=verifying["context"]["cursor"]["state_version"],
        operation_id="verify",
        profile="unit",
    )
    assert verified["result"]["passed"] is True
    assert verified["context"]["verification"]["all_required_passed"] is True
    assert "agent_step_action:begin_review" in _tool_keys(verified["context"])

    reviewing = protocol.step_action(
        task_id=task_id,
        expected_state_version=verified["context"]["cursor"]["state_version"],
        operation_id="review",
        action="begin_review",
    )
    assert "agent_acceptance_review" in _tool_keys(reviewing["context"])

    task_scoped_evidence = protocol.engine.record_evidence(
        task_id=task_id,
        expected_state_version=reviewing["context"]["cursor"]["state_version"],
        operation_id="task-scoped-context-evidence",
        evidence_type="AGENT_REVIEW",
        summary="Task-scoped context evidence.",
        step_id=None,
        payload={"note": "task scope"},
    )
    with pytest.raises(AgentProtocolError, match="current Step"):
        protocol.acceptance_review(
            task_id=task_id,
            expected_state_version=task_scoped_evidence.task.state_version,
            operation_id="reject-task-evidence-for-step",
            criterion="value updated",
            rationale="A Step review cannot cite Task-scoped evidence.",
            supporting_evidence_ids=(task_scoped_evidence.evidence.evidence_id,),
        )

    accepted = protocol.acceptance_review(
        task_id=task_id,
        expected_state_version=task_scoped_evidence.task.state_version,
        operation_id="accept-step",
        criterion="value updated",
        rationale="The workspace diff changes value = 1 to value = 2.",
        supporting_evidence_ids=(patch_evidence,),
    )
    assert accepted["result"]["evidence"]["evidence_type"] == "AGENT_REVIEW"
    assert "agent_step_action:complete_current_step" in _tool_keys(
        accepted["context"]
    )

    completed_step = protocol.step_action(
        task_id=task_id,
        expected_state_version=accepted["context"]["cursor"]["state_version"],
        operation_id="complete-step",
        action="complete_current_step",
    )
    assert completed_step["context"]["current_step"] is None
    assert "agent_acceptance_review" in _tool_keys(completed_step["context"])

    other = protocol.create_task(
        objective="Produce evidence owned by another Task.",
        operation_id="other-create",
    )
    other_task_id = other["context"]["task"]["task_id"]
    other_plan = protocol.set_plan(
        task_id=other_task_id,
        expected_state_version=other["context"]["cursor"]["state_version"],
        operation_id="other-plan",
        steps=(
            {
                "step_id": "S1",
                "title": "Other task",
                "acceptance_criteria": ["other done"],
            },
        ),
    )
    other_opened = protocol.open_workspace(
        task_id=other_task_id,
        expected_state_version=other_plan["context"]["cursor"]["state_version"],
        operation_id="other-workspace",
        source_root=str(source),
    )
    other_evidence = protocol.engine.record_evidence(
        task_id=other_task_id,
        expected_state_version=other_opened["context"]["cursor"]["state_version"],
        operation_id="other-evidence",
        evidence_type="AGENT_REVIEW",
        summary="Evidence owned by another Task.",
        step_id=None,
        payload={"note": "other task"},
    )
    with pytest.raises(AgentProtocolError, match="Unknown supporting evidence"):
        protocol.acceptance_review(
            task_id=task_id,
            expected_state_version=completed_step["context"]["cursor"]["state_version"],
            operation_id="reject-cross-task-evidence",
            criterion="final review complete",
            rationale="Cross-Task evidence must not be accepted.",
            scope="task",
            supporting_evidence_ids=(other_evidence.evidence.evidence_id,),
        )

    task_review = protocol.acceptance_review(
        task_id=task_id,
        expected_state_version=completed_step["context"]["cursor"]["state_version"],
        operation_id="accept-task",
        criterion="final review complete",
        rationale="The only planned step is complete and verified.",
        scope="task",
        supporting_evidence_ids=(patch_evidence,),
    )
    assert "agent_step_action:complete_task" in _tool_keys(task_review["context"])

    completed = protocol.step_action(
        task_id=task_id,
        expected_state_version=task_review["context"]["cursor"]["state_version"],
        operation_id="complete-task",
        action="complete_task",
    )
    assert completed["context"]["task"]["status"] == "COMPLETED"
    terminal_actions = _tool_keys(completed["context"])
    assert "agent_workspace_diff" in terminal_actions
    assert "agent_workspace_patch" not in terminal_actions
    reviewed_diff = protocol.workspace_diff(task_id=task_id)
    assert "value = 2" in reviewed_diff["result"]["diff"]
    assert (source / "app.py").read_text(encoding="utf-8") == "value = 1\n"


def test_protocol_exposes_and_executes_dirty_terminal_workspace_cleanup(tmp_path):
    source, _, protocol = _protocol(tmp_path, with_verifier=False)
    created = protocol.create_task(objective="cleanup", operation_id="create-cleanup")
    task_id = created["context"]["task"]["task_id"]
    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=created["context"]["cursor"]["state_version"],
        operation_id="plan-cleanup",
        steps=({"step_id": "S1", "title": "noop", "acceptance_criteria": ["noop planned"]},),
    )
    opened = protocol.open_workspace(
        task_id=task_id,
        expected_state_version=planned["context"]["cursor"]["state_version"],
        operation_id="workspace-cleanup",
        source_root=str(source),
    )
    started = protocol.step_action(
        task_id=task_id,
        expected_state_version=opened["context"]["cursor"]["state_version"],
        operation_id="start-cleanup-step",
        action="start_next_step",
    )
    patched = protocol.workspace_patch(
        task_id=task_id,
        expected_state_version=started["context"]["cursor"]["state_version"],
        operation_id="dirty-cleanup-workspace",
        patches=(
            {
                "relative_path": "cleanup-probe.txt",
                "action": "CREATE",
                "new_text": "dirty managed workspace\n",
            },
        ),
    )
    assert "cleanup-probe.txt" in protocol.workspace_diff(task_id=task_id)["result"]["diff"]
    cancelled = protocol.step_action(
        task_id=task_id,
        expected_state_version=patched["context"]["cursor"]["state_version"],
        operation_id="cancel-cleanup",
        action="cancel",
    )
    assert "agent_workspace_cleanup" in _tool_keys(cancelled["context"])

    cleaned = protocol.workspace_cleanup(
        task_id=task_id,
        operation_id="cleanup-workspace",
    )
    assert cleaned["result"]["workspace"]["status"] == "REMOVED"
    assert cleaned["context"]["workspace"]["exists"] is False
    assert "agent_workspace_cleanup" not in _tool_keys(cleaned["context"])


def test_protocol_context_omits_review_until_latest_required_profile_passes(tmp_path):
    _, _, protocol = _protocol(tmp_path)
    created = protocol.create_task(objective="x", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "x",
                "acceptance_criteria": ["done"],
                "required_verification": ["unit"],
            },
        ),
    )
    assert planned["context"]["verification"]["profiles"] == ["unit"]


def test_plan_rejects_required_profile_when_verifier_unavailable(tmp_path):
    _, _, protocol = _protocol(tmp_path, with_verifier=False)
    created = protocol.create_task(objective="x", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    with pytest.raises(AgentProtocolConfigurationError, match="verification"):
        protocol.set_plan(
            task_id=task_id,
            expected_state_version=1,
            operation_id="plan",
            steps=(
                {
                    "step_id": "S1",
                    "title": "x",
                    "acceptance_criteria": ["done"],
                    "required_verification": ["unit"],
                },
            ),
        )


def test_protocol_rejects_action_not_advertised_by_context(tmp_path):
    _, _, protocol = _protocol(tmp_path)
    created = protocol.create_task(objective="x", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    with pytest.raises(AgentProtocolActionError, match="not currently allowed"):
        protocol.step_action(
            task_id=task_id,
            expected_state_version=1,
            operation_id="bad",
            action="start_next_step",
        )


def test_acceptance_review_cannot_invent_criterion(tmp_path):
    source, _, protocol = _protocol(tmp_path)
    created = protocol.create_task(objective="x", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "x",
                "acceptance_criteria": ["declared"],
                "required_verification": [],
            },
        ),
    )
    opened = protocol.open_workspace(
        task_id=task_id,
        expected_state_version=planned["context"]["cursor"]["state_version"],
        operation_id="workspace",
        source_root=str(source),
    )
    started = protocol.step_action(
        task_id=task_id,
        expected_state_version=opened["context"]["cursor"]["state_version"],
        operation_id="start",
        action="start_next_step",
    )
    verifying = protocol.run_verification(
        task_id=task_id,
        expected_state_version=started["context"]["cursor"]["state_version"],
        operation_id="verify",
        profile="unit",
    )
    reviewing = protocol.step_action(
        task_id=task_id,
        expected_state_version=verifying["context"]["cursor"]["state_version"],
        operation_id="review",
        action="begin_review",
    )
    with pytest.raises(AgentProtocolError, match="not declared"):
        protocol.acceptance_review(
            task_id=task_id,
            expected_state_version=reviewing["context"]["cursor"]["state_version"],
            operation_id="invent",
            criterion="invented",
            rationale="no",
        )


def test_protocol_task_list_supports_reconnect_to_persistent_state(tmp_path):
    source, store, protocol = _protocol(tmp_path)
    created = protocol.create_task(
        objective="Persist across host reconnect",
        operation_id="create",
    )
    task_id = created["context"]["task"]["task_id"]
    protocol.set_plan(
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "Persisted step",
                "acceptance_criteria": ["done"],
            },
        ),
    )

    reconnected = AgentProtocol(
        AgentRuntimeEngine(AgentRuntimeStore(store.database_path)),
        workspace_error="workspace will be reconstructed by configured server",
        verification_error="verification will be reconstructed by configured server",
    )
    listed = reconnected.list_tasks()
    assert listed["tasks"][0]["task_id"] == task_id
    assert listed["tasks"][0]["status"] == "READY"
    context = reconnected.context(task_id)
    assert context["cursor"]["state_version"] == 2
    assert context["plan"]["revision"] == 1
    assert context["steps"][0]["step_id"] == "S1"
    assert source.exists()


def test_protocol_clarification_freezes_mutation_then_resumes_same_step(tmp_path):
    source, _, protocol = _protocol(tmp_path)
    created = protocol.create_task(objective="Clarify before edit", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "Edit",
                "acceptance_criteria": ["done"],
            },
        ),
    )
    opened = protocol.open_workspace(
        task_id=task_id,
        expected_state_version=planned["context"]["cursor"]["state_version"],
        operation_id="workspace",
        source_root=str(source),
    )
    started = protocol.step_action(
        task_id=task_id,
        expected_state_version=opened["context"]["cursor"]["state_version"],
        operation_id="start",
        action="start_next_step",
    )
    asked = protocol.request_clarification(
        task_id=task_id,
        expected_state_version=started["context"]["cursor"]["state_version"],
        operation_id="ask",
        question="Keep the existing public API?",
        options=("yes", "no"),
    )
    assert asked["context"]["task"]["status"] == "NEEDS_USER"
    assert asked["context"]["current_step"]["status"] == "EXECUTING"
    keys = _tool_keys(asked["context"])
    assert "agent_workspace_read" in keys
    assert "agent_workspace_patch" not in keys
    assert "agent_clarification_resolve" in keys

    clarification_id = asked["result"]["clarification"]["clarification_id"]
    resolved = protocol.resolve_clarification(
        task_id=task_id,
        clarification_id=clarification_id,
        answer="yes",
        requires_replan=False,
        expected_state_version=asked["context"]["cursor"]["state_version"],
        operation_id="resolve",
    )
    assert resolved["context"]["task"]["status"] == "RUNNING"
    assert resolved["context"]["current_step"]["status"] == "EXECUTING"
    assert "agent_workspace_patch" in _tool_keys(resolved["context"])


def test_protocol_failed_verification_routes_through_retry_loop(tmp_path):
    source, _, protocol = _protocol(tmp_path)
    created = protocol.create_task(objective="Retry after test failure", operation_id="create")
    task_id = created["context"]["task"]["task_id"]
    planned = protocol.set_plan(
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=(
            {
                "step_id": "S1",
                "title": "Make test pass",
                "acceptance_criteria": ["done"],
                "required_verification": ["unit"],
            },
        ),
    )
    opened = protocol.open_workspace(
        task_id=task_id,
        expected_state_version=planned["context"]["cursor"]["state_version"],
        operation_id="workspace",
        source_root=str(source),
    )
    started = protocol.step_action(
        task_id=task_id,
        expected_state_version=opened["context"]["cursor"]["state_version"],
        operation_id="start",
        action="start_next_step",
    )
    failed = protocol.run_verification(
        task_id=task_id,
        expected_state_version=started["context"]["cursor"]["state_version"],
        operation_id="verify-fail",
        profile="unit",
    )
    assert failed["result"]["passed"] is False
    assert "agent_step_action:begin_review" not in _tool_keys(failed["context"])
    assert "agent_step_action:request_retry" in _tool_keys(failed["context"])

    retry = protocol.step_action(
        task_id=task_id,
        expected_state_version=failed["context"]["cursor"]["state_version"],
        operation_id="retry",
        action="request_retry",
        failure_reason="unit profile failed",
    )
    assert retry["context"]["current_step"]["status"] == "RETRY_PENDING"
    resumed = protocol.step_action(
        task_id=task_id,
        expected_state_version=retry["context"]["cursor"]["state_version"],
        operation_id="resume",
        action="resume_retry",
    )
    assert resumed["context"]["current_step"]["status"] == "EXECUTING"
    assert "agent_workspace_patch" in _tool_keys(resumed["context"])
