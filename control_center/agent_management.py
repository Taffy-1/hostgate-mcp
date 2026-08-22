from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable
from uuid import uuid4

from agent_runtime import AgentProtocol, AgentRuntimeEngine, AgentRuntimeStore
from agent_runtime.workspace_config import load_agent_runtime_config
from agent_runtime.workspace_provider import build_git_worktree_provider
from core.execution_config import load_execution_config
from core.permission_config import load_permission_manager


class AgentManagementError(RuntimeError):
    """Control Center Agent management request cannot be completed safely."""


@dataclass(frozen=True, slots=True)
class AgentTaskSummary:
    task_id: str
    project_name: str
    objective: str
    status: str
    state_version: int
    status_summary: str | None
    updated_at: str
    current_step_title: str | None
    current_step_status: str | None
    workspace_status: str
    workspace_path: str | None
    workspace_exists: bool
    cleanup_allowed: bool


_PREFIX_RE = re.compile(
    r"^\s*(?:(?:v?\d+(?:\.\d+)*(?:[-\w]+)?\s*)?"
    r"(?:self[- ]iteration|dogfood|iteration|自我迭代|迭代)"
    r"(?:\s*#?\d+)?\s*[:：\-]\s*)",
    re.IGNORECASE,
)
_ACTION_RE = re.compile(
    r"^(?:please\s+)?(?:add|implement|build|create|develop|improve|update|"
    r"refine|fix|make)\s+",
    re.IGNORECASE,
)
_ARTICLE_RE = re.compile(r"^(?:a|an|the)\s+", re.IGNORECASE)
_ZH_ACTION_RE = re.compile(r"^(?:增加|实现|开发|添加|改进|更新|修复|构建|创建)")


def derive_project_name(
    objective: str,
    step_titles: Iterable[str] = (),
    *,
    max_chars: int = 64,
) -> str:
    """Derive stable display metadata without changing Agent Runtime schema."""
    text = " ".join(str(objective).split())
    text = _PREFIX_RE.sub("", text).strip()
    headline = re.split(r"[。.!?？；;\n]", text, maxsplit=1)[0].strip()
    headline = _ACTION_RE.sub("", headline).strip()
    headline = _ARTICLE_RE.sub("", headline).strip()
    headline = _ZH_ACTION_RE.sub("", headline).strip()

    titles = [" ".join(str(value).split()) for value in step_titles if str(value).strip()]
    if len(headline) < 6 and titles:
        headline = titles[0]
    if not headline:
        headline = titles[0] if titles else "Agent Task"

    if len(headline) <= max_chars:
        return headline
    shortened = headline[: max_chars - 1].rstrip()
    if " " in shortened:
        word_boundary = shortened.rfind(" ")
        if word_boundary >= max_chars // 2:
            shortened = shortened[:word_boundary].rstrip()
    return shortened + "…"


class AgentControlManager:
    """Project Agent state and delegate cleanup to the frozen Agent Protocol."""

    def __init__(self, protocol: AgentProtocol) -> None:
        self.protocol = protocol

    @classmethod
    def from_project_root(
        cls,
        project_root: str | Path,
        *,
        permission_config_path: str | Path,
        execution_config_path: str | Path,
    ) -> "AgentControlManager":
        root = Path(project_root).resolve()
        database_path = root / "data" / "agent_runtime" / "agent_runtime.db"
        if not database_path.exists():
            raise AgentManagementError(
                f"Agent Runtime database does not exist: {database_path}"
            )
        permissions = load_permission_manager(
            permission_config_path,
            control_plane_root=root,
        )
        execution = load_execution_config(execution_config_path)
        runtime = load_agent_runtime_config(
            root / "config" / "agent_runtime.toml",
            control_plane_root=root,
        )
        store = AgentRuntimeStore(database_path)
        engine = AgentRuntimeEngine(store)
        provider = build_git_worktree_provider(
            engine,
            runtime,
            execution,
            permissions,
        )
        return cls(
            AgentProtocol(
                engine,
                provider=provider,
                verification_error="Control Center does not execute verification profiles.",
            )
        )

    def list_tasks(self, *, limit: int = 100) -> tuple[AgentTaskSummary, ...]:
        listing = self.protocol.list_tasks(include_terminal=True, limit=limit)
        return tuple(
            self._summary_for(str(item["task_id"]))
            for item in listing["tasks"]
        )

    def cleanup_workspace(self, task_id: str) -> AgentTaskSummary:
        context = self.protocol.context(task_id)
        if not self._cleanup_advertised(context):
            raise AgentManagementError(
                "Workspace cleanup is not currently allowed for this task."
            )
        self.protocol.workspace_cleanup(
            task_id=task_id,
            operation_id=f"control-center-cleanup-{uuid4().hex}",
        )
        return self._summary_for(task_id)

    @staticmethod
    def _cleanup_advertised(context: dict) -> bool:
        return any(
            isinstance(action, dict)
            and action.get("tool") == "agent_workspace_cleanup"
            for action in context.get("next_actions", ())
        )

    def _summary_for(self, task_id: str) -> AgentTaskSummary:
        context = self.protocol.context(task_id)
        task = context["task"]
        steps = context.get("steps") or []
        current_step = context.get("current_step")
        workspace = context.get("workspace") or {}
        step_titles = [
            str(step.get("title") or "")
            for step in steps
            if isinstance(step, dict)
        ]
        return AgentTaskSummary(
            task_id=str(task["task_id"]),
            project_name=derive_project_name(str(task["objective"]), step_titles),
            objective=str(task["objective"]),
            status=str(task["status"]),
            state_version=int(task["state_version"]),
            status_summary=(
                str(task["status_summary"])
                if task.get("status_summary") is not None
                else None
            ),
            updated_at=str(task.get("updated_at") or ""),
            current_step_title=(
                str(current_step.get("title") or current_step.get("step_id") or "")
                if isinstance(current_step, dict)
                else None
            ),
            current_step_status=(
                str(current_step.get("status") or "")
                if isinstance(current_step, dict)
                else None
            ),
            workspace_status=str(workspace.get("status") or "NONE"),
            workspace_path=(
                str(workspace["workspace_path"])
                if workspace.get("workspace_path") is not None
                else None
            ),
            workspace_exists=bool(workspace.get("exists")),
            cleanup_allowed=self._cleanup_advertised(context),
        )
