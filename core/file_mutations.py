from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from typing import Literal

from .permissions import PermissionManager


DEFAULT_MAX_MUTATION_BYTES = 4 * 1024 * 1024
HASH_CHUNK_SIZE = 1024 * 1024

MutationOperation = Literal[
    "create",
    "replace",
]


class MutationError(RuntimeError):
    """Base class for controlled file-mutation failures."""


class WriteConflictError(MutationError):
    """The target changed or does not match the expected revision."""


class UnsafeMutationError(MutationError):
    """The target is unsafe for the requested mutation."""


class MutationTooLargeError(MutationError):
    """The mutation exceeds the configured byte limit."""


@dataclass(frozen=True, slots=True)
class FileRevision:
    path: str
    exists: bool
    size: int | None
    mtime_ns: int | None
    sha256: str | None


@dataclass(frozen=True, slots=True)
class MutationResult:
    ok: bool
    operation: MutationOperation
    path: str
    bytes_written: int
    sha256_before: str | None
    sha256_after: str

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "operation": self.operation,
            "path": self.path,
            "bytes_written": self.bytes_written,
            "sha256_before": self.sha256_before,
            "sha256_after": self.sha256_after,
        }


def inspect_file_revision(
    permissions: PermissionManager,
    path: str,
) -> FileRevision:
    """
    Inspect the current revision of a writable target.

    The function does not expose file content. It returns stable metadata
    plus SHA-256 so callers can implement optimistic concurrency control.
    """

    target = permissions.require_write(path)

    if not target.exists():
        return FileRevision(
            path=str(target),
            exists=False,
            size=None,
            mtime_ns=None,
            sha256=None,
        )

    if not target.is_file():
        raise UnsafeMutationError(
            f"Mutation target is not a regular file: {target}"
        )

    first = target.stat()
    digest = _sha256_file(target)
    second = target.stat()

    first_identity = (
        first.st_size,
        first.st_mtime_ns,
        getattr(first, "st_ino", None),
    )
    second_identity = (
        second.st_size,
        second.st_mtime_ns,
        getattr(second, "st_ino", None),
    )

    if first_identity != second_identity:
        raise WriteConflictError(
            "File changed while its revision was being inspected."
        )

    return FileRevision(
        path=str(target),
        exists=True,
        size=second.st_size,
        mtime_ns=second.st_mtime_ns,
        sha256=digest,
    )


def create_text_file(
    permissions: PermissionManager,
    path: str,
    content: str,
    *,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
) -> MutationResult:
    """
    Create a new text file without overwriting an existing path.

    The payload is first flushed to a temporary file in the destination
    directory. The final target is created with an atomic hard-link step,
    so an existing file is never silently overwritten.
    """

    data = _encode_text(
        content,
        encoding=encoding,
        max_bytes=max_bytes,
    )

    original_path = path
    target = permissions.require_write(original_path)
    _require_existing_parent(
        permissions,
        original_path,
        target,
    )

    if target.exists():
        raise WriteConflictError(
            f"Target already exists: {target}"
        )

    temp_path = _write_temp_file(
        target=target,
        data=data,
    )

    try:
        _require_same_resolved_target(
            permissions,
            original_path,
            target,
        )

        if target.exists():
            raise WriteConflictError(
                f"Target appeared during creation: {target}"
            )

        try:
            os.link(
                temp_path,
                target,
            )
        except FileExistsError as exc:
            raise WriteConflictError(
                f"Target appeared during creation: {target}"
            ) from exc
        except OSError as exc:
            raise MutationError(
                "Atomic create failed before the destination "
                f"was committed: {exc}"
            ) from exc

        temp_path.unlink()

        return MutationResult(
            ok=True,
            operation="create",
            path=str(target),
            bytes_written=len(data),
            sha256_before=None,
            sha256_after=_sha256_bytes(data),
        )

    finally:
        _safe_unlink(temp_path)


def replace_text_file(
    permissions: PermissionManager,
    path: str,
    content: str,
    *,
    expected_sha256: str,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
) -> MutationResult:
    """
    Atomically replace an existing text file.

    expected_sha256 is mandatory. The file is checked before staging and
    again immediately before os.replace(). A mismatch aborts the write.
    """

    expected = _normalize_sha256(
        expected_sha256
    )

    data = _encode_text(
        content,
        encoding=encoding,
        max_bytes=max_bytes,
    )

    original_path = path
    target = permissions.require_write(original_path)
    _require_existing_parent(
        permissions,
        original_path,
        target,
    )

    before = inspect_file_revision(
        permissions,
        original_path,
    )

    if not before.exists:
        raise WriteConflictError(
            f"Target does not exist: {target}"
        )

    if before.sha256 != expected:
        raise WriteConflictError(
            "File changed since the expected revision was obtained."
        )

    temp_path = _write_temp_file(
        target=target,
        data=data,
    )

    try:
        _copy_existing_metadata(
            source=target,
            destination=temp_path,
        )

        _require_same_resolved_target(
            permissions,
            original_path,
            target,
        )

        current = inspect_file_revision(
            permissions,
            original_path,
        )

        if (
            not current.exists
            or current.sha256 != expected
        ):
            raise WriteConflictError(
                "File changed before the replacement could be committed."
            )

        try:
            os.replace(
                temp_path,
                target,
            )
        except OSError as exc:
            raise MutationError(
                "Atomic replacement failed; the original file "
                f"was not intentionally removed: {exc}"
            ) from exc

        return MutationResult(
            ok=True,
            operation="replace",
            path=str(target),
            bytes_written=len(data),
            sha256_before=expected,
            sha256_after=_sha256_bytes(data),
        )

    finally:
        _safe_unlink(temp_path)


def _encode_text(
    content: str,
    *,
    encoding: str,
    max_bytes: int,
) -> bytes:
    if not isinstance(content, str):
        raise TypeError(
            "content must be a string."
        )

    if not isinstance(encoding, str):
        raise TypeError(
            "encoding must be a string."
        )

    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool):
        raise TypeError(
            "max_bytes must be an integer."
        )

    if max_bytes <= 0:
        raise ValueError(
            "max_bytes must be positive."
        )

    try:
        data = content.encode(
            encoding
        )
    except LookupError as exc:
        raise ValueError(
            f"Unknown text encoding: {encoding}"
        ) from exc
    except UnicodeEncodeError as exc:
        raise ValueError(
            f"Content cannot be encoded as {encoding}: {exc}"
        ) from exc

    if len(data) > max_bytes:
        raise MutationTooLargeError(
            "Encoded content exceeds the configured mutation "
            f"limit of {max_bytes} bytes."
        )

    return data


def _require_existing_parent(
    permissions: PermissionManager,
    original_path: str,
    target: Path,
) -> None:
    parent = target.parent

    if not parent.exists():
        raise UnsafeMutationError(
            f"Parent directory does not exist: {parent}"
        )

    if not parent.is_dir():
        raise UnsafeMutationError(
            f"Parent path is not a directory: {parent}"
        )

    original_parent = str(
        Path(original_path)
        .expanduser()
        .absolute()
        .parent
    )

    permissions.require_write(
        original_parent
    )


def _require_same_resolved_target(
    permissions: PermissionManager,
    original_path: str,
    expected_target: Path,
) -> None:
    current_target = permissions.require_write(
        original_path
    )

    if _path_key(current_target) != _path_key(expected_target):
        raise UnsafeMutationError(
            "Path resolution changed during the mutation."
        )


def _write_temp_file(
    *,
    target: Path,
    data: bytes,
) -> Path:
    parent = target.parent
    prefix = f".{target.name}."

    fd, raw_temp_path = tempfile.mkstemp(
        prefix=prefix,
        suffix=".mcp-tmp",
        dir=parent,
    )

    temp_path = Path(
        raw_temp_path
    )

    try:
        with os.fdopen(
            fd,
            "wb",
        ) as stream:
            stream.write(
                data
            )
            stream.flush()
            os.fsync(
                stream.fileno()
            )

    except BaseException:
        _safe_unlink(
            temp_path
        )
        raise

    return temp_path


def _copy_existing_metadata(
    *,
    source: Path,
    destination: Path,
) -> None:
    try:
        shutil.copystat(
            source,
            destination,
            follow_symlinks=False,
        )
    except OSError:
        # Metadata preservation is best-effort. Failure must not weaken
        # permission checks or concurrency checks.
        pass


def _sha256_file(
    path: Path,
) -> str:
    digest = hashlib.sha256()

    with path.open(
        "rb"
    ) as stream:
        while True:
            chunk = stream.read(
                HASH_CHUNK_SIZE
            )

            if not chunk:
                break

            digest.update(
                chunk
            )

    return digest.hexdigest()


def _sha256_bytes(
    data: bytes,
) -> str:
    return hashlib.sha256(
        data
    ).hexdigest()


def _normalize_sha256(
    value: str,
) -> str:
    if not isinstance(value, str):
        raise TypeError(
            "expected_sha256 must be a string."
        )

    normalized = value.strip().lower()

    if len(normalized) != 64:
        raise ValueError(
            "expected_sha256 must contain exactly 64 hexadecimal characters."
        )

    if any(
        character not in "0123456789abcdef"
        for character in normalized
    ):
        raise ValueError(
            "expected_sha256 must contain only hexadecimal characters."
        )

    return normalized


def _path_key(
    path: Path,
) -> str:
    return os.path.normcase(
        os.path.normpath(
            str(path)
        )
    )


def _safe_unlink(
    path: Path,
) -> None:
    try:
        path.unlink(
            missing_ok=True
        )
    except OSError:
        pass
