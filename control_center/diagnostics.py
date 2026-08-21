from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Iterable

from core.execution_config import load_execution_config
from core.permission_config import load_permission_config, load_permission_manager


@dataclass(frozen=True, slots=True)
class DiagnosticCheck:
    key: str
    ok: bool
    summary: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RevisionStats:
    total_files: int
    valid_revisions: int
    invalid_files: int


@dataclass(frozen=True, slots=True)
class DiagnosticsSnapshot:
    generated_at: str
    service_task_state: str
    service_pid: int | None
    service_started: str | None
    service_healthy: bool
    permission_read_roots: int
    permission_write_roots: int
    permission_denied_paths: int
    execution_entries: int
    revision_stats: RevisionStats
    audit_events_sampled: int
    audit_failures_sampled: int
    checks: tuple[DiagnosticCheck, ...]

    @property
    def healthy(self) -> bool:
        return all(check.ok for check in self.checks)


def config_sha256(path: str | Path) -> str:
    data = Path(path).read_bytes()
    return hashlib.sha256(data).hexdigest()


def revision_stats(revision_root: str | Path, valid_revisions: int) -> RevisionStats:
    root = Path(revision_root)
    if not root.exists():
        return RevisionStats(0, valid_revisions, 0)
    total = sum(1 for path in root.glob("*.json") if path.is_file())
    return RevisionStats(
        total_files=total,
        valid_revisions=valid_revisions,
        invalid_files=max(0, total - valid_revisions),
    )


def build_checks(
    *,
    service_task_state: str,
    service_healthy: bool,
    permission_path: str | Path,
    execution_path: str | Path,
    control_plane_root: str | Path,
    revision_stats_value: RevisionStats,
    audit_readable: bool,
) -> tuple[DiagnosticCheck, ...]:
    checks: list[DiagnosticCheck] = []

    checks.append(
        DiagnosticCheck(
            key="service_health",
            ok=service_healthy,
            summary="Local MCP endpoint is healthy" if service_healthy else "Local MCP endpoint is not healthy",
            detail=f"Scheduled Task state: {service_task_state}",
        )
    )

    try:
        load_permission_config(
            permission_path,
            control_plane_root=control_plane_root,
        )
    except Exception as exc:
        checks.append(
            DiagnosticCheck(
                key="permissions_config",
                ok=False,
                summary="permissions.toml validation failed",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                key="permissions_config",
                ok=True,
                summary="permissions.toml is valid",
            )
        )

    try:
        load_execution_config(execution_path)
    except Exception as exc:
        checks.append(
            DiagnosticCheck(
                key="execution_config",
                ok=False,
                summary="execution.toml validation failed",
                detail=f"{type(exc).__name__}: {exc}",
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                key="execution_config",
                ok=True,
                summary="execution.toml is valid",
            )
        )

    try:
        manager = load_permission_manager(
            permission_path,
            control_plane_root=control_plane_root,
        )
        decision = manager.check_read(
            str(Path(control_plane_root) / "data" / "control_center")
        )
        protected = not decision.allowed
        detail = decision.reason
    except Exception as exc:
        protected = False
        detail = f"{type(exc).__name__}: {exc}"
    checks.append(
        DiagnosticCheck(
            key="control_center_protection",
            ok=protected,
            summary=(
                "Control Center runtime data is denied to MCP file tools"
                if protected
                else "Control Center runtime data protection check failed"
            ),
            detail=detail,
        )
    )

    checks.append(
        DiagnosticCheck(
            key="audit_readable",
            ok=audit_readable,
            summary=(
                "Protected audit log is readable by Control Center"
                if audit_readable
                else "Protected audit log cannot be read by Control Center"
            ),
        )
    )

    checks.append(
        DiagnosticCheck(
            key="revision_integrity",
            ok=revision_stats_value.invalid_files == 0,
            summary=(
                "Revision store integrity is clean"
                if revision_stats_value.invalid_files == 0
                else f"Revision store has {revision_stats_value.invalid_files} invalid file(s)"
            ),
            detail=(
                f"{revision_stats_value.valid_revisions} valid / "
                f"{revision_stats_value.total_files} total revision file(s)"
            ),
        )
    )

    return tuple(checks)


def render_diagnostic_report(
    snapshot: DiagnosticsSnapshot,
    *,
    project_version: str,
    permission_sha256: str | None,
    execution_sha256: str | None,
    recent_failure_summaries: Iterable[str] = (),
) -> str:
    """Render a redacted JSON report.

    The report intentionally excludes configuration contents, configured filesystem
    paths, executable paths, OAuth/secrets, environment variables, command lines,
    audit event paths and revision contents.
    """
    payload = {
        "schema_version": 1,
        "generated_at": snapshot.generated_at,
        "project_version": project_version,
        "overall_healthy": snapshot.healthy,
        "service": {
            "task_state": snapshot.service_task_state,
            "pid": snapshot.service_pid,
            "started": snapshot.service_started,
            "local_healthy": snapshot.service_healthy,
        },
        "policy_counts": {
            "read_roots": snapshot.permission_read_roots,
            "write_roots": snapshot.permission_write_roots,
            "denied_paths": snapshot.permission_denied_paths,
            "execution_entries": snapshot.execution_entries,
        },
        "config_fingerprints": {
            "permissions_sha256": permission_sha256,
            "execution_sha256": execution_sha256,
        },
        "revisions": {
            "total_files": snapshot.revision_stats.total_files,
            "valid": snapshot.revision_stats.valid_revisions,
            "invalid": snapshot.revision_stats.invalid_files,
        },
        "audit_sample": {
            "events": snapshot.audit_events_sampled,
            "failures": snapshot.audit_failures_sampled,
            "recent_failure_summaries": list(recent_failure_summaries),
        },
        "checks": [
            {
                "key": check.key,
                "ok": check.ok,
                "summary": check.summary,
            }
            for check in snapshot.checks
        ],
        "redaction": {
            "configuration_contents": "excluded",
            "configured_paths": "excluded",
            "executable_paths": "excluded",
            "oauth_and_secrets": "excluded",
            "environment_variables": "excluded",
            "server_command_line": "excluded",
            "audit_paths": "excluded",
            "revision_contents": "excluded",
        },
    }
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def write_report_atomic(path: str | Path, text: str) -> Path:
    target = Path(path).expanduser().absolute()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, text=True
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, target)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return target
