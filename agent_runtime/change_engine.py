from __future__ import annotations

from dataclasses import asdict, dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Any, Iterable, Mapping
from uuid import uuid4

from .engine import AgentRuntimeEngine
from .enums import (
    EventType,
    EvidenceType,
    OperationStatus,
    PatchAction,
    StepStatus,
    TaskStatus,
)
from .errors import (
    AgentRuntimeDatabaseError,
    AgentRuntimeValidationError,
    IdempotencyConflictError,
    OperationInProgressError,
    OperationPreviouslyFailedError,
    StaleStateError,
)
from .git_backend import ControlledGitBackend
from .models import EvidenceRecord, TaskRecord
from .workspace import (
    TaskCapability,
    WorkspaceIdentity,
    WorkspaceRuntimeRecoveryResult,
)
from .workspace_provider import GitWorktreeProvider


READ_MAX_CHARS = 200_000
READ_MAX_BYTES = 4 * 1024 * 1024
SEARCH_MAX_RESULTS = 200
SEARCH_MAX_FILE_BYTES = 2 * 1024 * 1024
PATCH_MAX_FILE_BYTES = 4 * 1024 * 1024
PATCH_MAX_FILES = 50
PATCH_OPERATION = "workspace_apply_patch"


class WorkspaceChangeError(AgentRuntimeValidationError):
    """Workspace read/search/patch/diff operation was rejected."""


class PatchValidationError(WorkspaceChangeError):
    """A patch failed preflight validation before any workspace mutation."""


class PatchRecoveryRequiredError(WorkspaceChangeError):
    """Patch recovery could not deterministically restore or finalize state."""


@dataclass(frozen=True, slots=True)
class WorkspaceReadResult:
    task_id: str
    workspace_id: str
    relative_path: str
    content: str
    sha256: str
    size_bytes: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspaceSearchMatch:
    relative_path: str
    line: int
    text: str


@dataclass(frozen=True, slots=True)
class WorkspaceSearchResult:
    task_id: str
    workspace_id: str
    query: str
    matches: tuple[WorkspaceSearchMatch, ...]
    scanned_files: int
    skipped_files: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class WorkspaceChangedFile:
    relative_path: str
    status: str


@dataclass(frozen=True, slots=True)
class WorkspaceDiffResult:
    task_id: str
    workspace_id: str
    diff: str
    diff_sha256: str
    changed_files: tuple[WorkspaceChangedFile, ...]
    tracked_changes_count: int
    untracked_count: int


@dataclass(frozen=True, slots=True)
class TextPatch:
    relative_path: str
    action: PatchAction
    expected_sha256: str | None = None
    old_text: str | None = None
    new_text: str | None = None
    expected_count: int = 1


@dataclass(frozen=True, slots=True)
class FileChangeResult:
    relative_path: str
    action: PatchAction
    before_sha256: str | None
    after_sha256: str | None
    bytes_before: int
    bytes_after: int


@dataclass(frozen=True, slots=True)
class WorkspacePatchResult:
    task: TaskRecord
    workspace_id: str
    step_id: str
    changes: tuple[FileChangeResult, ...]
    diff_sha256: str
    evidence_id: str
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class PatchRecoveryResult:
    operation_id: str
    task_id: str
    action: str
    detail: str


@dataclass(frozen=True, slots=True)
class ChangeRuntimeRecoveryResult:
    patch_actions: tuple[PatchRecoveryResult, ...]
    workspace_runtime: WorkspaceRuntimeRecoveryResult


@dataclass(slots=True)
class _PreparedFile:
    relative_path: str
    target: Path
    action: PatchAction
    before_bytes: bytes | None
    after_bytes: bytes | None
    before_sha256: str | None
    after_sha256: str | None
    backup_path: Path | None = None
    staged_path: Path | None = None
    recorded_bytes_before: int | None = None
    recorded_bytes_after: int | None = None


class WorkspaceChangeEngine:
    """Coding-change semantics on top of a validated managed workspace.

    This layer never broadens filesystem policy. Every file path is resolved
    through the task-scoped capability issued by V1.5-B. Patch mutation is a
    direct filesystem transaction with explicit staging, rollback and crash
    reconciliation; it does not invoke a shell or arbitrary Git commands.
    """

    def __init__(self, provider: GitWorktreeProvider) -> None:
        if not isinstance(provider, GitWorktreeProvider):
            raise TypeError("provider must be a GitWorktreeProvider.")
        self.provider = provider
        self.engine: AgentRuntimeEngine = provider.engine
        self.store = provider.store
        self.security = provider.security
        self.git: ControlledGitBackend = provider.git

    # ------------------------------------------------------------------
    # Read / search / diff
    # ------------------------------------------------------------------

    def read(
        self,
        *,
        task_id: str,
        relative_path: str,
        max_chars: int = READ_MAX_CHARS,
        encoding: str = "utf-8",
    ) -> WorkspaceReadResult:
        if not isinstance(max_chars, int) or isinstance(max_chars, bool):
            raise WorkspaceChangeError("max_chars must be an integer.")
        if max_chars <= 0 or max_chars > READ_MAX_CHARS:
            raise WorkspaceChangeError(
                f"max_chars must be between 1 and {READ_MAX_CHARS}."
            )
        workspace, capability = self._workspace_access(task_id, require_write=False)
        target = self._resolve_relative(
            workspace,
            capability,
            relative_path,
            write=False,
        )
        if not target.exists() or not target.is_file():
            raise WorkspaceChangeError(
                f"Workspace path is not an existing file: {relative_path}"
            )
        data = self._read_bounded_bytes(target, READ_MAX_BYTES)
        try:
            text = data.decode(encoding)
        except (LookupError, UnicodeDecodeError) as exc:
            raise WorkspaceChangeError(
                f"Unable to decode workspace file {relative_path}: {exc}"
            ) from exc
        truncated = len(text) > max_chars
        content = text[:max_chars]
        return WorkspaceReadResult(
            task_id=task_id,
            workspace_id=workspace.workspace_id,
            relative_path=self._relative_name(workspace, target),
            content=content,
            sha256=self._sha256_bytes(data),
            size_bytes=len(data),
            truncated=truncated,
        )

    def search(
        self,
        *,
        task_id: str,
        query: str,
        case_sensitive: bool = False,
        max_results: int = SEARCH_MAX_RESULTS,
        max_file_bytes: int = SEARCH_MAX_FILE_BYTES,
    ) -> WorkspaceSearchResult:
        if not isinstance(query, str) or not query:
            raise WorkspaceChangeError("query must be a non-empty string.")
        if not isinstance(case_sensitive, bool):
            raise WorkspaceChangeError("case_sensitive must be boolean.")
        if (
            not isinstance(max_results, int)
            or isinstance(max_results, bool)
            or max_results <= 0
            or max_results > SEARCH_MAX_RESULTS
        ):
            raise WorkspaceChangeError(
                f"max_results must be between 1 and {SEARCH_MAX_RESULTS}."
            )
        if (
            not isinstance(max_file_bytes, int)
            or isinstance(max_file_bytes, bool)
            or max_file_bytes <= 0
            or max_file_bytes > SEARCH_MAX_FILE_BYTES
        ):
            raise WorkspaceChangeError(
                f"max_file_bytes must be between 1 and {SEARCH_MAX_FILE_BYTES}."
            )

        workspace, capability = self._workspace_access(task_id, require_write=False)
        needle = query if case_sensitive else query.casefold()
        matches: list[WorkspaceSearchMatch] = []
        scanned = 0
        skipped = 0
        truncated = False

        for root, dirs, files in os.walk(workspace.workspace_path, followlinks=False):
            root_path = Path(root)
            retained_dirs: list[str] = []
            for name in dirs:
                if name == ".git":
                    continue
                candidate = root_path / name
                if self._is_link_or_junction(candidate):
                    skipped += 1
                    continue
                retained_dirs.append(name)
            dirs[:] = retained_dirs

            for name in files:
                candidate = root_path / name
                if self._is_link_or_junction(candidate):
                    skipped += 1
                    continue
                try:
                    resolved = self.security.require_workspace_read(
                        capability,
                        candidate,
                    )
                    size = resolved.stat().st_size
                    if size > max_file_bytes:
                        skipped += 1
                        continue
                    data = resolved.read_bytes()
                    text = data.decode("utf-8")
                except (OSError, UnicodeDecodeError, WorkspaceChangeError):
                    skipped += 1
                    continue
                except Exception:
                    skipped += 1
                    continue
                scanned += 1
                for line_number, line in enumerate(text.splitlines(), start=1):
                    haystack = line if case_sensitive else line.casefold()
                    if needle not in haystack:
                        continue
                    matches.append(
                        WorkspaceSearchMatch(
                            relative_path=self._relative_name(workspace, resolved),
                            line=line_number,
                            text=line[:2000],
                        )
                    )
                    if len(matches) >= max_results:
                        truncated = True
                        return WorkspaceSearchResult(
                            task_id=task_id,
                            workspace_id=workspace.workspace_id,
                            query=query,
                            matches=tuple(matches),
                            scanned_files=scanned,
                            skipped_files=skipped,
                            truncated=truncated,
                        )

        return WorkspaceSearchResult(
            task_id=task_id,
            workspace_id=workspace.workspace_id,
            query=query,
            matches=tuple(matches),
            scanned_files=scanned,
            skipped_files=skipped,
            truncated=truncated,
        )

    def diff(self, *, task_id: str) -> WorkspaceDiffResult:
        workspace, capability = self._workspace_access(
            task_id,
            require_write=False,
        )
        return self._build_workspace_diff(workspace, capability)

    # ------------------------------------------------------------------
    # Patch mutation
    # ------------------------------------------------------------------

    def apply_patch(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        patches: Iterable[TextPatch],
    ) -> WorkspacePatchResult:
        task_value = self.store._validate_task_id(task_id)
        expected = self.store._validate_state_version(expected_state_version)
        operation_value = self.store._validate_operation_id(operation_id)
        patch_values = self._normalize_patches(tuple(patches))
        request_digest = self.store._request_digest(
            {
                "operation_type": PATCH_OPERATION,
                "task_id": task_value,
                "expected_state_version": expected,
                "patches": [self._patch_dict(item) for item in patch_values],
            }
        )

        replay = self._lookup_operation(
            operation_id=operation_value,
            request_digest=request_digest,
        )
        if replay is not None:
            return self._patch_result_from_payload(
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
        context = self.engine.task_context(task_value)
        if task.status is not TaskStatus.RUNNING:
            raise WorkspaceChangeError(
                f"Patch requires RUNNING Task, got {task.status.value}."
            )
        if context.current_step is None:
            raise WorkspaceChangeError("Patch requires a current Step.")
        if context.current_step.status is not StepStatus.EXECUTING:
            raise WorkspaceChangeError(
                "Patch is only allowed while the current Step is EXECUTING."
            )

        workspace, capability = self._workspace_access(task_value, require_write=True)
        prepared = self._prepare_patch_files(
            workspace,
            capability,
            patch_values,
        )
        transaction_dir = self._create_transaction_dir(
            task_value,
            operation_value,
        )
        cleanup_transaction = True
        try:
            self._stage_transaction(transaction_dir, prepared)
            manifest = self._manifest(
                task=task,
                workspace=workspace,
                step_id=context.current_step.step_id,
                transaction_dir=transaction_dir,
                prepared=prepared,
                request_digest=request_digest,
            )
            self._begin_patch_operation(
                task=task,
                operation_id=operation_value,
                request_digest=request_digest,
                manifest=manifest,
            )

            try:
                self._commit_files(capability, prepared)
            except BaseException as exc:
                rollback_error = self._rollback_files(capability, prepared)
                self._mark_patch_failed(
                    operation_id=operation_value,
                    task_id=task_value,
                    error_code=(
                        "PatchRollbackFailed"
                        if rollback_error is not None
                        else type(exc).__name__
                    ),
                    block_task=rollback_error is not None,
                )
                if rollback_error is not None:
                    cleanup_transaction = False
                    raise PatchRecoveryRequiredError(
                        "Patch commit failed and rollback could not restore all files: "
                        + str(rollback_error)
                    ) from exc
                raise

            try:
                diff_result = self._build_workspace_diff(workspace, capability)
                diff_digest = diff_result.diff_sha256
                result = self._finalize_patch(
                    task=task,
                    workspace=workspace,
                    step_id=context.current_step.step_id,
                    operation_id=operation_value,
                    request_digest=request_digest,
                    prepared=prepared,
                    diff_digest=diff_digest,
                )
            except BaseException as exc:
                rollback_error = self._rollback_files(capability, prepared)
                self._mark_patch_failed(
                    operation_id=operation_value,
                    task_id=task_value,
                    error_code=(
                        "PatchRollbackFailed"
                        if rollback_error is not None
                        else type(exc).__name__
                    ),
                    block_task=rollback_error is not None,
                )
                if rollback_error is not None:
                    cleanup_transaction = False
                    raise PatchRecoveryRequiredError(
                        "Patch finalize failed and rollback could not restore all files: "
                        + str(rollback_error)
                    ) from exc
                raise
            return result
        finally:
            if cleanup_transaction:
                self._remove_transaction_dir(transaction_dir)

    def recover_runtime(self) -> ChangeRuntimeRecoveryResult:
        patch_actions = self.recover_patch_operations()
        workspace_runtime = self.provider.recover_runtime()
        return ChangeRuntimeRecoveryResult(
            patch_actions=patch_actions,
            workspace_runtime=workspace_runtime,
        )

    def recover_patch_operations(self) -> tuple[PatchRecoveryResult, ...]:
        with self.store._connection() as db:
            rows = db.execute(
                """
                SELECT * FROM operations
                WHERE operation_type = ? AND status = ?
                ORDER BY created_at, operation_id
                """,
                (PATCH_OPERATION, OperationStatus.IN_PROGRESS.value),
            ).fetchall()
        results: list[PatchRecoveryResult] = []
        for row in rows:
            operation_id = str(row["operation_id"])
            task_id = str(row["task_id"])
            raw = row["result_json"]
            if raw is None:
                self._mark_patch_failed(
                    operation_id=operation_id,
                    task_id=task_id,
                    error_code="MissingPatchManifest",
                    block_task=True,
                )
                results.append(
                    PatchRecoveryResult(
                        operation_id=operation_id,
                        task_id=task_id,
                        action="blocked",
                        detail="Patch journal had no recovery manifest.",
                    )
                )
                continue
            try:
                manifest = json.loads(str(raw))
                if not isinstance(manifest, dict):
                    raise ValueError("manifest is not an object")
                result = self._recover_one(operation_id, task_id, manifest)
            except Exception as exc:
                self._mark_patch_failed(
                    operation_id=operation_id,
                    task_id=task_id,
                    error_code=type(exc).__name__,
                    block_task=True,
                )
                result = PatchRecoveryResult(
                    operation_id=operation_id,
                    task_id=task_id,
                    action="blocked",
                    detail=str(exc),
                )
            results.append(result)
        return tuple(results)

    def _build_workspace_diff(
        self,
        workspace: WorkspaceIdentity,
        capability: TaskCapability,
    ) -> WorkspaceDiffResult:
        tracked_paths, untracked_paths = self.git.changed_paths(
            workspace.workspace_path
        )
        parts = [self.git.diff(workspace.workspace_path)]
        changed: list[WorkspaceChangedFile] = []
        for relative in tracked_paths:
            target = workspace.workspace_path / Path(relative)
            status = "modified" if target.exists() else "deleted"
            changed.append(WorkspaceChangedFile(relative, status))
        for relative in untracked_paths:
            target = self.security.require_workspace_read(
                capability,
                workspace.workspace_path / Path(relative),
            )
            changed.append(WorkspaceChangedFile(relative, "untracked"))
            if not target.exists() or not target.is_file():
                continue
            if target.stat().st_size > READ_MAX_BYTES:
                parts.append(
                    f"\nBinary or oversized untracked file: {relative}\n"
                )
                continue
            data = target.read_bytes()
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                parts.append(f"\nBinary untracked file: {relative}\n")
                continue
            lines = text.splitlines(keepends=True)
            generated = "".join(
                difflib.unified_diff(
                    [],
                    lines,
                    fromfile="/dev/null",
                    tofile=f"b/{relative}",
                    lineterm="\n",
                )
            )
            parts.append(
                f"\ndiff --git a/{relative} b/{relative}\n" + generated
            )
        text = "".join(parts)
        if len(text) > READ_MAX_CHARS:
            text = text[:READ_MAX_CHARS] + "\n...[diff truncated]"
        return WorkspaceDiffResult(
            task_id=workspace.task_id,
            workspace_id=workspace.workspace_id,
            diff=text,
            diff_sha256=self._sha256_text(text),
            changed_files=tuple(changed),
            tracked_changes_count=len(tracked_paths),
            untracked_count=len(untracked_paths),
        )

    # ------------------------------------------------------------------
    # Workspace and patch validation
    # ------------------------------------------------------------------

    def _workspace_access(
        self,
        task_id: str,
        *,
        require_write: bool,
    ) -> tuple[WorkspaceIdentity, TaskCapability]:
        workspace = self.provider.validate_identity(task_id)
        capability = self.provider.capability(task_id)
        if require_write and not capability.can_write:
            raise WorkspaceChangeError(
                "Task capability does not permit workspace writes."
            )
        if not capability.can_read:
            raise WorkspaceChangeError("Task capability is revoked.")
        return workspace, capability

    def _resolve_relative(
        self,
        workspace: WorkspaceIdentity,
        capability: TaskCapability,
        relative_path: str,
        *,
        write: bool,
    ) -> Path:
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise WorkspaceChangeError("relative_path must be a non-empty string.")
        candidate = Path(relative_path)
        if candidate.is_absolute():
            raise WorkspaceChangeError("Workspace paths must be relative.")
        if any(part in {"..", "."} for part in candidate.parts):
            raise WorkspaceChangeError(
                "Workspace relative_path may not contain '.' or '..' components."
            )
        target = workspace.workspace_path.joinpath(candidate)
        if write:
            return self.security.require_workspace_write(capability, target)
        return self.security.require_workspace_read(capability, target)

    def _normalize_patches(self, patches: tuple[TextPatch, ...]) -> tuple[TextPatch, ...]:
        if not patches:
            raise PatchValidationError("patches must contain at least one file operation.")
        if len(patches) > PATCH_MAX_FILES:
            raise PatchValidationError(
                f"patches exceeds maximum of {PATCH_MAX_FILES} files."
            )
        normalized: list[TextPatch] = []
        seen: set[str] = set()
        for item in patches:
            if not isinstance(item, TextPatch):
                raise PatchValidationError("Each patch must be a TextPatch.")
            try:
                action = (
                    item.action
                    if isinstance(item.action, PatchAction)
                    else PatchAction(str(item.action))
                )
            except ValueError as exc:
                raise PatchValidationError(
                    f"Unsupported patch action for {item.relative_path}."
                ) from exc
            relative = item.relative_path.replace("\\", "/")
            key = os.path.normcase(relative)
            if key in seen:
                raise PatchValidationError(
                    f"Duplicate patch path: {item.relative_path}"
                )
            seen.add(key)
            if (
                not isinstance(item.expected_count, int)
                or isinstance(item.expected_count, bool)
                or item.expected_count <= 0
                or item.expected_count > 1000
            ):
                raise PatchValidationError(
                    f"expected_count is invalid for {item.relative_path}."
                )
            normalized.append(
                TextPatch(
                    relative_path=relative,
                    action=action,
                    expected_sha256=item.expected_sha256,
                    old_text=item.old_text,
                    new_text=item.new_text,
                    expected_count=item.expected_count,
                )
            )
        return tuple(normalized)

    def _prepare_patch_files(
        self,
        workspace: WorkspaceIdentity,
        capability: TaskCapability,
        patches: tuple[TextPatch, ...],
    ) -> list[_PreparedFile]:
        prepared: list[_PreparedFile] = []
        for patch in patches:
            target = self._resolve_relative(
                workspace,
                capability,
                patch.relative_path,
                write=True,
            )
            parent = target.parent
            if not parent.exists() or not parent.is_dir():
                raise PatchValidationError(
                    f"Parent directory does not exist: {patch.relative_path}"
                )
            if self._is_link_or_junction(parent):
                raise PatchValidationError(
                    f"Patch parent traverses a symbolic link or junction: {patch.relative_path}"
                )

            if patch.action is PatchAction.CREATE:
                if target.exists():
                    raise PatchValidationError(
                        f"CREATE target already exists: {patch.relative_path}"
                    )
                if patch.expected_sha256 is not None or patch.old_text is not None:
                    raise PatchValidationError(
                        f"CREATE cannot specify expected_sha256/old_text: {patch.relative_path}"
                    )
                if patch.new_text is None:
                    raise PatchValidationError(
                        f"CREATE requires new_text: {patch.relative_path}"
                    )
                after = patch.new_text.encode("utf-8")
                self._require_patch_size(after, patch.relative_path)
                prepared.append(
                    _PreparedFile(
                        relative_path=patch.relative_path,
                        target=target,
                        action=patch.action,
                        before_bytes=None,
                        after_bytes=after,
                        before_sha256=None,
                        after_sha256=self._sha256_bytes(after),
                    )
                )
                continue

            if not target.exists() or not target.is_file():
                raise PatchValidationError(
                    f"Patch target is not an existing file: {patch.relative_path}"
                )
            before = self._read_bounded_bytes(target, PATCH_MAX_FILE_BYTES)
            before_sha = self._sha256_bytes(before)
            self._require_expected_digest(
                patch.expected_sha256,
                before_sha,
                patch.relative_path,
            )

            if patch.action is PatchAction.DELETE:
                if patch.new_text is not None or patch.old_text is not None:
                    raise PatchValidationError(
                        f"DELETE cannot specify old_text/new_text: {patch.relative_path}"
                    )
                prepared.append(
                    _PreparedFile(
                        relative_path=patch.relative_path,
                        target=target,
                        action=patch.action,
                        before_bytes=before,
                        after_bytes=None,
                        before_sha256=before_sha,
                        after_sha256=None,
                    )
                )
                continue

            if patch.action is not PatchAction.REPLACE:
                raise PatchValidationError(
                    f"Unsupported patch action: {patch.action.value}"
                )
            if not patch.old_text:
                raise PatchValidationError(
                    f"REPLACE requires non-empty old_text: {patch.relative_path}"
                )
            if patch.new_text is None:
                raise PatchValidationError(
                    f"REPLACE requires new_text: {patch.relative_path}"
                )
            try:
                text = before.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PatchValidationError(
                    f"REPLACE supports UTF-8 text only: {patch.relative_path}"
                ) from exc
            count = text.count(patch.old_text)
            if count != patch.expected_count:
                raise PatchValidationError(
                    f"REPLACE expected {patch.expected_count} match(es) in "
                    f"{patch.relative_path}, found {count}."
                )
            after_text = text.replace(
                patch.old_text,
                patch.new_text,
                patch.expected_count,
            )
            after = after_text.encode("utf-8")
            self._require_patch_size(after, patch.relative_path)
            prepared.append(
                _PreparedFile(
                    relative_path=patch.relative_path,
                    target=target,
                    action=patch.action,
                    before_bytes=before,
                    after_bytes=after,
                    before_sha256=before_sha,
                    after_sha256=self._sha256_bytes(after),
                )
            )
        return prepared

    # ------------------------------------------------------------------
    # Transaction staging / commit / rollback
    # ------------------------------------------------------------------

    def _create_transaction_dir(self, task_id: str, operation_id: str) -> Path:
        transaction_root = self.security.workspace_root / ".hostgate-transactions"
        if transaction_root.exists() and self._is_link_or_junction(transaction_root):
            raise WorkspaceChangeError(
                "Patch transaction root may not be a symbolic link or junction."
            )
        transaction_root.mkdir(exist_ok=True)
        root = transaction_root / task_id
        if root.exists() and self._is_link_or_junction(root):
            raise WorkspaceChangeError(
                "Task patch transaction directory may not be a symbolic link or junction."
            )
        root.mkdir(exist_ok=True)
        token = hashlib.sha256(operation_id.encode("utf-8")).hexdigest()[:20]
        path = root / token
        if path.exists():
            shutil.rmtree(path)
        path.mkdir()
        return path.resolve()

    def _stage_transaction(
        self,
        transaction_dir: Path,
        prepared: list[_PreparedFile],
    ) -> None:
        for index, item in enumerate(prepared):
            if item.before_bytes is not None:
                backup = transaction_dir / f"{index:04d}.before"
                self._write_fsync(backup, item.before_bytes)
                item.backup_path = backup
            if item.after_bytes is not None:
                staged = transaction_dir / f"{index:04d}.after"
                self._write_fsync(staged, item.after_bytes)
                item.staged_path = staged

    def _commit_files(
        self,
        capability: TaskCapability,
        prepared: list[_PreparedFile],
    ) -> None:
        for item in prepared:
            target = self.security.require_workspace_write(capability, item.target)
            self._assert_current_before_state(item)
            if item.action in {PatchAction.REPLACE, PatchAction.CREATE}:
                if item.staged_path is None or not item.staged_path.exists():
                    raise AgentRuntimeDatabaseError(
                        f"Missing staged file for {item.relative_path}."
                    )
                os.replace(item.staged_path, target)
            elif item.action is PatchAction.DELETE:
                target.unlink()
            else:
                raise PatchValidationError(
                    f"Unsupported patch action: {item.action.value}"
                )

    def _rollback_files(
        self,
        capability: TaskCapability,
        prepared: list[_PreparedFile],
    ) -> Exception | None:
        first_error: Exception | None = None
        for item in reversed(prepared):
            try:
                target = self.security.require_workspace_write(capability, item.target)
                if item.action is PatchAction.CREATE:
                    if target.exists():
                        current = self._sha256_bytes(target.read_bytes())
                        if current == item.after_sha256:
                            target.unlink()
                else:
                    if item.backup_path is None or not item.backup_path.exists():
                        raise PatchRecoveryRequiredError(
                            f"Missing rollback backup for {item.relative_path}."
                        )
                    restore_temp = item.backup_path.with_suffix(".restore")
                    shutil.copyfile(item.backup_path, restore_temp)
                    os.replace(restore_temp, target)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        return first_error

    # ------------------------------------------------------------------
    # Operation journal / evidence
    # ------------------------------------------------------------------

    def _lookup_operation(
        self,
        *,
        operation_id: str,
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
            str(row["operation_type"]) != PATCH_OPERATION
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
                "Completed patch operation has no result payload."
            )
        value = json.loads(str(raw))
        if not isinstance(value, dict):
            raise AgentRuntimeDatabaseError(
                "Completed patch operation result is invalid."
            )
        return value

    def _begin_patch_operation(
        self,
        *,
        task: TaskRecord,
        operation_id: str,
        request_digest: str,
        manifest: Mapping[str, Any],
    ) -> None:
        with self.store._transaction() as db:
            existing = db.execute(
                "SELECT * FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if existing is not None:
                raise OperationInProgressError(operation_id)
            active = db.execute(
                """
                SELECT operation_id FROM operations
                WHERE task_id = ? AND operation_type = ? AND status = ?
                LIMIT 1
                """,
                (
                    task.task_id,
                    PATCH_OPERATION,
                    OperationStatus.IN_PROGRESS.value,
                ),
            ).fetchone()
            if active is not None:
                raise OperationInProgressError(str(active["operation_id"]))
            current = self.engine._task_locked(db, task.task_id)
            if current.state_version != task.state_version:
                raise StaleStateError(
                    task_id=task.task_id,
                    expected_state_version=task.state_version,
                    actual_state_version=current.state_version,
                )
            now = self.engine._utc_now().isoformat()
            db.execute(
                """
                INSERT INTO operations(
                    operation_id, task_id, step_id, operation_type,
                    request_digest, status, result_json, error_code,
                    created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?, NULL)
                """,
                (
                    operation_id,
                    task.task_id,
                    task.current_step_id,
                    PATCH_OPERATION,
                    request_digest,
                    OperationStatus.IN_PROGRESS.value,
                    self.store._canonical_json(dict(manifest)),
                    now,
                ),
            )

    def _finalize_patch(
        self,
        *,
        task: TaskRecord,
        workspace: WorkspaceIdentity,
        step_id: str,
        operation_id: str,
        request_digest: str,
        prepared: list[_PreparedFile],
        diff_digest: str,
    ) -> WorkspacePatchResult:
        with self.store._transaction() as db:
            current = self.engine._task_locked(db, task.task_id)
            if current.state_version != task.state_version:
                raise StaleStateError(
                    task_id=task.task_id,
                    expected_state_version=task.state_version,
                    actual_state_version=current.state_version,
                )
            if current.status is not TaskStatus.RUNNING:
                raise WorkspaceChangeError(
                    "Task stopped running before patch evidence could be committed."
                )
            step = self.engine._current_step_locked(db, current)
            if step.step_id != step_id or step.status is not StepStatus.EXECUTING:
                raise WorkspaceChangeError(
                    "Current Step changed before patch evidence could be committed."
                )

            evidence = EvidenceRecord(
                evidence_id=f"evidence_{uuid4().hex}",
                task_id=task.task_id,
                step_id=step_id,
                evidence_type=EvidenceType.PATCH_APPLIED,
                summary="Workspace text patch applied.",
                payload={
                    "workspace_id": workspace.workspace_id,
                    "changes": [self._change_dict(item) for item in prepared],
                    "diff_sha256": diff_digest,
                },
                digest=diff_digest,
                created_at=self.engine._utc_now(),
            )
            db.execute(
                """
                INSERT INTO evidence(
                    evidence_id, task_id, step_id, type, summary,
                    payload_json, digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    evidence.evidence_id,
                    evidence.task_id,
                    evidence.step_id,
                    evidence.evidence_type.value,
                    evidence.summary,
                    self.store._canonical_json(dict(evidence.payload or {})),
                    evidence.digest,
                    evidence.created_at.isoformat(),
                ),
            )
            updated = self.engine._bump_task_locked(
                db,
                current,
                status_summary=f"Workspace patch applied in Step {step_id}.",
            )
            self.store._insert_event(
                db,
                task_id=task.task_id,
                step_id=step_id,
                event_type=EventType.PATCH_APPLIED,
                summary="Workspace text patch applied.",
                evidence_id=evidence.evidence_id,
                metadata={
                    "workspace_id": workspace.workspace_id,
                    "changed_files": len(prepared),
                    "diff_sha256": diff_digest,
                    "state_version": updated.state_version,
                },
            )
            changes = tuple(self._change_result(item) for item in prepared)
            payload = {
                "task": updated.to_dict(),
                "workspace_id": workspace.workspace_id,
                "step_id": step_id,
                "changes": [self._change_result_dict(item) for item in changes],
                "diff_sha256": diff_digest,
                "evidence_id": evidence.evidence_id,
            }
            now = self.engine._utc_now().isoformat()
            cursor = db.execute(
                """
                UPDATE operations
                SET status = ?, result_json = ?, completed_at = ?, error_code = NULL
                WHERE operation_id = ? AND operation_type = ?
                  AND request_digest = ? AND status = ?
                """,
                (
                    OperationStatus.COMPLETED.value,
                    self.store._canonical_json(payload),
                    now,
                    operation_id,
                    PATCH_OPERATION,
                    request_digest,
                    OperationStatus.IN_PROGRESS.value,
                ),
            )
            if cursor.rowcount != 1:
                raise AgentRuntimeDatabaseError(
                    "Patch operation journal could not be finalized."
                )
            return WorkspacePatchResult(
                task=updated,
                workspace_id=workspace.workspace_id,
                step_id=step_id,
                changes=changes,
                diff_sha256=diff_digest,
                evidence_id=evidence.evidence_id,
                operation_id=operation_id,
                replayed=False,
            )

    def _mark_patch_failed(
        self,
        *,
        operation_id: str,
        task_id: str,
        error_code: str,
        block_task: bool,
    ) -> None:
        with self.store._transaction() as db:
            row = db.execute(
                "SELECT status FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is not None and str(row["status"]) == OperationStatus.IN_PROGRESS.value:
                db.execute(
                    """
                    UPDATE operations
                    SET status = ?, error_code = ?, completed_at = ?
                    WHERE operation_id = ?
                    """,
                    (
                        OperationStatus.FAILED.value,
                        error_code,
                        self.engine._utc_now().isoformat(),
                        operation_id,
                    ),
                )
            if block_task:
                task = self.engine._task_locked(db, task_id)
                if task.status not in {
                    TaskStatus.FAILED,
                    TaskStatus.CANCELLED,
                    TaskStatus.COMPLETED,
                    TaskStatus.BLOCKED,
                }:
                    updated = self.engine._bump_task_locked(
                        db,
                        task,
                        status=TaskStatus.BLOCKED,
                        status_reason_code="patch_reconciliation_required",
                        status_summary=(
                            "Task blocked because workspace patch recovery requires review."
                        ),
                    )
                    self.store._insert_event(
                        db,
                        task_id=task_id,
                        step_id=task.current_step_id,
                        event_type=EventType.TASK_BLOCKED,
                        summary="Workspace patch recovery requires review.",
                        reason_code="patch_reconciliation_required",
                        metadata={"state_version": updated.state_version},
                    )

    # ------------------------------------------------------------------
    # Crash recovery
    # ------------------------------------------------------------------

    def _recover_one(
        self,
        operation_id: str,
        task_id: str,
        manifest: Mapping[str, Any],
    ) -> PatchRecoveryResult:
        transaction_dir = Path(str(manifest["transaction_dir"])).resolve()
        workspace = self.provider.get_workspace(task_id)
        if str(workspace.workspace_id) != str(manifest.get("workspace_id")):
            raise PatchRecoveryRequiredError("Patch manifest workspace identity mismatch.")
        files = manifest.get("files")
        if not isinstance(files, list) or not files:
            raise PatchRecoveryRequiredError("Patch manifest has no file records.")

        states: list[str] = []
        prepared: list[_PreparedFile] = []
        capability = self.provider.capability(task_id)
        for index, raw in enumerate(files):
            if not isinstance(raw, dict):
                raise PatchRecoveryRequiredError("Patch manifest file record is invalid.")
            relative = str(raw["relative_path"])
            action = PatchAction(str(raw["action"]))
            target = self._resolve_relative(
                workspace,
                capability,
                relative,
                write=False,
            )
            before_sha = raw.get("before_sha256")
            after_sha = raw.get("after_sha256")
            current_sha = (
                self._sha256_bytes(target.read_bytes())
                if target.exists() and target.is_file()
                else None
            )
            if current_sha == before_sha:
                states.append("before")
            elif current_sha == after_sha:
                states.append("after")
            else:
                states.append("unknown")
            prepared.append(
                _PreparedFile(
                    relative_path=relative,
                    target=target,
                    action=action,
                    before_bytes=None,
                    after_bytes=None,
                    before_sha256=(str(before_sha) if before_sha is not None else None),
                    after_sha256=(str(after_sha) if after_sha is not None else None),
                    backup_path=(
                        transaction_dir / f"{index:04d}.before"
                        if before_sha is not None
                        else None
                    ),
                    recorded_bytes_before=int(raw.get("bytes_before", 0)),
                    recorded_bytes_after=int(raw.get("bytes_after", 0)),
                )
            )

        if all(state == "before" for state in states):
            self._mark_patch_failed(
                operation_id=operation_id,
                task_id=task_id,
                error_code="InterruptedBeforePatchCommit",
                block_task=False,
            )
            self._remove_transaction_dir(transaction_dir)
            return PatchRecoveryResult(
                operation_id=operation_id,
                task_id=task_id,
                action="rolled_back",
                detail="Workspace remained at the recorded before state.",
            )

        if all(state == "after" for state in states):
            expected_version = int(manifest["state_version"])
            task = self.store.get_task(task_id)
            if (
                task.state_version == expected_version
                and task.status is TaskStatus.RUNNING
                and task.current_step_id == str(manifest["step_id"])
            ):
                diff_result = self._build_workspace_diff(workspace, capability)
                result = self._finalize_patch(
                    task=task,
                    workspace=workspace,
                    step_id=str(manifest["step_id"]),
                    operation_id=operation_id,
                    request_digest=str(manifest["request_digest"]),
                    prepared=prepared,
                    diff_digest=diff_result.diff_sha256,
                )
                self._remove_transaction_dir(transaction_dir)
                return PatchRecoveryResult(
                    operation_id=operation_id,
                    task_id=task_id,
                    action="finalized",
                    detail=f"Recovered completed patch evidence {result.evidence_id}.",
                )
            self._mark_patch_failed(
                operation_id=operation_id,
                task_id=task_id,
                error_code="PatchStateChangedDuringRecovery",
                block_task=True,
            )
            return PatchRecoveryResult(
                operation_id=operation_id,
                task_id=task_id,
                action="blocked",
                detail="Patch files are applied but Task state changed; explicit review is required.",
            )

        if "unknown" not in states:
            rollback_error = self._rollback_from_manifest(
                workspace,
                capability,
                transaction_dir,
                prepared,
            )
            if rollback_error is None:
                self._mark_patch_failed(
                    operation_id=operation_id,
                    task_id=task_id,
                    error_code="InterruptedPartialPatchRolledBack",
                    block_task=False,
                )
                self._remove_transaction_dir(transaction_dir)
                return PatchRecoveryResult(
                    operation_id=operation_id,
                    task_id=task_id,
                    action="rolled_back",
                    detail="Partially applied patch was restored to before state.",
                )

        self._mark_patch_failed(
            operation_id=operation_id,
            task_id=task_id,
            error_code="PatchRecoveryStateUnknown",
            block_task=True,
        )
        return PatchRecoveryResult(
            operation_id=operation_id,
            task_id=task_id,
            action="blocked",
            detail="Patch file state could not be deterministically reconciled.",
        )

    def _rollback_from_manifest(
        self,
        workspace: WorkspaceIdentity,
        capability: TaskCapability,
        transaction_dir: Path,
        prepared: list[_PreparedFile],
    ) -> Exception | None:
        first_error: Exception | None = None
        for index, item in reversed(list(enumerate(prepared))):
            try:
                target = self.security.require_workspace_write(capability, item.target)
                if item.before_sha256 is None:
                    if target.exists():
                        target.unlink()
                    continue
                backup = transaction_dir / f"{index:04d}.before"
                if not backup.exists():
                    raise PatchRecoveryRequiredError(
                        f"Missing recovery backup for {item.relative_path}."
                    )
                restore = transaction_dir / f"{index:04d}.recover"
                shutil.copyfile(backup, restore)
                os.replace(restore, target)
            except Exception as exc:
                if first_error is None:
                    first_error = exc
        return first_error

    # ------------------------------------------------------------------
    # Serialization helpers
    # ------------------------------------------------------------------

    def _manifest(
        self,
        *,
        task: TaskRecord,
        workspace: WorkspaceIdentity,
        step_id: str,
        transaction_dir: Path,
        prepared: list[_PreparedFile],
        request_digest: str,
    ) -> dict[str, Any]:
        return {
            "task_id": task.task_id,
            "workspace_id": workspace.workspace_id,
            "workspace_path": str(workspace.workspace_path),
            "step_id": step_id,
            "state_version": task.state_version,
            "transaction_dir": str(transaction_dir),
            "request_digest": request_digest,
            "files": [
                {
                    "relative_path": item.relative_path,
                    "action": item.action.value,
                    "before_sha256": item.before_sha256,
                    "after_sha256": item.after_sha256,
                    "bytes_before": len(item.before_bytes or b""),
                    "bytes_after": len(item.after_bytes or b""),
                }
                for item in prepared
            ],
        }

    def _patch_result_from_payload(
        self,
        payload: Mapping[str, Any],
        operation_id: str,
        *,
        replayed: bool,
    ) -> WorkspacePatchResult:
        raw_changes = payload.get("changes")
        if not isinstance(raw_changes, list):
            raise AgentRuntimeDatabaseError("Patch result changes are invalid.")
        changes = tuple(
            FileChangeResult(
                relative_path=str(item["relative_path"]),
                action=PatchAction(str(item["action"])),
                before_sha256=(
                    str(item["before_sha256"])
                    if item.get("before_sha256") is not None
                    else None
                ),
                after_sha256=(
                    str(item["after_sha256"])
                    if item.get("after_sha256") is not None
                    else None
                ),
                bytes_before=int(item["bytes_before"]),
                bytes_after=int(item["bytes_after"]),
            )
            for item in raw_changes
            if isinstance(item, dict)
        )
        return WorkspacePatchResult(
            task=TaskRecord.from_dict(payload["task"]),
            workspace_id=str(payload["workspace_id"]),
            step_id=str(payload["step_id"]),
            changes=changes,
            diff_sha256=str(payload["diff_sha256"]),
            evidence_id=str(payload["evidence_id"]),
            operation_id=operation_id,
            replayed=replayed,
        )

    @staticmethod
    def _patch_dict(item: TextPatch) -> dict[str, Any]:
        return {
            "relative_path": item.relative_path,
            "action": item.action.value,
            "expected_sha256": item.expected_sha256,
            "old_text": item.old_text,
            "new_text": item.new_text,
            "expected_count": item.expected_count,
        }

    @staticmethod
    def _change_dict(item: _PreparedFile) -> dict[str, Any]:
        return {
            "relative_path": item.relative_path,
            "action": item.action.value,
            "before_sha256": item.before_sha256,
            "after_sha256": item.after_sha256,
            "bytes_before": (
                item.recorded_bytes_before
                if item.recorded_bytes_before is not None
                else len(item.before_bytes or b"")
            ),
            "bytes_after": (
                item.recorded_bytes_after
                if item.recorded_bytes_after is not None
                else len(item.after_bytes or b"")
            ),
        }

    @classmethod
    def _change_result(cls, item: _PreparedFile) -> FileChangeResult:
        value = cls._change_dict(item)
        return FileChangeResult(
            relative_path=str(value["relative_path"]),
            action=PatchAction(str(value["action"])),
            before_sha256=value["before_sha256"],
            after_sha256=value["after_sha256"],
            bytes_before=int(value["bytes_before"]),
            bytes_after=int(value["bytes_after"]),
        )

    @staticmethod
    def _change_result_dict(item: FileChangeResult) -> dict[str, Any]:
        value = asdict(item)
        value["action"] = item.action.value
        return value

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _sha256_bytes(value: bytes) -> str:
        return hashlib.sha256(value).hexdigest()

    @staticmethod
    def _sha256_text(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _read_bounded_bytes(path: Path, max_bytes: int) -> bytes:
        size = path.stat().st_size
        if size > max_bytes:
            raise WorkspaceChangeError(
                f"File exceeds maximum supported size of {max_bytes} bytes: {path}"
            )
        return path.read_bytes()

    @staticmethod
    def _write_fsync(path: Path, data: bytes) -> None:
        with path.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())

    @staticmethod
    def _remove_transaction_dir(path: Path) -> None:
        try:
            if path.exists():
                shutil.rmtree(path)
            parent = path.parent
            if parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
            grandparent = parent.parent
            if grandparent.exists() and grandparent.name == ".hostgate-transactions" and not any(grandparent.iterdir()):
                grandparent.rmdir()
        except OSError:
            pass

    @staticmethod
    def _require_patch_size(data: bytes, relative_path: str) -> None:
        if len(data) > PATCH_MAX_FILE_BYTES:
            raise PatchValidationError(
                f"Patched file exceeds {PATCH_MAX_FILE_BYTES} bytes: {relative_path}"
            )

    @staticmethod
    def _require_expected_digest(
        expected: str | None,
        actual: str,
        relative_path: str,
    ) -> None:
        if not isinstance(expected, str) or len(expected) != 64:
            raise PatchValidationError(
                f"Existing file patch requires a 64-character expected_sha256: {relative_path}"
            )
        try:
            int(expected, 16)
        except ValueError as exc:
            raise PatchValidationError(
                f"expected_sha256 is not hexadecimal: {relative_path}"
            ) from exc
        if expected.lower() != actual:
            raise PatchValidationError(
                f"Current-state SHA-256 mismatch: {relative_path}"
            )

    @staticmethod
    def _is_link_or_junction(path: Path) -> bool:
        try:
            if path.is_symlink():
                return True
            checker = getattr(path, "is_junction", None)
            return bool(checker is not None and checker())
        except OSError:
            return True

    @staticmethod
    def _relative_name(workspace: WorkspaceIdentity, path: Path) -> str:
        return path.relative_to(workspace.workspace_path).as_posix()

    def _assert_current_before_state(self, item: _PreparedFile) -> None:
        if item.before_sha256 is None:
            if item.target.exists():
                raise PatchValidationError(
                    f"CREATE target appeared after preflight: {item.relative_path}"
                )
            return
        if not item.target.exists() or not item.target.is_file():
            raise PatchValidationError(
                f"Patch target changed after preflight: {item.relative_path}"
            )
        current = self._sha256_bytes(item.target.read_bytes())
        if current != item.before_sha256:
            raise PatchValidationError(
                f"Patch target became stale after preflight: {item.relative_path}"
            )
