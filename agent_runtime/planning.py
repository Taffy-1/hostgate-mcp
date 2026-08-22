from __future__ import annotations

from collections.abc import Iterable

from .errors import PlanValidationError
from .models import StepSpec


MAX_STEP_ID_CHARS = 120
MAX_STEP_TITLE_CHARS = 500
MAX_STEP_INTENT_CHARS = 4000
MAX_CRITERION_CHARS = 2000
MAX_VERIFICATION_NAME_CHARS = 200


def _text(value: str, *, field: str, max_chars: int) -> str:
    if not isinstance(value, str):
        raise PlanValidationError(f"{field} must be a string.")
    normalized = value.strip()
    if not normalized:
        raise PlanValidationError(f"{field} cannot be empty.")
    if len(normalized) > max_chars:
        raise PlanValidationError(
            f"{field} exceeds {max_chars} characters."
        )
    return normalized


def _optional_text(
    value: str | None,
    *,
    field: str,
    max_chars: int,
) -> str | None:
    if value is None:
        return None
    return _text(value, field=field, max_chars=max_chars)


def _unique_texts(
    values: Iterable[str],
    *,
    field: str,
    max_chars: int,
    allow_empty: bool,
) -> tuple[str, ...]:
    normalized = tuple(
        _text(value, field=field, max_chars=max_chars)
        for value in values
    )
    if not allow_empty and not normalized:
        raise PlanValidationError(f"{field} cannot be empty.")
    if len(set(normalized)) != len(normalized):
        raise PlanValidationError(f"{field} contains duplicate values.")
    return normalized


def normalize_plan_steps(
    steps: Iterable[StepSpec],
    *,
    max_steps: int,
) -> tuple[StepSpec, ...]:
    normalized: list[StepSpec] = []

    for raw in steps:
        if not isinstance(raw, StepSpec):
            raise PlanValidationError("steps must contain StepSpec values.")
        normalized.append(
            StepSpec(
                step_id=_text(
                    raw.step_id,
                    field="step_id",
                    max_chars=MAX_STEP_ID_CHARS,
                ),
                title=_text(
                    raw.title,
                    field="step.title",
                    max_chars=MAX_STEP_TITLE_CHARS,
                ),
                intent=_optional_text(
                    raw.intent,
                    field="step.intent",
                    max_chars=MAX_STEP_INTENT_CHARS,
                ),
                dependencies=_unique_texts(
                    raw.dependencies,
                    field="step.dependencies",
                    max_chars=MAX_STEP_ID_CHARS,
                    allow_empty=True,
                ),
                acceptance_criteria=_unique_texts(
                    raw.acceptance_criteria,
                    field="step.acceptance_criteria",
                    max_chars=MAX_CRITERION_CHARS,
                    allow_empty=False,
                ),
                required_verification=_unique_texts(
                    raw.required_verification,
                    field="step.required_verification",
                    max_chars=MAX_VERIFICATION_NAME_CHARS,
                    allow_empty=True,
                ),
            )
        )

    if not normalized:
        raise PlanValidationError("Plan must contain at least one Step.")
    if len(normalized) > max_steps:
        raise PlanValidationError(
            f"Plan contains {len(normalized)} steps; max_steps is {max_steps}."
        )

    ids = [step.step_id for step in normalized]
    if len(set(ids)) != len(ids):
        raise PlanValidationError("Plan contains duplicate Step IDs.")

    known = set(ids)
    for step in normalized:
        for dependency in step.dependencies:
            if dependency not in known:
                raise PlanValidationError(
                    f"Step {step.step_id} depends on unknown Step {dependency}."
                )
            if dependency == step.step_id:
                raise PlanValidationError(
                    f"Step {step.step_id} cannot depend on itself."
                )

    graph = {
        step.step_id: step.dependencies
        for step in normalized
    }
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(step_id: str) -> None:
        if step_id in visited:
            return
        if step_id in visiting:
            raise PlanValidationError("Plan dependency graph contains a cycle.")
        visiting.add(step_id)
        for dependency in graph[step_id]:
            visit(dependency)
        visiting.remove(step_id)
        visited.add(step_id)

    for step_id in ids:
        visit(step_id)

    return tuple(normalized)
