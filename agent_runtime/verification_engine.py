from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any, Mapping
from uuid import uuid4

from core.audit import MutationAuditLogger, create_default_mutation_audit_logger
from core.execution_config import ExecutionConfig
from core.executor import ExecConfigurationError, resolve_trusted_executable
from core.process_runner import ProcessTimeoutError, run_bounded_process

from .engine import AgentRuntimeEngine
from .enums import EvidenceType, EventType, OperationStatus, StepStatus, TaskStatus
from .errors import (
    AgentRuntimeDatabaseError,
    AgentRuntimeValidationError,
    IdempotencyConflictError,
    OperationInProgressError,
    OperationPreviouslyFailedError,
    StaleStateError,
)
from .models import EvidenceRecord
from .verification_config import (
    VerificationConfig,
    VerificationConfigError,
    VerificationProfile,
)
from .workspace_provider import GitWorktreeProvider


VERIFICATION_OPERATION = "verification_run"
_EVIDENCE_OUTPUT_LIMIT = 20_000


class VerificationEngineError(AgentRuntimeValidationError):
    """Verification request or lifecycle rule failed."""


class VerificationExecutionError(VerificationEngineError):
    """Trusted verification process could not be executed reliably."""


@dataclass(frozen=True, slots=True)
class VerificationRunResult:
    task_id: str
    step_id: str
    state_version: int
    profile: str
    passed: bool
    timed_out: bool
    return_code: int | None
    stdout: str
    stderr: str
    stdout_sha256: str
    stderr_sha256: str
    executable_path: str
    argv_digest: str
    cwd: str
    workspace_id: str
    duration_ms: int
    output_truncated: bool
    evidence_id: str
    operation_id: str
    replayed: bool


@dataclass(frozen=True, slots=True)
class VerificationRecoveryResult:
    operation_id: str
    task_id: str
    step_id: str | None
    action: str
    detail: str


@dataclass(slots=True)
class _LiveVerification:
    request_digest: str
    done: threading.Event
    error: BaseException | None = None


class VerificationEngine:
    """Run fixed, named verification profiles inside a managed workspace.

    The caller may select a configured profile name only. Executable identity,
    argv, cwd, timeout, output bounds and environment are server-controlled.
    This is trusted execution, not an OS sandbox: the verified program still
    runs with the HostGate service account's operating-system privileges.
    """

    def __init__(
        self,
        engine: AgentRuntimeEngine,
        provider: GitWorktreeProvider,
        verification_config: VerificationConfig,
        execution_config: ExecutionConfig,
        audit: MutationAuditLogger | None = None,
    ) -> None:
        if not isinstance(engine, AgentRuntimeEngine):
            raise TypeError("engine must be an AgentRuntimeEngine.")
        if not isinstance(provider, GitWorktreeProvider):
            raise TypeError("provider must be a GitWorktreeProvider.")
        if not isinstance(verification_config, VerificationConfig):
            raise TypeError("verification_config must be a VerificationConfig.")
        if not isinstance(execution_config, ExecutionConfig):
            raise TypeError("execution_config must be an ExecutionConfig.")

        self.engine = engine
        self.store = engine.store
        self.provider = provider
        self.config = verification_config
        self.execution_config = execution_config
        self.audit = audit or create_default_mutation_audit_logger()
        self._live_lock = threading.RLock()
        self._live_verifications: dict[str, _LiveVerification] = {}
        self._executables: dict[str, Path] = {}
        trusted_path_dirs: list[Path] = []
        seen_trusted_dirs: set[str] = set()
        for allowed in self.execution_config.allowed_executables:
            try:
                trusted = resolve_trusted_executable(
                    self.execution_config.allowed_executables,
                    Path(allowed).name,
                )
            except ExecConfigurationError as exc:
                raise VerificationConfigError(
                    "execution.toml contains an executable that cannot be "
                    f"resolved for verification: {allowed}"
                ) from exc
            parent = trusted.parent
            key = os.path.normcase(str(parent))
            if key not in seen_trusted_dirs:
                seen_trusted_dirs.add(key)
                trusted_path_dirs.append(parent)
        self._trusted_path_dirs = tuple(trusted_path_dirs)

        for profile in self.config.profiles:
            try:
                resolved = resolve_trusted_executable(
                    self.execution_config.allowed_executables,
                    profile.executable,
                )
            except ExecConfigurationError as exc:
                raise VerificationConfigError(
                    f"Verification profile {profile.name!r} executable is not "
                    f"trusted by execution.toml: {profile.executable}"
                ) from exc
            self._executables[profile.name] = resolved

    def run_profile(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        profile: str,
    ) -> VerificationRunResult:
        task_value = self.store._validate_task_id(task_id)
        expected = self.store._validate_state_version(expected_state_version)
        operation_value = self.store._validate_operation_id(operation_id)
        profile_value = self._profile(profile)
        executable = self._executables[profile_value.name]
        profile_fingerprint = self._profile_fingerprint(profile_value, executable)
        request_digest = self.store._request_digest(
            {
                "operation_type": VERIFICATION_OPERATION,
                "task_id": task_value,
                "expected_state_version": expected,
                "profile": profile_value.name,
                "profile_fingerprint": profile_fingerprint,
            }
        )

        live, owner = self._claim_live_verification(
            operation_id=operation_value,
            request_digest=request_digest,
        )
        if not owner:
            return self._join_live_verification(
                live=live,
                operation_id=operation_value,
                request_digest=request_digest,
            )

        try:
            return self._run_profile_owned(
                task_id=task_value,
                expected_state_version=expected,
                operation_id=operation_value,
                request_digest=request_digest,
                profile=profile_value,
                executable=executable,
            )
        except BaseException as exc:
            live.error = exc
            raise
        finally:
            self._release_live_verification(operation_value, live)

    def _run_profile_owned(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        request_digest: str,
        profile: VerificationProfile,
        executable: Path,
    ) -> VerificationRunResult:
        replay = self._lookup_replay(
            operation_id=operation_id,
            request_digest=request_digest,
        )
        if replay is not None:
            return self._result_from_payload(
                replay,
                operation_id=operation_id,
                replayed=True,
            )

        workspace = self.provider.validate_identity(task_id)
        capability = self.provider.capability(task_id)
        cwd = self.provider.security.require_exec_cwd(
            capability,
            workspace.workspace_path,
        )
        argv = [str(executable), *profile.args]
        argv_digest = self._argv_digest(argv)
        started_at = self._utc_now()

        execution_state_version, step_id = self._begin_verification_operation(
            task_id=task_id,
            expected_state_version=expected_state_version,
            operation_id=operation_id,
            request_digest=request_digest,
            profile=profile,
            executable=executable,
            argv_digest=argv_digest,
            cwd=cwd,
            workspace_id=workspace.workspace_id,
            started_at=started_at,
        )

        event_id = self.audit.new_event_id()
        audit_operation = f"agent_verify:{profile.name}"
        self.audit.record_attempt(
            event_id=event_id,
            operation=audit_operation,
            path=str(cwd),
            sha256_before=argv_digest,
        )

        timed_out = False
        process_error: Exception | None = None
        process_result = None
        monotonic_started = time.monotonic()
        try:
            process_result = run_bounded_process(
                argv,
                cwd=str(cwd),
                timeout=profile.timeout,
                max_output_chars=profile.max_output_chars,
                env=self._minimal_environment(executable),
            )
        except ProcessTimeoutError as exc:
            timed_out = True
            process_error = exc
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=audit_operation,
                    path=str(cwd),
                    error=exc,
                    sha256_before=argv_digest,
                )
            except Exception:
                pass
        except Exception as exc:
            process_error = exc
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=audit_operation,
                    path=str(cwd),
                    error=exc,
                    sha256_before=argv_digest,
                )
            except Exception:
                pass
        else:
            self.audit.record_success(
                event_id=event_id,
                operation=audit_operation,
                path=str(cwd),
                bytes_written=len(
                    (process_result.stdout + process_result.stderr).encode("utf-8")
                ),
                sha256_before=argv_digest,
                sha256_after=argv_digest,
            )

        duration_ms = int((time.monotonic() - monotonic_started) * 1000)
        if process_result is not None:
            return_code = process_result.return_code
            stdout = process_result.stdout
            stderr = process_result.stderr
            duration_ms = process_result.duration_ms
            output_truncated = process_result.output_truncated
        else:
            return_code = None
            stdout = ""
            stderr = str(process_error) if process_error is not None else ""
            output_truncated = False

        if process_error is not None and not timed_out:
            self._fail_execution_operation(
                task_id=task_id,
                operation_id=operation_id,
                execution_state_version=execution_state_version,
                step_id=step_id,
                error=process_error,
            )
            raise VerificationExecutionError(
                f"Verification process infrastructure failed: {process_error}"
            ) from process_error

        passed = not timed_out and return_code == 0
        return self._finalize_result(
            task_id=task_id,
            operation_id=operation_id,
            request_digest=request_digest,
            execution_state_version=execution_state_version,
            step_id=step_id,
            profile=profile,
            executable=executable,
            argv_digest=argv_digest,
            cwd=cwd,
            workspace_id=workspace.workspace_id,
            started_at=started_at,
            passed=passed,
            timed_out=timed_out,
            return_code=return_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=duration_ms,
            output_truncated=output_truncated,
        )

    def _claim_live_verification(
        self,
        *,
        operation_id: str,
        request_digest: str,
    ) -> tuple[_LiveVerification, bool]:
        with self._live_lock:
            existing = self._live_verifications.get(operation_id)
            if existing is not None:
                if existing.request_digest != request_digest:
                    raise IdempotencyConflictError(operation_id)
                return existing, False
            live = _LiveVerification(
                request_digest=request_digest,
                done=threading.Event(),
            )
            self._live_verifications[operation_id] = live
            return live, True

    def _join_live_verification(
        self,
        *,
        live: _LiveVerification,
        operation_id: str,
        request_digest: str,
    ) -> VerificationRunResult:
        live.done.wait()
        try:
            replay = self._lookup_replay(
                operation_id=operation_id,
                request_digest=request_digest,
            )
        except OperationInProgressError:
            if live.error is not None:
                raise live.error
            raise
        if replay is not None:
            return self._result_from_payload(
                replay,
                operation_id=operation_id,
                replayed=True,
            )
        if live.error is not None:
            raise live.error
        raise AgentRuntimeDatabaseError(
            "Joined verification completed without a persistent operation result."
        )

    def _release_live_verification(
        self,
        operation_id: str,
        live: _LiveVerification,
    ) -> None:
        live.done.set()
        with self._live_lock:
            current = self._live_verifications.get(operation_id)
            if current is live:
                del self._live_verifications[operation_id]

    def recover_interrupted_verifications(
        self,
    ) -> tuple[VerificationRecoveryResult, ...]:
        with self.store._connection() as db:
            rows = db.execute(
                """
                SELECT * FROM operations
                WHERE operation_type = ? AND status = ?
                ORDER BY created_at, operation_id
                """,
                (VERIFICATION_OPERATION, OperationStatus.IN_PROGRESS.value),
            ).fetchall()

        recovered: list[VerificationRecoveryResult] = []
        for row in rows:
            operation_id = str(row["operation_id"])
            task_id = str(row["task_id"])
            step_id = str(row["step_id"]) if row["step_id"] is not None else None
            with self.store._transaction() as db:
                current_row = db.execute(
                    "SELECT * FROM operations WHERE operation_id = ?",
                    (operation_id,),
                ).fetchone()
                if current_row is None:
                    continue
                if OperationStatus(str(current_row["status"])) is not OperationStatus.IN_PROGRESS:
                    continue
                db.execute(
                    """
                    UPDATE operations
                    SET status = ?, error_code = ?, completed_at = ?
                    WHERE operation_id = ?
                    """,
                    (
                        OperationStatus.FAILED.value,
                        "VerificationInterrupted",
                        self._utc_now().isoformat(),
                        operation_id,
                    ),
                )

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
                        status_reason_code="verification_interrupted",
                        status_summary=(
                            "Verification was interrupted; explicit retry or "
                            "reconciliation is required."
                        ),
                    )
                    self.store._insert_event(
                        db,
                        task_id=task_id,
                        step_id=step_id,
                        event_type=EventType.TASK_BLOCKED,
                        summary="Interrupted verification blocked the Task.",
                        reason_code="verification_interrupted",
                        metadata={
                            "operation_id": operation_id,
                            "state_version": updated.state_version,
                        },
                    )
                recovered.append(
                    VerificationRecoveryResult(
                        operation_id=operation_id,
                        task_id=task_id,
                        step_id=step_id,
                        action="blocked",
                        detail="Interrupted verification was not replayed.",
                    )
                )
        return tuple(recovered)

    def latest_profile_results(
        self,
        task_id: str,
        *,
        step_id: str | None = None,
    ) -> dict[str, bool]:
        evidence = self.engine.list_evidence(task_id, step_id=step_id)
        latest: dict[str, bool] = {}
        for item in evidence:
            if item.evidence_type is not EvidenceType.VERIFICATION_RESULT:
                continue
            payload = item.payload or {}
            profile = payload.get("profile")
            passed = payload.get("passed")
            if isinstance(profile, str) and isinstance(passed, bool):
                latest[profile] = passed
        return latest

    def _begin_verification_operation(
        self,
        *,
        task_id: str,
        expected_state_version: int,
        operation_id: str,
        request_digest: str,
        profile: VerificationProfile,
        executable: Path,
        argv_digest: str,
        cwd: Path,
        workspace_id: str,
        started_at: datetime,
    ) -> tuple[int, str]:
        with self.store._transaction() as db:
            replay = self._replay_locked(
                db,
                operation_id=operation_id,
                request_digest=request_digest,
            )
            if replay is not None:
                raise AgentRuntimeDatabaseError(
                    "Verification replay changed after preflight."
                )
            task = self.engine._task_locked(db, task_id)
            if task.state_version != expected_state_version:
                raise StaleStateError(
                    task_id=task_id,
                    expected_state_version=expected_state_version,
                    actual_state_version=task.state_version,
                )
            if task.status is not TaskStatus.RUNNING:
                raise VerificationEngineError(
                    f"Verification requires RUNNING Task, got {task.status.value}."
                )
            step = self.engine._current_step_locked(db, task)
            if step.status not in {StepStatus.EXECUTING, StepStatus.VERIFYING}:
                raise VerificationEngineError(
                    "Verification requires current Step EXECUTING or VERIFYING."
                )

            active = db.execute(
                """
                SELECT operation_id FROM operations
                WHERE task_id = ? AND operation_type = ? AND status = ?
                LIMIT 1
                """,
                (
                    task_id,
                    VERIFICATION_OPERATION,
                    OperationStatus.IN_PROGRESS.value,
                ),
            ).fetchone()
            if active is not None:
                raise OperationInProgressError(str(active["operation_id"]))

            if step.status is StepStatus.EXECUTING:
                now = self._utc_now()
                db.execute(
                    """
                    UPDATE steps
                    SET status = ?, updated_at = ?
                    WHERE task_id = ? AND plan_revision = ? AND step_id = ?
                    """,
                    (
                        StepStatus.VERIFYING.value,
                        now.isoformat(),
                        step.task_id,
                        step.plan_revision,
                        step.step_id,
                    ),
                )
                task = self.engine._bump_task_locked(
                    db,
                    task,
                    status_summary=f"Verification started: {profile.name}.",
                )

            manifest = {
                "task_id": task_id,
                "step_id": step.step_id,
                "profile": profile.name,
                "profile_fingerprint": self._profile_fingerprint(
                    profile,
                    executable,
                ),
                "executable_path": str(executable),
                "argv_digest": argv_digest,
                "cwd": str(cwd),
                "workspace_id": workspace_id,
                "execution_state_version": task.state_version,
                "started_at": started_at.isoformat(),
            }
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
                    task_id,
                    step.step_id,
                    VERIFICATION_OPERATION,
                    request_digest,
                    OperationStatus.IN_PROGRESS.value,
                    self.store._canonical_json(manifest),
                    started_at.isoformat(),
                ),
            )
            self.store._insert_event(
                db,
                task_id=task_id,
                step_id=step.step_id,
                event_type=EventType.VERIFICATION_STARTED,
                summary=f"Verification started: {profile.name}.",
                metadata={
                    "profile": profile.name,
                    "workspace_id": workspace_id,
                    "argv_digest": argv_digest,
                    "state_version": task.state_version,
                },
            )
            return task.state_version, step.step_id

    def _finalize_result(
        self,
        *,
        task_id: str,
        operation_id: str,
        request_digest: str,
        execution_state_version: int,
        step_id: str,
        profile: VerificationProfile,
        executable: Path,
        argv_digest: str,
        cwd: Path,
        workspace_id: str,
        started_at: datetime,
        passed: bool,
        timed_out: bool,
        return_code: int | None,
        stdout: str,
        stderr: str,
        duration_ms: int,
        output_truncated: bool,
    ) -> VerificationRunResult:
        stdout_sha = self._sha256_text(stdout)
        stderr_sha = self._sha256_text(stderr)
        finished_at = self._utc_now()
        state_drift = False

        with self.store._transaction() as db:
            operation = db.execute(
                "SELECT * FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if operation is None:
                raise AgentRuntimeDatabaseError(
                    "Verification operation journal disappeared before finalize."
                )
            if OperationStatus(str(operation["status"])) is not OperationStatus.IN_PROGRESS:
                raise AgentRuntimeDatabaseError(
                    "Verification operation is not IN_PROGRESS during finalize."
                )

            task = self.engine._task_locked(db, task_id)
            state_matches = task.state_version == execution_state_version
            step_matches = (
                task.status is TaskStatus.RUNNING
                and task.current_step_id == step_id
                and task.current_plan_revision is not None
            )
            if step_matches:
                step = self.engine._step_locked(
                    db,
                    task_id,
                    task.current_plan_revision,
                    step_id,
                )
                step_matches = step.status is StepStatus.VERIFYING

            if not state_matches or not step_matches:
                db.execute(
                    """
                    UPDATE operations
                    SET status = ?, error_code = ?, result_json = ?, completed_at = ?
                    WHERE operation_id = ?
                    """,
                    (
                        OperationStatus.FAILED.value,
                        "VerificationStateChanged",
                        self.store._canonical_json(
                            {
                                "profile": profile.name,
                                "passed": passed,
                                "timed_out": timed_out,
                                "return_code": return_code,
                                "stdout_sha256": stdout_sha,
                                "stderr_sha256": stderr_sha,
                                "duration_ms": duration_ms,
                            }
                        ),
                        finished_at.isoformat(),
                        operation_id,
                    ),
                )
                if task.status is TaskStatus.RUNNING:
                    updated = self.engine._bump_task_locked(
                        db,
                        task,
                        status=TaskStatus.BLOCKED,
                        status_reason_code="verification_state_changed",
                        status_summary=(
                            "Task state changed while verification was running; "
                            "result was not accepted as evidence."
                        ),
                    )
                    self.store._insert_event(
                        db,
                        task_id=task_id,
                        step_id=step_id,
                        event_type=EventType.TASK_BLOCKED,
                        summary="Verification result rejected after state drift.",
                        reason_code="verification_state_changed",
                        metadata={
                            "operation_id": operation_id,
                            "state_version": updated.state_version,
                        },
                    )
                state_drift = True

            else:
                evidence_payload = {
                    "profile": profile.name,
                    "passed": passed,
                    "timed_out": timed_out,
                    "return_code": return_code,
                    "executable_path": str(executable),
                    "argv_digest": argv_digest,
                    "cwd": str(cwd),
                    "workspace_id": workspace_id,
                    "started_at": started_at.isoformat(),
                    "finished_at": finished_at.isoformat(),
                    "duration_ms": duration_ms,
                    "output_truncated": output_truncated,
                    "stdout_sha256": stdout_sha,
                    "stderr_sha256": stderr_sha,
                    "stdout": stdout[:_EVIDENCE_OUTPUT_LIMIT],
                    "stderr": stderr[:_EVIDENCE_OUTPUT_LIMIT],
                }
                evidence_digest = hashlib.sha256(
                    self.store._canonical_json(evidence_payload).encode("utf-8")
                ).hexdigest()
                evidence = EvidenceRecord(
                    evidence_id=f"evidence_{uuid4().hex}",
                    task_id=task_id,
                    step_id=step_id,
                    evidence_type=EvidenceType.VERIFICATION_RESULT,
                    summary=(
                        f"Verification {'PASS' if passed else 'FAIL'}: {profile.name}."
                    ),
                    payload=evidence_payload,
                    digest=evidence_digest,
                    created_at=finished_at,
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
                        self.store._canonical_json(evidence_payload),
                        evidence.digest,
                        evidence.created_at.isoformat(),
                    ),
                )
                updated_task = self.engine._bump_task_locked(
                    db,
                    task,
                    status_summary=(
                        f"Verification {'passed' if passed else 'failed'}: {profile.name}."
                    ),
                )
                self.store._insert_event(
                    db,
                    task_id=task_id,
                    step_id=step_id,
                    event_type=EventType.VERIFICATION_FINISHED,
                    summary=evidence.summary,
                    evidence_id=evidence.evidence_id,
                    metadata={
                        "profile": profile.name,
                        "passed": passed,
                        "timed_out": timed_out,
                        "return_code": return_code,
                        "state_version": updated_task.state_version,
                    },
                )
                self.store._insert_event(
                    db,
                    task_id=task_id,
                    step_id=step_id,
                    event_type=EventType.EVIDENCE_RECORDED,
                    summary=evidence.summary,
                    evidence_id=evidence.evidence_id,
                    metadata={
                        "evidence_type": EvidenceType.VERIFICATION_RESULT.value,
                        "state_version": updated_task.state_version,
                    },
                )

                payload = {
                    "task_id": task_id,
                    "step_id": step_id,
                    "state_version": updated_task.state_version,
                    "profile": profile.name,
                    "passed": passed,
                    "timed_out": timed_out,
                    "return_code": return_code,
                    "stdout": stdout,
                    "stderr": stderr,
                    "stdout_sha256": stdout_sha,
                    "stderr_sha256": stderr_sha,
                    "executable_path": str(executable),
                    "argv_digest": argv_digest,
                    "cwd": str(cwd),
                    "workspace_id": workspace_id,
                    "duration_ms": duration_ms,
                    "output_truncated": output_truncated,
                    "evidence_id": evidence.evidence_id,
                }
                db.execute(
                    """
                    UPDATE operations
                    SET status = ?, result_json = ?, error_code = NULL, completed_at = ?
                    WHERE operation_id = ?
                    """,
                    (
                        OperationStatus.COMPLETED.value,
                        self.store._canonical_json(payload),
                        finished_at.isoformat(),
                        operation_id,
                    ),
                )
                return self._result_from_payload(
                    payload,
                    operation_id=operation_id,
                    replayed=False,
                )

        if state_drift:
            raise VerificationExecutionError(
                "Task/Step state changed while verification was running; "
                "result was not accepted as evidence."
            )
        raise AgentRuntimeDatabaseError(
            "Verification finalize ended without a result."
        )

    def _fail_execution_operation(
        self,
        *,
        task_id: str,
        operation_id: str,
        execution_state_version: int,
        step_id: str,
        error: Exception,
    ) -> None:
        with self.store._transaction() as db:
            row = db.execute(
                "SELECT status FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None or OperationStatus(str(row["status"])) is not OperationStatus.IN_PROGRESS:
                return
            db.execute(
                """
                UPDATE operations
                SET status = ?, error_code = ?, completed_at = ?
                WHERE operation_id = ?
                """,
                (
                    OperationStatus.FAILED.value,
                    type(error).__name__,
                    self._utc_now().isoformat(),
                    operation_id,
                ),
            )
            task = self.engine._task_locked(db, task_id)
            if (
                task.status is TaskStatus.RUNNING
                and task.state_version == execution_state_version
            ):
                updated = self.engine._bump_task_locked(
                    db,
                    task,
                    status=TaskStatus.BLOCKED,
                    status_reason_code="verification_execution_error",
                    status_summary="Verification infrastructure failed.",
                )
                self.store._insert_event(
                    db,
                    task_id=task_id,
                    step_id=step_id,
                    event_type=EventType.TASK_BLOCKED,
                    summary="Verification infrastructure failure blocked the Task.",
                    reason_code="verification_execution_error",
                    metadata={
                        "operation_id": operation_id,
                        "error_type": type(error).__name__,
                        "state_version": updated.state_version,
                    },
                )

    def _lookup_replay(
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
            str(row["operation_type"]) != VERIFICATION_OPERATION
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
                "Completed verification operation has no result payload."
            )
        value = json.loads(str(raw))
        if not isinstance(value, dict):
            raise AgentRuntimeDatabaseError(
                "Completed verification operation result is invalid."
            )
        return value

    def _replay_locked(
        self,
        db,
        *,
        operation_id: str,
        request_digest: str,
    ) -> Mapping[str, Any] | None:
        row = db.execute(
            "SELECT * FROM operations WHERE operation_id = ?",
            (operation_id,),
        ).fetchone()
        if row is None:
            return None
        if (
            str(row["operation_type"]) != VERIFICATION_OPERATION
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
                "Completed verification operation has no result payload."
            )
        value = json.loads(str(raw))
        if not isinstance(value, dict):
            raise AgentRuntimeDatabaseError(
                "Completed verification operation result is invalid."
            )
        return value

    def _profile(self, name: str) -> VerificationProfile:
        if not isinstance(name, str) or not name.strip():
            raise VerificationEngineError("profile must be a non-empty string.")
        return self.config.profile(name.strip())

    @staticmethod
    def _profile_fingerprint(profile: VerificationProfile, executable: Path) -> str:
        payload = json.dumps(
            {
                "name": profile.name,
                "executable_path": str(executable),
                "args": list(profile.args),
                "timeout": profile.timeout,
                "max_output_chars": profile.max_output_chars,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _argv_digest(argv: list[str]) -> str:
        return hashlib.sha256("\0".join(argv).encode("utf-8")).hexdigest()

    @staticmethod
    def _sha256_text(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _utc_now() -> datetime:
        return datetime.now(timezone.utc)

    def _minimal_environment(self, executable: Path) -> dict[str, str]:
        source = os.environ
        env: dict[str, str] = {}
        for key in (
            "SystemRoot",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "HOME",
            "LOCALAPPDATA",
            "APPDATA",
            "PATHEXT",
            "COMSPEC",
        ):
            value = source.get(key)
            if value:
                env[key] = value

        path_parts: list[str] = []
        seen_path_dirs: set[str] = set()
        for directory in (executable.parent, *self._trusted_path_dirs):
            value = str(directory)
            key = os.path.normcase(value)
            if key not in seen_path_dirs:
                seen_path_dirs.add(key)
                path_parts.append(value)
        system_root = source.get("SystemRoot") or source.get("WINDIR")
        if system_root:
            system32 = str(Path(system_root) / "System32")
            key = os.path.normcase(system32)
            if key not in seen_path_dirs:
                path_parts.append(system32)
        env["PATH"] = os.pathsep.join(path_parts)
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        return env

    @staticmethod
    def _result_from_payload(
        payload: Mapping[str, Any],
        *,
        operation_id: str,
        replayed: bool,
    ) -> VerificationRunResult:
        return VerificationRunResult(
            task_id=str(payload["task_id"]),
            step_id=str(payload["step_id"]),
            state_version=int(payload["state_version"]),
            profile=str(payload["profile"]),
            passed=bool(payload["passed"]),
            timed_out=bool(payload["timed_out"]),
            return_code=(
                int(payload["return_code"])
                if payload.get("return_code") is not None
                else None
            ),
            stdout=str(payload["stdout"]),
            stderr=str(payload["stderr"]),
            stdout_sha256=str(payload["stdout_sha256"]),
            stderr_sha256=str(payload["stderr_sha256"]),
            executable_path=str(payload["executable_path"]),
            argv_digest=str(payload["argv_digest"]),
            cwd=str(payload["cwd"]),
            workspace_id=str(payload["workspace_id"]),
            duration_ms=int(payload["duration_ms"]),
            output_truncated=bool(payload["output_truncated"]),
            evidence_id=str(payload["evidence_id"]),
            operation_id=operation_id,
            replayed=replayed,
        )
