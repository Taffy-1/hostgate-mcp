from __future__ import annotations

import pytest

from agent_runtime import (
    InvalidTransitionError,
    StepStatus,
    TaskStatus,
)
from agent_runtime.transitions import (
    STEP_TRANSITIONS,
    TASK_TRANSITIONS,
    allowed_step_transitions,
    allowed_task_transitions,
    is_step_transition_allowed,
    is_task_transition_allowed,
    validate_step_transition,
    validate_task_transition,
)


def test_task_transition_graph_matches_frozen_design():
    expected = {
        TaskStatus.DRAFT: {
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.PLANNING: {
            TaskStatus.READY,
            TaskStatus.DRAFT,
            TaskStatus.CANCELLED,
        },
        TaskStatus.READY: {
            TaskStatus.RUNNING,
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.RUNNING: {
            TaskStatus.NEEDS_USER,
            TaskStatus.PLANNING,
            TaskStatus.BLOCKED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
        },
        TaskStatus.NEEDS_USER: {
            TaskStatus.RUNNING,
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.BLOCKED: {
            TaskStatus.PLANNING,
            TaskStatus.CANCELLED,
        },
        TaskStatus.FAILED: set(),
        TaskStatus.CANCELLED: set(),
        TaskStatus.COMPLETED: set(),
    }

    assert set(TASK_TRANSITIONS) == set(TaskStatus)
    for current in TaskStatus:
        assert set(allowed_task_transitions(current)) == expected[current]
        for target in TaskStatus:
            allowed = target in expected[current]
            assert is_task_transition_allowed(current, target) is allowed
            if allowed:
                validate_task_transition(current, target)
            else:
                with pytest.raises(InvalidTransitionError):
                    validate_task_transition(current, target)


def test_step_transition_graph_matches_frozen_design():
    expected = {
        StepStatus.PENDING: {
            StepStatus.READY,
            StepStatus.SUPERSEDED,
        },
        StepStatus.READY: {
            StepStatus.EXECUTING,
            StepStatus.SUPERSEDED,
        },
        StepStatus.EXECUTING: {
            StepStatus.VERIFYING,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        },
        StepStatus.VERIFYING: {
            StepStatus.REVIEWING,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        },
        StepStatus.REVIEWING: {
            StepStatus.COMPLETED,
            StepStatus.RETRY_PENDING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        },
        StepStatus.RETRY_PENDING: {
            StepStatus.EXECUTING,
            StepStatus.FAILED,
            StepStatus.SUPERSEDED,
        },
        StepStatus.FAILED: set(),
        StepStatus.COMPLETED: set(),
        StepStatus.SUPERSEDED: set(),
    }

    assert set(STEP_TRANSITIONS) == set(StepStatus)
    for current in StepStatus:
        assert set(allowed_step_transitions(current)) == expected[current]
        for target in StepStatus:
            allowed = target in expected[current]
            assert is_step_transition_allowed(current, target) is allowed
            if allowed:
                validate_step_transition(current, target)
            else:
                with pytest.raises(InvalidTransitionError):
                    validate_step_transition(current, target)


def test_terminal_task_states_cannot_resume():
    for status in (
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
        TaskStatus.COMPLETED,
    ):
        assert allowed_task_transitions(status) == frozenset()


def test_completed_failed_and_superseded_steps_cannot_resume():
    for status in (
        StepStatus.FAILED,
        StepStatus.COMPLETED,
        StepStatus.SUPERSEDED,
    ):
        assert allowed_step_transitions(status) == frozenset()


def test_transition_helpers_accept_serialized_status_values():
    assert is_task_transition_allowed("DRAFT", "PLANNING") is True
    assert is_step_transition_allowed("READY", "EXECUTING") is True
