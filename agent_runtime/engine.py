from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Iterable, Mapping
from uuid import uuid4

from .enums import (
    AssumptionStatus,
    EventType,
    EvidenceType,
    OperationStatus,
    StepStatus,
    TaskStatus,
)
from .errors import (
    AgentRuntimeDatabaseError,
    AgentRuntimeValidationError,
    AssumptionNotFoundError,
    BudgetExceededError,
    EvidenceGateError,
    IdempotencyConflictError,
    InvalidTransitionError,
    OperationInProgressError,
    OperationPreviouslyFailedError,
    PlanValidationError,
    StaleStateError,
    StepNotFoundError,
    TaskNotFoundError,
)
from .lifecycle import AgentLifecycleMixin
from .models import (
    AssumptionMutationResult,
    AssumptionRecord,
    BudgetCheckResult,
    EvidenceMutationResult,
    EvidenceRecord,
    PlanMutationResult,
    PlanRecord,
    StepMutationResult,
    StepRecord,
    StepSpec,
    TaskRecord,
)
from .planning import normalize_plan_steps
from .store import AgentRuntimeStore
from .transitions import validate_step_transition


SET_PLAN_OPERATION = "task_set_plan"
START_NEXT_STEP_OPERATION = "step_start_next"
STEP_TRANSITION_OPERATION = "step_transition"
STEP_RETRY_OPERATION = "step_retry"
STEP_COMPLETE_OPERATION = "step_complete"
RECORD_EVIDENCE_OPERATION = "evidence_record"
RECORD_ASSUMPTION_OPERATION = "assumption_record"
UPDATE_ASSUMPTION_OPERATION = "assumption_update"
CONSUME_TOOL_CALL_OPERATION = "budget_consume_tool_call"


class AgentRuntimeEngine(AgentLifecycleMixin):
    """Semantic V1.5-A state engine layered on AgentRuntimeStore.

    The Store owns SQLite infrastructure and Task-level structural state.
    This Engine owns Plan/Step/Assumption/Evidence and budget semantics.
    No MCP, workspace, process execution or GUI behavior lives here.
    """

    def __init__(self, store: AgentRuntimeStore) -> None:
        if not isinstance(store, AgentRuntimeStore):
            raise TypeError("store must be an AgentRuntimeStore.")
        self.store = store

    # ------------------------------------------------------------------
    # Plan revisions
    # ------------------------------------------------------------------

    def set_plan(
        self,
        *,
        task_id: str,
        steps: Iterable[StepSpec],
        expected_state_version: int,
        operation_id: str,
        reason: str | None = None,
        change_summary: Mapping[str, Any] | None = None,
    ) -> PlanMutationResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        reason_value = self.store._validate_optional_text(
            reason,
            field="reason",
            max_chars=4000,
        )
        summary_value = (
            dict(change_summary)
            if change_summary is not None
            else None
        )

        snapshot = self.store.get_task(task_value)
        normalized_steps = normalize_plan_steps(
            tuple(steps),
            max_steps=snapshot.budget.max_steps,
        )
        request = {
            "operation_type": SET_PLAN_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
            "reason": reason_value,
            "change_summary": summary_value,
            "steps": [self._step_spec_dict(step) for step in normalized_steps],
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=SET_PLAN_OPERATION,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._plan_result_from_payload(
                    replay_payload,
                    operation_value,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)

            is_initial = task.current_plan_revision is None
            if is_initial:
                if task.status is not TaskStatus.DRAFT:
                    raise InvalidTransitionError(
                        entity="task plan",
                        current=task.status.value,
                        target="READY",
                    )
                revision = 1
                replans_used = task.replans_used
                final_status = TaskStatus.READY
            else:
                if task.status not in {
                    TaskStatus.READY,
                    TaskStatus.RUNNING,
                    TaskStatus.NEEDS_USER,
                    TaskStatus.PLANNING,
                    TaskStatus.BLOCKED,
                }:
                    raise InvalidTransitionError(
                        entity="task replan",
                        current=task.status.value,
                        target="PLANNING",
                    )
                if task.replans_used >= task.budget.max_replans:
                    raise BudgetExceededError(
                        "max_replans",
                        task.replans_used,
                        task.budget.max_replans,
                    )
                revision = int(task.current_plan_revision) + 1
                replans_used = task.replans_used + 1
                final_status = (
                    TaskStatus.RUNNING
                    if (
                        task.current_step_id is not None
                        or task.status in {
                            TaskStatus.RUNNING,
                            TaskStatus.NEEDS_USER,
                        }
                    )
                    else TaskStatus.READY
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    event_type=EventType.REPLAN_REQUESTED,
                    summary="Task replan requested.",
                    metadata={
                        "from_revision": task.current_plan_revision,
                        "to_revision": revision,
                    },
                )
                db.execute(
                    """
                    UPDATE plan_revisions
                    SET is_active = 0
                    WHERE task_id = ? AND is_active = 1
                    """,
                    (task_value,),
                )
                db.execute(
                    """
                    UPDATE steps
                    SET status = ?, updated_at = ?
                    WHERE task_id = ?
                      AND plan_revision = ?
                      AND status NOT IN (?, ?, ?)
                    """,
                    (
                        StepStatus.SUPERSEDED.value,
                        self._utc_now().isoformat(),
                        task_value,
                        task.current_plan_revision,
                        StepStatus.COMPLETED.value,
                        StepStatus.FAILED.value,
                        StepStatus.SUPERSEDED.value,
                    ),
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    event_type=EventType.PLAN_SUPERSEDED,
                    summary="Previous Plan revision superseded.",
                    metadata={"revision": task.current_plan_revision},
                )

            now = self._utc_now()
            plan_id = f"plan_{uuid4().hex}"
            db.execute(
                """
                INSERT INTO plan_revisions(
                    task_id, revision, plan_id, reason,
                    change_summary_json, is_active, created_at
                ) VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    task_value,
                    revision,
                    plan_id,
                    reason_value,
                    (
                        self.store._canonical_json(summary_value)
                        if summary_value is not None
                        else None
                    ),
                    now.isoformat(),
                ),
            )
            for position, step in enumerate(normalized_steps):
                db.execute(
                    """
                    INSERT INTO steps(
                        task_id, plan_revision, step_id, position,
                        title, intent, status, dependencies_json,
                        acceptance_criteria_json,
                        required_verification_json,
                        retry_count, last_failure_reason,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)
                    """,
                    (
                        task_value,
                        revision,
                        step.step_id,
                        position,
                        step.title,
                        step.intent,
                        StepStatus.PENDING.value,
                        self.store._canonical_json(list(step.dependencies)),
                        self.store._canonical_json(
                            list(step.acceptance_criteria)
                        ),
                        self.store._canonical_json(
                            list(step.required_verification)
                        ),
                        now.isoformat(),
                        now.isoformat(),
                    ),
                )

            next_version = task.state_version + 1
            db.execute(
                """
                UPDATE tasks
                SET status = ?, state_version = ?,
                    current_plan_revision = ?, current_step_id = NULL,
                    replans_used = ?, status_reason_code = NULL,
                    status_summary = ?, updated_at = ?
                WHERE task_id = ? AND state_version = ?
                """,
                (
                    final_status.value,
                    next_version,
                    revision,
                    replans_used,
                    (
                        "Initial Plan accepted."
                        if is_initial
                        else "Revised Plan accepted."
                    ),
                    now.isoformat(),
                    task_value,
                    expected,
                ),
            )
            updated = self._task_locked(db, task_value)
            plan = self._plan_locked(db, task_value, revision)
            step_records = self._steps_locked(db, task_value, revision)
            self.store._insert_event(
                db,
                task_id=task_value,
                event_type=EventType.PLAN_REVISION_ACCEPTED,
                summary=(
                    "Initial Plan revision accepted."
                    if is_initial
                    else "Revised Plan revision accepted."
                ),
                metadata={
                    "revision": revision,
                    "plan_id": plan_id,
                    "step_count": len(step_records),
                    "state_version": updated.state_version,
                },
            )
            payload = self._plan_payload(updated, plan, step_records)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                operation_type=SET_PLAN_OPERATION,
                request_digest=digest,
                payload=payload,
            )
            return PlanMutationResult(
                task=updated,
                plan=plan,
                steps=step_records,
                operation_id=operation_value,
                replayed=False,
            )

    def get_active_plan(
        self,
        task_id: str,
    ) -> tuple[PlanRecord, tuple[StepRecord, ...]]:
        task_value = self.store._validate_task_id(task_id)
        task = self.store.get_task(task_value)
        if task.current_plan_revision is None:
            raise PlanValidationError("Task has no active Plan.")
        with self.store._connection() as db:
            plan = self._plan_locked(
                db,
                task_value,
                task.current_plan_revision,
            )
            steps = self._steps_locked(
                db,
                task_value,
                task.current_plan_revision,
            )
        return plan, steps

    # ------------------------------------------------------------------
    # Step lifecycle
    # ------------------------------------------------------------------

    def start_next_step(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> StepMutationResult:
        return self._step_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            operation_type=START_NEXT_STEP_OPERATION,
            mode="start_next",
        )

    def begin_verification(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> StepMutationResult:
        return self._step_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            operation_type=STEP_TRANSITION_OPERATION,
            mode="transition",
            target_status=StepStatus.VERIFYING,
        )

    def begin_review(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> StepMutationResult:
        return self._step_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            operation_type=STEP_TRANSITION_OPERATION,
            mode="transition",
            target_status=StepStatus.REVIEWING,
        )

    def resume_retry(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> StepMutationResult:
        return self._step_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            operation_type=STEP_TRANSITION_OPERATION,
            mode="transition",
            target_status=StepStatus.EXECUTING,
        )

    def request_retry(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        failure_reason: str,
    ) -> StepMutationResult:
        return self._step_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            operation_type=STEP_RETRY_OPERATION,
            mode="retry",
            failure_reason=self.store._validate_text(
                failure_reason,
                field="failure_reason",
                max_chars=4000,
            ),
        )

    def complete_current_step(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> StepMutationResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        request = {
            "operation_type": STEP_COMPLETE_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=STEP_COMPLETE_OPERATION,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._step_result_from_payload(
                    replay_payload,
                    operation_value,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            self._require_running(task)
            step = self._current_step_locked(db, task)
            if step.status is not StepStatus.REVIEWING:
                raise InvalidTransitionError(
                    entity="step",
                    current=step.status.value,
                    target=StepStatus.COMPLETED.value,
                )
            self._validate_step_evidence_gate(db, step)

            now = self._utc_now()
            db.execute(
                """
                UPDATE steps
                SET status = ?, updated_at = ?
                WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                """,
                (
                    StepStatus.COMPLETED.value,
                    now.isoformat(),
                    step.task_id,
                    step.plan_revision,
                    step.step_id,
                ),
            )
            updated_task = self._bump_task_locked(
                db,
                task,
                current_step_id=None,
                status_summary=f"Step completed: {step.step_id}.",
            )
            updated_step = self._step_locked(
                db,
                step.task_id,
                step.plan_revision,
                step.step_id,
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=step.step_id,
                event_type=EventType.STEP_COMPLETED,
                summary=f"Step completed: {step.step_id}.",
                metadata={
                    "state_version": updated_task.state_version,
                    "plan_revision": step.plan_revision,
                },
            )
            payload = self._step_payload(updated_task, updated_step)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=step.step_id,
                operation_type=STEP_COMPLETE_OPERATION,
                request_digest=digest,
                payload=payload,
            )
            return StepMutationResult(
                task=updated_task,
                step=updated_step,
                operation_id=operation_value,
                replayed=False,
            )

    # ------------------------------------------------------------------
    # Evidence
    # ------------------------------------------------------------------

    def record_evidence(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        evidence_type: EvidenceType | str,
        summary: str,
        step_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        digest: str | None = None,
    ) -> EvidenceMutationResult:
        """Persist trusted evidence produced by a HostGate subsystem.

        This is an internal semantic API, not a future model-facing MCP
        tool. A model must not be able to manufacture passing verification
        or acceptance evidence by calling this generic method directly.
        Workspace mutation, verifier, policy and user-decision adapters are
        responsible for creating evidence after the underlying fact exists.
        """
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        type_value = self._coerce_evidence_type(evidence_type)
        summary_value = self.store._validate_text(
            summary,
            field="evidence.summary",
            max_chars=4000,
        )
        step_value = (
            self.store._validate_text(
                step_id,
                field="step_id",
                max_chars=120,
            )
            if step_id is not None
            else None
        )
        digest_value = self.store._validate_optional_text(
            digest,
            field="evidence.digest",
            max_chars=256,
        )
        payload_value = dict(payload) if payload is not None else None
        request = {
            "operation_type": RECORD_EVIDENCE_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
            "evidence_type": type_value.value,
            "summary": summary_value,
            "step_id": step_value,
            "payload": payload_value,
            "digest": digest_value,
        }
        request_digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=RECORD_EVIDENCE_OPERATION,
                request_digest=request_digest,
            )
            if replay_payload is not None:
                return self._evidence_result_from_payload(
                    replay_payload,
                    operation_value,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            self._require_running(task)
            if step_value is not None:
                if task.current_plan_revision is None:
                    raise PlanValidationError("Task has no active Plan.")
                self._step_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                    step_value,
                )

            now = self._utc_now()
            evidence = EvidenceRecord(
                evidence_id=f"evidence_{uuid4().hex}",
                task_id=task_value,
                step_id=step_value,
                evidence_type=type_value,
                summary=summary_value,
                payload=payload_value,
                digest=digest_value,
                created_at=now,
            )
            db.execute(
                """
                INSERT INTO evidence(
                    evidence_id, task_id, step_id, type, summary,
                    payload_json, digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.evidence_id,
                    evidence.task_id,
                    evidence.step_id,
                    evidence.evidence_type.value,
                    evidence.summary,
                    (
                        self.store._canonical_json(payload_value)
                        if payload_value is not None
                        else None
                    ),
                    evidence.digest,
                    evidence.created_at.isoformat(),
                ),
            )
            updated_task = self._bump_task_locked(
                db,
                task,
                status_summary="Evidence recorded.",
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=step_value,
                event_type=EventType.EVIDENCE_RECORDED,
                summary=summary_value,
                evidence_id=evidence.evidence_id,
                metadata={
                    "evidence_type": type_value.value,
                    "state_version": updated_task.state_version,
                },
            )
            payload_result = self._evidence_payload(updated_task, evidence)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=step_value,
                operation_type=RECORD_EVIDENCE_OPERATION,
                request_digest=request_digest,
                payload=payload_result,
            )
            return EvidenceMutationResult(
                task=updated_task,
                evidence=evidence,
                operation_id=operation_value,
                replayed=False,
            )

    def list_evidence(
        self,
        task_id: str,
        *,
        step_id: str | None = None,
    ) -> tuple[EvidenceRecord, ...]:
        task_value = self.store._validate_task_id(task_id)
        with self.store._connection() as db:
            self._task_locked(db, task_value)
            if step_id is None:
                rows = db.execute(
                    "SELECT * FROM evidence WHERE task_id = ? ORDER BY created_at",
                    (task_value,),
                ).fetchall()
            else:
                rows = db.execute(
                    """
                    SELECT * FROM evidence
                    WHERE task_id = ? AND step_id = ?
                    ORDER BY created_at
                    """,
                    (task_value, step_id),
                ).fetchall()
        return tuple(self._evidence_from_row(row) for row in rows)

    # ------------------------------------------------------------------
    # Assumptions
    # ------------------------------------------------------------------

    def record_assumption(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        summary: str,
        reason: str | None = None,
        step_id: str | None = None,
    ) -> AssumptionMutationResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        summary_value = self.store._validate_text(
            summary,
            field="assumption.summary",
            max_chars=4000,
        )
        reason_value = self.store._validate_optional_text(
            reason,
            field="assumption.reason",
            max_chars=4000,
        )
        step_value = (
            self.store._validate_text(
                step_id,
                field="step_id",
                max_chars=120,
            )
            if step_id is not None
            else None
        )
        request = {
            "operation_type": RECORD_ASSUMPTION_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
            "summary": summary_value,
            "reason": reason_value,
            "step_id": step_value,
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=RECORD_ASSUMPTION_OPERATION,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._assumption_result_from_payload(
                    replay_payload,
                    operation_value,
                )
            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            self._require_running(task)
            if step_value is not None:
                if task.current_plan_revision is None:
                    raise PlanValidationError("Task has no active Plan.")
                self._step_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                    step_value,
                )
            now = self._utc_now()
            assumption = AssumptionRecord(
                assumption_id=f"assumption_{uuid4().hex}",
                task_id=task_value,
                step_id=step_value,
                status=AssumptionStatus.ACTIVE,
                summary=summary_value,
                reason=reason_value,
                created_at=now,
                updated_at=now,
            )
            db.execute(
                """
                INSERT INTO assumptions(
                    assumption_id, task_id, step_id, status,
                    summary, reason, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    assumption.assumption_id,
                    assumption.task_id,
                    assumption.step_id,
                    assumption.status.value,
                    assumption.summary,
                    assumption.reason,
                    assumption.created_at.isoformat(),
                    assumption.updated_at.isoformat(),
                ),
            )
            updated_task = self._bump_task_locked(
                db,
                task,
                status_summary="Assumption recorded.",
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=step_value,
                event_type=EventType.ASSUMPTION_RECORDED,
                summary=summary_value,
                metadata={
                    "assumption_id": assumption.assumption_id,
                    "state_version": updated_task.state_version,
                },
            )
            payload = self._assumption_payload(updated_task, assumption)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=step_value,
                operation_type=RECORD_ASSUMPTION_OPERATION,
                request_digest=digest,
                payload=payload,
            )
            return AssumptionMutationResult(
                task=updated_task,
                assumption=assumption,
                operation_id=operation_value,
                replayed=False,
            )

    def update_assumption(
        self,
        *,
        task_id: str,
        assumption_id: str,
        target_status: AssumptionStatus | str,
        expected_state_version: int,
        operation_id: str,
    ) -> AssumptionMutationResult:
        task_value = self.store._validate_task_id(task_id)
        assumption_value = self.store._validate_text(
            assumption_id,
            field="assumption_id",
            max_chars=200,
        )
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        target = self._coerce_assumption_status(target_status)
        request = {
            "operation_type": UPDATE_ASSUMPTION_OPERATION,
            "task_id": task_value,
            "assumption_id": assumption_value,
            "target_status": target.value,
            "expected_state_version": expected,
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=UPDATE_ASSUMPTION_OPERATION,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._assumption_result_from_payload(
                    replay_payload,
                    operation_value,
                )
            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            assumption = self._assumption_locked(
                db,
                task_value,
                assumption_value,
            )
            self._validate_assumption_transition(assumption.status, target)
            now = self._utc_now()
            db.execute(
                """
                UPDATE assumptions
                SET status = ?, updated_at = ?
                WHERE assumption_id = ?
                """,
                (target.value, now.isoformat(), assumption_value),
            )

            status_override: TaskStatus | None = None
            summary = f"Assumption changed to {target.value}."
            if (
                target is AssumptionStatus.REVOKED
                and assumption.step_id is not None
                and task.current_step_id == assumption.step_id
                and task.current_plan_revision is not None
                and task.status is TaskStatus.RUNNING
            ):
                step = self._step_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                    assumption.step_id,
                )
                if step.status in {
                    StepStatus.EXECUTING,
                    StepStatus.VERIFYING,
                    StepStatus.REVIEWING,
                }:
                    if step.retry_count < task.budget.max_retries_per_step:
                        db.execute(
                            """
                            UPDATE steps
                            SET status = ?, retry_count = retry_count + 1,
                                last_failure_reason = ?, updated_at = ?
                            WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                            """,
                            (
                                StepStatus.RETRY_PENDING.value,
                                "assumption_revoked",
                                now.isoformat(),
                                task_value,
                                task.current_plan_revision,
                                assumption.step_id,
                            ),
                        )
                        self.store._insert_event(
                            db,
                            task_id=task_value,
                            step_id=assumption.step_id,
                            event_type=EventType.STEP_RETRY,
                            summary="Current Step requires retry because an assumption was revoked.",
                            reason_code="assumption_revoked",
                        )
                    else:
                        status_override = TaskStatus.BLOCKED
                        summary = "Task blocked after revoked assumption exhausted retry budget."

            updated_task = self._bump_task_locked(
                db,
                task,
                status=(status_override or task.status),
                status_reason_code=(
                    "retry_budget_exhausted"
                    if status_override is TaskStatus.BLOCKED
                    else task.status_reason_code
                ),
                status_summary=summary,
            )
            updated_assumption = self._assumption_locked(
                db,
                task_value,
                assumption_value,
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=assumption.step_id,
                event_type=EventType.ASSUMPTION_UPDATED,
                summary=summary,
                metadata={
                    "assumption_id": assumption_value,
                    "from_status": assumption.status.value,
                    "to_status": target.value,
                    "state_version": updated_task.state_version,
                },
            )
            payload = self._assumption_payload(
                updated_task,
                updated_assumption,
            )
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=assumption.step_id,
                operation_type=UPDATE_ASSUMPTION_OPERATION,
                request_digest=digest,
                payload=payload,
            )
            return AssumptionMutationResult(
                task=updated_task,
                assumption=updated_assumption,
                operation_id=operation_value,
                replayed=False,
            )

    def list_assumptions(
        self,
        task_id: str,
    ) -> tuple[AssumptionRecord, ...]:
        task_value = self.store._validate_task_id(task_id)
        with self.store._connection() as db:
            self._task_locked(db, task_value)
            rows = db.execute(
                "SELECT * FROM assumptions WHERE task_id = ? ORDER BY created_at",
                (task_value,),
            ).fetchall()
        return tuple(self._assumption_from_row(row) for row in rows)

    # ------------------------------------------------------------------
    # Budget preflight
    # ------------------------------------------------------------------

    def consume_tool_call(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        now: datetime | None = None,
    ) -> BudgetCheckResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        now_value = now or self._utc_now()
        if now_value.tzinfo is None:
            raise AgentRuntimeValidationError("now must be timezone-aware.")
        # `now` is an internal observation used for the time-budget
        # decision, not part of the caller's semantic request. Excluding
        # it from the digest lets transport retries replay the original
        # result even when wall-clock time has advanced.
        request = {
            "operation_type": CONSUME_TOOL_CALL_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=CONSUME_TOOL_CALL_OPERATION,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._budget_result_from_payload(
                    replay_payload,
                    operation_value,
                )
            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            self._require_running(task)

            elapsed = max(
                0.0,
                (now_value - task.created_at).total_seconds(),
            )
            reason_code: str | None = None
            allowed = True
            used = task.tool_calls_used
            status = task.status
            if elapsed >= task.budget.max_execution_time_seconds:
                allowed = False
                reason_code = "execution_time_budget_exhausted"
                status = TaskStatus.BLOCKED
            elif used >= task.budget.max_tool_calls:
                allowed = False
                reason_code = "tool_call_budget_exhausted"
                status = TaskStatus.BLOCKED
            else:
                used += 1

            updated_task = self._bump_task_locked(
                db,
                task,
                status=status,
                tool_calls_used=used,
                status_reason_code=(reason_code or task.status_reason_code),
                status_summary=(
                    "Tool-call budget consumed."
                    if allowed
                    else "Task blocked by budget preflight."
                ),
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                event_type=(
                    EventType.BUDGET_CONSUMED
                    if allowed
                    else EventType.TASK_BLOCKED
                ),
                summary=(
                    "Tool-call budget consumed."
                    if allowed
                    else "Task blocked by budget preflight."
                ),
                reason_code=reason_code,
                metadata={
                    "allowed": allowed,
                    "tool_calls_used": updated_task.tool_calls_used,
                    "max_tool_calls": task.budget.max_tool_calls,
                    "elapsed_seconds": elapsed,
                    "max_execution_time_seconds": (
                        task.budget.max_execution_time_seconds
                    ),
                    "state_version": updated_task.state_version,
                },
            )
            payload = {
                "task": updated_task.to_dict(),
                "allowed": allowed,
                "reason_code": reason_code,
            }
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                operation_type=CONSUME_TOOL_CALL_OPERATION,
                request_digest=digest,
                payload=payload,
            )
            return BudgetCheckResult(
                task=updated_task,
                allowed=allowed,
                reason_code=reason_code,
                operation_id=operation_value,
                replayed=False,
            )

    # ------------------------------------------------------------------
    # Internal Step operation
    # ------------------------------------------------------------------

    def _step_operation(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        operation_type: str,
        mode: str,
        target_status: StepStatus | None = None,
        failure_reason: str | None = None,
    ) -> StepMutationResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        request = {
            "operation_type": operation_type,
            "task_id": task_value,
            "expected_state_version": expected,
            "mode": mode,
            "target_status": (
                target_status.value if target_status is not None else None
            ),
            "failure_reason": failure_reason,
        }
        digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=operation_type,
                request_digest=digest,
            )
            if replay_payload is not None:
                return self._step_result_from_payload(
                    replay_payload,
                    operation_value,
                )
            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            self._require_running(task)
            if task.current_plan_revision is None:
                raise PlanValidationError("Task has no active Plan.")
            now = self._utc_now()

            if mode == "start_next":
                if task.current_step_id is not None:
                    raise AgentRuntimeValidationError(
                        "Task already has a current Step."
                    )
                steps = self._steps_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                )
                completed = {
                    step.step_id
                    for step in steps
                    if step.status is StepStatus.COMPLETED
                }
                candidate = next(
                    (
                        step
                        for step in steps
                        if step.status is StepStatus.PENDING
                        and all(
                            dependency in completed
                            for dependency in step.dependencies
                        )
                    ),
                    None,
                )
                if candidate is None:
                    raise AgentRuntimeValidationError(
                        "No dependency-satisfied pending Step is available."
                    )
                db.execute(
                    """
                    UPDATE steps
                    SET status = ?, updated_at = ?
                    WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                    """,
                    (
                        StepStatus.READY.value,
                        now.isoformat(),
                        task_value,
                        task.current_plan_revision,
                        candidate.step_id,
                    ),
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    step_id=candidate.step_id,
                    event_type=EventType.STEP_READY,
                    summary=f"Step ready: {candidate.step_id}.",
                )
                db.execute(
                    """
                    UPDATE steps
                    SET status = ?, updated_at = ?
                    WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                    """,
                    (
                        StepStatus.EXECUTING.value,
                        now.isoformat(),
                        task_value,
                        task.current_plan_revision,
                        candidate.step_id,
                    ),
                )
                updated_task = self._bump_task_locked(
                    db,
                    task,
                    current_step_id=candidate.step_id,
                    status_summary=f"Step started: {candidate.step_id}.",
                )
                updated_step = self._step_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                    candidate.step_id,
                )
                event_type = EventType.STEP_STARTED
                event_summary = f"Step started: {candidate.step_id}."
            else:
                step = self._current_step_locked(db, task)
                if mode == "retry":
                    if step.status not in {
                        StepStatus.EXECUTING,
                        StepStatus.VERIFYING,
                        StepStatus.REVIEWING,
                    }:
                        raise InvalidTransitionError(
                            entity="step",
                            current=step.status.value,
                            target=StepStatus.RETRY_PENDING.value,
                        )
                    if step.retry_count >= task.budget.max_retries_per_step:
                        updated_task = self._bump_task_locked(
                            db,
                            task,
                            status=TaskStatus.BLOCKED,
                            status_reason_code="retry_budget_exhausted",
                            status_summary="Task blocked because Step retry budget is exhausted.",
                        )
                        updated_step = step
                        event_type = EventType.TASK_BLOCKED
                        event_summary = "Task blocked because Step retry budget is exhausted."
                    else:
                        validate_step_transition(
                            step.status,
                            StepStatus.RETRY_PENDING,
                        )
                        db.execute(
                            """
                            UPDATE steps
                            SET status = ?, retry_count = retry_count + 1,
                                last_failure_reason = ?, updated_at = ?
                            WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                            """,
                            (
                                StepStatus.RETRY_PENDING.value,
                                failure_reason,
                                now.isoformat(),
                                task_value,
                                step.plan_revision,
                                step.step_id,
                            ),
                        )
                        updated_task = self._bump_task_locked(
                            db,
                            task,
                            status_summary=f"Step retry requested: {step.step_id}.",
                        )
                        updated_step = self._step_locked(
                            db,
                            task_value,
                            step.plan_revision,
                            step.step_id,
                        )
                        event_type = EventType.STEP_RETRY
                        event_summary = f"Step retry requested: {step.step_id}."
                elif mode == "transition" and target_status is not None:
                    if target_status is StepStatus.REVIEWING:
                        self._validate_required_verification_gate(db, step)
                    validate_step_transition(step.status, target_status)
                    db.execute(
                        """
                        UPDATE steps
                        SET status = ?, updated_at = ?
                        WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                        """,
                        (
                            target_status.value,
                            now.isoformat(),
                            task_value,
                            step.plan_revision,
                            step.step_id,
                        ),
                    )
                    updated_task = self._bump_task_locked(
                        db,
                        task,
                        status_summary=(
                            f"Step state changed: {step.step_id} -> {target_status.value}."
                        ),
                    )
                    updated_step = self._step_locked(
                        db,
                        task_value,
                        step.plan_revision,
                        step.step_id,
                    )
                    event_type = EventType.STEP_STATE_CHANGED
                    event_summary = (
                        f"Step state changed: {step.step_id} -> {target_status.value}."
                    )
                else:
                    raise AgentRuntimeValidationError(
                        f"Unsupported Step operation mode: {mode}."
                    )

            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=updated_step.step_id,
                event_type=event_type,
                summary=event_summary,
                reason_code=(
                    "retry_budget_exhausted"
                    if updated_task.status is TaskStatus.BLOCKED
                    else None
                ),
                metadata={
                    "step_status": updated_step.status.value,
                    "retry_count": updated_step.retry_count,
                    "state_version": updated_task.state_version,
                },
            )
            payload = self._step_payload(updated_task, updated_step)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=updated_step.step_id,
                operation_type=operation_type,
                request_digest=digest,
                payload=payload,
            )
            return StepMutationResult(
                task=updated_task,
                step=updated_step,
                operation_id=operation_value,
                replayed=False,
            )

    # ------------------------------------------------------------------
    # Gate / row helpers
    # ------------------------------------------------------------------

    def _validate_required_verification_gate(
        self,
        db: sqlite3.Connection,
        step: StepRecord,
    ) -> None:
        rows = db.execute(
            """
            SELECT * FROM evidence
            WHERE task_id = ? AND step_id = ? AND type = ?
            ORDER BY created_at
            """,
            (
                step.task_id,
                step.step_id,
                EvidenceType.VERIFICATION_RESULT.value,
            ),
        ).fetchall()
        latest: dict[str, bool] = {}
        for row in rows:
            item = self._evidence_from_row(row)
            payload = item.payload or {}
            profile = payload.get("profile")
            passed = payload.get("passed")
            if isinstance(profile, str) and isinstance(passed, bool):
                latest[profile] = passed

        missing = [
            profile
            for profile in step.required_verification
            if latest.get(profile) is not True
        ]
        if missing:
            raise EvidenceGateError(
                "missing passing verification: " + ", ".join(missing)
            )

    def _validate_step_evidence_gate(
        self,
        db: sqlite3.Connection,
        step: StepRecord,
    ) -> None:
        rows = db.execute(
            """
            SELECT * FROM evidence
            WHERE task_id = ? AND step_id = ?
            ORDER BY created_at
            """,
            (step.task_id, step.step_id),
        ).fetchall()
        evidence = tuple(self._evidence_from_row(row) for row in rows)

        covered: set[str] = set()
        latest_profile_result: dict[str, bool] = {}
        for item in evidence:
            payload = item.payload or {}
            criteria = payload.get("acceptance_criteria", ())
            if isinstance(criteria, (list, tuple)):
                covered.update(str(value) for value in criteria)
            if item.evidence_type is EvidenceType.VERIFICATION_RESULT:
                profile = payload.get("profile")
                passed = payload.get("passed")
                if isinstance(profile, str) and isinstance(passed, bool):
                    latest_profile_result[profile] = passed

        passed_profiles = {
            profile
            for profile, passed in latest_profile_result.items()
            if passed
        }

        missing_criteria = [
            criterion
            for criterion in step.acceptance_criteria
            if criterion not in covered
        ]
        missing_verification = [
            profile
            for profile in step.required_verification
            if profile not in passed_profiles
        ]
        if missing_criteria or missing_verification:
            parts: list[str] = []
            if missing_criteria:
                parts.append(
                    "missing acceptance evidence: "
                    + ", ".join(missing_criteria)
                )
            if missing_verification:
                parts.append(
                    "missing passing verification: "
                    + ", ".join(missing_verification)
                )
            raise EvidenceGateError("; ".join(parts))

    def _task_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
    ) -> TaskRecord:
        row = db.execute(
            "SELECT * FROM tasks WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise TaskNotFoundError(task_id)
        return self.store._task_from_row(row)

    @staticmethod
    def _require_version(task: TaskRecord, expected: int) -> None:
        if task.state_version != expected:
            raise StaleStateError(
                task_id=task.task_id,
                expected_state_version=expected,
                actual_state_version=task.state_version,
            )

    @staticmethod
    def _require_running(task: TaskRecord) -> None:
        if task.status is not TaskStatus.RUNNING:
            raise InvalidTransitionError(
                entity="task operation",
                current=task.status.value,
                target=TaskStatus.RUNNING.value,
            )

    def _bump_task_locked(
        self,
        db: sqlite3.Connection,
        task: TaskRecord,
        *,
        status: TaskStatus | None = None,
        current_step_id: str | None | object = ...,
        tool_calls_used: int | None = None,
        status_reason_code: str | None | object = ...,
        status_summary: str | None = None,
    ) -> TaskRecord:
        next_status = status or task.status
        next_step = (
            task.current_step_id
            if current_step_id is ...
            else current_step_id
        )
        next_reason = (
            task.status_reason_code
            if status_reason_code is ...
            else status_reason_code
        )
        next_tool_calls = (
            task.tool_calls_used
            if tool_calls_used is None
            else tool_calls_used
        )
        now = self._utc_now()
        cursor = db.execute(
            """
            UPDATE tasks
            SET status = ?, state_version = state_version + 1,
                current_step_id = ?, tool_calls_used = ?,
                status_reason_code = ?, status_summary = ?, updated_at = ?
            WHERE task_id = ? AND state_version = ?
            """,
            (
                next_status.value,
                next_step,
                next_tool_calls,
                next_reason,
                status_summary,
                now.isoformat(),
                task.task_id,
                task.state_version,
            ),
        )
        if cursor.rowcount != 1:
            actual = self._task_locked(db, task.task_id)
            raise StaleStateError(
                task_id=task.task_id,
                expected_state_version=task.state_version,
                actual_state_version=actual.state_version,
            )
        return self._task_locked(db, task.task_id)

    def _current_step_locked(
        self,
        db: sqlite3.Connection,
        task: TaskRecord,
    ) -> StepRecord:
        if task.current_plan_revision is None or task.current_step_id is None:
            raise AgentRuntimeValidationError("Task has no current Step.")
        return self._step_locked(
            db,
            task.task_id,
            task.current_plan_revision,
            task.current_step_id,
        )

    def _plan_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
        revision: int,
    ) -> PlanRecord:
        row = db.execute(
            """
            SELECT * FROM plan_revisions
            WHERE task_id = ? AND revision = ?
            """,
            (task_id, revision),
        ).fetchone()
        if row is None:
            raise PlanValidationError(
                f"Plan revision not found: {task_id}/{revision}."
            )
        summary = (
            json.loads(str(row["change_summary_json"]))
            if row["change_summary_json"] is not None
            else None
        )
        return PlanRecord(
            task_id=str(row["task_id"]),
            revision=int(row["revision"]),
            plan_id=str(row["plan_id"]),
            reason=(
                str(row["reason"])
                if row["reason"] is not None
                else None
            ),
            change_summary=summary,
            is_active=bool(int(row["is_active"])),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    def _steps_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
        revision: int,
    ) -> tuple[StepRecord, ...]:
        rows = db.execute(
            """
            SELECT * FROM steps
            WHERE task_id = ? AND plan_revision = ?
            ORDER BY position ASC
            """,
            (task_id, revision),
        ).fetchall()
        return tuple(self._step_from_row(row) for row in rows)

    def _step_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
        revision: int,
        step_id: str,
    ) -> StepRecord:
        row = db.execute(
            """
            SELECT * FROM steps
            WHERE task_id = ? AND plan_revision = ? AND step_id = ?
            """,
            (task_id, revision, step_id),
        ).fetchone()
        if row is None:
            raise StepNotFoundError(task_id, step_id)
        return self._step_from_row(row)

    @staticmethod
    def _step_from_row(row: sqlite3.Row) -> StepRecord:
        return StepRecord(
            task_id=str(row["task_id"]),
            plan_revision=int(row["plan_revision"]),
            step_id=str(row["step_id"]),
            position=int(row["position"]),
            title=str(row["title"]),
            intent=(str(row["intent"]) if row["intent"] is not None else None),
            status=StepStatus(str(row["status"])),
            dependencies=tuple(json.loads(str(row["dependencies_json"]))),
            acceptance_criteria=tuple(
                json.loads(str(row["acceptance_criteria_json"]))
            ),
            required_verification=tuple(
                json.loads(str(row["required_verification_json"]))
            ),
            retry_count=int(row["retry_count"]),
            last_failure_reason=(
                str(row["last_failure_reason"])
                if row["last_failure_reason"] is not None
                else None
            ),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    def _assumption_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
        assumption_id: str,
    ) -> AssumptionRecord:
        row = db.execute(
            """
            SELECT * FROM assumptions
            WHERE task_id = ? AND assumption_id = ?
            """,
            (task_id, assumption_id),
        ).fetchone()
        if row is None:
            raise AssumptionNotFoundError(assumption_id)
        return self._assumption_from_row(row)

    @staticmethod
    def _assumption_from_row(row: sqlite3.Row) -> AssumptionRecord:
        return AssumptionRecord(
            assumption_id=str(row["assumption_id"]),
            task_id=str(row["task_id"]),
            step_id=(str(row["step_id"]) if row["step_id"] is not None else None),
            status=AssumptionStatus(str(row["status"])),
            summary=str(row["summary"]),
            reason=(str(row["reason"]) if row["reason"] is not None else None),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
        )

    @staticmethod
    def _evidence_from_row(row: sqlite3.Row) -> EvidenceRecord:
        payload = (
            json.loads(str(row["payload_json"]))
            if row["payload_json"] is not None
            else None
        )
        return EvidenceRecord(
            evidence_id=str(row["evidence_id"]),
            task_id=str(row["task_id"]),
            step_id=(str(row["step_id"]) if row["step_id"] is not None else None),
            evidence_type=EvidenceType(str(row["type"])),
            summary=str(row["summary"]),
            payload=payload,
            digest=(str(row["digest"]) if row["digest"] is not None else None),
            created_at=datetime.fromisoformat(str(row["created_at"])),
        )

    # ------------------------------------------------------------------
    # Generic operation replay / persistence
    # ------------------------------------------------------------------

    def _replay_operation(
        self,
        db: sqlite3.Connection,
        *,
        operation_id: str,
        operation_type: str,
        request_digest: str,
    ) -> Mapping[str, Any] | None:
        row = db.execute(
            "SELECT * FROM operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if row is None:
            return None
        if (
            str(row["operation_type"]) != operation_type
            or str(row["request_digest"]) != request_digest
        ):
            raise IdempotencyConflictError(operation_id)
        status = OperationStatus(str(row["status"]))
        if status is OperationStatus.IN_PROGRESS:
            raise OperationInProgressError(operation_id)
        if status is OperationStatus.FAILED:
            raise OperationPreviouslyFailedError(operation_id)
        if row["result_json"] is None:
            raise AgentRuntimeDatabaseError(
                "Completed Agent Runtime operation has no result payload."
            )
        try:
            payload = json.loads(str(row["result_json"]))
        except json.JSONDecodeError as exc:
            raise AgentRuntimeDatabaseError(
                "Completed Agent Runtime operation result is invalid JSON."
            ) from exc
        if not isinstance(payload, dict):
            raise AgentRuntimeDatabaseError(
                "Completed Agent Runtime operation result must be an object."
            )
        return payload

    def _complete_operation(
        self,
        db: sqlite3.Connection,
        *,
        operation_id: str,
        task_id: str,
        operation_type: str,
        request_digest: str,
        payload: Mapping[str, Any],
        step_id: str | None = None,
    ) -> None:
        now = self._utc_now().isoformat()
        db.execute(
            """
            INSERT INTO operations(
                operation_id, task_id, step_id, operation_type,
                request_digest, status, result_json, error_code,
                created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                operation_id,
                task_id,
                step_id,
                operation_type,
                request_digest,
                OperationStatus.COMPLETED.value,
                self.store._canonical_json(dict(payload)),
                now,
                now,
            ),
        )

    @staticmethod
    def _step_spec_dict(step: StepSpec) -> dict[str, Any]:
        return {
            "step_id": step.step_id,
            "title": step.title,
            "intent": step.intent,
            "dependencies": list(step.dependencies),
            "acceptance_criteria": list(step.acceptance_criteria),
            "required_verification": list(step.required_verification),
        }

    @staticmethod
    def _plan_record_dict(plan: PlanRecord) -> dict[str, Any]:
        return {
            "task_id": plan.task_id,
            "plan_id": plan.plan_id,
            "revision": plan.revision,
            "reason": plan.reason,
            "change_summary": plan.change_summary,
            "is_active": plan.is_active,
            "created_at": plan.created_at.isoformat(),
        }

    @staticmethod
    def _step_record_dict(step: StepRecord) -> dict[str, Any]:
        return {
            "task_id": step.task_id,
            "plan_revision": step.plan_revision,
            "step_id": step.step_id,
            "position": step.position,
            "title": step.title,
            "intent": step.intent,
            "status": step.status.value,
            "dependencies": list(step.dependencies),
            "acceptance_criteria": list(step.acceptance_criteria),
            "required_verification": list(step.required_verification),
            "retry_count": step.retry_count,
            "last_failure_reason": step.last_failure_reason,
            "created_at": step.created_at.isoformat(),
            "updated_at": step.updated_at.isoformat(),
        }

    @staticmethod
    def _assumption_record_dict(value: AssumptionRecord) -> dict[str, Any]:
        return {
            "assumption_id": value.assumption_id,
            "task_id": value.task_id,
            "step_id": value.step_id,
            "status": value.status.value,
            "summary": value.summary,
            "reason": value.reason,
            "created_at": value.created_at.isoformat(),
            "updated_at": value.updated_at.isoformat(),
        }

    @staticmethod
    def _evidence_record_dict(value: EvidenceRecord) -> dict[str, Any]:
        return {
            "evidence_id": value.evidence_id,
            "task_id": value.task_id,
            "step_id": value.step_id,
            "evidence_type": value.evidence_type.value,
            "summary": value.summary,
            "payload": value.payload,
            "digest": value.digest,
            "created_at": value.created_at.isoformat(),
        }

    def _plan_payload(
        self,
        task: TaskRecord,
        plan: PlanRecord,
        steps: tuple[StepRecord, ...],
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "plan": self._plan_record_dict(plan),
            "steps": [self._step_record_dict(step) for step in steps],
        }

    def _step_payload(
        self,
        task: TaskRecord,
        step: StepRecord,
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "step": self._step_record_dict(step),
        }

    def _assumption_payload(
        self,
        task: TaskRecord,
        assumption: AssumptionRecord,
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "assumption": self._assumption_record_dict(assumption),
        }

    def _evidence_payload(
        self,
        task: TaskRecord,
        evidence: EvidenceRecord,
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "evidence": self._evidence_record_dict(evidence),
        }

    def _plan_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> PlanMutationResult:
        task = TaskRecord.from_dict(payload["task"])
        raw_plan = payload["plan"]
        plan = PlanRecord(
            task_id=str(raw_plan["task_id"]),
            plan_id=str(raw_plan["plan_id"]),
            revision=int(raw_plan["revision"]),
            reason=raw_plan.get("reason"),
            change_summary=raw_plan.get("change_summary"),
            is_active=bool(raw_plan["is_active"]),
            created_at=datetime.fromisoformat(str(raw_plan["created_at"])),
        )
        steps = tuple(
            self._step_record_from_dict(raw)
            for raw in payload["steps"]
        )
        return PlanMutationResult(
            task=task,
            plan=plan,
            steps=steps,
            operation_id=operation_id,
            replayed=True,
        )

    def _step_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> StepMutationResult:
        return StepMutationResult(
            task=TaskRecord.from_dict(payload["task"]),
            step=self._step_record_from_dict(payload["step"]),
            operation_id=operation_id,
            replayed=True,
        )

    def _assumption_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> AssumptionMutationResult:
        raw = payload["assumption"]
        value = AssumptionRecord(
            assumption_id=str(raw["assumption_id"]),
            task_id=str(raw["task_id"]),
            step_id=(str(raw["step_id"]) if raw.get("step_id") is not None else None),
            status=AssumptionStatus(str(raw["status"])),
            summary=str(raw["summary"]),
            reason=(str(raw["reason"]) if raw.get("reason") is not None else None),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
        )
        return AssumptionMutationResult(
            task=TaskRecord.from_dict(payload["task"]),
            assumption=value,
            operation_id=operation_id,
            replayed=True,
        )

    def _evidence_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> EvidenceMutationResult:
        raw = payload["evidence"]
        value = EvidenceRecord(
            evidence_id=str(raw["evidence_id"]),
            task_id=str(raw["task_id"]),
            step_id=(str(raw["step_id"]) if raw.get("step_id") is not None else None),
            evidence_type=EvidenceType(str(raw["evidence_type"])),
            summary=str(raw["summary"]),
            payload=raw.get("payload"),
            digest=(str(raw["digest"]) if raw.get("digest") is not None else None),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
        )
        return EvidenceMutationResult(
            task=TaskRecord.from_dict(payload["task"]),
            evidence=value,
            operation_id=operation_id,
            replayed=True,
        )

    def _budget_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> BudgetCheckResult:
        return BudgetCheckResult(
            task=TaskRecord.from_dict(payload["task"]),
            allowed=bool(payload["allowed"]),
            reason_code=(
                str(payload["reason_code"])
                if payload.get("reason_code") is not None
                else None
            ),
            operation_id=operation_id,
            replayed=True,
        )

    @staticmethod
    def _step_record_from_dict(raw: Mapping[str, Any]) -> StepRecord:
        return StepRecord(
            task_id=str(raw["task_id"]),
            plan_revision=int(raw["plan_revision"]),
            step_id=str(raw["step_id"]),
            position=int(raw["position"]),
            title=str(raw["title"]),
            intent=(str(raw["intent"]) if raw.get("intent") is not None else None),
            status=StepStatus(str(raw["status"])),
            dependencies=tuple(str(v) for v in raw["dependencies"]),
            acceptance_criteria=tuple(
                str(v) for v in raw["acceptance_criteria"]
            ),
            required_verification=tuple(
                str(v) for v in raw["required_verification"]
            ),
            retry_count=int(raw["retry_count"]),
            last_failure_reason=(
                str(raw["last_failure_reason"])
                if raw.get("last_failure_reason") is not None
                else None
            ),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
        )

    @staticmethod
    def _coerce_evidence_type(value: EvidenceType | str) -> EvidenceType:
        if isinstance(value, EvidenceType):
            return value
        try:
            return EvidenceType(str(value))
        except ValueError as exc:
            raise AgentRuntimeValidationError(
                f"Unknown evidence type: {value}."
            ) from exc

    @staticmethod
    def _coerce_assumption_status(
        value: AssumptionStatus | str,
    ) -> AssumptionStatus:
        if isinstance(value, AssumptionStatus):
            return value
        try:
            return AssumptionStatus(str(value))
        except ValueError as exc:
            raise AgentRuntimeValidationError(
                f"Unknown assumption status: {value}."
            ) from exc

    @staticmethod
    def _validate_assumption_transition(
        current: AssumptionStatus,
        target: AssumptionStatus,
    ) -> None:
        allowed = {
            AssumptionStatus.ACTIVE: {
                AssumptionStatus.CONFIRMED,
                AssumptionStatus.REVOKED,
                AssumptionStatus.SUPERSEDED,
            },
            AssumptionStatus.CONFIRMED: {
                AssumptionStatus.REVOKED,
                AssumptionStatus.SUPERSEDED,
            },
            AssumptionStatus.REVOKED: set(),
            AssumptionStatus.SUPERSEDED: set(),
        }
        if target not in allowed[current]:
            raise InvalidTransitionError(
                entity="assumption",
                current=current.value,
                target=target.value,
            )

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)
