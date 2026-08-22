from __future__ import annotations

from .enums import StepStatus, TaskStatus
from .errors import InvalidTransitionError


TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.DRAFT: frozenset(
        {
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.PLANNING: frozenset(
        {
            TaskStatus.READY,
            TaskStatus.DRAFT,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.READY: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.RUNNING: frozenset(
        {
            TaskStatus.NEEDS_USER,
            TaskStatus.PLANNING,
            TaskStatus.BLOCKED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
        }
    ),
    TaskStatus.NEEDS_USER: frozenset(
        {
            TaskStatus.RUNNING,
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.BLOCKED: frozenset(
        {
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        }
    ),
    TaskStatus.FAILED: frozenset(),
    TaskStatus.CANCELLED: frozenset(),
    TaskStatus.COMPLETED: frozenset(),
}


STEP_TRANSITIONS: dict[StepStatus, frozenset[StepStatus]] = {
    StepStatus.PENDING: frozenset(
        {
            StepStatus.READY,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.READY: frozenset(
        {
            StepStatus.EXECUTING,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.EXECUTING: frozenset(
        {
            StepStatus.VERIFYING,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.VERIFYING: frozenset(
        {
            StepStatus.REVIEWING,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.REVIEWING: frozenset(
        {
            StepStatus.COMPLETED,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.RETRY_PENDING: frozenset(
        {
            StepStatus.EXECUTING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        }
    ),
    StepStatus.FAILED: frozenset(),
    StepStatus.COMPLETED: frozenset(),
    StepStatus.SUPERSEDED: frozenset(),
}


def coerce_task_status(value: TaskStatus | str) -> TaskStatus:
    if isinstance(value, TaskStatus):
        return value
    return TaskStatus(str(value))


def coerce_step_status(value: StepStatus | str) -> StepStatus:
    if isinstance(value, StepStatus):
        return value
    return StepStatus(str(value))


def allowed_task_transitions(
    current: TaskStatus | str,
) -> frozenset[TaskStatus]:
    return TASK_TRANSITIONS[coerce_task_status(current)]


def allowed_step_transitions(
    current: StepStatus | str,
) -> frozenset[StepStatus]:
    return STEP_TRANSITIONS[coerce_step_status(current)]


def is_task_transition_allowed(
    current: TaskStatus | str,
    target: TaskStatus | str,
) -> bool:
    current_status = coerce_task_status(current)
    target_status = coerce_task_status(target)
    return target_status in TASK_TRANSITIONS[current_status]


def is_step_transition_allowed(
    current: StepStatus | str,
    target: StepStatus | str,
) -> bool:
    current_status = coerce_step_status(current)
    target_status = coerce_step_status(target)
    return target_status in STEP_TRANSITIONS[current_status]


def validate_task_transition(
    current: TaskStatus | str,
    target: TaskStatus | str,
) -> None:
    current_status = coerce_task_status(current)
    target_status = coerce_task_status(target)
    if target_status not in TASK_TRANSITIONS[current_status]:
        raise InvalidTransitionError(
            entity="task",
            current=current_status.value,
            target=target_status.value,
        )


def validate_step_transition(
    current: StepStatus | str,
    target: StepStatus | str,
) -> None:
    current_status = coerce_step_status(current)
    target_status = coerce_step_status(target)
    if target_status not in STEP_TRANSITIONS[current_status]:
        raise InvalidTransitionError(
            entity="step",
            current=current_status.value,
            target=target_status.value,
        )
