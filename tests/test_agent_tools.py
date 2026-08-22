from __future__ import annotations

from agent_runtime import AgentProtocol, AgentRuntimeEngine, AgentRuntimeStore
from core.permissions import PermissionManager
from tools.agent import register_agent_tools


EXPECTED_AGENT_TOOLS = {
    "agent_task_create",
    "agent_task_context",
    "agent_task_list",
    "agent_plan_set",
    "agent_workspace_open",
    "agent_workspace_read",
    "agent_workspace_search",
    "agent_workspace_diff",
    "agent_workspace_cleanup",
    "agent_workspace_patch",
    "agent_verification_run",
    "agent_acceptance_review",
    "agent_step_action",
    "agent_clarification_request",
    "agent_clarification_resolve",
    "agent_assumption_record",
}


class FakeMCP:
    def __init__(self) -> None:
        self.tools = {}
        self.annotations = {}

    def tool(self, *, annotations=None):
        def register(func):
            self.tools[func.__name__] = func
            self.annotations[func.__name__] = annotations
            return func

        return register


def _protocol(tmp_path):
    store = AgentRuntimeStore(tmp_path / "state.db")
    engine = AgentRuntimeEngine(store)
    return AgentProtocol(
        engine,
        workspace_error="workspace policy not configured",
        verification_error="verification policy not configured",
    )


def test_agent_tool_surface_is_stable_and_high_level(tmp_path):
    mcp = FakeMCP()
    protocol = _protocol(tmp_path)
    returned = register_agent_tools(
        mcp,
        PermissionManager(),
        protocol=protocol,
    )

    assert returned is protocol
    assert set(mcp.tools) == EXPECTED_AGENT_TOOLS
    assert "begin_verification" not in mcp.tools
    assert "record_evidence" not in mcp.tools
    assert "git_worktree_add" not in mcp.tools


def test_agent_tools_return_refreshed_context_and_structured_errors(tmp_path):
    mcp = FakeMCP()
    protocol = _protocol(tmp_path)
    register_agent_tools(mcp, PermissionManager(), protocol=protocol)

    created = mcp.tools["agent_task_create"](
        objective="Do one controlled task",
        operation_id="create",
    )
    assert created["ok"] is True
    task_id = created["context"]["task"]["task_id"]
    assert created["context"]["cursor"]["state_version"] == 1

    listed = mcp.tools["agent_task_list"]()
    assert listed["ok"] is True
    assert listed["tasks"][0]["task_id"] == task_id

    context = mcp.tools["agent_task_context"](task_id=task_id)
    assert context["ok"] is True
    assert context["context"]["next_actions"][0]["tool"] == "agent_plan_set"

    invalid = mcp.tools["agent_step_action"](
        task_id=task_id,
        expected_state_version=1,
        operation_id="invalid",
        action="start_next_step",
    )
    assert invalid["ok"] is False
    assert invalid["error_type"] == "AgentProtocolActionError"
    assert invalid["context"]["task"]["status"] == "DRAFT"


def test_missing_workspace_policy_is_reported_as_readiness_blocker(tmp_path):
    mcp = FakeMCP()
    protocol = _protocol(tmp_path)
    register_agent_tools(mcp, PermissionManager(), protocol=protocol)

    created = mcp.tools["agent_task_create"](
        objective="Task needs workspace",
        operation_id="create",
    )
    task_id = created["context"]["task"]["task_id"]
    planned = mcp.tools["agent_plan_set"](
        task_id=task_id,
        expected_state_version=1,
        operation_id="plan",
        steps=[
            {
                "step_id": "S1",
                "title": "Do work",
                "acceptance_criteria": ["done"],
            }
        ],
    )
    assert planned["ok"] is True
    assert planned["context"]["workspace"]["configured"] is False
    assert planned["context"]["blockers"][0]["code"] == "workspace_unavailable"
    assert all(
        action["tool"] != "agent_workspace_open"
        for action in planned["context"]["next_actions"]
    )
