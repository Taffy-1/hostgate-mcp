from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable


@dataclass(frozen=True, slots=True)
class WorkflowDecision:
    action: str
    reason: str


class AgentWorkflowEngine:
    """First V1.6 workflow coordinator.

    It coordinates observation and next-action selection without owning tools.
    Execution remains delegated to existing protocol/workspace layers.
    """

    def __init__(self, runtime):
        self.runtime = runtime

    def observe(self, task_id: str) -> dict[str, Any]:
        return self.runtime.context(task_id)

    def decide_next(self, context: dict[str, Any]) -> WorkflowDecision:
        status = context.get("status")
        if status in ("done", "failed", "cancelled"):
            return WorkflowDecision("stop", "terminal task state")
        next_actions = context.get("next_actions", [])
        if next_actions:
            return WorkflowDecision(str(next_actions[0]), "protocol suggested action")
        return WorkflowDecision("observe", "no executable action available")

    def run_once(self, task_id: str) -> WorkflowDecision:
        context = self.observe(task_id)
        return self.decide_next(context)
