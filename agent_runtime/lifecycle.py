from __future__ import annotations

from datetime import datetime, timezone
import json
import sqlite3
from typing import Any, Mapping
from uuid import uuid4

from .enums import (
    ClarificationStatus,
    EventType,
    EvidenceType,
    OperationStatus,
    StepStatus,
    TaskStatus,
)
from .errors import (
    AgentRuntimeValidationError,
    ClarificationNotFoundError,
    ClarificationStateError,
    InvalidTransitionError,
    PlanValidationError,
    TaskCompletionGateError,
)
from .models import (
    ClarificationMutationResult,
    ClarificationRecord,
    RecoveryAction,
    TaskContext,
    TaskMutationResult,
    TaskRecord,
)


REQUEST_CLARIFICATION_OPERATION = "clarification_request"
RESOLVE_CLARIFICATION_OPERATION = "clarification_resolve"
COMPLETE_TASK_OPERATION = "task_complete"


class AgentLifecycleMixin:
    """Third-batch Task lifecycle semantics for AgentRuntimeEngine.

    The mixin deliberately depends on the transactional helpers provided by
    AgentRuntimeEngine/AgentRuntimeStore. It adds no workspace or process
    behavior. Clarification, recovery, completion and context remain pure
    state-machine concerns.
    """

    def request_clarification(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        question: str,
        reason: str | None = None,
        options: tuple[str, ...] | list[str] | None = None,
        step_id: str | None = None,
    ) -> ClarificationMutationResult:
        task_value = self.store._validate_task_id(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        expected = self.store._validate_state_version(expected_state_version)
        question_value = self.store._validate_text(
            question,
            field="clarification.question",
            max_chars=8000,
        )
        reason_value = self.store._validate_optional_text(
            reason,
            field="clarification.reason",
            max_chars=4000,
        )
        options_value = self.store._normalize_text_items(
            options,
            field="clarification.options",
            max_items=20,
            max_chars=1000,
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
            "operation_type": REQUEST_CLARIFICATION_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
            "question": question_value,
            "reason": reason_value,
            "options": list(options_value),
            "step_id": step_value,
        }
        request_digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=REQUEST_CLARIFICATION_OPERATION,
                request_digest=request_digest,
            )
            if replay_payload is not None:
                return self._clarification_result_from_payload(
                    replay_payload,
                    operation_value,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)

            existing = db.execute(
                """
                SELECT clarification_id
                FROM clarifications
                WHERE task_id = ? AND status = ?
                LIMIT 1
                """,
                (task_value, ClarificationStatus.OPEN.value),
            ).fetchone()
            if existing is not None:
                raise ClarificationStateError(
                    "Task already has an unresolved clarification."
                )
            if task.status is not TaskStatus.RUNNING:
                raise InvalidTransitionError(
                    entity="task clarification",
                    current=task.status.value,
                    target=TaskStatus.NEEDS_USER.value,
                )

            if step_value is None:
                step_value = task.current_step_id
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
            clarification = ClarificationRecord(
                clarification_id=f"clarification_{uuid4().hex}",
                task_id=task_value,
                step_id=step_value,
                status=ClarificationStatus.OPEN,
                question=question_value,
                reason=reason_value,
                options=options_value,
                answer=None,
                created_at=now,
                resolved_at=None,
            )
            db.execute(
                """
                INSERT INTO clarifications(
                    clarification_id, task_id, step_id, status,
                    question, reason, options_json, answer,
                    created_at, resolved_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
                """,
                (
                    clarification.clarification_id,
                    clarification.task_id,
                    clarification.step_id,
                    clarification.status.value,
                    clarification.question,
                    clarification.reason,
                    self.store._canonical_json(list(clarification.options)),
                    clarification.created_at.isoformat(),
                ),
            )
            updated_task = self._bump_task_locked(
                db,
                task,
                status=TaskStatus.NEEDS_USER,
                status_reason_code="clarification_required",
                status_summary="Task is waiting for user clarification.",
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=step_value,
                event_type=EventType.CLARIFICATION_REQUESTED,
                summary=question_value,
                reason_code="clarification_required",
                metadata={
                    "clarification_id": clarification.clarification_id,
                    "state_version": updated_task.state_version,
                    "options_count": len(options_value),
                },
            )
            payload = self._clarification_payload(
                updated_task,
                clarification,
            )
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=step_value,
                operation_type=REQUEST_CLARIFICATION_OPERATION,
                request_digest=request_digest,
                payload=payload,
            )
            return ClarificationMutationResult(
                task=updated_task,
                clarification=clarification,
                operation_id=operation_value,
                replayed=False,
            )

    def resolve_clarification(
        self,
        *,
        task_id: str,
        clarification_id: str,
        answer: str,
        requires_replan: bool,
        expected_state_version: int,
        operation_id: str,
    ) -> ClarificationMutationResult:
        task_value = self.store._validate_task_id(task_id)
        clarification_value = self.store._validate_text(
            clarification_id,
            field="clarification_id",
            max_chars=200,
        )
        answer_value = self.store._validate_text(
            answer,
            field="clarification.answer",
            max_chars=12000,
        )
        if not isinstance(requires_replan, bool):
            raise AgentRuntimeValidationError(
                "requires_replan must be a boolean."
            )
        expected = self.store._validate_state_version(expected_state_version)
        operation_value = self.store._validate_operation_id(operation_id)
        request = {
            "operation_type": RESOLVE_CLARIFICATION_OPERATION,
            "task_id": task_value,
            "clarification_id": clarification_value,
            "answer": answer_value,
            "requires_replan": requires_replan,
            "expected_state_version": expected,
        }
        request_digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=RESOLVE_CLARIFICATION_OPERATION,
                request_digest=request_digest,
            )
            if replay_payload is not None:
                return self._clarification_result_from_payload(
                    replay_payload,
                    operation_value,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            if task.status is not TaskStatus.NEEDS_USER:
                raise ClarificationStateError(
                    "Task is not waiting for clarification."
                )
            clarification = self._clarification_locked(
                db,
                task_value,
                clarification_value,
            )
            if clarification.status is not ClarificationStatus.OPEN:
                raise ClarificationStateError(
                    "Clarification has already been resolved."
                )

            now = self._utc_now()
            db.execute(
                """
                UPDATE clarifications
                SET status = ?, answer = ?, resolved_at = ?
                WHERE clarification_id = ? AND task_id = ? AND status = ?
                """,
                (
                    ClarificationStatus.RESOLVED.value,
                    answer_value,
                    now.isoformat(),
                    clarification_value,
                    task_value,
                    ClarificationStatus.OPEN.value,
                ),
            )
            target_status = (
                TaskStatus.PLANNING if requires_replan else TaskStatus.RUNNING
            )
            updated_task = self._bump_task_locked(
                db,
                task,
                status=target_status,
                status_reason_code=None,
                status_summary=(
                    "Clarification resolved; replan required."
                    if requires_replan
                    else "Clarification resolved; task may continue."
                ),
            )
            resolved = self._clarification_locked(
                db,
                task_value,
                clarification_value,
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                step_id=resolved.step_id,
                event_type=EventType.CLARIFICATION_RESOLVED,
                summary="User clarification resolved.",
                metadata={
                    "clarification_id": clarification_value,
                    "requires_replan": requires_replan,
                    "state_version": updated_task.state_version,
                },
            )
            payload = self._clarification_payload(updated_task, resolved)
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                step_id=resolved.step_id,
                operation_type=RESOLVE_CLARIFICATION_OPERATION,
                request_digest=request_digest,
                payload=payload,
            )
            return ClarificationMutationResult(
                task=updated_task,
                clarification=resolved,
                operation_id=operation_value,
                replayed=False,
            )

    def list_clarifications(
        self,
        task_id: str,
        *,
        open_only: bool = False,
    ) -> tuple[ClarificationRecord, ...]:
        task_value = self.store._validate_task_id(task_id)
        with self.store._connection() as db:
            self._task_locked(db, task_value)
            if open_only:
                rows = db.execute(
                    """
                    SELECT * FROM clarifications
                    WHERE task_id = ? AND status = ?
                    ORDER BY created_at
                    """,
                    (task_value, ClarificationStatus.OPEN.value),
                ).fetchall()
            else:
                rows = db.execute(
                    """
                    SELECT * FROM clarifications
                    WHERE task_id = ?
                    ORDER BY created_at
                    """,
                    (task_value,),
                ).fetchall()
        return tuple(self._clarification_from_row(row) for row in rows)

    def complete_task(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
    ) -> TaskMutationResult:
        task_value = self.store._validate_task_id(task_id)
        expected = self.store._validate_state_version(expected_state_version)
        operation_value = self.store._validate_operation_id(operation_id)
        request = {
            "operation_type": COMPLETE_TASK_OPERATION,
            "task_id": task_value,
            "expected_state_version": expected,
        }
        request_digest = self.store._request_digest(request)

        with self.store._transaction() as db:
            replay_payload = self._replay_operation(
                db,
                operation_id=operation_value,
                operation_type=COMPLETE_TASK_OPERATION,
                request_digest=request_digest,
            )
            if replay_payload is not None:
                task = TaskRecord.from_dict(replay_payload["task"])
                return TaskMutationResult(
                    task=task,
                    operation_id=operation_value,
                    replayed=True,
                )

            task = self._task_locked(db, task_value)
            self._require_version(task, expected)
            if task.status is not TaskStatus.RUNNING:
                raise InvalidTransitionError(
                    entity="task completion",
                    current=task.status.value,
                    target=TaskStatus.COMPLETED.value,
                )
            if task.current_step_id is not None:
                raise TaskCompletionGateError(
                    "Task cannot complete while a Step is active."
                )
            if task.current_plan_revision is None:
                raise TaskCompletionGateError(
                    "Task cannot complete without an active Plan."
                )

            steps = self._steps_locked(
                db,
                task_value,
                task.current_plan_revision,
            )
            incomplete = [
                step.step_id
                for step in steps
                if step.status is not StepStatus.COMPLETED
            ]
            if incomplete:
                raise TaskCompletionGateError(
                    "Task has incomplete Steps: " + ", ".join(incomplete)
                )

            open_row = db.execute(
                """
                SELECT clarification_id FROM clarifications
                WHERE task_id = ? AND status = ? LIMIT 1
                """,
                (task_value, ClarificationStatus.OPEN.value),
            ).fetchone()
            if open_row is not None:
                raise TaskCompletionGateError(
                    "Task has an unresolved clarification."
                )

            evidence_rows = db.execute(
                """
                SELECT * FROM evidence
                WHERE task_id = ? AND step_id IS NULL
                ORDER BY created_at
                """,
                (task_value,),
            ).fetchall()
            evidence = tuple(
                self._evidence_from_row(row) for row in evidence_rows
            )
            satisfied: set[str] = set()
            for item in evidence:
                payload = item.payload or {}
                criterion = payload.get("criterion")
                if not isinstance(criterion, str):
                    continue
                if (
                    item.evidence_type is EvidenceType.VERIFICATION_RESULT
                    and payload.get("passed") is not True
                ):
                    continue
                satisfied.add(criterion)
            missing = [
                criterion
                for criterion in task.completion_criteria
                if criterion not in satisfied
            ]
            if missing:
                raise TaskCompletionGateError(
                    "Task completion evidence is missing: "
                    + ", ".join(missing)
                )

            updated = self._bump_task_locked(
                db,
                task,
                status=TaskStatus.COMPLETED,
                status_reason_code=None,
                status_summary="Task completion gate passed.",
            )
            self.store._insert_event(
                db,
                task_id=task_value,
                event_type=EventType.TASK_COMPLETED,
                summary="Task completed after final gate validation.",
                metadata={
                    "state_version": updated.state_version,
                    "plan_revision": task.current_plan_revision,
                    "completion_criteria_count": len(task.completion_criteria),
                },
            )
            payload = {"task": updated.to_dict()}
            self._complete_operation(
                db,
                operation_id=operation_value,
                task_id=task_value,
                operation_type=COMPLETE_TASK_OPERATION,
                request_digest=request_digest,
                payload=payload,
            )
            return TaskMutationResult(
                task=updated,
                operation_id=operation_value,
                replayed=False,
            )

    def task_context(self, task_id: str) -> TaskContext:
        task_value = self.store._validate_task_id(task_id)
        with self.store._connection() as db:
            task = self._task_locked(db, task_value)
            if task.current_plan_revision is None:
                plan = None
                steps = ()
            else:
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
            current_step = (
                self._step_locked(
                    db,
                    task_value,
                    task.current_plan_revision,
                    task.current_step_id,
                )
                if (
                    task.current_plan_revision is not None
                    and task.current_step_id is not None
                )
                else None
            )
            assumption_rows = db.execute(
                """
                SELECT * FROM assumptions
                WHERE task_id = ? ORDER BY created_at
                """,
                (task_value,),
            ).fetchall()
            evidence_rows = db.execute(
                """
                SELECT * FROM evidence
                WHERE task_id = ? ORDER BY created_at
                """,
                (task_value,),
            ).fetchall()
            clarification_rows = db.execute(
                """
                SELECT * FROM clarifications
                WHERE task_id = ? ORDER BY created_at
                """,
                (task_value,),
            ).fetchall()

        assumptions = tuple(
            self._assumption_from_row(row) for row in assumption_rows
        )
        evidence = tuple(
            self._evidence_from_row(row) for row in evidence_rows
        )
        clarifications = tuple(
            self._clarification_from_row(row)
            for row in clarification_rows
        )
        elapsed = max(
            0,
            int((self._utc_now() - task.created_at).total_seconds()),
        )
        budget_remaining = {
            "steps": max(0, task.budget.max_steps - len(steps)),
            "retries_current_step": max(
                0,
                task.budget.max_retries_per_step
                - (current_step.retry_count if current_step is not None else 0),
            ),
            "replans": max(
                0,
                task.budget.max_replans - task.replans_used,
            ),
            "tool_calls": max(
                0,
                task.budget.max_tool_calls - task.tool_calls_used,
            ),
            "execution_time_seconds": max(
                0,
                task.budget.max_execution_time_seconds - elapsed,
            ),
        }
        return TaskContext(
            task=task,
            plan=plan,
            steps=steps,
            current_step=current_step,
            assumptions=assumptions,
            evidence=evidence,
            clarifications=clarifications,
            budget_remaining=budget_remaining,
            next_allowed_actions=self._next_allowed_actions(
                task,
                steps,
                current_step,
                clarifications,
            ),
        )

    def recover_interrupted_tasks(self) -> tuple[RecoveryAction, ...]:
        """Conservatively reconcile non-terminal tasks after a restart.

        No interrupted operation is replayed. EXECUTING/VERIFYING tasks and
        tasks with an IN_PROGRESS operation are blocked for explicit review.
        REVIEWING remains reviewable because its evidence can be checked
        again without re-running the side effect that produced it.
        """
        terminal = {
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
            TaskStatus.COMPLETED.value,
        }
        with self.store._connection() as db:
            rows = db.execute(
                "SELECT task_id FROM tasks ORDER BY created_at"
            ).fetchall()
        task_ids = [str(row[0]) for row in rows]
        actions: list[RecoveryAction] = []

        for task_id in task_ids:
            with self.store._transaction() as db:
                task = self._task_locked(db, task_id)
                if task.status.value in terminal:
                    continue

                in_progress = db.execute(
                    """
                    SELECT operation_id FROM operations
                    WHERE task_id = ? AND status = ?
                    LIMIT 1
                    """,
                    (task_id, OperationStatus.IN_PROGRESS.value),
                ).fetchone()
                reason_code: str | None = None
                if in_progress is not None:
                    reason_code = "operation_reconciliation_required"
                elif task.status is TaskStatus.RUNNING and task.current_step_id:
                    step = self._current_step_locked(db, task)
                    if step.status is StepStatus.EXECUTING:
                        reason_code = "recovery_required"
                    elif step.status is StepStatus.VERIFYING:
                        reason_code = "verification_interrupted"
                    elif step.status is StepStatus.REVIEWING:
                        actions.append(
                            RecoveryAction(
                                task_id=task.task_id,
                                previous_status=task.status,
                                recovered_status=task.status,
                                step_id=step.step_id,
                                reason_code="review_recheck",
                                state_version=task.state_version,
                            )
                        )
                        continue
                    elif step.status not in {
                        StepStatus.RETRY_PENDING,
                    }:
                        reason_code = "inconsistent_current_step"

                if reason_code is None:
                    continue

                previous = task.status
                updated = self._bump_task_locked(
                    db,
                    task,
                    status=TaskStatus.BLOCKED,
                    status_reason_code=reason_code,
                    status_summary=(
                        "Task blocked during crash recovery; explicit "
                        "reconciliation is required."
                    ),
                )
                self.store._insert_event(
                    db,
                    task_id=task.task_id,
                    step_id=task.current_step_id,
                    event_type=EventType.TASK_BLOCKED,
                    summary="Crash recovery blocked an interrupted task.",
                    reason_code=reason_code,
                    metadata={
                        "state_version": updated.state_version,
                        "previous_status": previous.value,
                    },
                )
                actions.append(
                    RecoveryAction(
                        task_id=task.task_id,
                        previous_status=previous,
                        recovered_status=updated.status,
                        step_id=task.current_step_id,
                        reason_code=reason_code,
                        state_version=updated.state_version,
                    )
                )

        return tuple(actions)

    def _clarification_locked(
        self,
        db: sqlite3.Connection,
        task_id: str,
        clarification_id: str,
    ) -> ClarificationRecord:
        row = db.execute(
            """
            SELECT * FROM clarifications
            WHERE task_id = ? AND clarification_id = ?
            """,
            (task_id, clarification_id),
        ).fetchone()
        if row is None:
            raise ClarificationNotFoundError(clarification_id)
        return self._clarification_from_row(row)

    @staticmethod
    def _clarification_from_row(row: sqlite3.Row) -> ClarificationRecord:
        return ClarificationRecord(
            clarification_id=str(row["clarification_id"]),
            task_id=str(row["task_id"]),
            step_id=(str(row["step_id"]) if row["step_id"] is not None else None),
            status=ClarificationStatus(str(row["status"])),
            question=str(row["question"]),
            reason=(str(row["reason"]) if row["reason"] is not None else None),
            options=tuple(str(item) for item in json.loads(str(row["options_json"]))),
            answer=(str(row["answer"]) if row["answer"] is not None else None),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            resolved_at=(
                datetime.fromisoformat(str(row["resolved_at"]))
                if row["resolved_at"] is not None
                else None
            ),
        )

    @staticmethod
    def _clarification_dict(value: ClarificationRecord) -> dict[str, Any]:
        return {
            "clarification_id": value.clarification_id,
            "task_id": value.task_id,
            "step_id": value.step_id,
            "status": value.status.value,
            "question": value.question,
            "reason": value.reason,
            "options": list(value.options),
            "answer": value.answer,
            "created_at": value.created_at.isoformat(),
            "resolved_at": (
                value.resolved_at.isoformat()
                if value.resolved_at is not None
                else None
            ),
        }

    def _clarification_payload(
        self,
        task: TaskRecord,
        clarification: ClarificationRecord,
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "clarification": self._clarification_dict(clarification),
        }

    def _clarification_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
    ) -> ClarificationMutationResult:
        task = TaskRecord.from_dict(payload["task"])
        raw = payload["clarification"]
        clarification = ClarificationRecord(
            clarification_id=str(raw["clarification_id"]),
            task_id=str(raw["task_id"]),
            step_id=(str(raw["step_id"]) if raw.get("step_id") is not None else None),
            status=ClarificationStatus(str(raw["status"])),
            question=str(raw["question"]),
            reason=(str(raw["reason"]) if raw.get("reason") is not None else None),
            options=tuple(str(item) for item in raw.get("options", ())),
            answer=(str(raw["answer"]) if raw.get("answer") is not None else None),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            resolved_at=(
                datetime.fromisoformat(str(raw["resolved_at"]))
                if raw.get("resolved_at") is not None
                else None
            ),
        )
        return ClarificationMutationResult(
            task=task,
            clarification=clarification,
            operation_id=operation_id,
            replayed=True,
        )

    @staticmethod
    def _next_allowed_actions(
        task: TaskRecord,
        steps,
        current_step,
        clarifications,
    ) -> tuple[str, ...]:
        if task.status is TaskStatus.DRAFT:
            return ("set_plan", "cancel")
        if task.status is TaskStatus.PLANNING:
            return ("set_plan", "cancel")
        if task.status is TaskStatus.READY:
            return ("task_start", "set_plan", "cancel")
        if task.status is TaskStatus.NEEDS_USER:
            if any(
                item.status is ClarificationStatus.OPEN
                for item in clarifications
            ):
                return ("resolve_clarification", "cancel")
            return ("set_plan", "cancel")
        if task.status is TaskStatus.BLOCKED:
            return ("set_plan", "cancel")
        if task.status is not TaskStatus.RUNNING:
            return ()

        if current_step is None:
            if steps and all(
                step.status is StepStatus.COMPLETED for step in steps
            ):
                return ("complete_task", "set_plan", "cancel")
            return (
                "start_next_step",
                "set_plan",
                "request_clarification",
                "cancel",
            )
        if current_step.status is StepStatus.EXECUTING:
            return (
                "begin_verification",
                "request_retry",
                "request_clarification",
                "record_assumption",
                "cancel",
            )
        if current_step.status is StepStatus.VERIFYING:
            return (
                "begin_review",
                "request_retry",
                "request_clarification",
                "cancel",
            )
        if current_step.status is StepStatus.REVIEWING:
            return (
                "complete_current_step",
                "request_retry",
                "request_clarification",
                "cancel",
            )
        if current_step.status is StepStatus.RETRY_PENDING:
            return ("resume_retry", "set_plan", "cancel")
        return ("set_plan", "cancel")
