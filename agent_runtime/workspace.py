from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
from typing import Mapping
from uuid import uuid4

from core.filesystem import normalize_path
from core.permissions import PermissionManager

from .enums import (
    CapabilityStatus,
    TaskStatus,
    WorkspaceStatus,
)
from .errors import AgentRuntimeValidationError
from .models import RecoveryAction, TaskRecord


class WorkspaceSecurityError(AgentRuntimeValidationError):
    """Workspace or ephemeral-capability security validation failed."""


@dataclass(frozen=True, slots=True)
class WorkspaceIdentity:
    workspace_id: str
    task_id: str
    provider: str
    managed_root: Path
    source_repo_root: Path
    workspace_path: Path
    status: WorkspaceStatus
    created_at: datetime
    updated_at: datetime
    base_commit: str | None = None
    current_head: str | None = None
    branch_name: str | None = None
    detached: bool = False
    source_dirty: bool = False
    tracked_changes_count: int = 0
    untracked_count: int = 0
    metadata: Mapping[str, object] | None = None


@dataclass(frozen=True, slots=True)
class TaskCapability:
    task_id: str
    workspace_id: str
    source_read_root: Path
    workspace_read_root: Path
    workspace_write_root: Path | None
    workspace_exec_cwd_root: Path | None
    status: CapabilityStatus
    created_at: datetime

    @property
    def can_read(self) -> bool:
        return self.status in {
            CapabilityStatus.ACTIVE,
            CapabilityStatus.READ_ONLY,
        }

    @property
    def can_write(self) -> bool:
        return (
            self.status is CapabilityStatus.ACTIVE
            and self.workspace_write_root is not None
        )

    @property
    def can_exec(self) -> bool:
        return (
            self.status is CapabilityStatus.ACTIVE
            and self.workspace_exec_cwd_root is not None
        )


class WorkspaceSecurity:
    """Path and task-capability rules for managed workspaces.

    This class does not create worktrees and does not mutate persistent
    PermissionManager state. It validates the security envelope that later
    WorkspaceProvider/Git backend code must stay inside.
    """

    PROVIDER_GIT_WORKTREE = "git-worktree"

    # Keep the generated worktree directory short.  The source repository can
    # contain deeply nested files, and the worktree path is prepended to every
    # checkout path on Windows.  A long task id here can therefore make an
    # otherwise valid repository fail during `git worktree add` with a
    # MAX_PATH-related checkout error.
    _WORKSPACE_NAME_PREFIX_LENGTH = 17
    _WORKSPACE_NONCE_LENGTH = 11

    def __init__(self, workspace_root: str | Path) -> None:
        root = normalize_path(str(workspace_root))
        if not root.exists() or not root.is_dir():
            raise WorkspaceSecurityError(
                f"Managed workspace root is unavailable: {root}"
            )
        link = PermissionManager._find_link_component(str(root))
        if link is not None:
            raise WorkspaceSecurityError(
                "Managed workspace root cannot traverse a symbolic link "
                f"or junction: {link}"
            )
        self.workspace_root = root

    def validate_source_repository_root(
        self,
        source_root: str | Path,
        *,
        persistent_permissions: PermissionManager,
    ) -> Path:
        requested = str(source_root)
        decision = persistent_permissions.check_read(requested)
        if not decision.allowed:
            raise WorkspaceSecurityError(
                "Source repository is not allowed by persistent read policy: "
                + decision.reason
            )
        source = Path(decision.resolved_path)
        if not source.exists() or not source.is_dir():
            raise WorkspaceSecurityError(
                f"Source repository must be an existing directory: {source}"
            )
        self._reject_overlap(source, self.workspace_root)
        return source

    def allocate_workspace_path(self, task_id: str) -> Path:
        task_value = self._validate_identifier(task_id, field="task_id")
        safe = re.sub(r"[^A-Za-z0-9_-]+", "-", task_value).strip("-_")
        if not safe:
            safe = "task"
        name = (
            f"{safe[:self._WORKSPACE_NAME_PREFIX_LENGTH]}-"
            f"{uuid4().hex[:self._WORKSPACE_NONCE_LENGTH]}"
        )
        candidate = self.workspace_root / name
        self.validate_allocated_workspace_path(candidate)
        return candidate

    def validate_allocated_workspace_path(
        self,
        workspace_path: str | Path,
        *,
        source_root: str | Path | None = None,
        require_absent: bool = True,
    ) -> Path:
        raw = Path(os.path.abspath(os.path.expanduser(str(workspace_path))))
        if PermissionManager._find_link_component(str(raw)) is not None:
            raise WorkspaceSecurityError(
                "Workspace allocation path cannot traverse a symbolic link "
                "or junction."
            )
        resolved = normalize_path(str(raw))
        if resolved == self.workspace_root:
            raise WorkspaceSecurityError(
                "A task workspace must be a child of workspace_root, not the root itself."
            )
        if not PermissionManager._is_within(resolved, self.workspace_root):
            raise WorkspaceSecurityError(
                "Workspace path is outside configured workspace_root."
            )
        if source_root is not None:
            self._reject_overlap(normalize_path(str(source_root)), resolved)
        if require_absent and resolved.exists():
            raise WorkspaceSecurityError(
                f"Allocated workspace path already exists: {resolved}"
            )
        return resolved

    def build_capability(
        self,
        *,
        task: TaskRecord,
        workspace: WorkspaceIdentity,
    ) -> TaskCapability:
        if task.task_id != workspace.task_id:
            raise WorkspaceSecurityError(
                "Workspace does not belong to the requested Task."
            )
        if workspace.provider != self.PROVIDER_GIT_WORKTREE:
            raise WorkspaceSecurityError(
                f"Unsupported workspace provider: {workspace.provider}"
            )
        if not PermissionManager._is_within(
            workspace.workspace_path,
            self.workspace_root,
        ):
            raise WorkspaceSecurityError(
                "Recorded workspace is outside configured workspace_root."
            )

        if workspace.status is WorkspaceStatus.ACTIVE:
            if task.status is TaskStatus.RUNNING:
                status = CapabilityStatus.ACTIVE
                write_root: Path | None = workspace.workspace_path
                exec_root: Path | None = workspace.workspace_path
            elif task.status in {
                TaskStatus.READY,
                TaskStatus.NEEDS_USER,
                TaskStatus.BLOCKED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.COMPLETED,
            }:
                status = CapabilityStatus.READ_ONLY
                write_root = None
                exec_root = None
            else:
                status = CapabilityStatus.REVOKED
                write_root = None
                exec_root = None
        elif workspace.status is WorkspaceStatus.READ_ONLY_REVIEW:
            status = CapabilityStatus.READ_ONLY
            write_root = None
            exec_root = None
        else:
            status = CapabilityStatus.REVOKED
            write_root = None
            exec_root = None

        return TaskCapability(
            task_id=task.task_id,
            workspace_id=workspace.workspace_id,
            source_read_root=workspace.source_repo_root,
            workspace_read_root=workspace.workspace_path,
            workspace_write_root=write_root,
            workspace_exec_cwd_root=exec_root,
            status=status,
            created_at=workspace.created_at,
        )

    def require_workspace_read(
        self,
        capability: TaskCapability,
        path: str | Path,
    ) -> Path:
        if not capability.can_read:
            raise WorkspaceSecurityError("Task capability is revoked.")
        return self._require_path(
            path,
            root=capability.workspace_read_root,
            operation="read",
            reject_links=False,
        )

    def require_workspace_write(
        self,
        capability: TaskCapability,
        path: str | Path,
    ) -> Path:
        if not capability.can_write or capability.workspace_write_root is None:
            raise WorkspaceSecurityError(
                "Task capability does not permit workspace writes."
            )
        return self._require_path(
            path,
            root=capability.workspace_write_root,
            operation="write",
            reject_links=True,
        )

    def require_exec_cwd(
        self,
        capability: TaskCapability,
        cwd: str | Path,
    ) -> Path:
        if not capability.can_exec or capability.workspace_exec_cwd_root is None:
            raise WorkspaceSecurityError(
                "Task capability does not permit workspace execution."
            )
        return self._require_path(
            cwd,
            root=capability.workspace_exec_cwd_root,
            operation="exec",
            reject_links=True,
        )

    def require_source_read(
        self,
        capability: TaskCapability,
        path: str | Path,
    ) -> Path:
        if not capability.can_read:
            raise WorkspaceSecurityError("Task capability is revoked.")
        return self._require_path(
            path,
            root=capability.source_read_root,
            operation="source-read",
            reject_links=False,
        )

    @staticmethod
    def _reject_overlap(first: Path, second: Path) -> None:
        if (
            PermissionManager._is_within(first, second)
            or PermissionManager._is_within(second, first)
        ):
            raise WorkspaceSecurityError(
                "Source repository and managed workspace paths must not overlap."
            )

    @classmethod
    def _require_path(
        cls,
        path: str | Path,
        *,
        root: Path,
        operation: str,
        reject_links: bool,
    ) -> Path:
        raw = Path(os.path.abspath(os.path.expanduser(str(path))))
        cls._reject_git_metadata_path(raw, root)
        if reject_links:
            link = PermissionManager._find_link_component(str(raw))
            if link is not None:
                raise WorkspaceSecurityError(
                    f"{operation} through a symbolic link or junction is not allowed: {link}"
                )
        resolved = normalize_path(str(raw))
        if not PermissionManager._is_within(resolved, root):
            raise WorkspaceSecurityError(
                f"{operation} path escapes its recorded capability root."
            )
        cls._reject_git_metadata_path(resolved, root)
        return resolved

    @staticmethod
    def _reject_git_metadata_path(path: Path, root: Path) -> None:
        try:
            relative = path.relative_to(root)
        except ValueError:
            return
        for part in relative.parts:
            if os.path.normcase(part) == os.path.normcase(".git"):
                raise WorkspaceSecurityError(
                    "Direct file-level access to Git metadata is not allowed."
                )

    @staticmethod
    def _validate_identifier(value: str, *, field: str) -> str:
        if not isinstance(value, str):
            raise WorkspaceSecurityError(f"{field} must be a string.")
        normalized = value.strip()
        if not normalized:
            raise WorkspaceSecurityError(f"{field} cannot be empty.")
        if len(normalized) > 200:
            raise WorkspaceSecurityError(f"{field} is too long.")
        return normalized


@dataclass(frozen=True, slots=True)
class WorkspaceMutationResult:
    task: TaskRecord
    workspace: WorkspaceIdentity
    capability: TaskCapability
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class WorkspaceRecoveryResult:
    task_id: str
    workspace_id: str | None
    action: str
    reason_code: str
    workspace_status: WorkspaceStatus | None
    task_status: TaskStatus


@dataclass(frozen=True, slots=True)
class WorkspaceRuntimeRecoveryResult:
    workspace_actions: tuple[WorkspaceRecoveryResult, ...]
    task_actions: tuple[RecoveryAction, ...]
