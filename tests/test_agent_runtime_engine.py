from __future__ import annotations

from datetime import timedelta

import pytest

from agent_runtime.engine import AgentRuntimeEngine
from agent_runtime.enums import (
    AssumptionStatus,
    EvidenceType,
    StepStatus,
    TaskStatus,
)
from agent_runtime.errors import (
    AgentRuntimeValidationError,
    BudgetExceededError,
    EvidenceGateError,
    InvalidTransitionError,
    PlanValidationError,
    StaleStateError,
)
from agent_runtime.models import StepSpec, TaskBudget
from agent_runtime.store import AgentRuntimeStore


def _runtime(tmp_path, *, budget: TaskBudget | None = None):
    store = AgentRuntimeStore(tmp_path / "agent.db")
    engine = AgentRuntimeEngine(store)
    created = store.create_task(
        objective="Implement one isolated change",
        operation_id="create",
        budget=budget,
    )
    return store, engine, created.task


def _two_step_plan():
    return (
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
    )


def _running_with_plan(tmp_path, *, budget: TaskBudget | None = None):
    store, engine, task = _runtime(tmp_path, budget=budget)
    plan = engine.set_plan(
        task_id=task.task_id,
        steps=_two_step_plan(),
        expected_state_version=task.state_version,
        operation_id="plan1",
    )
    running = store.transition_task(
        task_id=task.task_id,
        target_status=TaskStatus.RUNNING,
        expected_state_version=plan.task.state_version,
        operation_id="run",
    ).task
    return store, engine, running


def test_plan_validation_rejects_duplicate_ids(tmp_path):
    _, engine, task = _runtime(tmp_path)
    with pytest.raises(PlanValidationError, match="duplicate Step IDs"):
        engine.set_plan(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="plan",
            steps=(
                StepSpec("S1", "one", acceptance_criteria=("a",)),
                StepSpec("S1", "two", acceptance_criteria=("b",)),
            ),
        )


def test_plan_validation_rejects_missing_dependency(tmp_path):
    _, engine, task = _runtime(tmp_path)
    with pytest.raises(PlanValidationError, match="unknown Step"):
        engine.set_plan(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="plan",
            steps=(
                StepSpec(
                    "S1",
                    "one",
                    dependencies=("MISSING",),
                    acceptance_criteria=("a",),
                ),
            ),
        )


def test_plan_validation_rejects_dependency_cycle(tmp_path):
    _, engine, task = _runtime(tmp_path)
    with pytest.raises(PlanValidationError, match="cycle"):
        engine.set_plan(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="plan",
            steps=(
                StepSpec(
                    "S1",
                    "one",
                    dependencies=("S2",),
                    acceptance_criteria=("a",),
                ),
                StepSpec(
                    "S2",
                    "two",
                    dependencies=("S1",),
                    acceptance_criteria=("b",),
                ),
            ),
        )


def test_plan_validation_requires_acceptance_criteria(tmp_path):
    _, engine, task = _runtime(tmp_path)
    with pytest.raises(PlanValidationError, match="acceptance_criteria"):
        engine.set_plan(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="plan",
            steps=(StepSpec("S1", "one"),),
        )


def test_plan_validation_honors_max_steps(tmp_path):
    budget = TaskBudget(max_steps=1)
    _, engine, task = _runtime(tmp_path, budget=budget)
    with pytest.raises(PlanValidationError, match="max_steps"):
        engine.set_plan(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="plan",
            steps=_two_step_plan(),
        )


def test_initial_plan_persists_and_replays(tmp_path):
    store, engine, task = _runtime(tmp_path)
    result = engine.set_plan(
        task_id=task.task_id,
        steps=_two_step_plan(),
        expected_state_version=task.state_version,
        operation_id="plan",
        reason="initial",
    )
    assert result.task.status is TaskStatus.READY
    assert result.task.current_plan_revision == 1
    assert result.task.state_version == 2
    assert result.plan.revision == 1
    assert result.plan.is_active is True
    assert [step.status for step in result.steps] == [
        StepStatus.PENDING,
        StepStatus.PENDING,
    ]

    replay = engine.set_plan(
        task_id=task.task_id,
        steps=_two_step_plan(),
        expected_state_version=task.state_version,
        operation_id="plan",
        reason="initial",
    )
    assert replay.replayed is True
    assert replay.plan.plan_id == result.plan.plan_id
    assert replay.task.state_version == 2
    assert len(store.list_events(task.task_id)) == 2


def test_replan_increments_revision_and_supersedes_old_pending_steps(tmp_path):
    store, engine, task = _runtime(tmp_path)
    first = engine.set_plan(
        task_id=task.task_id,
        steps=_two_step_plan(),
        expected_state_version=task.state_version,
        operation_id="plan1",
    )
    second_steps = (
        StepSpec(
            "N1",
            "New approach",
            acceptance_criteria=("new approach exists",),
        ),
    )
    second = engine.set_plan(
        task_id=task.task_id,
        steps=second_steps,
        expected_state_version=first.task.state_version,
        operation_id="plan2",
        reason="new evidence",
    )
    assert second.plan.revision == 2
    assert second.task.replans_used == 1
    assert second.task.current_plan_revision == 2

    with store._connection() as db:
        old = db.execute(
            "SELECT status FROM steps WHERE task_id = ? AND plan_revision = 1 ORDER BY position",
            (task.task_id,),
        ).fetchall()
        active = db.execute(
            "SELECT revision FROM plan_revisions WHERE task_id = ? AND is_active = 1",
            (task.task_id,),
        ).fetchall()
    assert [row[0] for row in old] == ["SUPERSEDED", "SUPERSEDED"]
    assert [row[0] for row in active] == [2]
    event_types = [event.event_type.value for event in store.list_events(task.task_id)]
    assert "REPLAN_REQUESTED" in event_types
    assert "PLAN_SUPERSEDED" in event_types


def test_replan_budget_is_enforced(tmp_path):
    budget = TaskBudget(max_replans=0)
    _, engine, task = _runtime(tmp_path, budget=budget)
    first = engine.set_plan(
        task_id=task.task_id,
        steps=(StepSpec("S1", "one", acceptance_criteria=("a",)),),
        expected_state_version=task.state_version,
        operation_id="plan1",
    )
    with pytest.raises(BudgetExceededError, match="max_replans"):
        engine.set_plan(
            task_id=task.task_id,
            steps=(StepSpec("S2", "two", acceptance_criteria=("b",)),),
            expected_state_version=first.task.state_version,
            operation_id="plan2",
        )


def test_start_next_step_respects_single_current_step_and_dependencies(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    first = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start1",
    )
    assert first.step.step_id == "S1"
    assert first.step.status is StepStatus.EXECUTING
    assert first.task.current_step_id == "S1"

    with pytest.raises(AgentRuntimeValidationError, match="current Step"):
        engine.start_next_step(
            task_id=task.task_id,
            expected_state_version=first.task.state_version,
            operation_id="start-again",
        )


def test_step_completion_requires_acceptance_and_passing_verification(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    verifying = engine.begin_verification(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="verify-state",
    )

    with pytest.raises(EvidenceGateError, match="verification"):
        engine.begin_review(
            task_id=task.task_id,
            expected_state_version=verifying.task.state_version,
            operation_id="review-no-verification",
        )

    acceptance = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.PATCH_APPLIED,
        summary="Implementation exists.",
        payload={"acceptance_criteria": ["implementation exists"]},
        expected_state_version=verifying.task.state_version,
        operation_id="evidence-acceptance",
    )
    failed_verification = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Unit tests failed.",
        payload={"profile": "unit", "passed": False},
        expected_state_version=acceptance.task.state_version,
        operation_id="verification-fail",
    )
    with pytest.raises(EvidenceGateError, match="verification"):
        engine.begin_review(
            task_id=task.task_id,
            expected_state_version=failed_verification.task.state_version,
            operation_id="review-failed-verification",
        )

    passed = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Unit tests passed.",
        payload={"profile": "unit", "passed": True},
        expected_state_version=failed_verification.task.state_version,
        operation_id="verification-pass",
    )
    reviewing = engine.begin_review(
        task_id=task.task_id,
        expected_state_version=passed.task.state_version,
        operation_id="review-state",
    )
    completed = engine.complete_current_step(
        task_id=task.task_id,
        expected_state_version=reviewing.task.state_version,
        operation_id="complete",
    )
    assert completed.step.status is StepStatus.COMPLETED


def test_evidence_operation_is_idempotent(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    first = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.FILE_STATE,
        summary="Captured file state.",
        payload={"acceptance_criteria": ["implementation exists"]},
        expected_state_version=started.task.state_version,
        operation_id="evidence",
    )
    replay = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.FILE_STATE,
        summary="Captured file state.",
        payload={"acceptance_criteria": ["implementation exists"]},
        expected_state_version=started.task.state_version,
        operation_id="evidence",
    )
    assert replay.replayed is True
    assert replay.evidence.evidence_id == first.evidence.evidence_id
    assert len(engine.list_evidence(task.task_id, step_id="S1")) == 1


def test_retry_budget_blocks_after_limit(tmp_path):
    budget = TaskBudget(max_retries_per_step=1)
    _, engine, task = _running_with_plan(tmp_path, budget=budget)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    retry = engine.request_retry(
        task_id=task.task_id,
        expected_state_version=started.task.state_version,
        operation_id="retry1",
        failure_reason="first failure",
    )
    assert retry.step.status is StepStatus.RETRY_PENDING
    assert retry.step.retry_count == 1
    resumed = engine.resume_retry(
        task_id=task.task_id,
        expected_state_version=retry.task.state_version,
        operation_id="resume",
    )
    blocked = engine.request_retry(
        task_id=task.task_id,
        expected_state_version=resumed.task.state_version,
        operation_id="retry2",
        failure_reason="second failure",
    )
    assert blocked.task.status is TaskStatus.BLOCKED
    assert blocked.task.status_reason_code == "retry_budget_exhausted"
    assert blocked.step.status is StepStatus.EXECUTING
    assert blocked.step.retry_count == 1


def test_revoked_current_step_assumption_forces_retry(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    recorded = engine.record_assumption(
        task_id=task.task_id,
        step_id="S1",
        summary="Existing API remains stable.",
        expected_state_version=started.task.state_version,
        operation_id="assume",
    )
    revoked = engine.update_assumption(
        task_id=task.task_id,
        assumption_id=recorded.assumption.assumption_id,
        target_status=AssumptionStatus.REVOKED,
        expected_state_version=recorded.task.state_version,
        operation_id="revoke",
    )
    assert revoked.assumption.status is AssumptionStatus.REVOKED
    _, steps = engine.get_active_plan(task.task_id)
    s1 = next(step for step in steps if step.step_id == "S1")
    assert s1.status is StepStatus.RETRY_PENDING
    assert s1.retry_count == 1


def test_assumption_terminal_transition_is_rejected(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    recorded = engine.record_assumption(
        task_id=task.task_id,
        summary="Assume one thing.",
        expected_state_version=started.task.state_version,
        operation_id="assume",
    )
    confirmed = engine.update_assumption(
        task_id=task.task_id,
        assumption_id=recorded.assumption.assumption_id,
        target_status=AssumptionStatus.CONFIRMED,
        expected_state_version=recorded.task.state_version,
        operation_id="confirm",
    )
    revoked = engine.update_assumption(
        task_id=task.task_id,
        assumption_id=confirmed.assumption.assumption_id,
        target_status=AssumptionStatus.REVOKED,
        expected_state_version=confirmed.task.state_version,
        operation_id="revoke",
    )
    with pytest.raises(InvalidTransitionError):
        engine.update_assumption(
            task_id=task.task_id,
            assumption_id=revoked.assumption.assumption_id,
            target_status=AssumptionStatus.CONFIRMED,
            expected_state_version=revoked.task.state_version,
            operation_id="invalid",
        )


def test_tool_call_budget_allows_limit_then_blocks_next_call(tmp_path):
    budget = TaskBudget(max_tool_calls=1)
    _, engine, task = _running_with_plan(tmp_path, budget=budget)
    now = task.created_at + timedelta(seconds=1)
    first = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="call1",
        now=now,
    )
    assert first.allowed is True
    assert first.task.tool_calls_used == 1

    second_now = now + timedelta(seconds=1)
    second = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=first.task.state_version,
        operation_id="call2",
        now=second_now,
    )
    assert second.allowed is False
    assert second.reason_code == "tool_call_budget_exhausted"
    assert second.task.status is TaskStatus.BLOCKED
    assert second.task.tool_calls_used == 1

    replay = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=first.task.state_version,
        operation_id="call2",
        now=second_now,
    )
    assert replay.replayed is True
    assert replay.allowed is False


def test_execution_time_budget_blocks_before_consuming_tool_call(tmp_path):
    budget = TaskBudget(max_execution_time_seconds=10)
    _, engine, task = _running_with_plan(tmp_path, budget=budget)
    result = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="late",
        now=task.created_at + timedelta(seconds=10),
    )
    assert result.allowed is False
    assert result.reason_code == "execution_time_budget_exhausted"
    assert result.task.tool_calls_used == 0
    assert result.task.status is TaskStatus.BLOCKED


def test_engine_mutation_rejects_stale_state(tmp_path):
    _, engine, task = _running_with_plan(tmp_path)
    started = engine.start_next_step(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="start",
    )
    with pytest.raises(StaleStateError):
        engine.begin_verification(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="stale",
        )
    assert started.step.status is StepStatus.EXECUTING


def test_tool_call_replay_ignores_internal_time_sampling(tmp_path):
    budget = TaskBudget(max_tool_calls=2)
    _, engine, task = _running_with_plan(tmp_path, budget=budget)
    first_now = task.created_at + timedelta(seconds=1)
    first = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="same-call",
        now=first_now,
    )
    replay = engine.consume_tool_call(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="same-call",
        now=first_now + timedelta(seconds=100),
    )
    assert first.allowed is True
    assert replay.replayed is True
    assert replay.task.state_version == first.task.state_version
    assert replay.task.tool_calls_used == 1


def test_failed_step_completion_is_transactionally_clean(tmp_path):
    store, engine, task = _running_with_plan(tmp_path)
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
    passed = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Unit passed.",
        payload={"profile": "unit", "passed": True},
        expected_state_version=verifying.task.state_version,
        operation_id="verification-pass-before-review",
    )
    reviewing = engine.begin_review(
        task_id=task.task_id,
        expected_state_version=passed.task.state_version,
        operation_id="review",
    )
    events_before = len(store.list_events(task.task_id))
    with store._connection() as db:
        operations_before = db.execute(
            "SELECT COUNT(*) FROM operations WHERE task_id = ?",
            (task.task_id,),
        ).fetchone()[0]

    with pytest.raises(EvidenceGateError):
        engine.complete_current_step(
            task_id=task.task_id,
            expected_state_version=reviewing.task.state_version,
            operation_id="complete-invalid",
        )

    current = store.get_task(task.task_id)
    assert current.state_version == reviewing.task.state_version
    assert len(store.list_events(task.task_id)) == events_before
    with store._connection() as db:
        operations_after = db.execute(
            "SELECT COUNT(*) FROM operations WHERE task_id = ?",
            (task.task_id,),
        ).fetchone()[0]
    assert operations_after == operations_before


def test_replan_preserves_completed_step_history(tmp_path):
    store, engine, task = _running_with_plan(tmp_path)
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
    passed = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.VERIFICATION_RESULT,
        summary="Unit passed.",
        payload={"profile": "unit", "passed": True},
        expected_state_version=verifying.task.state_version,
        operation_id="pass",
    )
    reviewing = engine.begin_review(
        task_id=task.task_id,
        expected_state_version=passed.task.state_version,
        operation_id="review",
    )
    acceptance = engine.record_evidence(
        task_id=task.task_id,
        step_id="S1",
        evidence_type=EvidenceType.FILE_STATE,
        summary="Implementation exists.",
        payload={"acceptance_criteria": ["implementation exists"]},
        expected_state_version=reviewing.task.state_version,
        operation_id="accept",
    )
    completed = engine.complete_current_step(
        task_id=task.task_id,
        expected_state_version=acceptance.task.state_version,
        operation_id="complete",
    )
    replanned = engine.set_plan(
        task_id=task.task_id,
        steps=(
            StepSpec(
                "N1",
                "Continue with new approach",
                acceptance_criteria=("new approach checked",),
            ),
        ),
        expected_state_version=completed.task.state_version,
        operation_id="replan",
        reason="scope changed",
    )
    assert replanned.plan.revision == 2
    with store._connection() as db:
        old_rows = db.execute(
            """
            SELECT step_id, status FROM steps
            WHERE task_id = ? AND plan_revision = 1
            ORDER BY position
            """,
            (task.task_id,),
        ).fetchall()
    assert [(row[0], row[1]) for row in old_rows] == [
        ("S1", "COMPLETED"),
        ("S2", "SUPERSEDED"),
    ]


def test_evidence_for_unknown_active_step_is_rejected_without_state_change(tmp_path):
    store, engine, task = _running_with_plan(tmp_path)
    before = store.get_task(task.task_id)
    with pytest.raises(Exception) as exc_info:
        engine.record_evidence(
            task_id=task.task_id,
            step_id="NOPE",
            evidence_type=EvidenceType.FILE_STATE,
            summary="bad",
            expected_state_version=before.state_version,
            operation_id="bad-evidence",
        )
    assert "Step not found" in str(exc_info.value)
    after = store.get_task(task.task_id)
    assert after.state_version == before.state_version


def test_concurrent_replan_accepts_one_writer_and_rejects_stale_writer(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    store, engine, task = _runtime(tmp_path)
    first = engine.set_plan(
        task_id=task.task_id,
        steps=(StepSpec("S1", "one", acceptance_criteria=("a",)),),
        expected_state_version=task.state_version,
        operation_id="plan1",
    )
    barrier = Barrier(2)

    def worker(name: str):
        barrier.wait()
        try:
            return engine.set_plan(
                task_id=task.task_id,
                steps=(
                    StepSpec(
                        name,
                        name,
                        acceptance_criteria=(f"{name}-done",),
                    ),
                ),
                expected_state_version=first.task.state_version,
                operation_id=f"replan-{name}",
                reason=name,
            )
        except StaleStateError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, ("A", "B")))

    successes = [value for value in results if not isinstance(value, Exception)]
    stale = [value for value in results if isinstance(value, StaleStateError)]
    assert len(successes) == 1
    assert len(stale) == 1
    current = store.get_task(task.task_id)
    assert current.current_plan_revision == 2
    assert current.replans_used == 1
