from __future__ import annotations

from datetime import datetime, timezone
import sqlite3

import pytest

from agent_runtime import (
    AgentRuntimeEngine,
    AgentRuntimeStore,
    ClarificationStateError,
    ClarificationStatus,
    EvidenceType,
    SCHEMA_VERSION,
    StaleStateError,
    StepSpec,
    StepStatus,
    TaskCompletionGateError,
    TaskStatus,
)
from agent_runtime.enums import OperationStatus
from agent_runtime.errors import InvalidTransitionError


def _runtime(tmp_path, *, completion_criteria=()):
    store = AgentRuntimeStore(tmp_path / "agent.db")
    engine = AgentRuntimeEngine(store)
    task = store.create_task(
        objective="Exercise lifecycle semantics",
        operation_id="create",
        completion_criteria=completion_criteria,
    ).task
    plan = engine.set_plan(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="plan",
        steps=(
            StepSpec(
                step_id="S1",
                title="Implement",
                acceptance_criteria=("implementation exists",),
                required_verification=("unit",),
            ),
            StepSpec(
                step_id="S2",
                title="Regression",
                dependencies=("S1",),
                acceptance_criteria=("regression checked",),
            ),
        ),
    )
    running = store.transition_task(
        task_id=task.task_id,
        target_status=TaskStatus.RUNNING,
        expected_state_version=plan.task.state_version,
        operation_id="run",
    ).task
    return store, engine, running


def _complete_current_step(engine, task, *, prefix: str):
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id=f"{prefix}-start",
    )
    criterion = started.step.acceptance_criteria[0]
    evidence = engine.record_evidence(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id=f"{prefix}-criterion",
        evidence_type=EvidenceType.WORKSPACE_CHANGE,
        step_id=started.step.step_id,
        summary="Acceptance evidence",
        payload={"acceptance_criteria": [criterion]},
    )
    current_task = evidence.task
    if started.step.required_verification:
        verifying = engine.begin_verification(
            task_id=task.task_id,
            expected_state_version=current_task.state_version,
            operation_id=f"{prefix}-verify",
        )
        verified = engine.record_evidence(
            task_id=task.task_id,
            expected_state_version=verifying.task.state_version,
            operation_id=f"{prefix}-verification-evidence",
            evidence_type=EvidenceType.VERIFICATION_RESULT,
            step_id=started.step.step_id,
            summary="Verification passed",
            payload={"profile": "unit", "passed": True},
        )
        reviewed = engine.begin_review(
            task_id=task.task_id,
            expected_state_version=verified.task.state_version,
            operation_id=f"{prefix}-review",
        )
    else:
        verifying = engine.begin_verification(
            task_id=task.task_id,
            expected_state_version=current_task.state_version,
            operation_id=f"{prefix}-verify",
        )
        reviewed = engine.begin_review(
            task_id=task.task_id,
            expected_state_version=verifying.task.state_version,
            operation_id=f"{prefix}-review",
        )
    return engine.complete_current_step(
        task_id=task.task_id,
        expected_state_version=reviewed.task.state_version,
        operation_id=f"{prefix}-complete",
    ).task


def test_create_task_completion_criteria_persist_across_reload(tmp_path):
    path = tmp_path / "agent.db"
    store = AgentRuntimeStore(path)
    created = store.create_task(
        objective="Persist final criteria",
        operation_id="create",
        completion_criteria=("full regression passes", "diff reviewed"),
    ).task

    assert created.completion_criteria == (
        "full regression passes",
        "diff reviewed",
    )
    assert AgentRuntimeStore(path).get_task(created.task_id) == created


def test_clarification_pauses_task_without_changing_step_state(tmp_path):
    store, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    requested = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask",
        question="Should the public API remain backward compatible?",
        options=("yes", "no"),
    )

    assert requested.task.status is TaskStatus.NEEDS_USER
    assert requested.clarification.status is ClarificationStatus.OPEN
    assert requested.clarification.step_id == "S1"
    assert engine.get_active_plan(task.task_id)[1][0].status is StepStatus.EXECUTING

    with pytest.raises(InvalidTransitionError):
        engine.begin_verification(
            task_id=task.task_id,
            expected_state_version=requested.task.state_version,
            operation_id="forbidden-while-waiting",
        )

    replay = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask",
        question="Should the public API remain backward compatible?",
        options=("yes", "no"),
    )
    assert replay.replayed is True
    assert len(engine.list_clarifications(task.task_id)) == 1


def test_resolve_clarification_resumes_same_step_without_replan(tmp_path):
    _, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    asked = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask",
        question="Keep compatibility?",
    )
    resolved = engine.resolve_clarification(
        task_id=task.task_id,
        clarification_id=asked.clarification.clarification_id,
        answer="Yes, preserve compatibility.",
        requires_replan=False,
        expected_state_version=asked.task.state_version,
        operation_id="answer",
    )

    assert resolved.task.status is TaskStatus.RUNNING
    assert resolved.task.current_step_id == "S1"
    assert resolved.clarification.status is ClarificationStatus.RESOLVED
    assert resolved.clarification.answer == "Yes, preserve compatibility."


def test_resolve_clarification_can_require_explicit_replan(tmp_path):
    _, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    asked = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask",
        question="Change implementation direction?",
    )
    resolved = engine.resolve_clarification(
        task_id=task.task_id,
        clarification_id=asked.clarification.clarification_id,
        answer="Use the alternate design.",
        requires_replan=True,
        expected_state_version=asked.task.state_version,
        operation_id="answer",
    )
    assert resolved.task.status is TaskStatus.PLANNING
    assert resolved.task.current_step_id == "S1"

    replanned = engine.set_plan(
        task_id=task.task_id,
        expected_state_version=resolved.task.state_version,
        operation_id="replan",
        reason="User changed implementation direction.",
        steps=(
            StepSpec(
                step_id="N1",
                title="Alternate design",
                acceptance_criteria=("alternate design implemented",),
            ),
        ),
    )
    assert replanned.task.status is TaskStatus.RUNNING
    assert replanned.task.current_step_id is None
    old_steps = engine.get_active_plan(task.task_id)[1]
    assert [step.step_id for step in old_steps] == ["N1"]


def test_only_one_open_clarification_is_allowed(tmp_path):
    _, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    asked = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask-1",
        question="First question?",
    )

    with pytest.raises(ClarificationStateError):
        engine.request_clarification(
            task_id=task.task_id,
            expected_state_version=asked.task.state_version,
            operation_id="ask-2",
            question="Second question?",
        )


def test_task_completion_requires_steps_and_task_level_evidence(tmp_path):
    _, engine, task = _runtime(
        tmp_path,
        completion_criteria=("full regression passes",),
    )
    task = _complete_current_step(engine, task, prefix="s1")
    task = _complete_current_step(engine, task, prefix="s2")

    with pytest.raises(TaskCompletionGateError, match="missing"):
        engine.complete_task(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="finish-too-soon",
        )

    final_evidence = engine.record_evidence(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="final-evidence",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Full regression passed",
        payload={
            "criterion": "full regression passes",
            "profile": "full",
            "passed": True,
        },
    )
    completed = engine.complete_task(
        task_id=task.task_id,
        expected_state_version=final_evidence.task.state_version,
        operation_id="finish",
    )
    assert completed.task.status is TaskStatus.COMPLETED

    replay = engine.complete_task(
        task_id=task.task_id,
        expected_state_version=final_evidence.task.state_version,
        operation_id="finish",
    )
    assert replay.replayed is True
    assert replay.task == completed.task


def test_failed_final_verification_does_not_satisfy_completion(tmp_path):
    _, engine, task = _runtime(
        tmp_path,
        completion_criteria=("full regression passes",),
    )
    task = _complete_current_step(engine, task, prefix="s1")
    task = _complete_current_step(engine, task, prefix="s2")
    failed = engine.record_evidence(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="failed-final",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Full regression failed",
        payload={
            "criterion": "full regression passes",
            "profile": "full",
            "passed": False,
        },
    )
    with pytest.raises(TaskCompletionGateError):
        engine.complete_task(
            task_id=task.task_id,
            expected_state_version=failed.task.state_version,
            operation_id="finish",
        )


def test_task_context_returns_task_coordinates_and_next_actions(tmp_path):
    _, engine, task = _runtime(tmp_path)
    context = engine.task_context(task.task_id)
    assert context.task.task_id == task.task_id
    assert context.plan is not None
    assert context.current_step is None
    assert "start_next_step" in context.next_allowed_actions
    assert context.budget_remaining["replans"] == task.budget.max_replans

    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    context = engine.task_context(task.task_id)
    assert context.current_step is not None
    assert context.current_step.step_id == "S1"
    assert "begin_verification" in context.next_allowed_actions
    assert context.task.state_version == started.task.state_version


def test_recovery_blocks_interrupted_executing_step(tmp_path):
    store, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )

    restarted_engine = AgentRuntimeEngine(AgentRuntimeStore(store.database_path))
    actions = restarted_engine.recover_interrupted_tasks()
    assert len(actions) == 1
    assert actions[0].reason_code == "recovery_required"
    recovered = store.get_task(task.task_id)
    assert recovered.status is TaskStatus.BLOCKED
    assert recovered.current_step_id == "S1"
    assert engine.get_active_plan(task.task_id)[1][0].status is StepStatus.EXECUTING
    assert restarted_engine.recover_interrupted_tasks() == ()


def test_recovery_blocks_interrupted_verification(tmp_path):
    store, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    verifying = engine.begin_verification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="verify",
    )
    actions = AgentRuntimeEngine(
        AgentRuntimeStore(store.database_path)
    ).recover_interrupted_tasks()
    assert len(actions) == 1
    assert actions[0].reason_code == "verification_interrupted"
    assert store.get_task(task.task_id).status is TaskStatus.BLOCKED
    assert verifying.step.status is StepStatus.VERIFYING


def test_recovery_keeps_reviewing_step_reviewable(tmp_path):
    store, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    evidence = engine.record_evidence(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="criterion",
        evidence_type=EvidenceType.WORKSPACE_CHANGE,
        step_id="S1",
        summary="criterion",
        payload={"criterion": "implementation exists"},
    )
    verifying = engine.begin_verification(
        task_id=task.task_id,
        expected_state_version=evidence.task.state_version,
        operation_id="verify",
    )
    verified = engine.record_evidence(
        task_id=task.task_id,
        expected_state_version=verifying.task.state_version,
        operation_id="verification-evidence",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        step_id="S1",
        summary="unit passed",
        payload={"profile": "unit", "passed": True},
    )
    reviewing = engine.begin_review(
        task_id=task.task_id,
        expected_state_version=verified.task.state_version,
        operation_id="review",
    )

    actions = AgentRuntimeEngine(
        AgentRuntimeStore(store.database_path)
    ).recover_interrupted_tasks()
    assert len(actions) == 1
    assert actions[0].reason_code == "review_recheck"
    recovered = store.get_task(task.task_id)
    assert recovered.status is TaskStatus.RUNNING
    assert recovered.state_version == reviewing.task.state_version


def test_recovery_blocks_in_progress_operation_without_replay(tmp_path):
    store, engine, task = _runtime(tmp_path)
    with sqlite3.connect(store.database_path) as db:
        db.execute(
            """
            INSERT INTO operations(
                operation_id, task_id, step_id, operation_type,
                request_digest, status, result_json, error_code,
                created_at, completed_at
            ) VALUES (?, ?, NULL, ?, ?, ?, NULL, NULL, ?, NULL)
            """,
            (
                "external-in-progress",
                task.task_id,
                "future-side-effect",
                "digest",
                OperationStatus.IN_PROGRESS.value,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        db.commit()

    actions = engine.recover_interrupted_tasks()
    assert len(actions) == 1
    assert actions[0].reason_code == "operation_reconciliation_required"
    assert store.get_task(task.task_id).status is TaskStatus.BLOCKED


def test_clarification_stale_version_is_rejected_without_partial_record(tmp_path):
    _, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    with pytest.raises(StaleStateError):
        engine.request_clarification(
            task_id=task.task_id,
            expected_state_version=started.task.state_version - 1,
            operation_id="stale-ask",
            question="Should not persist?",
        )
    assert engine.list_clarifications(task.task_id) == ()


def test_unresolved_clarification_survives_store_restart(tmp_path):
    store, engine, task = _runtime(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    asked = engine.request_clarification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="ask",
        question="Persist this question across restart?",
        reason="restart test",
    )

    restarted = AgentRuntimeEngine(AgentRuntimeStore(store.database_path))
    clarifications = restarted.list_clarifications(task.task_id, open_only=True)
    assert len(clarifications) == 1
    assert clarifications[0].clarification_id == asked.clarification.clarification_id
    assert clarifications[0].status is ClarificationStatus.OPEN
    assert restarted.task_context(task.task_id).task.status is TaskStatus.NEEDS_USER
