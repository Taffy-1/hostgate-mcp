from __future__ import annotations

from typing import Any

from core.annotations import (
    CREATE_LOCAL_FILE,
    MODIFY_LOCAL_FILE,
    READ_ONLY,
)
from core.audit import (
    AuditError,
    AuditRecordTooLargeError,
    MutationAuditLogger,
    create_default_mutation_audit_logger,
)
from core.file_mutations import (
    DEFAULT_MAX_MUTATION_BYTES,
    MutationError,
    MutationResult,
    MutationTooLargeError,
    UnsafeMutationError,
    WriteConflictError,
    inspect_file_revision as inspect_revision_core,
)
from core.mutation_service import (
    MutationAuditCompletionError,
    MutationService,
)
from core.permissions import (
    PermissionDecision,
    PermissionManager,
)
from core.text_mutations import (
    DEFAULT_EXPECTED_REPLACEMENTS,
    DEFAULT_MAX_PREVIEW_CHARS,
    DEFAULT_MAX_PREVIEW_MATCHES,
    DEFAULT_PREVIEW_CONTEXT_CHARS,
    TextEncodingError,
    TextMatchCountError,
    TextNoChangeError,
    TextReplaceResult,
)


def inspect_file_revision(
    permissions: PermissionManager,
    path: str,
) -> dict[str, Any]:
    """
    Inspect a file revision for safe mutation.

    Both read and write permission are required. The result includes
    SHA-256, size and mtime, but never returns file content.
    """

    permission_error = _require_read_write_permissions(
        permissions,
        path,
    )

    if permission_error is not None:
        return permission_error

    try:
        revision = inspect_revision_core(
            permissions,
            path,
        )

        return {
            "ok": True,
            "path": revision.path,
            "exists": revision.exists,
            "size": revision.size,
            "mtime_ns": revision.mtime_ns,
            "sha256": revision.sha256,
        }

    except Exception as exc:
        return mutation_error_response(
            exc
        )


def preview_replace_text(
    service: MutationService,
    path: str,
    old_text: str,
    new_text: str,
    expected_sha256: str,
    expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
    max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
    max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
) -> dict[str, Any]:
    """
    Validate an exact text replacement without modifying the file.

    Supply the SHA-256 returned by inspect_file_revision. The operation
    fails if the file changed, the exact match count differs, or the
    path is outside the configured read/write roots.
    """

    permission_error = _require_read_write_permissions(
        service.permissions,
        path,
    )

    if permission_error is not None:
        return permission_error

    try:
        result = service.replace_text(
            path,
            old_text,
            new_text,
            expected_sha256=expected_sha256,
            expected_count=expected_count,
            dry_run=True,
            encoding=encoding,
            max_bytes=max_bytes,
            preview_context_chars=preview_context_chars,
            max_preview_matches=max_preview_matches,
            max_preview_chars=max_preview_chars,
        )

        return result.to_dict()

    except Exception as exc:
        return mutation_error_response(
            exc
        )


def replace_text(
    service: MutationService,
    path: str,
    old_text: str,
    new_text: str,
    expected_sha256: str,
    expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
    max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
    max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
) -> dict[str, Any]:
    """
    Atomically replace exact text in an existing file.

    Both read and write permission are required. Supply the SHA-256 from
    inspect_file_revision and normally call preview_replace_text first.
    The default expected_count is 1 to prevent accidental broad edits.
    """

    permission_error = _require_read_write_permissions(
        service.permissions,
        path,
    )

    if permission_error is not None:
        return permission_error

    try:
        result = service.replace_text(
            path,
            old_text,
            new_text,
            expected_sha256=expected_sha256,
            expected_count=expected_count,
            dry_run=False,
            encoding=encoding,
            max_bytes=max_bytes,
            preview_context_chars=preview_context_chars,
            max_preview_matches=max_preview_matches,
            max_preview_chars=max_preview_chars,
        )

        return result.to_dict()

    except Exception as exc:
        return mutation_error_response(
            exc
        )


def create_text_file(
    service: MutationService,
    path: str,
    content: str,
    encoding: str = "utf-8",
    max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
) -> dict[str, Any]:
    """
    Create a new text file inside an allowed write root.

    Existing targets are never overwritten. Parent directories must
    already exist. The write is audited and committed atomically.
    """

    permission_error = _require_write_permission(
        service.permissions,
        path,
    )

    if permission_error is not None:
        return permission_error

    try:
        result = service.create_text_file(
            path,
            content,
            encoding=encoding,
            max_bytes=max_bytes,
        )

        return result.to_dict()

    except Exception as exc:
        return mutation_error_response(
            exc
        )


def mutation_error_response(
    exc: Exception,
) -> dict[str, Any]:
    if isinstance(
        exc,
        MutationAuditCompletionError,
    ):
        result = exc.result

        return {
            "ok": False,
            "error_code": "AUDIT_COMPLETION_FAILURE",
            "error": (
                "The file mutation committed, but the final "
                "success audit record could not be written. "
                "Do not retry blindly."
            ),
            "mutation_committed": True,
            "result": result.to_dict(),
        }

    if isinstance(
        exc,
        TextMatchCountError,
    ):
        return {
            "ok": False,
            "error_code": "MATCH_COUNT_MISMATCH",
            "error": str(exc),
            "expected_count": exc.expected_count,
            "actual_count": exc.actual_count,
        }

    if isinstance(
        exc,
        WriteConflictError,
    ):
        return _error(
            "WRITE_CONFLICT",
            str(exc),
        )

    if isinstance(
        exc,
        MutationTooLargeError,
    ):
        return _error(
            "MUTATION_TOO_LARGE",
            str(exc),
        )

    if isinstance(
        exc,
        UnsafeMutationError,
    ):
        return _error(
            "UNSAFE_PATH",
            str(exc),
        )

    if isinstance(
        exc,
        TextEncodingError,
    ):
        return _error(
            "TEXT_ENCODING_ERROR",
            str(exc),
        )

    if isinstance(
        exc,
        TextNoChangeError,
    ):
        return _error(
            "NO_CHANGE",
            str(exc),
        )

    if isinstance(
        exc,
        (
            AuditRecordTooLargeError,
            AuditError,
        ),
    ):
        return _error(
            "AUDIT_FAILURE",
            str(exc),
        )

    if isinstance(
        exc,
        PermissionError,
    ):
        return _error(
            "PERMISSION_DENIED",
            "Filesystem permission denied.",
        )

    if isinstance(
        exc,
        (
            TypeError,
            ValueError,
        ),
    ):
        return _error(
            "INVALID_ARGUMENT",
            str(exc),
        )

    if isinstance(
        exc,
        MutationError,
    ):
        return _error(
            "MUTATION_FAILED",
            str(exc),
        )

    if isinstance(
        exc,
        OSError,
    ):
        return _error(
            "IO_ERROR",
            str(exc),
        )

    return _error(
        "INTERNAL_ERROR",
        "Internal mutation error.",
    )


def register_write_tools(
    mcp,
    permissions: PermissionManager,
    *,
    audit: MutationAuditLogger | None = None,
) -> None:
    """
    Register the first controlled write-tool surface.

    The default audit log lives under the protected OAuth data area.
    Tests may inject a temporary MutationAuditLogger.
    """

    if audit is None:
        audit = create_default_mutation_audit_logger()

    service = MutationService(
        permissions=permissions,
        audit=audit,
    )

    def _inspect_file_revision(
        path: str,
    ) -> dict[str, Any]:
        return inspect_file_revision(
            permissions,
            path,
        )

    def _preview_replace_text(
        path: str,
        old_text: str,
        new_text: str,
        expected_sha256: str,
        expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
        preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
        max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
        max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
    ) -> dict[str, Any]:
        return preview_replace_text(
            service,
            path,
            old_text,
            new_text,
            expected_sha256,
            expected_count,
            encoding,
            max_bytes,
            preview_context_chars,
            max_preview_matches,
            max_preview_chars,
        )

    def _replace_text(
        path: str,
        old_text: str,
        new_text: str,
        expected_sha256: str,
        expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
        preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
        max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
        max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
    ) -> dict[str, Any]:
        return replace_text(
            service,
            path,
            old_text,
            new_text,
            expected_sha256,
            expected_count,
            encoding,
            max_bytes,
            preview_context_chars,
            max_preview_matches,
            max_preview_chars,
        )

    def _create_text_file(
        path: str,
        content: str,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    ) -> dict[str, Any]:
        return create_text_file(
            service,
            path,
            content,
            encoding,
            max_bytes,
        )

    _inspect_file_revision.__name__ = "inspect_file_revision"
    _inspect_file_revision.__doc__ = inspect_file_revision.__doc__

    _preview_replace_text.__name__ = "preview_replace_text"
    _preview_replace_text.__doc__ = preview_replace_text.__doc__

    _replace_text.__name__ = "replace_text"
    _replace_text.__doc__ = replace_text.__doc__

    _create_text_file.__name__ = "create_text_file"
    _create_text_file.__doc__ = create_text_file.__doc__

    mcp.tool(
        annotations=READ_ONLY
    )(_inspect_file_revision)

    mcp.tool(
        annotations=READ_ONLY
    )(_preview_replace_text)

    mcp.tool(
        annotations=MODIFY_LOCAL_FILE
    )(_replace_text)

    mcp.tool(
        annotations=CREATE_LOCAL_FILE
    )(_create_text_file)


def _require_read_write_permissions(
    permissions: PermissionManager,
    path: str,
) -> dict[str, Any] | None:
    read_decision = permissions.check_read(
        path
    )

    if not read_decision.allowed:
        return _permission_error(
            "READ_DENIED",
            read_decision,
        )

    write_decision = permissions.check_write(
        path
    )

    if not write_decision.allowed:
        return _permission_error(
            "WRITE_DENIED",
            write_decision,
        )

    return None


def _require_write_permission(
    permissions: PermissionManager,
    path: str,
) -> dict[str, Any] | None:
    decision = permissions.check_write(
        path
    )

    if not decision.allowed:
        return _permission_error(
            "WRITE_DENIED",
            decision,
        )

    return None


def _permission_error(
    error_code: str,
    decision: PermissionDecision,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": error_code,
        "error": decision.reason,
        "path": decision.resolved_path,
        "blocked_by": decision.blocked_by,
    }


def _error(
    error_code: str,
    message: str,
) -> dict[str, Any]:
    return {
        "ok": False,
        "error_code": error_code,
        "error": message,
    }
