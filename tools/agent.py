from __future__ import annotations

from typing import Any

from core.annotations import EXEC_LOCAL_PROCESS, MODIFY_LOCAL_FILE, READ_ONLY
from core.permissions import PermissionManager
from agent_runtime.protocol import AgentProtocol, build_default_agent_protocol


def _ok(payload: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, **payload}


def _error(
    protocol: AgentProtocol,
    exc: Exception,
    *,
    task_id: str | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "error_type": type(exc).__name__,
        "error": str(exc),
    }
    if task_id:
        try:
            result["context"] = protocol.context(task_id)
        except Exception:
            pass
    return result


def register_agent_tools(
    mcp,
    permissions: PermissionManager,
    *,
    protocol: AgentProtocol | None = None,
) -> AgentProtocol:
    """Register the V1.5-E Host-facing Agent Protocol tools."""
    runtime = protocol or build_default_agent_protocol(permissions)

    def agent_task_create(
        objective: str,
        operation_id: str,
        clarification_policy: str = "autonomous",
        completion_criteria: list[str] | None = None,
        budget: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a persistent Agent task and return its canonical context.

        The task begins in DRAFT. The host should use agent_plan_set next.
        completion_criteria must describe evidence observable before task
        completion; criteria that depend on the task reaching its own terminal
        state are rejected to prevent a completion-gate cycle. operation_id is
        the idempotency key for transport retries.
        """
        try:
            return _ok(
                runtime.create_task(
                    objective=objective,
                    operation_id=operation_id,
                    clarification_policy=clarification_policy,
                    completion_criteria=completion_criteria,
                    budget=budget,
                )
            )
        except Exception as exc:
            return _error(runtime, exc)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_task_create)

    def agent_task_list(
        include_terminal: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        """List persistent Agent tasks so a reconnected host can resume work."""
        try:
            return _ok(runtime.list_tasks(
                include_terminal=include_terminal,
                limit=limit,
            ))
        except Exception as exc:
            return _error(runtime, exc)

    mcp.tool(annotations=READ_ONLY)(agent_task_list)

    def agent_task_context(task_id: str) -> dict[str, Any]:
        """Return the canonical Agent task cursor and protocol next actions."""
        try:
            return _ok({"context": runtime.context(task_id)})
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=READ_ONLY)(agent_task_context)

    def agent_plan_set(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        steps: list[dict[str, Any]],
        reason: str | None = None,
        change_summary: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create or revise the structured task plan.

        Each step may contain step_id, title, intent, dependencies,
        acceptance_criteria and required_verification profile names.
        """
        try:
            return _ok(
                runtime.set_plan(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    steps=steps,
                    reason=reason,
                    change_summary=change_summary,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_plan_set)

    def agent_workspace_open(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        source_root: str,
        base_ref: str = "HEAD",
    ) -> dict[str, Any]:
        """Create the managed Git worktree and start a READY task.

        The source checkout remains unchanged. This action requires configured
        workspace policy and trusted git.exe.
        """
        try:
            return _ok(
                runtime.open_workspace(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    source_root=source_root,
                    base_ref=base_ref,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_workspace_open)

    def agent_workspace_read(
        task_id: str,
        relative_path: str,
        max_chars: int = 50000,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        """Read one file from the task's managed workspace by relative path."""
        try:
            return _ok(
                runtime.workspace_read(
                    task_id=task_id,
                    relative_path=relative_path,
                    max_chars=max_chars,
                    encoding=encoding,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=READ_ONLY)(agent_workspace_read)

    def agent_workspace_search(
        task_id: str,
        query: str,
        case_sensitive: bool = False,
        max_results: int = 100,
        max_file_bytes: int = 1000000,
    ) -> dict[str, Any]:
        """Search bounded UTF-8 text inside the managed workspace."""
        try:
            return _ok(
                runtime.workspace_search(
                    task_id=task_id,
                    query=query,
                    case_sensitive=case_sensitive,
                    max_results=max_results,
                    max_file_bytes=max_file_bytes,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=READ_ONLY)(agent_workspace_search)

    def agent_workspace_diff(task_id: str) -> dict[str, Any]:
        """Return the bounded complete task-workspace change set."""
        try:
            return _ok(runtime.workspace_diff(task_id=task_id))
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=READ_ONLY)(agent_workspace_diff)

    def agent_workspace_cleanup(
        task_id: str,
        operation_id: str,
    ) -> dict[str, Any]:
        """Remove a managed worktree after the task is blocked or terminal."""
        try:
            return _ok(
                runtime.workspace_cleanup(
                    task_id=task_id,
                    operation_id=operation_id,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_workspace_cleanup)

    def agent_workspace_patch(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        patches: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Apply a structured multi-file workspace patch.

        Patch actions are REPLACE, CREATE or DELETE. Existing-file mutations
        require expected_sha256; this tool never accepts shell or git-apply
        input and only runs while the current Step is EXECUTING.
        """
        try:
            return _ok(
                runtime.workspace_patch(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    patches=patches,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_workspace_patch)

    def agent_verification_run(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        profile: str,
    ) -> dict[str, Any]:
        """Run one configured named verification profile.

        The caller cannot provide executable, argv, cwd or environment.
        PASS/FAIL evidence is produced only from the real bounded process.
        """
        try:
            return _ok(
                runtime.run_verification(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    profile=profile,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=EXEC_LOCAL_PROCESS)(agent_verification_run)

    def agent_acceptance_review(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        criterion: str,
        rationale: str,
        scope: str = "step",
        supporting_evidence_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        """Record the MCP host's explicit acceptance judgment.

        This creates AGENT_REVIEW evidence, never VERIFICATION_RESULT. The
        criterion must already exist on the current Step or Task contract.
        """
        try:
            return _ok(
                runtime.acceptance_review(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    criterion=criterion,
                    rationale=rationale,
                    scope=scope,
                    supporting_evidence_ids=supporting_evidence_ids,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_acceptance_review)

    def agent_step_action(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        action: str,
        failure_reason: str | None = None,
    ) -> dict[str, Any]:
        """Advance one lifecycle boundary selected from protocol next_actions.

        Supported actions: start_next_step, begin_verification, begin_review,
        complete_current_step, request_retry, resume_retry, complete_task,
        cancel.
        """
        try:
            return _ok(
                runtime.step_action(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    action=action,
                    failure_reason=failure_reason,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_step_action)

    def agent_clarification_request(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        question: str,
        reason: str | None = None,
        options: list[str] | None = None,
    ) -> dict[str, Any]:
        """Pause the running task and persist a user clarification request."""
        try:
            return _ok(
                runtime.request_clarification(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    question=question,
                    reason=reason,
                    options=options,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_clarification_request)

    def agent_clarification_resolve(
        task_id: str,
        clarification_id: str,
        answer: str,
        requires_replan: bool,
        expected_state_version: int,
        operation_id: str,
    ) -> dict[str, Any]:
        """Persist the user's clarification answer and resume or replan."""
        try:
            return _ok(
                runtime.resolve_clarification(
                    task_id=task_id,
                    clarification_id=clarification_id,
                    answer=answer,
                    requires_replan=requires_replan,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_clarification_resolve)

    def agent_assumption_record(
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        summary: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Persist an explicit autonomous assumption for the current task."""
        try:
            return _ok(
                runtime.record_assumption(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    operation_id=operation_id,
                    summary=summary,
                    reason=reason,
                )
            )
        except Exception as exc:
            return _error(runtime, exc, task_id=task_id)

    mcp.tool(annotations=MODIFY_LOCAL_FILE)(agent_assumption_record)

    return runtime
