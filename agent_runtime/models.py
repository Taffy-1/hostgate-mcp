from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from .enums import (
    AssumptionStatus,
    ClarificationPolicy,
    ClarificationStatus,
    EventType,
    EvidenceType,
    StepStatus,
    TaskStatus,
)
from .errors import AgentRuntimeValidationError


def _require_int(
    name: str,
    value: int,
    *,
    minimum: int,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AgentRuntimeValidationError(
            f"{name} must be an integer."
        )
    if value < minimum:
        raise AgentRuntimeValidationError(
            f"{name} must be >= {minimum}."
        )
    return value


@dataclass(frozen=True, slots=True)
class TaskBudget:
    max_steps: int = 20
    max_retries_per_step: int = 3
    max_replans: int = 3
    max_tool_calls: int = 200
    max_execution_time_seconds: int = 3600

    def __post_init__(self) -> None:
        _require_int(
            "max_steps",
            self.max_steps,
            minimum=1,
        )
        _require_int(
            "max_retries_per_step",
            self.max_retries_per_step,
            minimum=0,
        )
        _require_int(
            "max_replans",
            self.max_replans,
            minimum=0,
        )
        _require_int(
            "max_tool_calls",
            self.max_tool_calls,
            minimum=1,
        )
        _require_int(
            "max_execution_time_seconds",
            self.max_execution_time_seconds,
            minimum=1,
        )

    def to_dict(self) -> dict[str, int]:
        return {
            "max_steps": self.max_steps,
            "max_retries_per_step": self.max_retries_per_step,
            "max_replans": self.max_replans,
            "max_tool_calls": self.max_tool_calls,
            "max_execution_time_seconds": (
                self.max_execution_time_seconds
            ),
        }

    @classmethod
    def from_mapping(
        cls,
        values: Mapping[str, Any] | None,
    ) -> "TaskBudget":
        if values is None:
            return cls()
        return cls(
            max_steps=values.get("max_steps", 20),
            max_retries_per_step=values.get(
                "max_retries_per_step",
                3,
            ),
            max_replans=values.get("max_replans", 3),
            max_tool_calls=values.get("max_tool_calls", 200),
            max_execution_time_seconds=values.get(
                "max_execution_time_seconds",
                3600,
            ),
        )


@dataclass(frozen=True, slots=True)
class TaskRecord:
    task_id: str
    objective: str
    status: TaskStatus
    clarification_policy: ClarificationPolicy
    state_version: int
    budget: TaskBudget
    created_at: datetime
    updated_at: datetime
    completion_criteria: tuple[str, ...] = ()
    current_plan_revision: int | None = None
    current_step_id: str | None = None
    replans_used: int = 0
    tool_calls_used: int = 0
    status_reason_code: str | None = None
    status_summary: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "objective": self.objective,
            "status": self.status.value,
            "clarification_policy": (
                self.clarification_policy.value
            ),
            "state_version": self.state_version,
            "budget": self.budget.to_dict(),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "completion_criteria": list(self.completion_criteria),
            "current_plan_revision": self.current_plan_revision,
            "current_step_id": self.current_step_id,
            "replans_used": self.replans_used,
            "tool_calls_used": self.tool_calls_used,
            "status_reason_code": self.status_reason_code,
            "status_summary": self.status_summary,
        }

    @classmethod
    def from_dict(
        cls,
        value: Mapping[str, Any],
    ) -> "TaskRecord":
        return cls(
            task_id=str(value["task_id"]),
            objective=str(value["objective"]),
            status=TaskStatus(str(value["status"])),
            clarification_policy=ClarificationPolicy(
                str(value["clarification_policy"])
            ),
            state_version=int(value["state_version"]),
            budget=TaskBudget.from_mapping(value.get("budget")),
            created_at=datetime.fromisoformat(
                str(value["created_at"])
            ),
            updated_at=datetime.fromisoformat(
                str(value["updated_at"])
            ),
            completion_criteria=tuple(
                str(item) for item in value.get("completion_criteria", ())
            ),
            current_plan_revision=(
                int(value["current_plan_revision"])
                if value.get("current_plan_revision")
                is not None
                else None
            ),
            current_step_id=(
                str(value["current_step_id"])
                if value.get("current_step_id")
                is not None
                else None
            ),
            replans_used=int(value.get("replans_used", 0)),
            tool_calls_used=int(
                value.get("tool_calls_used", 0)
            ),
            status_reason_code=(
                str(value["status_reason_code"])
                if value.get("status_reason_code")
                is not None
                else None
            ),
            status_summary=(
                str(value["status_summary"])
                if value.get("status_summary")
                is not None
                else None
            ),
        )


@dataclass(frozen=True, slots=True)
class EventRecord:
    event_id: str
    sequence: int
    task_id: str
    event_type: EventType
    timestamp: datetime
    summary: str
    step_id: str | None = None
    reason_code: str | None = None
    evidence_id: str | None = None
    metadata: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class TaskMutationResult:
    task: TaskRecord
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class StepSpec:
    step_id: str
    title: str
    intent: str | None = None
    dependencies: tuple[str, ...] = ()
    acceptance_criteria: tuple[str, ...] = ()
    required_verification: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlanRecord:
    task_id: str
    plan_id: str
    revision: int
    reason: str | None
    is_active: bool
    created_at: datetime
    change_summary: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class StepRecord:
    task_id: str
    plan_revision: int
    step_id: str
    position: int
    title: str
    intent: str | None
    status: StepStatus
    dependencies: tuple[str, ...]
    acceptance_criteria: tuple[str, ...]
    required_verification: tuple[str, ...]
    retry_count: int
    last_failure_reason: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AssumptionRecord:
    assumption_id: str
    task_id: str
    step_id: str | None
    status: AssumptionStatus
    summary: str
    reason: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    evidence_id: str
    task_id: str
    step_id: str | None
    evidence_type: EvidenceType
    summary: str
    created_at: datetime
    payload: Mapping[str, Any] | None = None
    digest: str | None = None


@dataclass(frozen=True, slots=True)
class PlanMutationResult:
    task: TaskRecord
    plan: PlanRecord
    steps: tuple[StepRecord, ...]
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class StepMutationResult:
    task: TaskRecord
    step: StepRecord
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class AssumptionMutationResult:
    task: TaskRecord
    assumption: AssumptionRecord
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class EvidenceMutationResult:
    task: TaskRecord
    evidence: EvidenceRecord
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class BudgetCheckResult:
    task: TaskRecord
    allowed: bool
    reason_code: str | None
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class ClarificationRecord:
    clarification_id: str
    task_id: str
    step_id: str | None
    status: ClarificationStatus
    question: str
    reason: str | None
    options: tuple[str, ...]
    answer: str | None
    created_at: datetime
    resolved_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ClarificationMutationResult:
    task: TaskRecord
    clarification: ClarificationRecord
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class RecoveryAction:
    task_id: str
    previous_status: TaskStatus
    recovered_status: TaskStatus
    step_id: str | None
    reason_code: str
    state_version: int


@dataclass(frozen=True, slots=True)
class TaskContext:
    task: TaskRecord
    plan: PlanRecord | None
    steps: tuple[StepRecord, ...]
    current_step: StepRecord | None
    assumptions: tuple[AssumptionRecord, ...]
    evidence: tuple[EvidenceRecord, ...]
    clarifications: tuple[ClarificationRecord, ...]
    budget_remaining: Mapping[str, int]
    next_allowed_actions: tuple[str, ...]
