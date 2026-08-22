from __future__ import annotations


class AgentRuntimeError(RuntimeError):
    """Base error for the V1.5 Agent Runtime."""


class AgentRuntimeDatabaseError(AgentRuntimeError):
    """SQLite infrastructure or transaction failure."""


class SchemaVersionError(AgentRuntimeError):
    """The Agent Runtime database schema is unsupported or invalid."""


class AgentRuntimeValidationError(AgentRuntimeError):
    """Input or state failed an Agent Runtime validation rule."""


class TaskNotFoundError(AgentRuntimeError):
    def __init__(self, task_id: str) -> None:
        super().__init__(f"Task not found: {task_id}")
        self.task_id = task_id


class InvalidTransitionError(AgentRuntimeError):
    def __init__(
        self,
        *,
        entity: str,
        current: str,
        target: str,
    ) -> None:
        super().__init__(
            f"Invalid {entity} transition: {current} -> {target}."
        )
        self.entity = entity
        self.current = current
        self.target = target


class StaleStateError(AgentRuntimeError):
    def __init__(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        actual_state_version: int,
    ) -> None:
        super().__init__(
            "Task state is stale: "
            f"{task_id} expected version "
            f"{expected_state_version}, actual version "
            f"{actual_state_version}."
        )
        self.task_id = task_id
        self.expected_state_version = expected_state_version
        self.actual_state_version = actual_state_version


class IdempotencyConflictError(AgentRuntimeError):
    def __init__(self, operation_id: str) -> None:
        super().__init__(
            "operation_id was already used for a different request: "
            f"{operation_id}"
        )
        self.operation_id = operation_id


class OperationInProgressError(AgentRuntimeError):
    def __init__(self, operation_id: str) -> None:
        super().__init__(
            "Operation is already in progress and requires reconciliation: "
            f"{operation_id}"
        )
        self.operation_id = operation_id


class OperationPreviouslyFailedError(AgentRuntimeError):
    def __init__(self, operation_id: str) -> None:
        super().__init__(
            "Operation previously failed and cannot be replayed implicitly: "
            f"{operation_id}"
        )
        self.operation_id = operation_id


class PlanValidationError(AgentRuntimeValidationError):
    """A Plan or Step graph failed structural validation."""


class StepNotFoundError(AgentRuntimeError):
    def __init__(self, task_id: str, step_id: str) -> None:
        super().__init__(f"Step not found: {task_id}/{step_id}")
        self.task_id = task_id
        self.step_id = step_id


class AssumptionNotFoundError(AgentRuntimeError):
    def __init__(self, assumption_id: str) -> None:
        super().__init__(f"Assumption not found: {assumption_id}")
        self.assumption_id = assumption_id


class EvidenceGateError(AgentRuntimeError):
    """A Step cannot complete because required evidence is missing."""


class BudgetExceededError(AgentRuntimeError):
    def __init__(self, key: str, current: int | float, limit: int | float) -> None:
        super().__init__(f"Task budget exceeded: {key}={current}, limit={limit}.")
        self.key = key
        self.current = current
        self.limit = limit


class ClarificationNotFoundError(AgentRuntimeError):
    def __init__(self, clarification_id: str) -> None:
        super().__init__(f"Clarification not found: {clarification_id}")
        self.clarification_id = clarification_id


class ClarificationStateError(AgentRuntimeError):
    """Clarification is not in the state required by the operation."""


class TaskCompletionGateError(AgentRuntimeError):
    """Task-level completion criteria are not yet satisfied."""
