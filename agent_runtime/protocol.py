from __future__ import annotations

from dataclasses import fields, is_dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping

from core.constants import AGENT_RUNTIME_DATA_DIR
from core.execution_config import ExecutionConfigError, load_execution_config
from core.permissions import PermissionManager

from .change_engine import WorkspaceChangeEngine
from .engine import AgentRuntimeEngine
from .enums import (
    ClarificationStatus,
    EvidenceType,
    PatchAction,
    StepStatus,
    TaskStatus,
)
from .errors import AgentRuntimeValidationError
from .models import StepSpec, TaskBudget, TaskContext
from .store import AgentRuntimeStore
from .verification_config import VerificationConfigError, load_verification_config
from .verification_engine import VerificationEngine
from .workspace_config import AgentRuntimeConfigError, load_agent_runtime_config
from .workspace_provider import (
    GitWorktreeProvider,
    WorkspaceProviderError,
    build_git_worktree_provider,
)


PROTOCOL_VERSION = 1
DEFAULT_AGENT_RUNTIME_DATABASE = AGENT_RUNTIME_DATA_DIR / "agent_runtime.db"


class AgentProtocolError(AgentRuntimeValidationError):
    """High-level Host-facing Agent Protocol request is invalid."""


class AgentProtocolConfigurationError(AgentProtocolError):
    """A protocol capability is unavailable because policy is not configured."""


class AgentProtocolActionError(AgentProtocolError):
    """The requested high-level action is not valid in the current task state."""


class AgentProtocol:
    """Host-facing facade over the frozen V1.5-A through V1.5-D layers.

    The protocol intentionally owns no new OS capability. It combines state,
    workspace, change and verification semantics into a stable interface for
    an MCP host. Every mutating method returns a refreshed context so the host
    can reason from the new canonical cursor instead of conversational memory.
    """

    def __init__(
        self,
        engine: AgentRuntimeEngine,
        *,
        provider: GitWorktreeProvider | None = None,
        change_engine: WorkspaceChangeEngine | None = None,
        verification_engine: VerificationEngine | None = None,
        workspace_error: str | None = None,
        verification_error: str | None = None,
    ) -> None:
        if not isinstance(engine, AgentRuntimeEngine):
            raise TypeError("engine must be an AgentRuntimeEngine.")
        if provider is not None and not isinstance(provider, GitWorktreeProvider):
            raise TypeError("provider must be a GitWorktreeProvider or None.")
        if change_engine is not None and not isinstance(
            change_engine,
            WorkspaceChangeEngine,
        ):
            raise TypeError(
                "change_engine must be a WorkspaceChangeEngine or None."
            )
        if verification_engine is not None and not isinstance(
            verification_engine,
            VerificationEngine,
        ):
            raise TypeError(
                "verification_engine must be a VerificationEngine or None."
            )
        if change_engine is not None and provider is None:
            raise ValueError("change_engine requires provider.")
        if verification_engine is not None and provider is None:
            raise ValueError("verification_engine requires provider.")

        self.engine = engine
        self.store = engine.store
        self.provider = provider
        self.change_engine = change_engine
        self.verification_engine = verification_engine
        self.workspace_error = workspace_error
        self.verification_error = verification_error

    # ------------------------------------------------------------------
    # Context / recovery
    # ------------------------------------------------------------------

    def context(self, task_id: str) -> dict[str, Any]:
        context = self.engine.task_context(task_id)
        latest_verification = self._latest_verification(context)
        satisfied_step_criteria = self._satisfied_step_criteria(context)
        satisfied_task_criteria = self._satisfied_task_criteria(context)
        verification = self._verification_context(
            context,
            latest_verification,
        )
        workspace = self._workspace_context(context)
        blockers = self._blockers(
            context,
            workspace,
            verification,
        )
        next_actions = self._next_actions(
            context,
            workspace,
            verification,
            satisfied_step_criteria,
            satisfied_task_criteria,
        )
        return {
            "protocol_version": PROTOCOL_VERSION,
            "cursor": {
                "task_id": context.task.task_id,
                "state_version": context.task.state_version,
            },
            "task": _jsonable(context.task),
            "plan": _jsonable(context.plan),
            "steps": _jsonable(context.steps),
            "current_step": _jsonable(context.current_step),
            "assumptions": _jsonable(context.assumptions),
            "clarifications": _jsonable(context.clarifications),
            "evidence": self._compact_evidence(context),
            "budget_remaining": dict(context.budget_remaining),
            "workspace": workspace,
            "verification": verification,
            "acceptance": {
                "step_satisfied": sorted(satisfied_step_criteria),
                "task_satisfied": sorted(satisfied_task_criteria),
            },
            "blockers": blockers,
            "next_actions": next_actions,
        }

    def recover_runtime(self) -> dict[str, Any]:
        verification_actions: tuple[Any, ...] = ()
        if self.verification_engine is not None:
            verification_actions = (
                self.verification_engine.recover_interrupted_verifications()
            )

        patch_actions: tuple[Any, ...] = ()
        workspace_actions: tuple[Any, ...] = ()
        task_actions: tuple[Any, ...] = ()
        if self.change_engine is not None:
            recovered = self.change_engine.recover_runtime()
            patch_actions = recovered.patch_actions
            workspace_actions = recovered.workspace_runtime.workspace_actions
            task_actions = recovered.workspace_runtime.task_actions
        elif self.provider is not None:
            recovered = self.provider.recover_runtime()
            workspace_actions = recovered.workspace_actions
            task_actions = recovered.task_actions
        else:
            task_actions = self.engine.recover_interrupted_tasks()

        return {
            "verification_actions": _jsonable(verification_actions),
            "patch_actions": _jsonable(patch_actions),
            "workspace_actions": _jsonable(workspace_actions),
            "task_actions": _jsonable(task_actions),
        }

    # ------------------------------------------------------------------
    # Task / plan
    # ------------------------------------------------------------------

    def list_tasks(
        self,
        *,
        include_terminal: bool = False,
        limit: int = 100,
    ) -> dict[str, Any]:
        if not isinstance(include_terminal, bool):
            raise AgentProtocolError("include_terminal must be a boolean.")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1 or limit > 500:
            raise AgentProtocolError("limit must be an integer between 1 and 500.")
        terminal = (
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
            TaskStatus.COMPLETED.value,
        )
        with self.store._connection() as db:
            if include_terminal:
                rows = db.execute(
                    "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            else:
                rows = db.execute(
                    """
                    SELECT * FROM tasks
                    WHERE status NOT IN (?, ?, ?)
                    ORDER BY updated_at DESC LIMIT ?
                    """,
                    (*terminal, limit),
                ).fetchall()
        tasks = []
        for row in rows:
            task = self.store._task_from_row(row)
            tasks.append(
                {
                    "task_id": task.task_id,
                    "objective": task.objective,
                    "status": task.status.value,
                    "state_version": task.state_version,
                    "current_plan_revision": task.current_plan_revision,
                    "current_step_id": task.current_step_id,
                    "status_reason_code": task.status_reason_code,
                    "status_summary": task.status_summary,
                    "updated_at": task.updated_at.isoformat(),
                }
            )
        return {
            "protocol_version": PROTOCOL_VERSION,
            "tasks": tasks,
            "include_terminal": include_terminal,
        }

    def create_task(
        self,
        *,
        objective: str,
        operation_id: str,
        clarification_policy: str = "autonomous",
        budget: Mapping[str, Any] | None = None,
        completion_criteria: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        result = self.store.create_task(
            objective=objective,
            operation_id=operation_id,
            clarification_policy=clarification_policy,
            budget=(TaskBudget.from_mapping(budget) if budget is not None else None),
            completion_criteria=completion_criteria,
        )
        return self._response(
            result.task.task_id,
            result=result,
        )

    def set_plan(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        steps: Iterable[Mapping[str, Any]],
        reason: str | None = None,
        change_summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        specs = self._step_specs(steps)
        self._validate_plan_verification_profiles(specs)
        result = self.engine.set_plan(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            steps=specs,
            reason=reason,
            change_summary=change_summary,
        )
        return self._response(task_id, result=result)

    # ------------------------------------------------------------------
    # Workspace / change
    # ------------------------------------------------------------------

    def open_workspace(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        source_root: str,
        base_ref: str = "HEAD",
    ) -> dict[str, Any]:
        provider = self._require_provider()
        self._require_protocol_action(task_id, "agent_workspace_open")
        result = provider.prepare(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            source_root=source_root,
            base_ref=base_ref,
        )
        return self._response(task_id, result=result)

    def workspace_read(
        self,
        *,
        task_id: str,
        relative_path: str,
        max_chars: int = 50_000,
        encoding: str = "utf-8",
    ) -> dict[str, Any]:
        change = self._require_change_engine()
        self._require_protocol_action(task_id, "agent_workspace_read")
        result = change.read(
            task_id=task_id,
            relative_path=relative_path,
            max_chars=max_chars,
            encoding=encoding,
        )
        return self._response(task_id, result=result)

    def workspace_search(
        self,
        *,
        task_id: str,
        query: str,
        case_sensitive: bool = False,
        max_results: int = 100,
        max_file_bytes: int = 1_000_000,
    ) -> dict[str, Any]:
        change = self._require_change_engine()
        self._require_protocol_action(task_id, "agent_workspace_search")
        result = change.search(
            task_id=task_id,
            query=query,
            case_sensitive=case_sensitive,
            max_results=max_results,
            max_file_bytes=max_file_bytes,
        )
        return self._response(task_id, result=result)

    def workspace_diff(self, *, task_id: str) -> dict[str, Any]:
        change = self._require_change_engine()
        self._require_protocol_action(task_id, "agent_workspace_diff")
        result = change.diff(task_id=task_id)
        return self._response(task_id, result=result)

    def workspace_cleanup(
        self,
        *,
        task_id: str,
        operation_id: str,
    ) -> dict[str, Any]:
        provider = self._require_provider()
        self._require_protocol_action(task_id, "agent_workspace_cleanup")
        result = provider.cleanup(
            task_id=task_id,
            operation_id=operation_id,
        )
        return self._response(task_id, result=result)

    def workspace_patch(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        patches: Iterable[Mapping[str, Any]],
    ) -> dict[str, Any]:
        from .change_engine import TextPatch

        change = self._require_change_engine()
        self._require_protocol_action(task_id, "agent_workspace_patch")
        normalized: list[TextPatch] = []
        for index, raw in enumerate(patches):
            if not isinstance(raw, Mapping):
                raise AgentProtocolError(f"patches[{index}] must be an object.")
            try:
                action = PatchAction(str(raw.get("action", "")).upper())
            except ValueError as exc:
                raise AgentProtocolError(
                    f"patches[{index}].action must be REPLACE, CREATE or DELETE."
                ) from exc
            normalized.append(
                TextPatch(
                    relative_path=str(raw.get("relative_path", "")),
                    action=action,
                    expected_sha256=(
                        str(raw["expected_sha256"])
                        if raw.get("expected_sha256") is not None
                        else None
                    ),
                    old_text=(
                        str(raw["old_text"])
                        if raw.get("old_text") is not None
                        else None
                    ),
                    new_text=(
                        str(raw["new_text"])
                        if raw.get("new_text") is not None
                        else None
                    ),
                    expected_count=int(raw.get("expected_count", 1)),
                )
            )
        result = change.apply_patch(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            patches=tuple(normalized),
        )
        return self._response(task_id, result=result)

    # ------------------------------------------------------------------
    # Verification / review
    # ------------------------------------------------------------------

    def run_verification(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        profile: str,
    ) -> dict[str, Any]:
        verifier = self._require_verification_engine()
        self._require_protocol_action(task_id, "agent_verification_run")
        result = verifier.run_profile(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            profile=profile,
        )
        return self._response(task_id, result=result)

    def acceptance_review(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        criterion: str,
        rationale: str,
        scope: str = "step",
        supporting_evidence_ids: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        scope_value = str(scope).strip().lower()
        if scope_value not in {"step", "task"}:
            raise AgentProtocolError("scope must be 'step' or 'task'.")
        context = self.engine.task_context(task_id)
        criterion_value = str(criterion).strip()
        if not criterion_value:
            raise AgentProtocolError("criterion cannot be empty.")
        rationale_value = str(rationale).strip()
        if not rationale_value:
            raise AgentProtocolError("rationale cannot be empty.")

        evidence_ids = self._validate_supporting_evidence(
            context,
            supporting_evidence_ids,
            scope=scope_value,
        )
        if scope_value == "step":
            self._require_protocol_action(task_id, "agent_acceptance_review")
            step = context.current_step
            if step is None or step.status is not StepStatus.REVIEWING:
                raise AgentProtocolActionError(
                    "Step acceptance review requires current Step REVIEWING."
                )
            if criterion_value not in step.acceptance_criteria:
                raise AgentProtocolError(
                    "criterion is not declared by the current Step."
                )
            payload = {
                "acceptance_criteria": [criterion_value],
                "reviewer": "mcp_host",
                "rationale": rationale_value,
                "supporting_evidence_ids": list(evidence_ids),
            }
            step_id = step.step_id
        else:
            self._require_protocol_action(task_id, "agent_acceptance_review")
            if context.current_step is not None:
                raise AgentProtocolActionError(
                    "Task acceptance review requires no active current Step."
                )
            if criterion_value not in context.task.completion_criteria:
                raise AgentProtocolError(
                    "criterion is not declared by the Task completion criteria."
                )
            payload = {
                "criterion": criterion_value,
                "reviewer": "mcp_host",
                "rationale": rationale_value,
                "supporting_evidence_ids": list(evidence_ids),
            }
            step_id = None

        result = self.engine.record_evidence(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            evidence_type=EvidenceType.AGENT_REVIEW,
            summary=f"Agent review accepted criterion: {criterion_value}",
            step_id=step_id,
            payload=payload,
        )
        return self._response(task_id, result=result)

    # ------------------------------------------------------------------
    # Lifecycle / clarification / assumptions
    # ------------------------------------------------------------------

    def step_action(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        action: str,
        failure_reason: str | None = None,
    ) -> dict[str, Any]:
        action_value = str(action).strip().lower()
        mapping = {
            "start_next_step": "agent_step_action:start_next_step",
            "begin_verification": "agent_step_action:begin_verification",
            "begin_review": "agent_step_action:begin_review",
            "complete_current_step": "agent_step_action:complete_current_step",
            "request_retry": "agent_step_action:request_retry",
            "resume_retry": "agent_step_action:resume_retry",
            "complete_task": "agent_step_action:complete_task",
            "cancel": "agent_step_action:cancel",
        }
        if action_value not in mapping:
            raise AgentProtocolError(
                "Unsupported step action. Expected one of: "
                + ", ".join(sorted(mapping))
            )
        self._require_protocol_action(task_id, mapping[action_value])

        if action_value == "start_next_step":
            result = self.engine.start_next_step(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        elif action_value == "begin_verification":
            result = self.engine.begin_verification(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        elif action_value == "begin_review":
            result = self.engine.begin_review(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        elif action_value == "complete_current_step":
            result = self.engine.complete_current_step(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        elif action_value == "request_retry":
            if not failure_reason or not str(failure_reason).strip():
                raise AgentProtocolError(
                    "failure_reason is required for request_retry."
                )
            result = self.engine.request_retry(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
                failure_reason=str(failure_reason),
            )
        elif action_value == "resume_retry":
            result = self.engine.resume_retry(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        elif action_value == "complete_task":
            result = self.engine.complete_task(
                task_id=task_id,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
            )
        else:
            result = self.store.transition_task(
                task_id=task_id,
                target_status=TaskStatus.CANCELLED,
                expected_state_version=expected_state_version,
                operation_id=operation_id,
                summary="Task cancelled through Agent Protocol.",
            )
        return self._response(task_id, result=result)

    def request_clarification(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        question: str,
        reason: str | None = None,
        options: Iterable[str] | None = None,
    ) -> dict[str, Any]:
        self._require_protocol_action(task_id, "agent_clarification_request")
        result = self.engine.request_clarification(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            question=question,
            reason=reason,
            options=tuple(options or ()),
        )
        return self._response(task_id, result=result)

    def resolve_clarification(
        self,
        *,
        task_id: str,
        clarification_id: str,
        answer: str,
        requires_replan: bool,
        expected_state_version: int,
        operation_id: str,
    ) -> dict[str, Any]:
        self._require_protocol_action(task_id, "agent_clarification_resolve")
        result = self.engine.resolve_clarification(
            task_id=task_id,
            clarification_id=clarification_id,
            answer=answer,
            requires_replan=requires_replan,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
        )
        return self._response(task_id, result=result)

    def record_assumption(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        summary: str,
        reason: str | None = None,
    ) -> dict[str, Any]:
        self._require_protocol_action(task_id, "agent_assumption_record")
        context = self.engine.task_context(task_id)
        result = self.engine.record_assumption(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            summary=summary,
            reason=reason,
            step_id=(
                context.current_step.step_id
                if context.current_step is not None
                else None
            ),
        )
        return self._response(task_id, result=result)

    # ------------------------------------------------------------------
    # Protocol context helpers
    # ------------------------------------------------------------------

    def _response(
        self,
        task_id: str,
        *,
        result: Any,
    ) -> dict[str, Any]:
        return {
            "result": _jsonable(result),
            "context": self.context(task_id),
        }

    def _workspace_context(self, context: TaskContext) -> dict[str, Any]:
        if self.provider is None:
            return {
                "configured": False,
                "exists": False,
                "error": self.workspace_error or "Workspace capability is unavailable.",
            }
        try:
            workspace = self.provider.get_workspace(context.task.task_id)
        except WorkspaceProviderError:
            return {
                "configured": True,
                "exists": False,
                "error": None,
            }
        capability = self.provider.security.build_capability(
            task=context.task,
            workspace=workspace,
        )
        safe_available = (
            workspace.status.value not in {"REMOVED", "ORPHANED"}
            and capability.can_read
        )
        return {
            "configured": True,
            "recorded": True,
            "exists": safe_available,
            "cleanup_allowed": (
                workspace.status.value in {"ACTIVE", "READ_ONLY_REVIEW"}
                and context.task.status in {
                    TaskStatus.BLOCKED,
                    TaskStatus.FAILED,
                    TaskStatus.CANCELLED,
                    TaskStatus.COMPLETED,
                }
            ),
            "workspace_id": workspace.workspace_id,
            "status": workspace.status.value,
            "source_repo_root": str(workspace.source_repo_root),
            "base_commit": workspace.base_commit,
            "current_head": workspace.current_head,
            "detached": workspace.detached,
            "source_dirty": workspace.source_dirty,
            "source_tracked_changes_count": workspace.tracked_changes_count,
            "source_untracked_count": workspace.untracked_count,
            "capability": {
                "status": capability.status.value,
                "can_read": capability.can_read,
                "can_write": capability.can_write,
                "can_exec": capability.can_exec,
            },
        }

    def _verification_context(
        self,
        context: TaskContext,
        latest: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, Any]:
        if self.verification_engine is None:
            profiles: list[str] = []
            configured = False
        else:
            profiles = sorted(
                profile.name for profile in self.verification_engine.config.profiles
            )
            configured = True
        required = (
            list(context.current_step.required_verification)
            if context.current_step is not None
            else []
        )
        missing_or_failed = [
            profile
            for profile in required
            if latest.get(profile, {}).get("passed") is not True
        ]
        return {
            "configured": configured,
            "profiles": profiles,
            "required_for_current_step": required,
            "latest_results": dict(latest),
            "missing_or_failed": missing_or_failed,
            "all_required_passed": not missing_or_failed,
            "error": (
                None
                if configured
                else self.verification_error
                or "Verification capability is unavailable."
            ),
        }

    @staticmethod
    def _latest_verification(context: TaskContext) -> dict[str, dict[str, Any]]:
        latest: dict[str, dict[str, Any]] = {}
        current_step_id = (
            context.current_step.step_id if context.current_step is not None else None
        )
        for item in context.evidence:
            if item.evidence_type is not EvidenceType.VERIFICATION_RESULT:
                continue
            if current_step_id is not None and item.step_id != current_step_id:
                continue
            payload = item.payload or {}
            profile = payload.get("profile")
            passed = payload.get("passed")
            if not isinstance(profile, str) or not isinstance(passed, bool):
                continue
            latest[profile] = {
                "passed": passed,
                "timed_out": payload.get("timed_out"),
                "return_code": payload.get("return_code"),
                "duration_ms": payload.get("duration_ms"),
                "evidence_id": item.evidence_id,
                "created_at": item.created_at.isoformat(),
            }
        return latest

    @staticmethod
    def _satisfied_step_criteria(context: TaskContext) -> set[str]:
        if context.current_step is None:
            return set()
        result: set[str] = set()
        for item in context.evidence:
            if item.step_id != context.current_step.step_id:
                continue
            payload = item.payload or {}
            values = payload.get("acceptance_criteria", ())
            if isinstance(values, (list, tuple)):
                result.update(str(value) for value in values)
        return result

    @staticmethod
    def _satisfied_task_criteria(context: TaskContext) -> set[str]:
        result: set[str] = set()
        for item in context.evidence:
            if item.step_id is not None:
                continue
            payload = item.payload or {}
            criterion = payload.get("criterion")
            if not isinstance(criterion, str):
                continue
            if (
                item.evidence_type is EvidenceType.VERIFICATION_RESULT
                and payload.get("passed") is not True
            ):
                continue
            result.add(criterion)
        return result

    def _compact_evidence(self, context: TaskContext) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for item in context.evidence[-50:]:
            payload = dict(item.payload or {})
            if item.evidence_type is EvidenceType.VERIFICATION_RESULT:
                payload = {
                    key: payload.get(key)
                    for key in (
                        "profile",
                        "passed",
                        "timed_out",
                        "return_code",
                        "duration_ms",
                        "workspace_id",
                        "argv_digest",
                        "stdout_sha256",
                        "stderr_sha256",
                    )
                    if key in payload
                }
            result.append(
                {
                    "evidence_id": item.evidence_id,
                    "step_id": item.step_id,
                    "type": item.evidence_type.value,
                    "summary": item.summary,
                    "digest": item.digest,
                    "payload": _jsonable(payload),
                    "created_at": item.created_at.isoformat(),
                }
            )
        return result

    def _blockers(
        self,
        context: TaskContext,
        workspace: Mapping[str, Any],
        verification: Mapping[str, Any],
    ) -> list[dict[str, str]]:
        blockers: list[dict[str, str]] = []
        task = context.task
        if task.status is TaskStatus.BLOCKED:
            blockers.append(
                {
                    "code": task.status_reason_code or "task_blocked",
                    "detail": task.status_summary or "Task is blocked.",
                }
            )
        if task.status is TaskStatus.READY and not workspace.get("configured"):
            blockers.append(
                {
                    "code": "workspace_unavailable",
                    "detail": str(workspace.get("error") or "Workspace unavailable."),
                }
            )
        if (
            context.current_step is not None
            and context.current_step.required_verification
            and not verification.get("configured")
        ):
            blockers.append(
                {
                    "code": "verification_unavailable",
                    "detail": str(
                        verification.get("error") or "Verification unavailable."
                    ),
                }
            )
        if task.status is TaskStatus.NEEDS_USER:
            open_items = [
                item
                for item in context.clarifications
                if item.status is ClarificationStatus.OPEN
            ]
            if open_items:
                blockers.append(
                    {
                        "code": "clarification_required",
                        "detail": open_items[-1].question,
                    }
                )
        return blockers

    def _next_actions(
        self,
        context: TaskContext,
        workspace: Mapping[str, Any],
        verification: Mapping[str, Any],
        satisfied_step_criteria: set[str],
        satisfied_task_criteria: set[str],
    ) -> list[dict[str, Any]]:
        task = context.task
        actions: list[dict[str, Any]] = []

        def add(tool: str, **kwargs: Any) -> None:
            item: dict[str, Any] = {"tool": tool}
            item.update(kwargs)
            actions.append(item)

        if task.status in {TaskStatus.DRAFT, TaskStatus.PLANNING}:
            add("agent_plan_set")
            add("agent_step_action", action="cancel")
            return actions
        if task.status is TaskStatus.READY:
            if workspace.get("configured"):
                add("agent_workspace_open")
            add("agent_plan_set")
            add("agent_step_action", action="cancel")
            return actions
        if task.status is TaskStatus.NEEDS_USER:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
            if any(
                item.status is ClarificationStatus.OPEN
                for item in context.clarifications
            ):
                add("agent_clarification_resolve")
            add("agent_step_action", action="cancel")
            return actions
        if task.status is TaskStatus.BLOCKED:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
                if workspace.get("cleanup_allowed"):
                    add("agent_workspace_cleanup")
            add("agent_plan_set")
            add("agent_step_action", action="cancel")
            return actions
        if task.status in {
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
        }:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
                if workspace.get("cleanup_allowed"):
                    add("agent_workspace_cleanup")
            return actions
        if task.status is not TaskStatus.RUNNING:
            return actions

        if context.current_step is None:
            if context.steps and all(
                step.status is StepStatus.COMPLETED for step in context.steps
            ):
                missing_task = [
                    value
                    for value in task.completion_criteria
                    if value not in satisfied_task_criteria
                ]
                if missing_task:
                    add(
                        "agent_acceptance_review",
                        scope="task",
                        criteria=missing_task,
                    )
                else:
                    add("agent_step_action", action="complete_task")
            else:
                add("agent_step_action", action="start_next_step")
                add("agent_plan_set")
                add("agent_clarification_request")
            add("agent_step_action", action="cancel")
            return actions

        step = context.current_step
        if step.status is StepStatus.EXECUTING:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
                if workspace.get("capability", {}).get("can_write"):
                    add("agent_workspace_patch")
            if verification.get("configured"):
                add(
                    "agent_verification_run",
                    profiles=(
                        list(step.required_verification)
                        if step.required_verification
                        else list(verification.get("profiles", ()))
                    ),
                )
            add("agent_step_action", action="begin_verification")
            add("agent_clarification_request")
            add("agent_assumption_record")
            add("agent_step_action", action="request_retry")
            add("agent_step_action", action="cancel")
            return actions

        if step.status is StepStatus.VERIFYING:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
            if verification.get("configured"):
                add(
                    "agent_verification_run",
                    profiles=list(verification.get("missing_or_failed", ()))
                    or list(verification.get("profiles", ())),
                )
            if verification.get("all_required_passed"):
                add("agent_step_action", action="begin_review")
            add("agent_clarification_request")
            add("agent_step_action", action="request_retry")
            add("agent_step_action", action="cancel")
            return actions

        if step.status is StepStatus.REVIEWING:
            if workspace.get("exists"):
                add("agent_workspace_read")
                add("agent_workspace_search")
                add("agent_workspace_diff")
            missing_step = [
                value
                for value in step.acceptance_criteria
                if value not in satisfied_step_criteria
            ]
            if missing_step:
                add(
                    "agent_acceptance_review",
                    scope="step",
                    criteria=missing_step,
                )
            elif verification.get("all_required_passed"):
                add("agent_step_action", action="complete_current_step")
            add("agent_clarification_request")
            add("agent_step_action", action="request_retry")
            add("agent_step_action", action="cancel")
            return actions

        if step.status is StepStatus.RETRY_PENDING:
            add("agent_step_action", action="resume_retry")
            add("agent_plan_set")
            add("agent_step_action", action="cancel")
            return actions

        add("agent_plan_set")
        add("agent_step_action", action="cancel")
        return actions

    def _require_protocol_action(self, task_id: str, action_key: str) -> None:
        context = self.context(task_id)
        for action in context["next_actions"]:
            tool = action.get("tool")
            action_name = action.get("action")
            key = f"{tool}:{action_name}" if action_name else str(tool)
            if key == action_key:
                return
        raise AgentProtocolActionError(
            f"Action is not currently allowed by Agent Protocol: {action_key}"
        )

    def _require_provider(self) -> GitWorktreeProvider:
        if self.provider is None:
            raise AgentProtocolConfigurationError(
                self.workspace_error or "Workspace capability is not configured."
            )
        return self.provider

    def _require_change_engine(self) -> WorkspaceChangeEngine:
        if self.change_engine is None:
            raise AgentProtocolConfigurationError(
                self.workspace_error or "Workspace change capability is unavailable."
            )
        return self.change_engine

    def _require_verification_engine(self) -> VerificationEngine:
        if self.verification_engine is None:
            raise AgentProtocolConfigurationError(
                self.verification_error or "Verification capability is not configured."
            )
        return self.verification_engine

    def _validate_plan_verification_profiles(
        self,
        specs: tuple[StepSpec, ...],
    ) -> None:
        required = {
            profile
            for step in specs
            for profile in step.required_verification
        }
        if not required:
            return
        if self.verification_engine is None:
            raise AgentProtocolConfigurationError(
                self.verification_error
                or "Plan requires verification profiles but verification is unavailable."
            )
        available = {
            profile.name for profile in self.verification_engine.config.profiles
        }
        missing = sorted(required - available)
        if missing:
            raise AgentProtocolConfigurationError(
                "Plan references unknown verification profile(s): "
                + ", ".join(missing)
            )

    def _step_specs(
        self,
        steps: Iterable[Mapping[str, Any]],
    ) -> tuple[StepSpec, ...]:
        result: list[StepSpec] = []
        for index, raw in enumerate(steps):
            if not isinstance(raw, Mapping):
                raise AgentProtocolError(f"steps[{index}] must be an object.")
            result.append(
                StepSpec(
                    step_id=str(raw.get("step_id", "")),
                    title=str(raw.get("title", "")),
                    intent=(
                        str(raw["intent"])
                        if raw.get("intent") is not None
                        else None
                    ),
                    dependencies=tuple(
                        str(value) for value in raw.get("dependencies", ())
                    ),
                    acceptance_criteria=tuple(
                        str(value)
                        for value in raw.get("acceptance_criteria", ())
                    ),
                    required_verification=tuple(
                        str(value)
                        for value in raw.get("required_verification", ())
                    ),
                )
            )
        return tuple(result)

    @staticmethod
    def _validate_supporting_evidence(
        context: TaskContext,
        values: Iterable[str] | None,
        *,
        scope: str,
    ) -> tuple[str, ...]:
        requested = tuple(str(value).strip() for value in (values or ()))
        if any(not value for value in requested):
            raise AgentProtocolError(
                "supporting_evidence_ids cannot contain empty values."
            )
        by_id = {item.evidence_id: item for item in context.evidence}
        completed_step_ids = {
            step.step_id
            for step in context.steps
            if step.status is StepStatus.COMPLETED
        }
        for evidence_id in requested:
            if evidence_id not in by_id:
                raise AgentProtocolError(
                    f"Unknown supporting evidence: {evidence_id}"
                )
            item = by_id[evidence_id]
            if scope == "step":
                if context.current_step is None or item.step_id != context.current_step.step_id:
                    raise AgentProtocolError(
                        "Step review supporting evidence must belong to the current Step."
                    )
            elif item.step_id is not None and item.step_id not in completed_step_ids:
                raise AgentProtocolError(
                    "Task review supporting Step evidence must belong to a completed Step in the current Task."
                )
        return requested


def build_default_agent_protocol(
    permissions: PermissionManager,
    *,
    database_path: str | Path = DEFAULT_AGENT_RUNTIME_DATABASE,
    recover: bool = True,
) -> AgentProtocol:
    """Build the Host-facing protocol without weakening fail-closed policy.

    Task state is always available. Workspace and verification capabilities are
    optional and remain unavailable when their control-plane configuration is
    missing or invalid. This preserves existing server startup behavior while
    making configuration readiness explicit in Agent Protocol context.
    """
    store = AgentRuntimeStore(database_path)
    engine = AgentRuntimeEngine(store)

    provider: GitWorktreeProvider | None = None
    change: WorkspaceChangeEngine | None = None
    verifier: VerificationEngine | None = None
    workspace_error: str | None = None
    verification_error: str | None = None

    execution_config = None
    try:
        execution_config = load_execution_config()
    except ExecutionConfigError as exc:
        workspace_error = f"Execution policy unavailable: {exc}"
        verification_error = workspace_error

    if execution_config is not None:
        try:
            runtime_config = load_agent_runtime_config()
            provider = build_git_worktree_provider(
                engine,
                runtime_config,
                execution_config,
                permissions,
            )
            change = WorkspaceChangeEngine(provider)
        except AgentRuntimeConfigError as exc:
            workspace_error = str(exc)
        except Exception as exc:
            workspace_error = f"Workspace provider initialization failed: {exc}"

    if provider is None:
        verification_error = verification_error or (
            "Verification requires an available managed workspace provider."
        )
    elif execution_config is not None:
        try:
            verification_config = load_verification_config()
            verifier = VerificationEngine(
                engine,
                provider,
                verification_config,
                execution_config,
            )
        except VerificationConfigError as exc:
            verification_error = str(exc)
        except Exception as exc:
            verification_error = (
                f"Verification engine initialization failed: {exc}"
            )

    protocol = AgentProtocol(
        engine,
        provider=provider,
        change_engine=change,
        verification_engine=verifier,
        workspace_error=workspace_error,
        verification_error=verification_error,
    )
    if recover:
        protocol.recover_runtime()
    return protocol


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_jsonable(item) for item in value]
    if is_dataclass(value):
        return {
            field.name: _jsonable(getattr(value, field.name))
            for field in fields(value)
        }
    return str(value)
