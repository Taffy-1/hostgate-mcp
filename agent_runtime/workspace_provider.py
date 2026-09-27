from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Mapping, Protocol
from uuid import uuid4

from core.audit import MutationAuditLogger
from core.execution_config import ExecutionConfig
from core.permissions import PermissionManager

from .engine import AgentRuntimeEngine
from .enums import (
    CapabilityStatus,
    EventType,
    OperationStatus,
    TaskStatus,
    WorkspaceStatus,
)
from .errors import (
    AgentRuntimeDatabaseError,
    AgentRuntimeValidationError,
    IdempotencyConflictError,
    OperationInProgressError,
    OperationPreviouslyFailedError,
    StaleStateError,
)
from .git_backend import ControlledGitBackend, GitBackendError, GitRepoInfo
from .models import TaskRecord
from .workspace_config import AgentRuntimeConfig
from .workspace_recovery import WorkspaceRecoveryMixin
from .workspace import (
    TaskCapability,
    WorkspaceIdentity,
    WorkspaceMutationResult,
    WorkspaceSecurity,
    WorkspaceSecurityError,
)


PREPARE_WORKSPACE_OPERATION = "workspace_prepare"
CLEANUP_WORKSPACE_OPERATION = "workspace_cleanup"


class WorkspaceProviderError(AgentRuntimeValidationError):
    """WorkspaceProvider operation cannot proceed safely."""


class WorkspaceProvider(Protocol):
    provider_name: str

    def prepare(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        source_root: str | Path,
        base_ref: str = "HEAD",
    ) -> WorkspaceMutationResult: ...

    def get_workspace(self, task_id: str) -> WorkspaceIdentity: ...

    def capability(self, task_id: str) -> TaskCapability: ...

    def validate_identity(self, task_id: str) -> WorkspaceIdentity: ...

    def cleanup(
        self,
        *,
        task_id: str,
        operation_id: str,
    ) -> WorkspaceMutationResult: ...


class GitWorktreeProvider(WorkspaceRecoveryMixin):
    """Managed Git worktree provider for V1.5-B.

    Workspace creation is a journaled external side effect:
    1. validate Task/source/path and persist an IN_PROGRESS operation;
    2. run the fixed-operation ControlledGitBackend outside the DB lock;
    3. atomically activate workspace + Task RUNNING when state_version is
       unchanged, otherwise persist ORPHANED state for explicit recovery.
    """

    provider_name = WorkspaceSecurity.PROVIDER_GIT_WORKTREE

    def __init__(
        self,
        engine: AgentRuntimeEngine,
        security: WorkspaceSecurity,
        git: ControlledGitBackend,
        persistent_permissions: PermissionManager,
    ) -> None:
        if not isinstance(engine, AgentRuntimeEngine):
            raise TypeError("engine must be an AgentRuntimeEngine.")
        if not isinstance(security, WorkspaceSecurity):
            raise TypeError("security must be a WorkspaceSecurity.")
        if not isinstance(git, ControlledGitBackend):
            raise TypeError("git must be a ControlledGitBackend.")
        if not isinstance(persistent_permissions, PermissionManager):
            raise TypeError(
                "persistent_permissions must be a PermissionManager."
            )
        self.engine = engine
        self.store = engine.store
        self.security = security
        self.git = git
        self.persistent_permissions = persistent_permissions

    def prepare(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        source_root: str | Path,
        base_ref: str = "HEAD",
    ) -> WorkspaceMutationResult:
        task_value = self.store._validate_task_id(task_id)
        expected = self.store._validate_state_version(expected_state_version)
        operation_value = self.store._validate_operation_id(operation_id)
        source_request = str(Path(source_root).expanduser().resolve())
        digest = self.store._request_digest(
            {
                "operation_type": PREPARE_WORKSPACE_OPERATION,
                "task_id": task_value,
                "expected_state_version": expected,
                "source_root": source_request,
                "base_ref": base_ref,
            }
        )
        replay = self._lookup_external_operation(
            operation_id=operation_value,
            operation_type=PREPARE_WORKSPACE_OPERATION,
            request_digest=digest,
        )
        if replay is not None:
            return self._result_from_payload(
                replay,
                operation_value,
                replayed=True,
            )

        task = self.store.get_task(task_value)
        if task.state_version != expected:
            raise StaleStateError(
                task_id=task_value,
                expected_state_version=expected,
                actual_state_version=task.state_version,
            )
        if task.status is not TaskStatus.READY:
            raise WorkspaceProviderError(
                f"Workspace can only be prepared from READY, got {task.status.value}."
            )
        if task.current_plan_revision is None:
            raise WorkspaceProviderError("Task has no accepted Plan revision.")

        source = self.security.validate_source_repository_root(
            source_root,
            persistent_permissions=self.persistent_permissions,
        )
        repo = self.git.repo_info(source)
        self.git.require_safe_repository(repo.repo_root)
        base_commit = self.git.resolve_commit(repo.repo_root, base_ref)
        target = self.security.allocate_workspace_path(task_value)
        target = self.security.validate_allocated_workspace_path(
            target,
            source_root=repo.repo_root,
        )
        workspace_id = f"workspace_{uuid4().hex}"

        replay = self._begin_external_operation(
            task=task,
            operation_id=operation_value,
            operation_type=PREPARE_WORKSPACE_OPERATION,
            request_digest=digest,
            in_progress_payload={
                "workspace_id": workspace_id,
                "source_root": str(repo.repo_root),
                "workspace_path": str(target),
                "base_commit": base_commit,
                "source_head": repo.head,
                "source_branch": repo.branch,
                "source_dirty": repo.dirty,
                "tracked_changes_count": repo.tracked_changes_count,
                "untracked_count": repo.untracked_count,
            },
        )
        if replay is not None:
            return self._result_from_payload(
                replay,
                operation_value,
                replayed=True,
            )

        try:
            result = self.git.worktree_add(
                source_root=repo.repo_root,
                workspace_path=target,
                base_ref=base_commit,
            )
        except Exception as exc:
            self._finish_failed_prepare(
                task=task,
                workspace_id=workspace_id,
                repo=repo,
                workspace_path=target,
                operation_id=operation_value,
                error=exc,
            )
            raise

        stale_actual_version: int | None = None
        prepared_result: WorkspaceMutationResult | None = None
        with self.store._transaction() as db:
            current = self.engine._task_locked(db, task_value)
            if current.state_version != expected or current.status is not TaskStatus.READY:
                workspace = self._insert_workspace_locked(
                    db,
                    workspace_id=workspace_id,
                    task_id=task_value,
                    repo=repo,
                    workspace_path=result.workspace_path,
                    status=WorkspaceStatus.ORPHANED,
                    base_commit=result.base_commit,
                    current_head=result.current_head,
                    branch_name=result.branch,
                    detached=result.detached,
                    metadata={
                        "reason": "task_state_changed_during_workspace_prepare",
                        "managed_root": str(self.security.workspace_root),
                    },
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    event_type=EventType.WORKSPACE_ORPHANED,
                    summary="Workspace created but Task state changed before activation.",
                    reason_code="workspace_prepare_stale_state",
                    metadata={
                        "workspace_id": workspace.workspace_id,
                        "workspace_path": str(workspace.workspace_path),
                        "expected_state_version": expected,
                        "actual_state_version": current.state_version,
                    },
                )
                self._mark_operation_failed_locked(
                    db,
                    operation_id=operation_value,
                    error_code="StaleStateError",
                )
                stale_actual_version = current.state_version
            else:
                workspace = self._insert_workspace_locked(
                    db,
                    workspace_id=workspace_id,
                    task_id=task_value,
                    repo=repo,
                    workspace_path=result.workspace_path,
                    status=WorkspaceStatus.ACTIVE,
                    base_commit=result.base_commit,
                    current_head=result.current_head,
                    branch_name=result.branch,
                    detached=result.detached,
                    metadata={"managed_root": str(self.security.workspace_root)},
                )
                updated_task = self.engine._bump_task_locked(
                    db,
                    current,
                    status=TaskStatus.RUNNING,
                    status_reason_code=None,
                    status_summary="Managed Git workspace created.",
                )
                capability = self.security.build_capability(
                    task=updated_task,
                    workspace=workspace,
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    event_type=EventType.WORKSPACE_CREATED,
                    summary="Managed Git worktree created.",
                    metadata=self._workspace_event_metadata(workspace),
                )
                self.store._insert_event(
                    db,
                    task_id=task_value,
                    event_type=EventType.CAPABILITY_ISSUED,
                    summary="Task-scoped workspace capability issued.",
                    metadata={
                        "workspace_id": workspace.workspace_id,
                        "capability_status": capability.status.value,
                        "state_version": updated_task.state_version,
                    },
                )
                payload = self._result_payload(
                    updated_task,
                    workspace,
                    capability,
                )
                self._complete_external_operation_locked(
                    db,
                    operation_id=operation_value,
                    request_digest=digest,
                    task_id=task_value,
                    operation_type=PREPARE_WORKSPACE_OPERATION,
                    payload=payload,
                )
                prepared_result = WorkspaceMutationResult(
                    task=updated_task,
                    workspace=workspace,
                    capability=capability,
                    operation_id=operation_value,
                    replayed=False,
                )

        if stale_actual_version is not None:
            raise StaleStateError(
                task_id=task_value,
                expected_state_version=expected,
                actual_state_version=stale_actual_version,
            )
        assert prepared_result is not None
        return prepared_result

    def get_workspace(self, task_id: str) -> WorkspaceIdentity:
        task_value = self.store._validate_task_id(task_id)
        with self.store._connection() as db:
            row = db.execute(
                "SELECT * FROM workspaces WHERE task_id = ?",
                (task_value,),
            ).fetchone()
        if row is None:
            raise WorkspaceProviderError(
                f"Task has no managed workspace: {task_value}"
            )
        return self._workspace_from_row(row)

    def capability(self, task_id: str) -> TaskCapability:
        task = self.store.get_task(task_id)
        workspace = self.synchronize_workspace_mode(task_id)
        return self.security.build_capability(task=task, workspace=workspace)

    def validate_identity(self, task_id: str) -> WorkspaceIdentity:
        workspace = self.get_workspace(task_id)
        if workspace.status in {
            WorkspaceStatus.REMOVED,
            WorkspaceStatus.ORPHANED,
        }:
            raise WorkspaceProviderError(
                f"Workspace is not active: {workspace.status.value}"
            )
        path = self.security.validate_allocated_workspace_path(
            workspace.workspace_path,
            source_root=workspace.source_repo_root,
            require_absent=False,
        )
        if not path.exists() or not path.is_dir():
            raise WorkspaceProviderError("Recorded workspace directory is missing.")
        actual_head = self.git.head(path)
        if workspace.current_head is not None and actual_head != workspace.current_head:
            raise WorkspaceProviderError(
                "Workspace HEAD drifted from recorded identity."
            )
        return workspace

    def cleanup(
        self,
        *,
        task_id: str,
        operation_id: str,
    ) -> WorkspaceMutationResult:
        task = self.store.get_task(task_id)
        operation_value = self.store._validate_operation_id(operation_id)
        if task.status not in {
            TaskStatus.BLOCKED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
        }:
            raise WorkspaceProviderError(
                "Workspace cleanup requires a blocked or terminal Task."
            )
        workspace = self.synchronize_workspace_mode(task.task_id)
        if workspace.status is WorkspaceStatus.REMOVED:
            capability = self.security.build_capability(task=task, workspace=workspace)
            return WorkspaceMutationResult(
                task=task,
                workspace=workspace,
                capability=capability,
                operation_id=operation_value,
                replayed=True,
            )
        self.validate_identity(task.task_id)

        request_digest = self.store._request_digest(
            {
                "operation_type": CLEANUP_WORKSPACE_OPERATION,
                "task_id": task.task_id,
                "workspace_id": workspace.workspace_id,
                "workspace_path": str(workspace.workspace_path),
            }
        )
        replay = self._begin_external_operation(
            task=task,
            operation_id=operation_value,
            operation_type=CLEANUP_WORKSPACE_OPERATION,
            request_digest=request_digest,
        )
        if replay is not None:
            return self._result_from_payload(
                replay,
                operation_value,
                replayed=True,
            )

        with self.store._transaction() as db:
            db.execute(
                "UPDATE workspaces SET status = ?, updated_at = ? WHERE workspace_id = ?",
                (
                    WorkspaceStatus.CLEANUP_PENDING.value,
                    self._utc_now().isoformat(),
                    workspace.workspace_id,
                ),
            )

        try:
            self.git.worktree_remove(
                source_root=workspace.source_repo_root,
                workspace_path=workspace.workspace_path,
                force=True,
            )
        except Exception as exc:
            with self.store._transaction() as db:
                db.execute(
                    "UPDATE workspaces SET status = ?, updated_at = ? WHERE workspace_id = ?",
                    (
                        WorkspaceStatus.READ_ONLY_REVIEW.value,
                        self._utc_now().isoformat(),
                        workspace.workspace_id,
                    ),
                )
                self._mark_operation_failed_locked(
                    db,
                    operation_id=operation_value,
                    error_code=type(exc).__name__,
                )
                self.store._insert_event(
                    db,
                    task_id=task.task_id,
                    event_type=EventType.WORKSPACE_STATE_CHANGED,
                    summary="Workspace cleanup failed; review workspace retained.",
                    reason_code="workspace_cleanup_failed",
                    metadata={"workspace_id": workspace.workspace_id},
                )
            raise

        with self.store._transaction() as db:
            db.execute(
                "UPDATE workspaces SET status = ?, updated_at = ? WHERE workspace_id = ?",
                (
                    WorkspaceStatus.REMOVED.value,
                    self._utc_now().isoformat(),
                    workspace.workspace_id,
                ),
            )
            removed = self._workspace_locked(db, task.task_id)
            capability = self.security.build_capability(
                task=task,
                workspace=removed,
            )
            self.store._insert_event(
                db,
                task_id=task.task_id,
                event_type=EventType.CAPABILITY_REVOKED,
                summary="Task-scoped workspace capability revoked.",
                metadata={
                    "workspace_id": removed.workspace_id,
                    "capability_status": capability.status.value,
                },
            )
            self.store._insert_event(
                db,
                task_id=task.task_id,
                event_type=EventType.WORKSPACE_CLEANED,
                summary="Managed Git worktree removed.",
                metadata=self._workspace_event_metadata(removed),
            )
            payload = self._result_payload(task, removed, capability)
            self._complete_external_operation_locked(
                db,
                operation_id=operation_value,
                request_digest=request_digest,
                task_id=task.task_id,
                operation_type=CLEANUP_WORKSPACE_OPERATION,
                payload=payload,
            )
            return WorkspaceMutationResult(
                task=task,
                workspace=removed,
                capability=capability,
                operation_id=operation_value,
                replayed=False,
            )

    def _lookup_external_operation(
        self,
        *,
        operation_id: str,
        operation_type: str,
        request_digest: str,
    ) -> Mapping[str, Any] | None:
        with self.store._connection() as db:
            row = db.execute(
                "SELECT * FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
        if row is None:
            return None
        if (
            str(row["operation_type"]) != operation_type
            or str(row["request_digest"]) != request_digest
        ):
            raise IdempotencyConflictError(operation_id)
        status = OperationStatus(str(row["status"]))
        if status is OperationStatus.IN_PROGRESS:
            raise OperationInProgressError(operation_id)
        if status is OperationStatus.FAILED:
            raise OperationPreviouslyFailedError(operation_id)
        raw = row["result_json"]
        if raw is None:
            raise AgentRuntimeDatabaseError(
                "Completed workspace operation has no result payload."
            )
        value = json.loads(str(raw))
        if not isinstance(value, dict):
            raise AgentRuntimeDatabaseError(
                "Completed workspace operation result is invalid."
            )
        return value

    def _begin_external_operation(
        self,
        *,
        task: TaskRecord,
        operation_id: str,
        operation_type: str,
        request_digest: str,
        in_progress_payload: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any] | None:
        with self.store._transaction() as db:
            row = db.execute(
                "SELECT * FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is not None:
                if (
                    str(row["operation_type"]) != operation_type
                    or str(row["request_digest"]) != request_digest
                ):
                    raise IdempotencyConflictError(operation_id)
                status = OperationStatus(str(row["status"]))
                if status is OperationStatus.IN_PROGRESS:
                    raise OperationInProgressError(operation_id)
                if status is OperationStatus.FAILED:
                    raise OperationPreviouslyFailedError(operation_id)
                raw = row["result_json"]
                if raw is None:
                    raise AgentRuntimeDatabaseError(
                        "Completed workspace operation has no result payload."
                    )
                value = json.loads(str(raw))
                if not isinstance(value, dict):
                    raise AgentRuntimeDatabaseError(
                        "Completed workspace operation result is invalid."
                    )
                return value

            active = db.execute(
                """
                SELECT operation_id FROM operations
                WHERE task_id = ? AND operation_type = ? AND status = ?
                LIMIT 1
                """,
                (
                    task.task_id,
                    operation_type,
                    OperationStatus.IN_PROGRESS.value,
                ),
            ).fetchone()
            if active is not None:
                raise OperationInProgressError(str(active["operation_id"]))

            now = self._utc_now().isoformat()
            progress_json = (
                self.store._canonical_json(dict(in_progress_payload))
                if in_progress_payload is not None
                else None
            )
            db.execute(
                """
                INSERT INTO operations(
                    operation_id, task_id, step_id, operation_type,
                    request_digest, status, result_json, error_code,
                    created_at, completed_at
                ) VALUES (?, ?, NULL, ?, ?, ?, ?, NULL, ?, NULL)
                """,
                (
                    operation_id,
                    task.task_id,
                    operation_type,
                    request_digest,
                    OperationStatus.IN_PROGRESS.value,
                    progress_json,
                    now,
                ),
            )
        return None

    def _finish_failed_prepare(
        self,
        *,
        task: TaskRecord,
        workspace_id: str,
        repo: GitRepoInfo,
        workspace_path: Path,
        operation_id: str,
        error: Exception,
    ) -> None:
        with self.store._transaction() as db:
            if workspace_path.exists():
                self._insert_workspace_locked(
                    db,
                    workspace_id=workspace_id,
                    task_id=task.task_id,
                    repo=repo,
                    workspace_path=workspace_path,
                    status=WorkspaceStatus.ORPHANED,
                    base_commit=repo.head,
                    current_head=None,
                    branch_name=None,
                    detached=True,
                    metadata={
                        "reason": "workspace_prepare_failed_after_side_effect",
                        "managed_root": str(self.security.workspace_root),
                    },
                )
                self.store._insert_event(
                    db,
                    task_id=task.task_id,
                    event_type=EventType.WORKSPACE_ORPHANED,
                    summary="Workspace prepare failed after creating filesystem state.",
                    reason_code="workspace_prepare_failed",
                    metadata={"workspace_path": str(workspace_path)},
                )
            self._mark_operation_failed_locked(
                db,
                operation_id=operation_id,
                error_code=type(error).__name__,
            )

    def _insert_workspace_locked(
        self,
        db,
        *,
        workspace_id: str,
        task_id: str,
        repo: GitRepoInfo,
        workspace_path: Path,
        status: WorkspaceStatus,
        base_commit: str,
        current_head: str | None,
        branch_name: str | None,
        detached: bool,
        metadata: Mapping[str, Any] | None,
    ) -> WorkspaceIdentity:
        now = self._utc_now()
        full_metadata = {
            "managed_root": str(self.security.workspace_root),
            "base_commit": base_commit,
            "current_head": current_head,
            "branch_name": branch_name,
            "detached": detached,
            "source_dirty": repo.dirty,
            "tracked_changes_count": repo.tracked_changes_count,
            "untracked_count": repo.untracked_count,
            **(dict(metadata) if metadata is not None else {}),
        }
        db.execute(
            """
            INSERT INTO workspaces(
                workspace_id, task_id, provider, source_root,
                workspace_root, status, metadata_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                workspace_id,
                task_id,
                self.provider_name,
                str(repo.repo_root),
                str(Path(workspace_path).resolve()),
                status.value,
                self.store._canonical_json(full_metadata),
                now.isoformat(),
                now.isoformat(),
            ),
        )
        return self._workspace_locked(db, task_id)

    def _workspace_locked(self, db, task_id: str) -> WorkspaceIdentity:
        row = db.execute(
            "SELECT * FROM workspaces WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        if row is None:
            raise WorkspaceProviderError(f"Task has no workspace: {task_id}")
        return self._workspace_from_row(row)

    def _workspace_from_row(self, row) -> WorkspaceIdentity:
        metadata = (
            json.loads(str(row["metadata_json"]))
            if row["metadata_json"] is not None
            else {}
        )
        if not isinstance(metadata, dict):
            raise AgentRuntimeDatabaseError("Workspace metadata is invalid.")
        return WorkspaceIdentity(
            workspace_id=str(row["workspace_id"]),
            task_id=str(row["task_id"]),
            provider=str(row["provider"]),
            managed_root=Path(
                str(metadata.get("managed_root", self.security.workspace_root))
            ).resolve(),
            source_repo_root=Path(str(row["source_root"])).resolve(),
            workspace_path=Path(str(row["workspace_root"])).resolve(),
            status=WorkspaceStatus(str(row["status"])),
            created_at=datetime.fromisoformat(str(row["created_at"])),
            updated_at=datetime.fromisoformat(str(row["updated_at"])),
            base_commit=self._optional_string(metadata.get("base_commit")),
            current_head=self._optional_string(metadata.get("current_head")),
            branch_name=self._optional_string(metadata.get("branch_name")),
            detached=bool(metadata.get("detached", False)),
            source_dirty=bool(metadata.get("source_dirty", False)),
            tracked_changes_count=int(metadata.get("tracked_changes_count", 0)),
            untracked_count=int(metadata.get("untracked_count", 0)),
            metadata=metadata,
        )

    def _complete_external_operation_locked(
        self,
        db,
        *,
        operation_id: str,
        request_digest: str,
        task_id: str,
        operation_type: str,
        payload: Mapping[str, Any],
    ) -> None:
        cursor = db.execute(
            """
            UPDATE operations
            SET status = ?, result_json = ?, error_code = NULL,
                completed_at = ?
            WHERE operation_id = ?
              AND task_id = ?
              AND operation_type = ?
              AND request_digest = ?
              AND status = ?
            """,
            (
                OperationStatus.COMPLETED.value,
                self.store._canonical_json(dict(payload)),
                self._utc_now().isoformat(),
                operation_id,
                task_id,
                operation_type,
                request_digest,
                OperationStatus.IN_PROGRESS.value,
            ),
        )
        if cursor.rowcount != 1:
            raise AgentRuntimeDatabaseError(
                "Workspace operation journal could not be completed atomically."
            )

    def _mark_operation_failed_locked(
        self,
        db,
        *,
        operation_id: str,
        error_code: str,
    ) -> None:
        db.execute(
            """
            UPDATE operations
            SET status = ?, error_code = ?, completed_at = ?
            WHERE operation_id = ? AND status = ?
            """,
            (
                OperationStatus.FAILED.value,
                error_code,
                self._utc_now().isoformat(),
                operation_id,
                OperationStatus.IN_PROGRESS.value,
            ),
        )

    def _result_payload(
        self,
        task: TaskRecord,
        workspace: WorkspaceIdentity,
        capability: TaskCapability,
    ) -> dict[str, Any]:
        return {
            "task": task.to_dict(),
            "workspace": self._workspace_dict(workspace),
            "capability_status": capability.status.value,
        }

    def _result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
        *,
        replayed: bool,
    ) -> WorkspaceMutationResult:
        try:
            task = TaskRecord.from_dict(payload["task"])
            workspace = self._workspace_from_dict(payload["workspace"])
        except (KeyError, TypeError, ValueError) as exc:
            raise AgentRuntimeDatabaseError(
                "Workspace operation replay payload is invalid."
            ) from exc
        capability = self.security.build_capability(
            task=task,
            workspace=workspace,
        )
        return WorkspaceMutationResult(
            task=task,
            workspace=workspace,
            capability=capability,
            operation_id=operation_id,
            replayed=replayed,
        )

    @staticmethod
    def _workspace_event_metadata(workspace: WorkspaceIdentity) -> dict[str, Any]:
        return {
            "workspace_id": workspace.workspace_id,
            "provider": workspace.provider,
            "source_root": str(workspace.source_repo_root),
            "workspace_path": str(workspace.workspace_path),
            "base_commit": workspace.base_commit,
            "current_head": workspace.current_head,
            "source_dirty": workspace.source_dirty,
            "tracked_changes_count": workspace.tracked_changes_count,
            "untracked_count": workspace.untracked_count,
            "workspace_status": workspace.status.value,
        }

    @staticmethod
    def _workspace_dict(workspace: WorkspaceIdentity) -> dict[str, Any]:
        return {
            "workspace_id": workspace.workspace_id,
            "task_id": workspace.task_id,
            "provider": workspace.provider,
            "managed_root": str(workspace.managed_root),
            "source_repo_root": str(workspace.source_repo_root),
            "workspace_path": str(workspace.workspace_path),
            "status": workspace.status.value,
            "created_at": workspace.created_at.isoformat(),
            "updated_at": workspace.updated_at.isoformat(),
            "base_commit": workspace.base_commit,
            "current_head": workspace.current_head,
            "branch_name": workspace.branch_name,
            "detached": workspace.detached,
            "source_dirty": workspace.source_dirty,
            "tracked_changes_count": workspace.tracked_changes_count,
            "untracked_count": workspace.untracked_count,
            "metadata": dict(workspace.metadata or {}),
        }

    @staticmethod
    def _workspace_from_dict(raw: Mapping[str, Any]) -> WorkspaceIdentity:
        return WorkspaceIdentity(
            workspace_id=str(raw["workspace_id"]),
            task_id=str(raw["task_id"]),
            provider=str(raw["provider"]),
            managed_root=Path(str(raw["managed_root"])).resolve(),
            source_repo_root=Path(str(raw["source_repo_root"])).resolve(),
            workspace_path=Path(str(raw["workspace_path"])).resolve(),
            status=WorkspaceStatus(str(raw["status"])),
            created_at=datetime.fromisoformat(str(raw["created_at"])),
            updated_at=datetime.fromisoformat(str(raw["updated_at"])),
            base_commit=GitWorktreeProvider._optional_string(raw.get("base_commit")),
            current_head=GitWorktreeProvider._optional_string(raw.get("current_head")),
            branch_name=GitWorktreeProvider._optional_string(raw.get("branch_name")),
            detached=bool(raw.get("detached", False)),
            source_dirty=bool(raw.get("source_dirty", False)),
            tracked_changes_count=int(raw.get("tracked_changes_count", 0)),
            untracked_count=int(raw.get("untracked_count", 0)),
            metadata=(
                dict(raw["metadata"])
                if isinstance(raw.get("metadata"), Mapping)
                else None
            ),
        )

    @staticmethod
    def _optional_string(value: object) -> str | None:
        return None if value is None else str(value)

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)


def build_git_worktree_provider(
    engine: AgentRuntimeEngine,
    runtime_config: AgentRuntimeConfig,
    execution_config: ExecutionConfig,
    persistent_permissions: PermissionManager,
    *,
    audit: MutationAuditLogger | None = None,
) -> GitWorktreeProvider:
    """Build the V1.5-B provider from validated control-plane policy."""
    security = WorkspaceSecurity(runtime_config.workspace_root)
    git = ControlledGitBackend(
        execution_config.allowed_executables,
        audit=audit,
    )
    return GitWorktreeProvider(
        engine,
        security,
        git,
        persistent_permissions,
    )
