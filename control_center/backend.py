from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import subprocess
import time
import tomllib
from typing import Any
from urllib.request import urlopen

from core.audit import MutationAuditLogger
from core.constants import (
    DEFAULT_EXECUTION_CONFIG,
    DEFAULT_PERMISSION_CONFIG,
    MUTATION_AUDIT_LOG,
)
from core.execution_config import load_execution_config
from core.filesystem import normalize_path
from core.permission_config import load_permission_config

from control_center import __version__
from control_center.agent_management import AgentControlManager, AgentTaskSummary
from control_center.config_transactions import (
    ConfigApplyResult,
    ConfigPreview,
    commit_preview,
    ensure_preview_current,
    prepare_execution_additions,
    prepare_execution_update,
    prepare_permission_additions,
    prepare_permission_update,
    rollback_preview,
)
from control_center.policy_management import (
    ConfigRevision,
    PolicySimulation,
    RevisionStore,
    simulate_policy,
)
from control_center.diagnostics import (
    DiagnosticsSnapshot,
    build_checks,
    config_sha256,
    render_diagnostic_report,
    revision_stats,
    utc_now,
    write_report_atomic,
)


DEFAULT_TASK_NAME = "Local File MCP HTTP Server"
DEFAULT_SERVER_PORT = 8000


class ControlCenterError(RuntimeError):
    """Raised when a Control Center operation cannot be completed safely."""


@dataclass(frozen=True, slots=True)
class ServiceStatus:
    task_state: str
    server_pid: int | None
    server_started: str | None
    local_healthy: bool
    command_line: str | None


@dataclass(frozen=True, slots=True)
class PermissionSnapshot:
    read_roots: tuple[str, ...]
    write_roots: tuple[str, ...]
    denied_paths: tuple[str, ...]
    reject_symlink_writes: bool


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    allowed_executables: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AuditEvent:
    timestamp: str
    phase: str
    operation: str
    path: str
    error_type: str | None
    error: str | None
    event_id: str


class ControlCenterBackend:
    """Non-Qt control plane used by the desktop Control Center.

    V1.4 control-plane rules:
    - configuration changes are candidate-based, validated and diff-reviewed;
    - commits use stale-preview detection and atomic replacement;
    - permission policy changes hot-reload through the server-side proxy;
    - execution policy changes require restart and rollback on failure;
    - all config commits are appended to the protected audit log.
    """

    def __init__(
        self,
        project_root: str | Path,
        *,
        task_name: str = DEFAULT_TASK_NAME,
        server_port: int = DEFAULT_SERVER_PORT,
        permission_config_path: str | Path | None = None,
        execution_config_path: str | Path | None = None,
        audit_path: str | Path | None = None,
        revision_dir: str | Path | None = None,
        agent_manager: AgentControlManager | None = None,
    ) -> None:
        self.project_root = Path(project_root).resolve()
        self.task_name = task_name
        self.server_port = int(server_port)
        self.permission_config_path = (
            Path(permission_config_path)
            if permission_config_path is not None
            else self.project_root / "config" / "permissions.toml"
        )
        self.execution_config_path = (
            Path(execution_config_path)
            if execution_config_path is not None
            else self.project_root / "config" / "execution.toml"
        )
        self.audit_path = (
            Path(audit_path)
            if audit_path is not None
            else self.project_root / "data" / "auth" / "audit" / "mutations.jsonl"
        )
        self.server_script = (self.project_root / "server_http.py").resolve()
        self.config_audit = MutationAuditLogger(
            self.audit_path,
            trusted_root=self.audit_path.parent,
        )
        self.revision_store = RevisionStore(
            revision_dir
            if revision_dir is not None
            else self.project_root / "data" / "control_center" / "revisions"
        )
        self._agent_manager = agent_manager

    def agent_tasks(self, *, limit: int = 100) -> tuple[AgentTaskSummary, ...]:
        return self._get_agent_manager().list_tasks(limit=limit)

    def cleanup_agent_workspace(self, task_id: str) -> AgentTaskSummary:
        return self._get_agent_manager().cleanup_workspace(task_id)

    def _get_agent_manager(self) -> AgentControlManager:
        if self._agent_manager is None:
            self._agent_manager = AgentControlManager.from_project_root(
                self.project_root,
                permission_config_path=self.permission_config_path,
                execution_config_path=self.execution_config_path,
            )
        return self._agent_manager

    def load_permissions(self) -> PermissionSnapshot:
        config = load_permission_config(
            self.permission_config_path,
            control_plane_root=self.project_root,
        )
        raw = tomllib.loads(self.permission_config_path.read_text(encoding="utf-8"))
        table = raw.get("permissions", {})
        return PermissionSnapshot(
            read_roots=tuple(
                str(normalize_path(str(value)))
                for value in table.get("read_roots", ())
            ),
            write_roots=tuple(
                str(normalize_path(str(value)))
                for value in table.get("write_roots", ())
            ),
            denied_paths=tuple(
                str(normalize_path(str(value)))
                for value in table.get("denied_paths", ())
            ),
            reject_symlink_writes=config.reject_symlink_writes,
        )

    def load_execution(self) -> ExecutionSnapshot:
        config = load_execution_config(self.execution_config_path)
        return ExecutionSnapshot(
            allowed_executables=config.allowed_executables,
        )

    def service_status(self) -> ServiceStatus:
        payload = self._query_windows_service_state()
        task_state = str(payload.get("task_state") or "Unknown")
        pid_value = payload.get("server_pid")
        server_pid = int(pid_value) if pid_value not in (None, "") else None
        command_line = payload.get("command_line") or None
        server_started = payload.get("server_started") or None

        return ServiceStatus(
            task_state=task_state,
            server_pid=server_pid,
            server_started=server_started,
            local_healthy=self._local_health_check(),
            command_line=command_line,
        )

    def start_service(self, *, timeout_seconds: float = 20.0) -> ServiceStatus:
        self._run_powershell(
            f"Start-ScheduledTask -TaskName {self._ps_quote(self.task_name)}"
        )
        return self._wait_for_health(True, timeout_seconds)

    def stop_service(self, *, timeout_seconds: float = 15.0) -> ServiceStatus:
        script_path = self._ps_quote(str(self.server_script))
        task_name = self._ps_quote(self.task_name)
        port = self.server_port
        script = f"""
Stop-ScheduledTask -TaskName {task_name} -ErrorAction SilentlyContinue
$l = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
if ($null -ne $l) {{
    $p = Get-CimInstance Win32_Process -Filter (\"ProcessId=\" + $l.OwningProcess) -ErrorAction SilentlyContinue
    if ($null -ne $p -and ([string]$p.CommandLine) -like (\"*\" + {script_path} + \"*\")) {{
        Stop-Process -Id $l.OwningProcess -Force -ErrorAction Stop
    }}
}}
"""
        self._run_powershell(script)
        return self._wait_for_health(False, timeout_seconds)

    def restart_service(self, *, timeout_seconds: float = 60.0) -> ServiceStatus:
        self.stop_service(timeout_seconds=min(timeout_seconds, 15.0))
        return self.start_service(timeout_seconds=timeout_seconds)

    def recent_audit(self, limit: int = 100) -> tuple[AuditEvent, ...]:
        if limit <= 0:
            return ()
        if not self.audit_path.exists():
            return ()

        lines: deque[str] = deque(maxlen=limit)
        with self.audit_path.open("r", encoding="utf-8") as file:
            for line in file:
                stripped = line.strip()
                if stripped:
                    lines.append(stripped)

        events: list[AuditEvent] = []
        for line in lines:
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(item, dict):
                continue
            events.append(
                AuditEvent(
                    timestamp=str(item.get("timestamp") or ""),
                    phase=str(item.get("phase") or ""),
                    operation=str(item.get("operation") or ""),
                    path=str(item.get("path") or ""),
                    error_type=(
                        str(item["error_type"])
                        if item.get("error_type") is not None
                        else None
                    ),
                    error=(
                        str(item["error"])
                        if item.get("error") is not None
                        else None
                    ),
                    event_id=str(item.get("event_id") or ""),
                )
            )

        events.reverse()
        return tuple(events)


    def preview_permission_policy(
        self,
        *,
        read_roots: tuple[str, ...],
        write_roots: tuple[str, ...],
        denied_paths: tuple[str, ...],
        reject_symlink_writes: bool | None = None,
    ) -> ConfigPreview:
        return prepare_permission_update(
            self.permission_config_path,
            read_roots=read_roots,
            write_roots=write_roots,
            denied_paths=denied_paths,
            reject_symlink_writes=reject_symlink_writes,
        )

    def preview_permission_additions(
        self,
        *,
        read_additions: tuple[str, ...] = (),
        write_additions: tuple[str, ...] = (),
        denied_additions: tuple[str, ...] = (),
    ) -> ConfigPreview:
        return prepare_permission_additions(
            self.permission_config_path,
            read_additions=read_additions,
            write_additions=write_additions,
            denied_additions=denied_additions,
        )

    def apply_permission_preview(
        self,
        preview: ConfigPreview,
    ) -> ConfigApplyResult:
        if preview.kind != "permissions":
            raise ControlCenterError("Expected a permissions configuration preview.")

        event_id = self.config_audit.new_event_id()
        operation = "control_center:permissions"
        self.config_audit.ensure_ready()
        self.config_audit.record_attempt(
            event_id=event_id,
            operation=operation,
            path=str(preview.path),
            sha256_before=preview.original_sha256,
        )
        try:
            ensure_preview_current(preview)
            self.revision_store.capture(preview)
            result = commit_preview(preview)
            self.config_audit.record_success(
                event_id=event_id,
                operation=operation,
                path=str(preview.path),
                bytes_written=(
                    len(preview.candidate_text.encode("utf-8"))
                    if result.changed
                    else 0
                ),
                sha256_before=result.sha256_before,
                sha256_after=result.sha256_after,
            )
            return result
        except Exception as exc:
            self.config_audit.record_failure(
                event_id=event_id,
                operation=operation,
                path=str(preview.path),
                error=exc,
                sha256_before=preview.original_sha256,
            )
            raise

    def preview_execution_policy(
        self,
        *,
        allowed_executables: tuple[str, ...],
    ) -> ConfigPreview:
        return prepare_execution_update(
            self.execution_config_path,
            allowed_executables=allowed_executables,
        )

    def preview_execution_additions(
        self,
        *,
        executable_additions: tuple[str, ...] = (),
    ) -> ConfigPreview:
        return prepare_execution_additions(
            self.execution_config_path,
            executable_additions=executable_additions,
        )

    def apply_execution_preview(
        self,
        preview: ConfigPreview,
        *,
        timeout_seconds: float = 30.0,
    ) -> tuple[ConfigApplyResult, ServiceStatus]:
        if preview.kind != "execution":
            raise ControlCenterError("Expected an execution configuration preview.")

        event_id = self.config_audit.new_event_id()
        operation = "control_center:execution"
        self.config_audit.ensure_ready()
        self.config_audit.record_attempt(
            event_id=event_id,
            operation=operation,
            path=str(preview.path),
            sha256_before=preview.original_sha256,
        )

        result: ConfigApplyResult | None = None
        try:
            ensure_preview_current(preview)
            self.revision_store.capture(preview)
            result = commit_preview(preview)
            if result.changed:
                status = self.restart_service(timeout_seconds=timeout_seconds)
            else:
                status = self.service_status()

            self.config_audit.record_success(
                event_id=event_id,
                operation=operation,
                path=str(preview.path),
                bytes_written=(
                    len(preview.candidate_text.encode("utf-8"))
                    if result.changed
                    else 0
                ),
                sha256_before=result.sha256_before,
                sha256_after=result.sha256_after,
            )
            return result, status
        except Exception as exc:
            rollback_error: Exception | None = None
            recovery_error: Exception | None = None
            if result is not None and result.changed:
                try:
                    rollback_preview(preview)
                except Exception as rollback_exc:
                    rollback_error = rollback_exc
                else:
                    try:
                        self.stop_service(timeout_seconds=min(timeout_seconds, 15.0))
                        self.start_service(timeout_seconds=timeout_seconds)
                    except Exception as recovery_exc:
                        recovery_error = recovery_exc

            failure = exc
            if rollback_error is not None:
                failure = ControlCenterError(
                    f"Execution policy apply failed: {exc}; rollback failed: {rollback_error}"
                )
            elif recovery_error is not None:
                failure = ControlCenterError(
                    f"Execution policy apply failed: {exc}; configuration rolled back, "
                    f"but service recovery failed: {recovery_error}"
                )

            self.config_audit.record_failure(
                event_id=event_id,
                operation=operation,
                path=str(preview.path),
                error=failure,
                sha256_before=preview.original_sha256,
            )
            if failure is exc:
                raise
            raise failure from exc

    def simulate_path(self, path: str) -> PolicySimulation:
        return simulate_policy(self.permission_config_path, path)

    def config_revisions(self, limit: int = 100) -> tuple[ConfigRevision, ...]:
        return self.revision_store.list(limit)

    def diagnostics_snapshot(self) -> DiagnosticsSnapshot:
        try:
            status = self.service_status()
        except Exception:
            status = ServiceStatus("Unknown", None, None, False, None)

        try:
            permissions = self.load_permissions()
            read_count = len(permissions.read_roots)
            write_count = len(permissions.write_roots)
            denied_count = len(permissions.denied_paths)
        except Exception:
            read_count = write_count = denied_count = 0

        try:
            execution_count = len(self.load_execution().allowed_executables)
        except Exception:
            execution_count = 0

        revisions = self.config_revisions(1000000)
        stats = revision_stats(self.revision_store.root, len(revisions))

        try:
            audit_events = self.recent_audit(200)
            audit_readable = True
        except Exception:
            audit_events = ()
            audit_readable = False
        audit_failures = sum(1 for event in audit_events if event.phase == "failure")

        checks = build_checks(
            service_task_state=status.task_state,
            service_healthy=status.local_healthy,
            permission_path=self.permission_config_path,
            execution_path=self.execution_config_path,
            control_plane_root=self.project_root,
            revision_stats_value=stats,
            audit_readable=audit_readable,
        )
        return DiagnosticsSnapshot(
            generated_at=utc_now(),
            service_task_state=status.task_state,
            service_pid=status.server_pid,
            service_started=status.server_started,
            service_healthy=status.local_healthy,
            permission_read_roots=read_count,
            permission_write_roots=write_count,
            permission_denied_paths=denied_count,
            execution_entries=execution_count,
            revision_stats=stats,
            audit_events_sampled=len(audit_events),
            audit_failures_sampled=audit_failures,
            checks=checks,
        )

    def export_diagnostic_report(self, path: str | Path) -> Path:
        snapshot = self.diagnostics_snapshot()
        try:
            permission_fingerprint = config_sha256(self.permission_config_path)
        except Exception:
            permission_fingerprint = None
        try:
            execution_fingerprint = config_sha256(self.execution_config_path)
        except Exception:
            execution_fingerprint = None
        try:
            failures = tuple(
                f"{event.operation.split(':', 1)[0]}: {event.error_type or 'failure'}"
                for event in self.recent_audit(100)
                if event.phase == "failure"
            )[:10]
        except Exception:
            failures = ()
        report = render_diagnostic_report(
            snapshot,
            project_version=__version__,
            permission_sha256=permission_fingerprint,
            execution_sha256=execution_fingerprint,
            recent_failure_summaries=failures,
        )
        return write_report_atomic(path, report)

    def cleanup_revisions(self, keep_latest: int = 100) -> tuple[str, ...]:
        event_id = self.config_audit.new_event_id()
        operation = "control_center:revision_cleanup"
        audit_path = str(self.revision_store.root)
        self.config_audit.ensure_ready()
        self.config_audit.record_attempt(
            event_id=event_id, operation=operation, path=audit_path
        )
        try:
            removed = self.revision_store.cleanup(keep_latest)
            digest = hashlib.sha256(
                "\n".join(removed).encode("utf-8")
            ).hexdigest()
            self.config_audit.record_success(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                bytes_written=0,
                sha256_before=None,
                sha256_after=digest,
            )
            return removed
        except Exception as exc:
            self.config_audit.record_failure(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                error=exc,
            )
            raise

    def prepare_revision_restore(self, revision_id: str) -> ConfigPreview:
        return self.revision_store.prepare_restore(
            revision_id,
            permission_path=self.permission_config_path,
            execution_path=self.execution_config_path,
        )

    def apply_revision_preview(
        self,
        preview: ConfigPreview,
        *,
        timeout_seconds: float = 30.0,
    ):
        if preview.kind == "permissions":
            return self.apply_permission_preview(preview)
        if preview.kind == "execution":
            return self.apply_execution_preview(
                preview, timeout_seconds=timeout_seconds
            )
        raise ControlCenterError(f"Unsupported revision kind: {preview.kind}")

    def _query_windows_service_state(self) -> dict[str, Any]:
        task_name = self._ps_quote(self.task_name)
        port = self.server_port
        script = f"""
$task = Get-ScheduledTask -TaskName {task_name} -ErrorAction SilentlyContinue
$l = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
$p = $null
if ($null -ne $l) {{
    $p = Get-CimInstance Win32_Process -Filter (\"ProcessId=\" + $l.OwningProcess) -ErrorAction SilentlyContinue
}}
[pscustomobject]@{{
    task_state = if ($null -eq $task) {{ 'NotFound' }} else {{ [string]$task.State }}
    server_pid = if ($null -eq $l) {{ $null }} else {{ [int]$l.OwningProcess }}
    server_started = if ($null -eq $p) {{ $null }} else {{ $p.CreationDate.ToString('yyyy-MM-dd HH:mm:ss') }}
    command_line = if ($null -eq $p) {{ $null }} else {{ [string]$p.CommandLine }}
}} | ConvertTo-Json -Compress
"""
        output = self._run_powershell(script)
        if not output.strip():
            return {}
        try:
            value = json.loads(output)
        except json.JSONDecodeError as exc:
            raise ControlCenterError(
                f"Unable to decode Windows service status: {output!r}"
            ) from exc
        return value if isinstance(value, dict) else {}

    def _local_health_check(self) -> bool:
        url = (
            f"http://127.0.0.1:{self.server_port}"
            "/.well-known/oauth-authorization-server"
        )
        try:
            with urlopen(url, timeout=1.5) as response:  # noqa: S310 - localhost only
                return 200 <= int(response.status) < 500
        except Exception:
            return False

    def _wait_for_health(
        self,
        expected_healthy: bool,
        timeout_seconds: float,
    ) -> ServiceStatus:
        deadline = time.monotonic() + max(0.5, float(timeout_seconds))
        status = self.service_status()
        while status.local_healthy != expected_healthy and time.monotonic() < deadline:
            time.sleep(0.4)
            status = self.service_status()

        if status.local_healthy != expected_healthy:
            expected = "healthy" if expected_healthy else "stopped"
            raise ControlCenterError(
                f"Local MCP did not become {expected} within {timeout_seconds:g} seconds."
            )
        return status

    @staticmethod
    def _ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    @staticmethod
    def _run_powershell(script: str) -> str:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                script,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout).strip()
            raise ControlCenterError(
                detail or f"PowerShell exited with code {completed.returncode}."
            )
        return completed.stdout.strip()


def format_timestamp(value: str | None) -> str:
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S")
