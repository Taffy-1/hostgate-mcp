from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .enums import EventType, OperationStatus, TaskStatus, WorkspaceStatus
from .git_backend import GitRepoInfo
from .workspace import (
    WorkspaceRecoveryResult,
    WorkspaceRuntimeRecoveryResult,
)


class WorkspaceRecoveryMixin:
    """Crash/restart reconciliation for GitWorktreeProvider.

    The mixin assumes the concrete provider exposes ``store``, ``engine``,
    ``security``, ``git`` and the private row/journal helpers implemented by
    GitWorktreeProvider. Recovery never creates a new worktree and never
    force-removes one.
    """

    _PREPARE_OPERATION = "workspace_prepare"
    _CLEANUP_OPERATION = "workspace_cleanup"

    def synchronize_workspace_mode(self, task_id: str):
        task = self.store.get_task(task_id)
        workspace = self.get_workspace(task_id)
        if (
            workspace.status is WorkspaceStatus.ACTIVE
            and task.status
            in {
                TaskStatus.BLOCKED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.COMPLETED,
            }
        ):
            with self.store._transaction() as db:
                current = self._workspace_locked(db, task.task_id)
                if current.status is WorkspaceStatus.ACTIVE:
                    db.execute(
                        """
                        UPDATE workspaces
                        SET status = ?, updated_at = ?
                        WHERE workspace_id = ?
                        """,
                        (
                            WorkspaceStatus.READ_ONLY_REVIEW.value,
                            self._utc_now().isoformat(),
                            current.workspace_id,
                        ),
                    )
                    current = self._workspace_locked(db, task.task_id)
                    self.store._insert_event(
                        db,
                        task_id=task.task_id,
                        event_type=EventType.CAPABILITY_REVOKED,
                        summary=(
                            "Workspace write/exec capability revoked; "
                            "workspace retained for read-only review."
                        ),
                        metadata={
                            "workspace_id": current.workspace_id,
                            "workspace_status": current.status.value,
                            "task_status": task.status.value,
                        },
                    )
                workspace = current
        return workspace

    def recover_runtime(self) -> WorkspaceRuntimeRecoveryResult:
        """Recover workspace journals first, then V1.5-A Task state."""
        workspace_actions = self.recover_workspaces()
        task_actions = self.engine.recover_interrupted_tasks()
        return WorkspaceRuntimeRecoveryResult(
            workspace_actions=workspace_actions,
            task_actions=task_actions,
        )

    def recover_workspaces(self) -> tuple[WorkspaceRecoveryResult, ...]:
        actions: list[WorkspaceRecoveryResult] = []

        with self.store._connection() as db:
            rows = db.execute(
                """
                SELECT * FROM operations
                WHERE status = ?
                  AND operation_type IN (?, ?)
                ORDER BY created_at
                """,
                (
                    OperationStatus.IN_PROGRESS.value,
                    self._PREPARE_OPERATION,
                    self._CLEANUP_OPERATION,
                ),
            ).fetchall()

        for row in rows:
            operation_type = str(row["operation_type"])
            if operation_type == self._PREPARE_OPERATION:
                action = self._recover_prepare_operation(row)
            else:
                action = self._recover_cleanup_operation(row)
            if action is not None:
                actions.append(action)

        # After external journals are reconciled, verify persisted workspace
        # identities and convert terminal/blocked ACTIVE workspaces to review.
        with self.store._connection() as db:
            task_rows = db.execute(
                """
                SELECT task_id FROM workspaces
                WHERE status IN (?, ?, ?)
                ORDER BY created_at
                """,
                (
                    WorkspaceStatus.ACTIVE.value,
                    WorkspaceStatus.READ_ONLY_REVIEW.value,
                    WorkspaceStatus.CLEANUP_PENDING.value,
                ),
            ).fetchall()

        for row in task_rows:
            task_id = str(row["task_id"])
            action = self._reconcile_persisted_workspace(task_id)
            if action is not None:
                actions.append(action)

        return tuple(actions)

    def _recover_prepare_operation(self, row) -> WorkspaceRecoveryResult | None:
        task_id = str(row["task_id"])
        operation_id = str(row["operation_id"])
        payload = self._progress_payload(row)
        workspace_id = self._required_text(payload, "workspace_id")
        source = Path(self._required_text(payload, "source_root")).resolve()
        target = Path(self._required_text(payload, "workspace_path")).resolve()
        base_commit = self._required_text(payload, "base_commit")

        target_exists = target.exists() and target.is_dir()
        try:
            registered = self.git.is_registered_worktree(source, target)
        except Exception:
            registered = False

        if not target_exists and not registered:
            with self.store._transaction() as db:
                self._mark_operation_failed_locked(
                    db,
                    operation_id=operation_id,
                    error_code="InterruptedBeforeWorkspaceSideEffect",
                )
                task = self.engine._task_locked(db, task_id)
                self.store._insert_event(
                    db,
                    task_id=task_id,
                    event_type=EventType.WORKSPACE_STATE_CHANGED,
                    summary=(
                        "Interrupted workspace prepare produced no observable "
                        "worktree side effect."
                    ),
                    reason_code="workspace_prepare_interrupted_before_side_effect",
                    metadata={
                        "operation_id": operation_id,
                        "workspace_path": str(target),
                    },
                )
            return WorkspaceRecoveryResult(
                task_id=task_id,
                workspace_id=None,
                action="prepare_marked_failed",
                reason_code="workspace_prepare_interrupted_before_side_effect",
                workspace_status=None,
                task_status=task.status,
            )

        current_head: str | None = None
        if target_exists:
            try:
                current_head = self.git.head(target)
            except Exception:
                current_head = None

        repo = self._repo_snapshot_from_progress(source, payload)
        with self.store._transaction() as db:
            existing = db.execute(
                "SELECT * FROM workspaces WHERE task_id = ?",
                (task_id,),
            ).fetchone()
            if existing is None:
                workspace = self._insert_workspace_locked(
                    db,
                    workspace_id=workspace_id,
                    task_id=task_id,
                    repo=repo,
                    workspace_path=target,
                    status=WorkspaceStatus.ORPHANED,
                    base_commit=base_commit,
                    current_head=current_head,
                    branch_name=None,
                    detached=True,
                    metadata={
                        "reason": "workspace_prepare_interrupted_after_side_effect",
                        "managed_root": str(self.security.workspace_root),
                    },
                )
            else:
                db.execute(
                    """
                    UPDATE workspaces SET status = ?, updated_at = ?
                    WHERE task_id = ?
                    """,
                    (
                        WorkspaceStatus.ORPHANED.value,
                        self._utc_now().isoformat(),
                        task_id,
                    ),
                )
                workspace = self._workspace_locked(db, task_id)

            task = self.engine._task_locked(db, task_id)
            if task.status not in {
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.COMPLETED,
                TaskStatus.BLOCKED,
            }:
                task = self.engine._bump_task_locked(
                    db,
                    task,
                    status=TaskStatus.BLOCKED,
                    status_reason_code="workspace_reconciliation_required",
                    status_summary=(
                        "Workspace prepare was interrupted after external "
                        "state appeared; explicit reconciliation is required."
                    ),
                )
            self._mark_operation_failed_locked(
                db,
                operation_id=operation_id,
                error_code="WorkspaceReconciliationRequired",
            )
            self.store._insert_event(
                db,
                task_id=task_id,
                event_type=EventType.WORKSPACE_ORPHANED,
                summary="Interrupted workspace prepare reconciled as ORPHANED.",
                reason_code="workspace_reconciliation_required",
                metadata={
                    "workspace_id": workspace.workspace_id,
                    "workspace_path": str(target),
                    "registered": registered,
                    "target_exists": target_exists,
                    "base_commit": base_commit,
                    "current_head": current_head,
                },
            )

        return WorkspaceRecoveryResult(
            task_id=task_id,
            workspace_id=workspace.workspace_id,
            action="workspace_orphaned",
            reason_code="workspace_reconciliation_required",
            workspace_status=WorkspaceStatus.ORPHANED,
            task_status=task.status,
        )

    def _recover_cleanup_operation(self, row) -> WorkspaceRecoveryResult | None:
        task_id = str(row["task_id"])
        operation_id = str(row["operation_id"])
        try:
            workspace = self.get_workspace(task_id)
        except Exception:
            with self.store._transaction() as db:
                self._mark_operation_failed_locked(
                    db,
                    operation_id=operation_id,
                    error_code="WorkspaceMissingDuringCleanupRecovery",
                )
                task = self.engine._task_locked(db, task_id)
            return WorkspaceRecoveryResult(
                task_id=task_id,
                workspace_id=None,
                action="cleanup_marked_failed",
                reason_code="workspace_missing_during_cleanup_recovery",
                workspace_status=None,
                task_status=task.status,
            )

        target_exists = workspace.workspace_path.exists()
        try:
            registered = self.git.is_registered_worktree(
                workspace.source_repo_root,
                workspace.workspace_path,
            )
        except Exception:
            registered = True

        task = self.store.get_task(task_id)
        if not target_exists and not registered:
            with self.store._transaction() as db:
                db.execute(
                    """
                    UPDATE workspaces SET status = ?, updated_at = ?
                    WHERE workspace_id = ?
                    """,
                    (
                        WorkspaceStatus.REMOVED.value,
                        self._utc_now().isoformat(),
                        workspace.workspace_id,
                    ),
                )
                removed = self._workspace_locked(db, task_id)
                capability = self.security.build_capability(
                    task=task,
                    workspace=removed,
                )
                request_digest = str(row["request_digest"])
                payload = self._result_payload(task, removed, capability)
                self._complete_external_operation_locked(
                    db,
                    operation_id=operation_id,
                    request_digest=request_digest,
                    task_id=task_id,
                    operation_type=self._CLEANUP_OPERATION,
                    payload=payload,
                )
                self.store._insert_event(
                    db,
                    task_id=task_id,
                    event_type=EventType.WORKSPACE_CLEANED,
                    summary="Interrupted cleanup deterministically reconciled as removed.",
                    reason_code="workspace_cleanup_recovered",
                    metadata={"workspace_id": workspace.workspace_id},
                )
            return WorkspaceRecoveryResult(
                task_id=task_id,
                workspace_id=workspace.workspace_id,
                action="cleanup_completed",
                reason_code="workspace_cleanup_recovered",
                workspace_status=WorkspaceStatus.REMOVED,
                task_status=task.status,
            )

        with self.store._transaction() as db:
            db.execute(
                """
                UPDATE workspaces SET status = ?, updated_at = ?
                WHERE workspace_id = ?
                """,
                (
                    WorkspaceStatus.READ_ONLY_REVIEW.value,
                    self._utc_now().isoformat(),
                    workspace.workspace_id,
                ),
            )
            self._mark_operation_failed_locked(
                db,
                operation_id=operation_id,
                error_code="CleanupReconciliationRequired",
            )
            self.store._insert_event(
                db,
                task_id=task_id,
                event_type=EventType.WORKSPACE_STATE_CHANGED,
                summary=(
                    "Interrupted cleanup retained workspace for read-only review."
                ),
                reason_code="workspace_cleanup_reconciliation_required",
                metadata={
                    "workspace_id": workspace.workspace_id,
                    "target_exists": target_exists,
                    "registered": registered,
                },
            )
        return WorkspaceRecoveryResult(
            task_id=task_id,
            workspace_id=workspace.workspace_id,
            action="cleanup_requires_review",
            reason_code="workspace_cleanup_reconciliation_required",
            workspace_status=WorkspaceStatus.READ_ONLY_REVIEW,
            task_status=task.status,
        )

    def _reconcile_persisted_workspace(
        self,
        task_id: str,
    ) -> WorkspaceRecoveryResult | None:
        task = self.store.get_task(task_id)
        workspace = self.get_workspace(task_id)

        if workspace.status is WorkspaceStatus.ACTIVE and task.status in {
            TaskStatus.BLOCKED,
            TaskStatus.FAILED,
            TaskStatus.CANCELLED,
            TaskStatus.COMPLETED,
        }:
            workspace = self.synchronize_workspace_mode(task_id)
            return WorkspaceRecoveryResult(
                task_id=task_id,
                workspace_id=workspace.workspace_id,
                action="workspace_review_only",
                reason_code="task_not_mutation_active",
                workspace_status=workspace.status,
                task_status=task.status,
            )

        try:
            self.security.validate_allocated_workspace_path(
                workspace.workspace_path,
                source_root=workspace.source_repo_root,
                require_absent=False,
            )
            target_exists = (
                workspace.workspace_path.exists()
                and workspace.workspace_path.is_dir()
            )
            registered = self.git.is_registered_worktree(
                workspace.source_repo_root,
                workspace.workspace_path,
            )
            head_matches = False
            if target_exists and registered:
                actual_head = self.git.head(workspace.workspace_path)
                head_matches = (
                    workspace.current_head is None
                    or actual_head == workspace.current_head
                )
        except Exception:
            target_exists = False
            registered = False
            head_matches = False

        if target_exists and registered and head_matches:
            return None

        with self.store._transaction() as db:
            db.execute(
                """
                UPDATE workspaces SET status = ?, updated_at = ?
                WHERE workspace_id = ?
                """,
                (
                    WorkspaceStatus.ORPHANED.value,
                    self._utc_now().isoformat(),
                    workspace.workspace_id,
                ),
            )
            task = self.engine._task_locked(db, task_id)
            if task.status not in {
                TaskStatus.BLOCKED,
                TaskStatus.FAILED,
                TaskStatus.CANCELLED,
                TaskStatus.COMPLETED,
            }:
                task = self.engine._bump_task_locked(
                    db,
                    task,
                    status=TaskStatus.BLOCKED,
                    status_reason_code="workspace_identity_drift",
                    status_summary=(
                        "Managed workspace identity drifted from persisted state."
                    ),
                )
            self.store._insert_event(
                db,
                task_id=task_id,
                event_type=EventType.WORKSPACE_ORPHANED,
                summary="Workspace identity validation failed during recovery.",
                reason_code="workspace_identity_drift",
                metadata={
                    "workspace_id": workspace.workspace_id,
                    "target_exists": target_exists,
                    "registered": registered,
                    "head_matches": head_matches,
                },
            )
        return WorkspaceRecoveryResult(
            task_id=task_id,
            workspace_id=workspace.workspace_id,
            action="workspace_orphaned",
            reason_code="workspace_identity_drift",
            workspace_status=WorkspaceStatus.ORPHANED,
            task_status=task.status,
        )

    @staticmethod
    def _progress_payload(row) -> Mapping[str, Any]:
        raw = row["result_json"]
        if raw is None:
            return {}
        value = json.loads(str(raw))
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _required_text(payload: Mapping[str, Any], key: str) -> str:
        value = payload.get(key)
        if not isinstance(value, str) or not value:
            raise ValueError(f"Workspace recovery payload is missing {key}.")
        return value

    @staticmethod
    def _repo_snapshot_from_progress(
        source: Path,
        payload: Mapping[str, Any],
    ) -> GitRepoInfo:
        head = str(payload.get("source_head") or payload.get("base_commit") or "")
        branch_raw = payload.get("source_branch")
        return GitRepoInfo(
            repo_root=source,
            head=head,
            branch=None if branch_raw is None else str(branch_raw),
            detached=branch_raw is None,
            dirty=bool(payload.get("source_dirty", False)),
            tracked_changes_count=int(payload.get("tracked_changes_count", 0)),
            untracked_count=int(payload.get("untracked_count", 0)),
        )
