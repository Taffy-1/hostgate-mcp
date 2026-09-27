from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable, Iterator, Mapping
from uuid import uuid4

from .enums import (
    ClarificationPolicy,
    EventType,
    OperationStatus,
    TaskStatus,
)
from .errors import (
    AgentRuntimeDatabaseError,
    AgentRuntimeValidationError,
    IdempotencyConflictError,
    OperationInProgressError,
    OperationPreviouslyFailedError,
    SchemaVersionError,
    StaleStateError,
    TaskNotFoundError,
)
from .models import (
    EventRecord,
    TaskBudget,
    TaskMutationResult,
    TaskRecord,
)
from .schema import (
    SCHEMA_VERSION,
    initialize_or_validate_schema,
    validate_schema,
)
from .transitions import (
    coerce_task_status,
    validate_task_transition,
)


CREATE_TASK_OPERATION = "task_create"
TRANSITION_TASK_OPERATION = "task_transition"


class AgentRuntimeStore:
    """Transactional SQLite state store for V1.5 Agent Runtime.

    First-batch responsibilities are deliberately narrow:
    - create/read Task records;
    - enforce structural Task transitions;
    - atomically couple state changes with events;
    - enforce optimistic state_version checks;
    - provide operation-id idempotency for DB-only mutations;
    - fail closed on unsupported database schemas.

    Plan/Step persistence, evidence gates, budgets and workspace behavior
    are layered on this store in later V1.5-A/B batches.
    """

    DEFAULT_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        database_path: str | Path,
        *,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
        ):
            raise TypeError("timeout_seconds must be a number.")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")

        self.database_path = Path(database_path).expanduser().resolve()
        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )
        self.timeout_seconds = float(timeout_seconds)
        self.busy_timeout_ms = max(
            1,
            int(self.timeout_seconds * 1000),
        )
        self._initialize_database()

    @property
    def schema_version(self) -> int:
        with self._connection() as db:
            return validate_schema(db)

    def create_task(
        self,
        *,
        objective: str,
        operation_id: str,
        clarification_policy: (
            ClarificationPolicy | str
        ) = ClarificationPolicy.AUTONOMOUS,
        budget: TaskBudget | Mapping[str, Any] | None = None,
        completion_criteria: Iterable[str] | None = None,
    ) -> TaskMutationResult:
        objective_value = self._validate_text(
            objective,
            field="objective",
            max_chars=20000,
        )
        operation_value = self._validate_operation_id(operation_id)
        policy = self._coerce_clarification_policy(
            clarification_policy
        )
        budget_value = (
            budget
            if isinstance(budget, TaskBudget)
            else TaskBudget.from_mapping(budget)
        )
        completion_value = self._normalize_text_items(
            completion_criteria,
            field="completion_criteria",
            max_items=100,
            max_chars=2000,
        )
        self._validate_completion_criteria_contract(completion_value)

        request_payload = {
            "operation_type": CREATE_TASK_OPERATION,
            "objective": objective_value,
            "clarification_policy": policy.value,
            "budget": budget_value.to_dict(),
            "completion_criteria": list(completion_value),
        }
        request_digest = self._request_digest(request_payload)

        with self._transaction() as db:
            replay = self._replay_task_operation(
                db,
                operation_id=operation_value,
                operation_type=CREATE_TASK_OPERATION,
                request_digest=request_digest,
            )
            if replay is not None:
                return replay

            now = self._utc_now()
            task = TaskRecord(
                task_id=f"task_{uuid4().hex}",
                objective=objective_value,
                status=TaskStatus.DRAFT,
                clarification_policy=policy,
                state_version=1,
                budget=budget_value,
                created_at=now,
                updated_at=now,
                completion_criteria=completion_value,
            )

            db.execute(
                """
                INSERT INTO tasks(
                    task_id,
                    objective,
                    status,
                    clarification_policy,
                    state_version,
                    current_plan_revision,
                    current_step_id,
                    completion_criteria_json,
                    max_steps,
                    max_retries_per_step,
                    max_replans,
                    max_tool_calls,
                    max_execution_time_seconds,
                    replans_used,
                    tool_calls_used,
                    status_reason_code,
                    status_summary,
                    created_at,
                    updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.objective,
                    task.status.value,
                    task.clarification_policy.value,
                    task.state_version,
                    task.current_plan_revision,
                    task.current_step_id,
                    self._canonical_json(list(task.completion_criteria)),
                    task.budget.max_steps,
                    task.budget.max_retries_per_step,
                    task.budget.max_replans,
                    task.budget.max_tool_calls,
                    task.budget.max_execution_time_seconds,
                    task.replans_used,
                    task.tool_calls_used,
                    task.status_reason_code,
                    task.status_summary,
                    task.created_at.isoformat(),
                    task.updated_at.isoformat(),
                ),
            )

            self._insert_event(
                db,
                task_id=task.task_id,
                event_type=EventType.TASK_CREATED,
                summary="Task created.",
                metadata={
                    "state_version": task.state_version,
                    "clarification_policy": (
                        task.clarification_policy.value
                    ),
                },
            )
            self._insert_completed_operation(
                db,
                operation_id=operation_value,
                task=task,
                operation_type=CREATE_TASK_OPERATION,
                request_digest=request_digest,
            )

            return TaskMutationResult(
                task=task,
                operation_id=operation_value,
                replayed=False,
            )

    def get_task(self, task_id: str) -> TaskRecord:
        task_value = self._validate_task_id(task_id)
        with self._connection() as db:
            row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_value,),
            ).fetchone()
        if row is None:
            raise TaskNotFoundError(task_value)
        return self._task_from_row(row)

    def transition_task(
        self,
        *,
        task_id: str,
        target_status: TaskStatus | str,
        expected_state_version: int,
        operation_id: str,
        summary: str | None = None,
        reason_code: str | None = None,
    ) -> TaskMutationResult:
        """Apply one structural Task transition atomically.

        This low-level V1.5-A primitive enforces the frozen transition
        graph and stale-state/idempotency rules. Later services add the
        semantic gates required for workspace start, evidence-backed
        completion, budget blocking and replan workflows before calling
        the store.
        """

        task_value = self._validate_task_id(task_id)
        operation_value = self._validate_operation_id(operation_id)
        target = coerce_task_status(target_status)
        expected = self._validate_state_version(
            expected_state_version
        )
        summary_value = self._validate_optional_text(
            summary,
            field="summary",
            max_chars=4000,
        )
        reason_value = self._validate_optional_text(
            reason_code,
            field="reason_code",
            max_chars=200,
        )

        request_payload = {
            "operation_type": TRANSITION_TASK_OPERATION,
            "task_id": task_value,
            "target_status": target.value,
            "expected_state_version": expected,
            "summary": summary_value,
            "reason_code": reason_value,
        }
        request_digest = self._request_digest(request_payload)

        with self._transaction() as db:
            replay = self._replay_task_operation(
                db,
                operation_id=operation_value,
                operation_type=TRANSITION_TASK_OPERATION,
                request_digest=request_digest,
            )
            if replay is not None:
                return replay

            row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_value,),
            ).fetchone()
            if row is None:
                raise TaskNotFoundError(task_value)

            current = self._task_from_row(row)
            if current.state_version != expected:
                raise StaleStateError(
                    task_id=task_value,
                    expected_state_version=expected,
                    actual_state_version=current.state_version,
                )

            validate_task_transition(
                current.status,
                target,
            )

            now = self._utc_now()
            next_version = current.state_version + 1
            default_summary = (
                "Task state changed: "
                f"{current.status.value} -> {target.value}."
            )
            stored_summary = summary_value or default_summary

            cursor = db.execute(
                """
                UPDATE tasks
                SET status = ?,
                    state_version = ?,
                    status_reason_code = ?,
                    status_summary = ?,
                    updated_at = ?
                WHERE task_id = ?
                  AND state_version = ?
                """,
                (
                    target.value,
                    next_version,
                    reason_value,
                    stored_summary,
                    now.isoformat(),
                    task_value,
                    expected,
                ),
            )
            if cursor.rowcount != 1:
                actual_row = db.execute(
                    "SELECT state_version FROM tasks WHERE task_id = ?",
                    (task_value,),
                ).fetchone()
                actual = (
                    int(actual_row[0])
                    if actual_row is not None
                    else expected
                )
                raise StaleStateError(
                    task_id=task_value,
                    expected_state_version=expected,
                    actual_state_version=actual,
                )

            updated_row = db.execute(
                "SELECT * FROM tasks WHERE task_id = ?",
                (task_value,),
            ).fetchone()
            assert updated_row is not None
            updated = self._task_from_row(updated_row)

            self._insert_event(
                db,
                task_id=task_value,
                event_type=self._event_type_for_target(target),
                summary=stored_summary,
                reason_code=reason_value,
                metadata={
                    "from_status": current.status.value,
                    "to_status": target.value,
                    "state_version": updated.state_version,
                },
            )
            self._insert_completed_operation(
                db,
                operation_id=operation_value,
                task=updated,
                operation_type=TRANSITION_TASK_OPERATION,
                request_digest=request_digest,
            )

            return TaskMutationResult(
                task=updated,
                operation_id=operation_value,
                replayed=False,
            )

    def list_events(
        self,
        task_id: str,
    ) -> tuple[EventRecord, ...]:
        task_value = self._validate_task_id(task_id)
        with self._connection() as db:
            exists = db.execute(
                "SELECT 1 FROM tasks WHERE task_id = ?",
                (task_value,),
            ).fetchone()
            if exists is None:
                raise TaskNotFoundError(task_value)
            rows = db.execute(
                """
                SELECT *
                FROM events
                WHERE task_id = ?
                ORDER BY sequence ASC
                """,
                (task_value,),
            ).fetchall()

        events: list[EventRecord] = []
        for row in rows:
            metadata = (
                json.loads(str(row["metadata_json"]))
                if row["metadata_json"] is not None
                else None
            )
            events.append(
                EventRecord(
                    event_id=str(row["event_id"]),
                    sequence=int(row["sequence"]),
                    task_id=str(row["task_id"]),
                    step_id=(
                        str(row["step_id"])
                        if row["step_id"] is not None
                        else None
                    ),
                    timestamp=datetime.fromisoformat(
                        str(row["timestamp"])
                    ),
                    event_type=EventType(str(row["type"])),
                    summary=str(row["summary"]),
                    reason_code=(
                        str(row["reason_code"])
                        if row["reason_code"] is not None
                        else None
                    ),
                    evidence_id=(
                        str(row["evidence_id"])
                        if row["evidence_id"] is not None
                        else None
                    ),
                    metadata=metadata,
                )
            )
        return tuple(events)

    def _initialize_database(self) -> None:
        try:
            with self._connection() as db:
                row = db.execute(
                    "PRAGMA journal_mode = WAL"
                ).fetchone()
                if (
                    row is None
                    or str(row[0]).lower() != "wal"
                ):
                    raise AgentRuntimeDatabaseError(
                        "Agent Runtime database could not enter WAL mode."
                    )
                initialize_or_validate_schema(db)
        except (
            AgentRuntimeDatabaseError,
            SchemaVersionError,
        ):
            raise
        except sqlite3.Error as exc:
            raise AgentRuntimeDatabaseError(
                "Failed to initialize Agent Runtime database."
            ) from exc

    def _connect(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            connection = sqlite3.connect(
                self.database_path,
                timeout=self.timeout_seconds,
                isolation_level=None,
            )
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute(
                f"PRAGMA busy_timeout = {self.busy_timeout_ms}"
            )
            connection.execute("PRAGMA synchronous = NORMAL")
            foreign_keys = connection.execute(
                "PRAGMA foreign_keys"
            ).fetchone()
            if (
                foreign_keys is None
                or int(foreign_keys[0]) != 1
            ):
                raise AgentRuntimeDatabaseError(
                    "SQLite foreign-key enforcement could not be enabled."
                )
            return connection
        except AgentRuntimeDatabaseError:
            if connection is not None:
                connection.close()
            raise
        except sqlite3.Error as exc:
            if connection is not None:
                connection.close()
            raise AgentRuntimeDatabaseError(
                "Failed to open Agent Runtime database."
            ) from exc

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                yield db
            except BaseException:
                if db.in_transaction:
                    try:
                        db.rollback()
                    except sqlite3.Error as exc:
                        raise AgentRuntimeDatabaseError(
                            "Failed to roll back Agent Runtime transaction."
                        ) from exc
                raise
            else:
                try:
                    db.commit()
                except sqlite3.Error as exc:
                    if db.in_transaction:
                        try:
                            db.rollback()
                        except sqlite3.Error as rollback_exc:
                            raise AgentRuntimeDatabaseError(
                                "Agent Runtime transaction commit failed "
                                "and rollback also failed."
                            ) from rollback_exc
                    raise AgentRuntimeDatabaseError(
                        "Failed to commit Agent Runtime transaction."
                    ) from exc

    def _task_from_row(self, row: sqlite3.Row) -> TaskRecord:
        budget = TaskBudget(
            max_steps=int(row["max_steps"]),
            max_retries_per_step=int(
                row["max_retries_per_step"]
            ),
            max_replans=int(row["max_replans"]),
            max_tool_calls=int(row["max_tool_calls"]),
            max_execution_time_seconds=int(
                row["max_execution_time_seconds"]
            ),
        )
        return TaskRecord(
            task_id=str(row["task_id"]),
            objective=str(row["objective"]),
            status=TaskStatus(str(row["status"])),
            clarification_policy=ClarificationPolicy(
                str(row["clarification_policy"])
            ),
            state_version=int(row["state_version"]),
            budget=budget,
            created_at=datetime.fromisoformat(
                str(row["created_at"])
            ),
            updated_at=datetime.fromisoformat(
                str(row["updated_at"])
            ),
            completion_criteria=tuple(
                str(item)
                for item in json.loads(str(row["completion_criteria_json"]))
            ),
            current_plan_revision=(
                int(row["current_plan_revision"])
                if row["current_plan_revision"] is not None
                else None
            ),
            current_step_id=(
                str(row["current_step_id"])
                if row["current_step_id"] is not None
                else None
            ),
            replans_used=int(row["replans_used"]),
            tool_calls_used=int(row["tool_calls_used"]),
            status_reason_code=(
                str(row["status_reason_code"])
                if row["status_reason_code"] is not None
                else None
            ),
            status_summary=(
                str(row["status_summary"])
                if row["status_summary"] is not None
                else None
            ),
        )

    def _insert_event(
        self,
        db: sqlite3.Connection,
        *,
        task_id: str,
        event_type: EventType,
        summary: str,
        step_id: str | None = None,
        reason_code: str | None = None,
        evidence_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> EventRecord:
        row = db.execute(
            """
            SELECT COALESCE(MAX(sequence), 0) + 1
            FROM events
            WHERE task_id = ?
            """,
            (task_id,),
        ).fetchone()
        assert row is not None
        sequence = int(row[0])
        timestamp = self._utc_now()
        event = EventRecord(
            event_id=f"event_{uuid4().hex}",
            sequence=sequence,
            task_id=task_id,
            step_id=step_id,
            timestamp=timestamp,
            event_type=event_type,
            summary=summary,
            reason_code=reason_code,
            evidence_id=evidence_id,
            metadata=metadata,
        )
        db.execute(
            """
            INSERT INTO events(
                event_id,
                sequence,
                task_id,
                step_id,
                timestamp,
                type,
                summary,
                reason_code,
                evidence_id,
                metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event.event_id,
                event.sequence,
                event.task_id,
                event.step_id,
                event.timestamp.isoformat(),
                event.event_type.value,
                event.summary,
                event.reason_code,
                event.evidence_id,
                (
                    self._canonical_json(dict(metadata))
                    if metadata is not None
                    else None
                ),
            ),
        )
        return event

    def _replay_task_operation(
        self,
        db: sqlite3.Connection,
        *,
        operation_id: str,
        operation_type: str,
        request_digest: str,
    ) -> TaskMutationResult | None:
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

        result_json = row["result_json"]
        if result_json is None:
            raise AgentRuntimeDatabaseError(
                "Completed operation has no result payload."
            )
        try:
            payload = json.loads(str(result_json))
            task = TaskRecord.from_dict(payload["task"])
        except (
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise AgentRuntimeDatabaseError(
                "Completed operation result payload is invalid."
            ) from exc

        return TaskMutationResult(
            task=task,
            operation_id=operation_id,
            replayed=True,
        )

    def _insert_completed_operation(
        self,
        db: sqlite3.Connection,
        *,
        operation_id: str,
        task: TaskRecord,
        operation_type: str,
        request_digest: str,
    ) -> None:
        now = self._utc_now().isoformat()
        result_json = self._canonical_json(
            {"task": task.to_dict()}
        )
        db.execute(
            """
            INSERT INTO operations(
                operation_id,
                task_id,
                step_id,
                operation_type,
                request_digest,
                status,
                result_json,
                error_code,
                created_at,
                completed_at
            ) VALUES (?, ?, NULL, ?, ?, ?, ?, NULL, ?, ?)
            """,
            (
                operation_id,
                task.task_id,
                operation_type,
                request_digest,
                OperationStatus.COMPLETED.value,
                result_json,
                now,
                now,
            ),
        )

    @staticmethod
    def _event_type_for_target(
        target: TaskStatus,
    ) -> EventType:
        return {
            TaskStatus.RUNNING: EventType.TASK_STARTED,
            TaskStatus.BLOCKED: EventType.TASK_BLOCKED,
            TaskStatus.FAILED: EventType.TASK_FAILED,
            TaskStatus.CANCELLED: EventType.TASK_CANCELLED,
            TaskStatus.COMPLETED: EventType.TASK_COMPLETED,
        }.get(target, EventType.TASK_STATE_CHANGED)

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def _canonical_json(value: Any) -> str:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )

    @classmethod
    def _request_digest(cls, value: Any) -> str:
        return hashlib.sha256(
            cls._canonical_json(value).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _validate_text(
        value: str,
        *,
        field: str,
        max_chars: int,
    ) -> str:
        if not isinstance(value, str):
            raise AgentRuntimeValidationError(
                f"{field} must be a string."
            )
        normalized = value.strip()
        if not normalized:
            raise AgentRuntimeValidationError(
                f"{field} cannot be empty."
            )
        if len(normalized) > max_chars:
            raise AgentRuntimeValidationError(
                f"{field} exceeds {max_chars} characters."
            )
        return normalized

    @classmethod
    def _validate_optional_text(
        cls,
        value: str | None,
        *,
        field: str,
        max_chars: int,
    ) -> str | None:
        if value is None:
            return None
        return cls._validate_text(
            value,
            field=field,
            max_chars=max_chars,
        )

    @classmethod
    def _validate_operation_id(cls, value: str) -> str:
        return cls._validate_text(
            value,
            field="operation_id",
            max_chars=200,
        )

    @classmethod
    def _validate_task_id(cls, value: str) -> str:
        return cls._validate_text(
            value,
            field="task_id",
            max_chars=200,
        )

    @classmethod
    def _normalize_text_items(
        cls,
        values: Iterable[str] | None,
        *,
        field: str,
        max_items: int,
        max_chars: int,
    ) -> tuple[str, ...]:
        if values is None:
            return ()
        if isinstance(values, (str, bytes)):
            raise AgentRuntimeValidationError(
                f"{field} must be an iterable of strings."
            )
        normalized = tuple(
            cls._validate_text(
                item,
                field=field,
                max_chars=max_chars,
            )
            for item in values
        )
        if len(normalized) > max_items:
            raise AgentRuntimeValidationError(
                f"{field} exceeds {max_items} items."
            )
        if len(set(normalized)) != len(normalized):
            raise AgentRuntimeValidationError(
                f"{field} contains duplicate entries."
            )
        return normalized

    @classmethod
    def _validate_completion_criteria_contract(
        cls,
        values: tuple[str, ...],
    ) -> None:
        terminal_terms = {
            "terminal",
            "complete",
            "completed",
            "completion",
            "finish",
            "finished",
            "finalize",
            "finalized",
            "cancel",
            "cancelled",
            "canceled",
            "failed",
            "failure",
        }
        punctuation = ".,:;!?()[]{}<>\"'`"
        chinese_markers = (
            "任务达到终态",
            "任务进入终态",
            "任务完成",
            "完成任务",
            "任务已完成",
            "任务取消",
            "任务被取消",
            "任务失败",
        )
        for criterion in values:
            folded = criterion.casefold()
            words = {
                part.strip(punctuation)
                for part in folded.replace("-", " ").replace("_", " ").split()
                if part.strip(punctuation)
            }
            self_referential = (
                ("task" in words and bool(words & terminal_terms))
                or any(marker in criterion for marker in chinese_markers)
            )
            if self_referential:
                raise AgentRuntimeValidationError(
                    "completion_criteria must describe evidence observable "
                    "before task completion; self-referential terminal-state "
                    f"criterion is not allowed: {criterion!r}"
                )

    @staticmethod
    def _validate_state_version(value: int) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise AgentRuntimeValidationError(
                "expected_state_version must be an integer."
            )
        if value < 1:
            raise AgentRuntimeValidationError(
                "expected_state_version must be >= 1."
            )
        return value

    @staticmethod
    def _coerce_clarification_policy(
        value: ClarificationPolicy | str,
    ) -> ClarificationPolicy:
        if isinstance(value, ClarificationPolicy):
            return value
        try:
            return ClarificationPolicy(str(value))
        except ValueError as exc:
            raise AgentRuntimeValidationError(
                "clarification_policy must be 'strict' or 'autonomous'."
            ) from exc
