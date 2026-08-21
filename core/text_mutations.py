from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path

from .file_mutations import (
    DEFAULT_MAX_MUTATION_BYTES,
    MutationError,
    MutationTooLargeError,
    UnsafeMutationError,
    WriteConflictError,
)
from .permissions import PermissionManager


DEFAULT_EXPECTED_REPLACEMENTS = 1
MAX_TEXT_REPLACEMENTS = 100
DEFAULT_PREVIEW_CONTEXT_CHARS = 120
DEFAULT_MAX_PREVIEW_MATCHES = 3
DEFAULT_MAX_PREVIEW_CHARS = 1000


class TextMutationError(MutationError):
    """Base class for exact text-replacement failures."""


class TextMatchCountError(TextMutationError):
    """The exact old_text match count was not what the caller expected."""

    def __init__(
        self,
        *,
        expected_count: int,
        actual_count: int,
    ) -> None:
        super().__init__(
            "Exact text match count mismatch: "
            f"expected {expected_count}, found {actual_count}."
        )
        self.expected_count = expected_count
        self.actual_count = actual_count


class TextEncodingError(TextMutationError):
    """The target cannot be decoded or replacement cannot be encoded."""


class TextNoChangeError(TextMutationError):
    """The requested text replacement would not change the file."""


@dataclass(frozen=True, slots=True)
class TextReplacementSnippet:
    match_index: int
    start_char: int
    before: str
    after: str

    def to_dict(self) -> dict[str, object]:
        return {
            "match_index": self.match_index,
            "start_char": self.start_char,
            "before": self.before,
            "after": self.after,
        }


@dataclass(frozen=True, slots=True)
class TextReplacePlan:
    path: str
    encoding: str
    expected_count: int
    match_count: int
    bytes_before: int
    bytes_after: int
    sha256_before: str
    sha256_after: str
    previews: tuple[TextReplacementSnippet, ...]
    preview_truncated: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "path": self.path,
            "encoding": self.encoding,
            "expected_count": self.expected_count,
            "match_count": self.match_count,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "sha256_before": self.sha256_before,
            "sha256_after": self.sha256_after,
            "previews": [
                item.to_dict()
                for item in self.previews
            ],
            "preview_truncated": self.preview_truncated,
        }


@dataclass(frozen=True, slots=True)
class PreparedTextReplacement:
    """
    Internal prepared replacement.

    replacement_text intentionally does not appear in repr() or to_dict().
    Future MCP tools should expose only TextReplacePlan / TextReplaceResult.
    """

    plan: TextReplacePlan
    replacement_text: str = field(
        repr=False,
        compare=False,
    )


@dataclass(frozen=True, slots=True)
class TextReplaceResult:
    ok: bool
    operation: str
    path: str
    dry_run: bool
    committed: bool
    match_count: int
    bytes_before: int
    bytes_after: int
    bytes_written: int
    sha256_before: str
    sha256_after: str
    previews: tuple[TextReplacementSnippet, ...]
    preview_truncated: bool

    def to_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "operation": self.operation,
            "path": self.path,
            "dry_run": self.dry_run,
            "committed": self.committed,
            "match_count": self.match_count,
            "bytes_before": self.bytes_before,
            "bytes_after": self.bytes_after,
            "bytes_written": self.bytes_written,
            "sha256_before": self.sha256_before,
            "sha256_after": self.sha256_after,
            "previews": [
                item.to_dict()
                for item in self.previews
            ],
            "preview_truncated": self.preview_truncated,
        }

    @classmethod
    def from_plan(
        cls,
        plan: TextReplacePlan,
        *,
        dry_run: bool,
        committed: bool,
    ) -> TextReplaceResult:
        return cls(
            ok=True,
            operation="replace_text",
            path=plan.path,
            dry_run=dry_run,
            committed=committed,
            match_count=plan.match_count,
            bytes_before=plan.bytes_before,
            bytes_after=plan.bytes_after,
            bytes_written=(
                0
                if dry_run
                else plan.bytes_after
            ),
            sha256_before=plan.sha256_before,
            sha256_after=plan.sha256_after,
            previews=plan.previews,
            preview_truncated=plan.preview_truncated,
        )


def preview_text_replacement(
    permissions: PermissionManager,
    path: str,
    old_text: str,
    new_text: str,
    *,
    expected_sha256: str,
    expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
    max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
    max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
) -> TextReplacePlan:
    """
    Build a validated replacement plan without modifying the file.
    """

    return prepare_text_replacement(
        permissions,
        path,
        old_text,
        new_text,
        expected_sha256=expected_sha256,
        expected_count=expected_count,
        encoding=encoding,
        max_bytes=max_bytes,
        preview_context_chars=preview_context_chars,
        max_preview_matches=max_preview_matches,
        max_preview_chars=max_preview_chars,
    ).plan


def prepare_text_replacement(
    permissions: PermissionManager,
    path: str,
    old_text: str,
    new_text: str,
    *,
    expected_sha256: str,
    expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
    max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
    max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
) -> PreparedTextReplacement:
    """
    Validate and prepare an exact text replacement.

    Both read and write permission are required because this operation
    reads file content before constructing a replacement.
    """

    _validate_text_arguments(
        old_text=old_text,
        new_text=new_text,
        expected_count=expected_count,
        encoding=encoding,
        max_bytes=max_bytes,
        preview_context_chars=preview_context_chars,
        max_preview_matches=max_preview_matches,
        max_preview_chars=max_preview_chars,
    )

    expected = _normalize_sha256(
        expected_sha256
    )

    read_target = permissions.require_read(
        path
    )

    write_target = permissions.require_write(
        path
    )

    if _path_key(read_target) != _path_key(write_target):
        raise UnsafeMutationError(
            "Read and write permission resolved to different targets."
        )

    target = write_target

    if not target.exists():
        raise WriteConflictError(
            f"Target does not exist: {target}"
        )

    if not target.is_file():
        raise UnsafeMutationError(
            f"Mutation target is not a regular file: {target}"
        )

    data = _read_stable_bytes(
        target,
        max_bytes=max_bytes,
    )

    actual_sha256 = _sha256_bytes(
        data
    )

    if actual_sha256 != expected:
        raise WriteConflictError(
            "File changed since the expected revision was obtained."
        )

    try:
        text = data.decode(
            encoding
        )
    except LookupError as exc:
        raise TextEncodingError(
            f"Unknown text encoding: {encoding}"
        ) from exc
    except UnicodeDecodeError as exc:
        raise TextEncodingError(
            f"File cannot be decoded as {encoding}: {exc}"
        ) from exc

    match_positions = _find_non_overlapping_matches(
        text,
        old_text,
    )

    match_count = len(
        match_positions
    )

    if match_count != expected_count:
        raise TextMatchCountError(
            expected_count=expected_count,
            actual_count=match_count,
        )

    replacement_text = text.replace(
        old_text,
        new_text,
    )

    if replacement_text == text:
        raise TextNoChangeError(
            "Requested replacement would not change the file."
        )

    try:
        replacement_bytes = replacement_text.encode(
            encoding
        )
    except LookupError as exc:
        raise TextEncodingError(
            f"Unknown text encoding: {encoding}"
        ) from exc
    except UnicodeEncodeError as exc:
        raise TextEncodingError(
            f"Replacement cannot be encoded as {encoding}: {exc}"
        ) from exc

    if len(replacement_bytes) > max_bytes:
        raise MutationTooLargeError(
            "Replacement result exceeds the configured mutation "
            f"limit of {max_bytes} bytes."
        )

    previews, preview_truncated = _build_previews(
        text=text,
        old_text=old_text,
        new_text=new_text,
        match_positions=match_positions,
        context_chars=preview_context_chars,
        max_preview_matches=max_preview_matches,
        max_preview_chars=max_preview_chars,
    )

    plan = TextReplacePlan(
        path=str(target),
        encoding=encoding,
        expected_count=expected_count,
        match_count=match_count,
        bytes_before=len(data),
        bytes_after=len(replacement_bytes),
        sha256_before=actual_sha256,
        sha256_after=_sha256_bytes(
            replacement_bytes
        ),
        previews=previews,
        preview_truncated=preview_truncated,
    )

    return PreparedTextReplacement(
        plan=plan,
        replacement_text=replacement_text,
    )


def _validate_text_arguments(
    *,
    old_text: str,
    new_text: str,
    expected_count: int,
    encoding: str,
    max_bytes: int,
    preview_context_chars: int,
    max_preview_matches: int,
    max_preview_chars: int,
) -> None:
    if not isinstance(old_text, str):
        raise TypeError(
            "old_text must be a string."
        )

    if not old_text:
        raise ValueError(
            "old_text cannot be empty."
        )

    if not isinstance(new_text, str):
        raise TypeError(
            "new_text must be a string."
        )

    if (
        not isinstance(expected_count, int)
        or isinstance(expected_count, bool)
    ):
        raise TypeError(
            "expected_count must be an integer."
        )

    if (
        expected_count < 1
        or expected_count > MAX_TEXT_REPLACEMENTS
    ):
        raise ValueError(
            "expected_count must be between 1 and "
            f"{MAX_TEXT_REPLACEMENTS}."
        )

    if not isinstance(encoding, str):
        raise TypeError(
            "encoding must be a string."
        )

    if not encoding.strip():
        raise ValueError(
            "encoding cannot be empty."
        )

    _require_positive_integer(
        max_bytes,
        "max_bytes",
    )

    _require_non_negative_integer(
        preview_context_chars,
        "preview_context_chars",
    )

    _require_positive_integer(
        max_preview_matches,
        "max_preview_matches",
    )

    _require_positive_integer(
        max_preview_chars,
        "max_preview_chars",
    )


def _read_stable_bytes(
    path: Path,
    *,
    max_bytes: int,
) -> bytes:
    try:
        with path.open(
            "rb"
        ) as stream:
            before = os.fstat(
                stream.fileno()
            )

            if before.st_size > max_bytes:
                raise MutationTooLargeError(
                    "Existing file exceeds the configured mutation "
                    f"limit of {max_bytes} bytes."
                )

            data = stream.read(
                max_bytes + 1
            )

            after = os.fstat(
                stream.fileno()
            )

    except MutationTooLargeError:
        raise
    except OSError as exc:
        raise MutationError(
            f"Unable to read mutation target: {exc}"
        ) from exc

    if len(data) > max_bytes:
        raise MutationTooLargeError(
            "Existing file exceeds the configured mutation "
            f"limit of {max_bytes} bytes."
        )

    before_identity = (
        before.st_size,
        before.st_mtime_ns,
        getattr(before, "st_ino", None),
    )

    after_identity = (
        after.st_size,
        after.st_mtime_ns,
        getattr(after, "st_ino", None),
    )

    if before_identity != after_identity:
        raise WriteConflictError(
            "File changed while text replacement was being prepared."
        )

    return data


def _find_non_overlapping_matches(
    text: str,
    old_text: str,
) -> tuple[int, ...]:
    positions: list[int] = []
    start = 0

    while True:
        index = text.find(
            old_text,
            start,
        )

        if index < 0:
            break

        positions.append(
            index
        )

        start = (
            index
            + len(old_text)
        )

    return tuple(
        positions
    )


def _build_previews(
    *,
    text: str,
    old_text: str,
    new_text: str,
    match_positions: tuple[int, ...],
    context_chars: int,
    max_preview_matches: int,
    max_preview_chars: int,
) -> tuple[
    tuple[TextReplacementSnippet, ...],
    bool,
]:
    snippets: list[TextReplacementSnippet] = []
    clipped = False

    for match_index, start in enumerate(
        match_positions[:max_preview_matches],
        start=1,
    ):
        end = start + len(
            old_text
        )

        left = max(
            0,
            start - context_chars,
        )

        right = min(
            len(text),
            end + context_chars,
        )

        before = text[
            left:right
        ]

        after = (
            text[left:start]
            + new_text
            + text[end:right]
        )

        before, before_clipped = _clip_preview(
            before,
            max_preview_chars,
        )

        after, after_clipped = _clip_preview(
            after,
            max_preview_chars,
        )

        if before_clipped or after_clipped:
            clipped = True

        snippets.append(
            TextReplacementSnippet(
                match_index=match_index,
                start_char=start,
                before=before,
                after=after,
            )
        )

    truncated = (
        clipped
        or len(match_positions) > max_preview_matches
    )

    return (
        tuple(snippets),
        truncated,
    )


def _clip_preview(
    value: str,
    limit: int,
) -> tuple[str, bool]:
    if len(value) <= limit:
        return (
            value,
            False,
        )

    if limit <= 20:
        return (
            value[:limit],
            True,
        )

    marker = "...[truncated]..."
    remaining = (
        limit
        - len(marker)
    )

    left = remaining // 2
    right = remaining - left

    return (
        value[:left]
        + marker
        + value[-right:],
        True,
    )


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
            "expected_sha256 must contain exactly "
            "64 hexadecimal characters."
        )

    if any(
        character not in "0123456789abcdef"
        for character in normalized
    ):
        raise ValueError(
            "expected_sha256 must contain only "
            "hexadecimal characters."
        )

    return normalized


def _sha256_bytes(
    data: bytes,
) -> str:
    return hashlib.sha256(
        data
    ).hexdigest()


def _path_key(
    path: Path,
) -> str:
    return os.path.normcase(
        os.path.normpath(
            str(path)
        )
    )


def _require_positive_integer(
    value: int,
    field_name: str,
) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
    ):
        raise TypeError(
            f"{field_name} must be an integer."
        )

    if value <= 0:
        raise ValueError(
            f"{field_name} must be positive."
        )


def _require_non_negative_integer(
    value: int,
    field_name: str,
) -> None:
    if (
        not isinstance(value, int)
        or isinstance(value, bool)
    ):
        raise TypeError(
            f"{field_name} must be an integer."
        )

    if value < 0:
        raise ValueError(
            f"{field_name} cannot be negative."
        )
