from __future__ import annotations

from dataclasses import dataclass

from .audit import (
    AuditError,
    MutationAuditLogger,
)
from .file_mutations import (
    DEFAULT_MAX_MUTATION_BYTES,
    MutationResult,
    create_text_file as atomic_create_text_file,
    replace_text_file as atomic_replace_text_file,
)
from .permissions import PermissionManager
from .text_mutations import (
    DEFAULT_EXPECTED_REPLACEMENTS,
    DEFAULT_MAX_PREVIEW_CHARS,
    DEFAULT_MAX_PREVIEW_MATCHES,
    DEFAULT_PREVIEW_CONTEXT_CHARS,
    TextReplaceResult,
    prepare_text_replacement,
)


class MutationAuditCompletionError(RuntimeError):
    """
    The file mutation committed, but its final success audit
    record could not be written.

    The committed result is retained so callers can report the
    real filesystem state instead of retrying blindly.
    """

    def __init__(
        self,
        message: str,
        *,
        result: MutationResult | TextReplaceResult,
    ) -> None:
        super().__init__(
            message
        )
        self.result = result
        self.mutation_committed = True


@dataclass(frozen=True, slots=True)
class MutationService:
    """
    Audited application-layer mutation service.

    Future MCP write tools should call this service rather than
    calling core.file_mutations directly.
    """

    permissions: PermissionManager
    audit: MutationAuditLogger

    def create_text_file(
        self,
        path: str,
        content: str,
        *,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    ) -> MutationResult:
        event_id = self.audit.new_event_id()

        self.audit.record_attempt(
            event_id=event_id,
            operation="create",
            path=path,
            sha256_before=None,
        )

        try:
            result = atomic_create_text_file(
                self.permissions,
                path,
                content,
                encoding=encoding,
                max_bytes=max_bytes,
            )
        except BaseException as exc:
            self._record_failure_or_raise(
                event_id=event_id,
                operation="create",
                path=path,
                error=exc,
                sha256_before=None,
            )
            raise

        self._record_success_or_raise(
            event_id=event_id,
            result=result,
        )

        return result

    def replace_text_file(
        self,
        path: str,
        content: str,
        *,
        expected_sha256: str,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
    ) -> MutationResult:
        event_id = self.audit.new_event_id()

        self.audit.record_attempt(
            event_id=event_id,
            operation="replace",
            path=path,
            sha256_before=expected_sha256,
        )

        try:
            result = atomic_replace_text_file(
                self.permissions,
                path,
                content,
                expected_sha256=expected_sha256,
                encoding=encoding,
                max_bytes=max_bytes,
            )
        except BaseException as exc:
            self._record_failure_or_raise(
                event_id=event_id,
                operation="replace",
                path=path,
                error=exc,
                sha256_before=expected_sha256,
            )
            raise

        self._record_success_or_raise(
            event_id=event_id,
            result=result,
        )

        return result

    def replace_text(
        self,
        path: str,
        old_text: str,
        new_text: str,
        *,
        expected_sha256: str,
        expected_count: int = DEFAULT_EXPECTED_REPLACEMENTS,
        dry_run: bool = False,
        encoding: str = "utf-8",
        max_bytes: int = DEFAULT_MAX_MUTATION_BYTES,
        preview_context_chars: int = DEFAULT_PREVIEW_CONTEXT_CHARS,
        max_preview_matches: int = DEFAULT_MAX_PREVIEW_MATCHES,
        max_preview_chars: int = DEFAULT_MAX_PREVIEW_CHARS,
    ) -> TextReplaceResult:
        """
        Replace exact text occurrences with optimistic concurrency control.

        dry_run=True performs full validation and returns previews without
        writing the target or mutation audit.
        """

        if not isinstance(
            dry_run,
            bool,
        ):
            raise TypeError(
                "dry_run must be a boolean."
            )

        if dry_run:
            prepared = prepare_text_replacement(
                self.permissions,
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
            )

            return TextReplaceResult.from_plan(
                prepared.plan,
                dry_run=True,
                committed=False,
            )

        event_id = self.audit.new_event_id()

        self.audit.record_attempt(
            event_id=event_id,
            operation="replace_text",
            path=path,
            sha256_before=expected_sha256,
        )

        try:
            prepared = prepare_text_replacement(
                self.permissions,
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
            )

            atomic_result = atomic_replace_text_file(
                self.permissions,
                path,
                prepared.replacement_text,
                expected_sha256=(
                    prepared.plan.sha256_before
                ),
                encoding=encoding,
                max_bytes=max_bytes,
            )

        except BaseException as exc:
            self._record_failure_or_raise(
                event_id=event_id,
                operation="replace_text",
                path=path,
                error=exc,
                sha256_before=expected_sha256,
            )
            raise

        result = TextReplaceResult(
            ok=True,
            operation="replace_text",
            path=atomic_result.path,
            dry_run=False,
            committed=True,
            match_count=prepared.plan.match_count,
            bytes_before=prepared.plan.bytes_before,
            bytes_after=atomic_result.bytes_written,
            bytes_written=atomic_result.bytes_written,
            sha256_before=atomic_result.sha256_before,
            sha256_after=atomic_result.sha256_after,
            previews=prepared.plan.previews,
            preview_truncated=prepared.plan.preview_truncated,
        )

        self._record_text_success_or_raise(
            event_id=event_id,
            result=result,
        )

        return result

    def _record_success_or_raise(
        self,
        *,
        event_id: str,
        result: MutationResult,
    ) -> None:
        try:
            self.audit.record_success(
                event_id=event_id,
                operation=result.operation,
                path=result.path,
                bytes_written=result.bytes_written,
                sha256_before=result.sha256_before,
                sha256_after=result.sha256_after,
            )
        except AuditError as exc:
            raise MutationAuditCompletionError(
                "Mutation committed, but the final success "
                "audit record could not be written.",
                result=result,
            ) from exc

    def _record_text_success_or_raise(
        self,
        *,
        event_id: str,
        result: TextReplaceResult,
    ) -> None:
        try:
            self.audit.record_success(
                event_id=event_id,
                operation="replace_text",
                path=result.path,
                bytes_written=result.bytes_written,
                sha256_before=result.sha256_before,
                sha256_after=result.sha256_after,
            )
        except AuditError as exc:
            raise MutationAuditCompletionError(
                "Mutation committed, but the final success "
                "audit record could not be written.",
                result=result,
            ) from exc

    def _record_failure_or_raise(
        self,
        *,
        event_id: str,
        operation: str,
        path: str,
        error: BaseException,
        sha256_before: str | None,
    ) -> None:
        try:
            self.audit.record_failure(
                event_id=event_id,
                operation=operation,
                path=path,
                error=error,
                sha256_before=sha256_before,
            )
        except AuditError as audit_exc:
            raise AuditError(
                "Mutation failed and its failure audit "
                "record could not be written."
            ) from audit_exc
