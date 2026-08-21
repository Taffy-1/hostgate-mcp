from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import threading
from typing import Literal
from uuid import uuid4

from .constants import (
    AUTH_DATA_DIR,
    MUTATION_AUDIT_LOG,
)


AUDIT_SCHEMA_VERSION = 1
DEFAULT_MAX_AUDIT_RECORD_BYTES = 16 * 1024
DEFAULT_MAX_ERROR_CHARS = 2000

AuditPhase = Literal[
    "attempt",
    "success",
    "failure",
]


class AuditError(RuntimeError):
    """Base class for mutation-audit failures."""


class AuditRecordTooLargeError(AuditError):
    """An audit record exceeded the configured size limit."""


class UnsafeAuditPathError(AuditError):
    """The audit log path is unsafe or escaped its trusted root."""


@dataclass(frozen=True, slots=True)
class AuditRecord:
    schema_version: int
    timestamp: str
    event_id: str
    phase: AuditPhase
    operation: str
    path: str
    bytes_written: int | None = None
    sha256_before: str | None = None
    sha256_after: str | None = None
    error_type: str | None = None
    error: str | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "schema_version": self.schema_version,
            "timestamp": self.timestamp,
            "event_id": self.event_id,
            "phase": self.phase,
            "operation": self.operation,
            "path": self.path,
            "bytes_written": self.bytes_written,
            "sha256_before": self.sha256_before,
            "sha256_after": self.sha256_after,
            "error_type": self.error_type,
            "error": self.error,
        }


class MutationAuditLogger:
    """
    Append-only JSONL mutation audit.

    Security properties:
    - no file content is recorded;
    - records are bounded in size;
    - every record is flushed and fsync()'d;
    - symbolic-link/junction audit paths are rejected;
    - an optional trusted_root prevents audit redirection.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        trusted_root: str | Path | None = None,
        max_record_bytes: int = DEFAULT_MAX_AUDIT_RECORD_BYTES,
        max_error_chars: int = DEFAULT_MAX_ERROR_CHARS,
    ) -> None:
        self._path = Path(path).expanduser().absolute()
        self._trusted_root = (
            None
            if trusted_root is None
            else Path(trusted_root).expanduser().absolute()
        )

        if (
            not isinstance(max_record_bytes, int)
            or isinstance(max_record_bytes, bool)
            or max_record_bytes <= 0
        ):
            raise ValueError(
                "max_record_bytes must be a positive integer."
            )

        if (
            not isinstance(max_error_chars, int)
            or isinstance(max_error_chars, bool)
            or max_error_chars <= 0
        ):
            raise ValueError(
                "max_error_chars must be a positive integer."
            )

        self._max_record_bytes = max_record_bytes
        self._max_error_chars = max_error_chars
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    @property
    def trusted_root(self) -> Path | None:
        return self._trusted_root

    def new_event_id(self) -> str:
        return uuid4().hex

    def ensure_ready(self) -> None:
        """
        Validate and open the audit target before a mutation begins.

        This creates the audit directory/log when necessary. If this
        step fails, callers should not proceed with the mutation.
        """

        self._validate_audit_path()

        try:
            self._path.parent.mkdir(
                parents=True,
                exist_ok=True,
            )
        except OSError as exc:
            raise AuditError(
                f"Unable to create audit directory: {exc}"
            ) from exc

        self._validate_audit_path()

        if self._path.exists() and not self._path.is_file():
            raise UnsafeAuditPathError(
                f"Audit path is not a regular file: {self._path}"
            )

        try:
            fd = os.open(
                self._path,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                0o600,
            )
            os.close(fd)
        except OSError as exc:
            raise AuditError(
                f"Audit log is not writable: {exc}"
            ) from exc

    def record_attempt(
        self,
        *,
        event_id: str,
        operation: str,
        path: str,
        sha256_before: str | None = None,
    ) -> AuditRecord:
        return self._record(
            event_id=event_id,
            phase="attempt",
            operation=operation,
            path=path,
            sha256_before=sha256_before,
        )

    def record_success(
        self,
        *,
        event_id: str,
        operation: str,
        path: str,
        bytes_written: int,
        sha256_before: str | None,
        sha256_after: str,
    ) -> AuditRecord:
        return self._record(
            event_id=event_id,
            phase="success",
            operation=operation,
            path=path,
            bytes_written=bytes_written,
            sha256_before=sha256_before,
            sha256_after=sha256_after,
        )

    def record_failure(
        self,
        *,
        event_id: str,
        operation: str,
        path: str,
        error: BaseException,
        sha256_before: str | None = None,
    ) -> AuditRecord:
        message = str(error)

        if len(message) > self._max_error_chars:
            message = (
                message[: self._max_error_chars]
                + "...[truncated]"
            )

        return self._record(
            event_id=event_id,
            phase="failure",
            operation=operation,
            path=path,
            sha256_before=sha256_before,
            error_type=type(error).__name__,
            error=message,
        )

    def _record(
        self,
        *,
        event_id: str,
        phase: AuditPhase,
        operation: str,
        path: str,
        bytes_written: int | None = None,
        sha256_before: str | None = None,
        sha256_after: str | None = None,
        error_type: str | None = None,
        error: str | None = None,
    ) -> AuditRecord:
        self.ensure_ready()

        record = AuditRecord(
            schema_version=AUDIT_SCHEMA_VERSION,
            timestamp=_utc_timestamp(),
            event_id=_require_non_empty_string(
                event_id,
                "event_id",
            ),
            phase=phase,
            operation=_require_non_empty_string(
                operation,
                "operation",
            ),
            path=_require_non_empty_string(
                path,
                "path",
            ),
            bytes_written=bytes_written,
            sha256_before=sha256_before,
            sha256_after=sha256_after,
            error_type=error_type,
            error=error,
        )

        payload = (
            json.dumps(
                record.to_dict(),
                ensure_ascii=False,
                separators=(",", ":"),
                sort_keys=True,
            )
            + "\n"
        ).encode("utf-8")

        if len(payload) > self._max_record_bytes:
            raise AuditRecordTooLargeError(
                "Audit record exceeds the configured "
                f"limit of {self._max_record_bytes} bytes."
            )

        with self._lock:
            self._append_bytes(
                payload
            )

        return record

    def _append_bytes(
        self,
        payload: bytes,
    ) -> None:
        try:
            fd = os.open(
                self._path,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT,
                0o600,
            )

            try:
                view = memoryview(
                    payload
                )

                while view:
                    written = os.write(
                        fd,
                        view,
                    )

                    if written <= 0:
                        raise OSError(
                            "Audit append made no progress."
                        )

                    view = view[written:]

                os.fsync(
                    fd
                )

            finally:
                os.close(
                    fd
                )

        except OSError as exc:
            raise AuditError(
                f"Unable to append mutation audit record: {exc}"
            ) from exc

    def query_history(
        self,
        *,
        limit: int = 50,
        operation: str | None = None,
        path: str | None = None,
    ) -> list[dict[str, object]]:
        """Query records from the unified mutation audit stream."""

        if (
            not isinstance(limit, int)
            or isinstance(limit, bool)
            or limit <= 0
        ):
            raise ValueError(
                "limit must be a positive integer."
            )

        if not self._path.exists():
            return []

        records: list[dict[str, object]] = []

        for line in reversed(self._path.read_text(encoding="utf-8").splitlines()):
            if not line:
                continue

            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue

            if operation is not None and record.get("operation") != operation:
                continue

            if path is not None and record.get("path") != path:
                continue

            records.append(record)

            if len(records) >= limit:
                break

        records.reverse()
        return records

    def _validate_audit_path(self) -> None:
        candidate = self._path

        if self._trusted_root is not None:
            trusted = self._trusted_root

            try:
                common = os.path.commonpath(
                    [
                        _path_key(candidate),
                        _path_key(trusted),
                    ]
                )
            except ValueError as exc:
                raise UnsafeAuditPathError(
                    "Audit path and trusted root are on "
                    "different filesystem roots."
                ) from exc

            if common != _path_key(trusted):
                raise UnsafeAuditPathError(
                    "Audit path is outside its trusted root."
                )

        link = _find_link_component(
            candidate
        )

        if link is not None:
            raise UnsafeAuditPathError(
                "Audit path uses a symbolic link or junction: "
                f"{link}"
            )


def create_default_mutation_audit_logger() -> MutationAuditLogger:
    return MutationAuditLogger(
        MUTATION_AUDIT_LOG,
        trusted_root=AUTH_DATA_DIR,
    )


def _require_non_empty_string(
    value: str,
    field_name: str,
) -> str:
    if not isinstance(value, str):
        raise TypeError(
            f"{field_name} must be a string."
        )

    normalized = value.strip()

    if not normalized:
        raise ValueError(
            f"{field_name} cannot be empty."
        )

    return normalized


def _utc_timestamp() -> str:
    return (
        datetime.now(
            timezone.utc
        )
        .isoformat(
            timespec="milliseconds"
        )
        .replace(
            "+00:00",
            "Z",
        )
    )


def _path_key(
    path: Path,
) -> str:
    return os.path.normcase(
        os.path.normpath(
            str(path)
        )
    )


def _find_link_component(
    path: Path,
) -> Path | None:
    absolute = Path(
        os.path.abspath(
            str(path)
        )
    )

    components = (
        list(
            reversed(
                absolute.parents
            )
        )
        + [absolute]
    )

    for component in components:
        try:
            if component.is_symlink():
                return component

            is_junction = getattr(
                component,
                "is_junction",
                None,
            )

            if (
                is_junction is not None
                and is_junction()
            ):
                return component

        except OSError:
            continue

    return None
