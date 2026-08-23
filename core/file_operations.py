from __future__ import annotations

from pathlib import Path
import shutil
import hashlib
import json
from datetime import datetime, timezone
from functools import wraps

from core.permissions import PermissionManager
from core.audit import (
    MutationAuditLogger,
    create_default_mutation_audit_logger,
)
from core.operation_result import OperationResult, OperationFailure


def mutation_guard(operation: str):
    """Convert mutation exceptions into the unified failure envelope."""

    def decorator(func):
        @wraps(func)
        def wrapper(self, path, *args, **kwargs):
            try:
                return func(self, path, *args, **kwargs)
            except Exception as exc:
                self._audit_failure(
                    operation,
                    path=str(path),
                    error=exc,
                )
                return OperationFailure(
                    ok=False,
                    operation=operation,
                    path=str(path),
                    error_code=type(exc).__name__,
                    error=str(exc),
                ).to_dict()

        return wrapper

    return decorator


class FileOperationError(Exception):
    pass


class FileOperationService:
    def __init__(
        self,
        permissions: PermissionManager,
        audit: MutationAuditLogger | None = None,
        trash_root: str = "D:\\MCP\\data\\trash",
    ):
        self.permissions = permissions
        self.audit = (
            audit
            if audit is not None
            else create_default_mutation_audit_logger()
        )
        self.trash_root = Path(trash_root)

    def _check_permission_result(self, decision, message: str):
        """Normalize permission responses across PermissionManager and test doubles.

        Production PermissionManager returns a decision object with an
        ``allowed`` attribute. Some tests and lightweight integrations return
        a plain bool. Both forms are accepted here to keep the service
        boundary stable.
        """
        if isinstance(decision, bool):
            allowed = decision
            reason = message
        else:
            allowed = decision.allowed
            reason = getattr(decision, "reason", message)

        if not allowed:
            raise FileOperationError(reason)

    def _check_read(self, path: str):
        try:
            decision = self.permissions.check_read(path)
        except PermissionError as exc:
            raise FileOperationError(str(exc)) from exc

        self._check_permission_result(decision, "Read permission denied")

    def _check_write(self, path: str):
        try:
            decision = self.permissions.check_write(path)
        except PermissionError as exc:
            raise FileOperationError(str(exc)) from exc

        self._check_permission_result(decision, "Write permission denied")

    def _hash(self, path: Path) -> str:
        h = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()

    def _audit_success(
        self,
        operation: str,
        *,
        path: str,
        bytes_written: int = 0,
        size: int | None = None,
        sha256_before: str | None = None,
        sha256_after: str | None = None,
        sha256: str | None = None,
        target: str | None = None,
    ):
        if size is not None and bytes_written == 0:
            bytes_written = size

        if sha256_after is None:
            sha256_after = sha256

        event_id = self.audit.new_event_id()

        self.audit.record_attempt(
            event_id=event_id,
            operation=operation,
            path=path,
            sha256_before=sha256_before,
        )

        self.audit.record_success(
            event_id=event_id,
            operation=operation,
            path=path,
            bytes_written=bytes_written,
            sha256_before=sha256_before,
            sha256_after=sha256_after or "unknown",
        )

    def _audit_failure(
        self,
        operation: str,
        *,
        path: str,
        error: BaseException,
        sha256_before: str | None = None,
    ):
        event_id = self.audit.new_event_id()

        self.audit.record_attempt(
            event_id=event_id,
            operation=operation,
            path=path,
            sha256_before=sha256_before,
        )

        self.audit.record_failure(
            event_id=event_id,
            operation=operation,
            path=path,
            error=error,
            sha256_before=sha256_before,
        )

    @mutation_guard("create_directory")
    def create_directory(self, path: str):
        self._check_write(path)
        p = Path(path)
        p.mkdir(parents=False, exist_ok=False)
        self._audit_success("create_directory", path=str(p))
        return OperationResult(
            ok=True,
            operation="create_directory",
            path=str(p),
        ).to_dict()

    @mutation_guard("append_text_file")
    def append_text_file(self, path: str, content: str):
        self._check_read(path)
        self._check_write(path)
        p = Path(path)
        if not p.exists():
            raise FileOperationError("File does not exist")

        before = self._hash(p)
        size_before = p.stat().st_size

        # Disable platform newline translation so the bytes committed to disk
        # exactly match the UTF-8 encoding of the supplied content.
        with p.open("a", encoding="utf-8", newline="") as f:
            f.write(content)

        size_after = p.stat().st_size
        bytes_written = size_after - size_before
        after = self._hash(p)

        self._audit_success(
            "append_text_file",
            path=str(p),
            bytes_written=bytes_written,
            sha256_before=before,
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="append_text_file",
            path=str(p),
            bytes_written=bytes_written,
            sha256_before=before,
            sha256_after=after,
        ).to_dict()

    @mutation_guard("delete_file")
    def delete_file(self, path: str, expected_sha256: str):
        self._check_read(path)
        self._check_write(path)
        p = Path(path)
        current = self._hash(p)
        if current != expected_sha256:
            raise FileOperationError("SHA256 conflict")
        size = p.stat().st_size
        p.unlink()
        self._audit_success("delete_file", path=str(p), sha256=current, size=size)
        return OperationResult(
            ok=True,
            operation="delete_file",
            path=str(p),
            bytes_written=size,
            sha256_before=current,
            sha256_after=None,
        ).to_dict()

    @mutation_guard("save_external_file")
    def save_external_file(self, target: str, content: bytes):
        self._check_write(target)
        if not isinstance(content, (bytes, bytearray)):
            raise TypeError("content must be bytes")
        dst = Path(target)
        if dst.exists():
            raise FileOperationError("Target exists")
        if not dst.parent.exists():
            raise FileOperationError("Parent directory does not exist")
        payload = bytes(content)
        with dst.open("xb") as f:
            f.write(payload)
        after = self._hash(dst)
        self._audit_success(
            "save_external_file",
            path=str(dst),
            bytes_written=len(payload),
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="save_external_file",
            path=str(dst),
            bytes_written=len(payload),
            sha256_after=after,
        ).to_dict()

    @mutation_guard("copy_file")
    def copy_file(self, source: str, target: str):
        self._check_read(source)
        self._check_write(target)
        src = Path(source)
        dst = Path(target)
        if dst.exists():
            raise FileOperationError("Target exists")

        before = self._hash(src)
        size = src.stat().st_size
        shutil.copy2(src, dst)
        after = self._hash(dst)

        self._audit_success(
            "copy_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="copy_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        ).to_dict()

    @mutation_guard("move_file")
    def move_file(self, source: str, target: str):
        self._check_read(source)
        self._check_write(target)
        src = Path(source)
        dst = Path(target)
        if dst.exists():
            raise FileOperationError("Target exists")

        before = self._hash(src)
        size = src.stat().st_size
        shutil.move(src, dst)
        after = self._hash(dst)

        self._audit_success(
            "move_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="move_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        ).to_dict()

    @mutation_guard("trash_file")
    def trash_file(self, path: str):
        self._check_read(path)
        self._check_write(path)
        src = Path(path)
        self.trash_root.mkdir(parents=True, exist_ok=True)
        dst = self.trash_root / src.name

        before = self._hash(src)
        size = src.stat().st_size
        shutil.move(src, dst)
        after = self._hash(dst)

        self._audit_success(
            "trash_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="trash_file",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        ).to_dict()

    def mutation_history(
        self,
        limit: int = 50,
        operation: str | None = None,
        path: str | None = None,
    ):
        return self.audit.query_history(
            limit=limit,
            operation=operation,
            path=path,
        )

    @mutation_guard("restore_file_revision")
    def restore_file_revision(self, trash_path: str, target: str):
        self._check_read(trash_path)
        self._check_write(target)
        src = Path(trash_path)
        dst = Path(target)
        if dst.exists():
            raise FileOperationError("Target exists")

        before = self._hash(src)
        size = src.stat().st_size
        shutil.move(src, dst)
        after = self._hash(dst)

        self._audit_success(
            "restore_file_revision",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        )
        return OperationResult(
            ok=True,
            operation="restore_file_revision",
            path=str(src),
            target=str(dst),
            bytes_written=size,
            sha256_before=before,
            sha256_after=after,
        ).to_dict()
