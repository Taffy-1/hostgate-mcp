from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import shlex
import shutil
import sys
from typing import Any, Iterable

from .audit import MutationAuditLogger, create_default_mutation_audit_logger
from .permissions import PermissionManager
from .process_runner import ProcessTimeoutError, run_bounded_process


DEFAULT_EXEC_TIMEOUT_SECONDS = 30
MAX_EXEC_TIMEOUT_SECONDS = 300
DEFAULT_MAX_OUTPUT_CHARS = 100_000
MAX_OUTPUT_CHARS = 1_000_000

# Without an explicit execution policy, fail to the narrowest useful default:
# the exact interpreter running the MCP server. Production registration passes
# the validated config/execution.toml allowlist explicitly.
DEFAULT_ALLOWED_EXECUTABLES = (sys.executable,)


class ExecError(RuntimeError):
    """Base class for controlled local execution failures."""


class ExecConfigurationError(ExecError):
    """The configured executable policy cannot be resolved safely."""


class ExecPermissionError(ExecError):
    """Execution was rejected by the filesystem or executable policy."""


class ExecTimeoutError(ExecError):
    """Execution exceeded the configured timeout."""


@dataclass(frozen=True, slots=True)
class ExecResult:
    # ok means the authorized invocation completed and its result was
    # collected. The program's own exit status is process_succeeded.
    ok: bool
    process_succeeded: bool
    operation: str
    command: str
    executable: str
    executable_path: str
    cwd: str
    return_code: int
    stdout: str
    stderr: str
    duration_ms: int
    output_truncated: bool
    audit_id: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ExecFailure:
    ok: bool
    operation: str
    command: str
    cwd: str
    error_code: str
    error: str
    audit_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in asdict(self).items()
            if value is not None
        }


class ExecService:
    """Explicitly authorized, audited local process execution for V1.3.

    Enforced boundaries:
    - cwd must be inside both an allowed read root and write root;
    - denied cwd paths still override allowed roots;
    - executable aliases resolve to exact trusted paths at service startup;
    - shell=False and stdin is disabled;
    - retained stdout/stderr is bounded while streams are drained;
    - timeout terminates the contained process tree;
    - descendants are cleaned up when the call completes;
    - every rejected, failed, or completed attempt is audited.

    This is deliberately not a filesystem sandbox. Once Python, Git, or
    another executable is authorized, that program and its descendants run
    with the OS privileges of the MCP server account and may access resources
    available to that account while the call is active. The cwd permission
    check authorizes where execution starts; it does not confine subsequent
    filesystem access by the authorized program.
    """

    def __init__(
        self,
        permissions: PermissionManager,
        audit: MutationAuditLogger | None = None,
        *,
        allowed_executables: Iterable[str] = DEFAULT_ALLOWED_EXECUTABLES,
    ) -> None:
        self.permissions = permissions
        self.audit = audit or create_default_mutation_audit_logger()
        (
            self._trusted_executables,
            unresolved_executables,
        ) = _build_trusted_executable_map(allowed_executables)

        if unresolved_executables:
            raise ExecConfigurationError(
                "Configured executable(s) could not be resolved to trusted "
                "paths: " + ", ".join(unresolved_executables)
            )

        if not self._trusted_executables:
            raise ExecConfigurationError(
                "No configured executable could be resolved to a trusted path."
            )

        self.allowed_executables = frozenset(self._trusted_executables)
        self.allowed_executable_paths = frozenset(
            _path_key(path)
            for path in self._trusted_executables.values()
        )

    def exec_command(
        self,
        command: str,
        *,
        cwd: str,
        timeout: int = DEFAULT_EXEC_TIMEOUT_SECONDS,
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        operation = "exec_command"
        event_id = self.audit.new_event_id()
        audit_path = cwd if isinstance(cwd, str) and cwd.strip() else "."
        command_hash: str | None = None

        try:
            if not isinstance(command, str):
                raise TypeError("command must be a string.")

            command_hash = _sha256_text(command)
            argv = self._validate_request(
                command=command,
                cwd=cwd,
                timeout=timeout,
                max_output_chars=max_output_chars,
            )
            resolved_cwd = self._require_exec_cwd(cwd)
            executable, executable_path = self._require_allowed_executable(
                argv[0]
            )

            # Execute the exact path selected by server-side authorization.
            # This prevents current-directory/PATH executable shadowing.
            argv[0] = str(executable_path)

            self.audit.record_attempt(
                event_id=event_id,
                operation=f"{operation}:{executable}",
                path=str(resolved_cwd),
                sha256_before=command_hash,
            )

            try:
                completed = run_bounded_process(
                    argv,
                    cwd=str(resolved_cwd),
                    timeout=timeout,
                    max_output_chars=max_output_chars,
                    env=os.environ.copy(),
                )
            except ProcessTimeoutError as exc:
                raise ExecTimeoutError(str(exc)) from exc

            # Audit success means the authorized invocation completed and its
            # result was collected. Non-zero program exit is represented by
            # process_succeeded/return_code rather than an audit transport
            # failure.
            self.audit.record_success(
                event_id=event_id,
                operation=f"{operation}:{executable}",
                path=str(resolved_cwd),
                bytes_written=len(
                    (completed.stdout + completed.stderr).encode("utf-8")
                ),
                sha256_before=command_hash,
                sha256_after=command_hash,
            )

            return ExecResult(
                ok=True,
                process_succeeded=completed.return_code == 0,
                operation=operation,
                command=command,
                executable=executable,
                executable_path=str(executable_path),
                cwd=str(resolved_cwd),
                return_code=completed.return_code,
                stdout=completed.stdout,
                stderr=completed.stderr,
                duration_ms=completed.duration_ms,
                output_truncated=completed.output_truncated,
                audit_id=event_id,
            ).to_dict()

        except Exception as exc:
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=operation,
                    path=audit_path or ".",
                    error=exc,
                    sha256_before=command_hash,
                )
            except Exception:
                # The original execution failure remains primary. Audit
                # failures are exercised separately by the audit test suite.
                pass

            return ExecFailure(
                ok=False,
                operation=operation,
                command=command if isinstance(command, str) else "",
                cwd=cwd if isinstance(cwd, str) else "",
                error_code=type(exc).__name__,
                error=str(exc),
                audit_id=event_id,
            ).to_dict()

    def _validate_request(
        self,
        *,
        command: str,
        cwd: str,
        timeout: int,
        max_output_chars: int,
    ) -> list[str]:
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command must be a non-empty string.")

        if not isinstance(cwd, str) or not cwd.strip():
            raise ValueError("cwd must be a non-empty string.")

        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or timeout <= 0
            or timeout > MAX_EXEC_TIMEOUT_SECONDS
        ):
            raise ValueError(
                f"timeout must be an integer between 1 and {MAX_EXEC_TIMEOUT_SECONDS}."
            )

        if (
            not isinstance(max_output_chars, int)
            or isinstance(max_output_chars, bool)
            or max_output_chars <= 0
            or max_output_chars > MAX_OUTPUT_CHARS
        ):
            raise ValueError(
                "max_output_chars must be an integer between 1 and "
                f"{MAX_OUTPUT_CHARS}."
            )

        argv = _split_command(command)
        if not argv:
            raise ValueError("command did not contain an executable.")

        return argv

    def _require_exec_cwd(self, cwd: str) -> Path:
        try:
            read_decision = self.permissions.check_read(cwd)
            write_decision = self.permissions.check_write(cwd)
        except PermissionError as exc:
            raise ExecPermissionError(str(exc)) from exc

        read_allowed, read_reason, _ = _normalize_permission_decision(
            read_decision,
            fallback_path=cwd,
            denied_message="Read permission denied.",
        )
        if not read_allowed:
            raise ExecPermissionError(
                f"cwd is not readable: {read_reason}"
            )

        write_allowed, write_reason, resolved_path = (
            _normalize_permission_decision(
                write_decision,
                fallback_path=cwd,
                denied_message="Write permission denied.",
            )
        )
        if not write_allowed:
            raise ExecPermissionError(
                f"cwd is not writable: {write_reason}"
            )

        resolved = Path(resolved_path).expanduser().absolute()
        if not resolved.exists() or not resolved.is_dir():
            raise ExecPermissionError(
                f"cwd must be an existing directory: {resolved}"
            )

        return resolved

    def _require_allowed_executable(
        self,
        executable: str,
    ) -> tuple[str, Path]:
        if _looks_like_path(executable):
            try:
                candidate = Path(executable).expanduser().resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ExecPermissionError(
                    f"Executable path cannot be resolved: {executable}"
                ) from exc

            if not candidate.is_file():
                raise ExecPermissionError(
                    f"Executable path is not a file: {candidate}"
                )

            if _path_key(candidate) not in self.allowed_executable_paths:
                raise ExecPermissionError(
                    "Executable path is not trusted by V1.3 policy: "
                    f"{candidate}"
                )

            return candidate.name.lower(), candidate

        alias = executable.strip().lower()
        candidate = self._trusted_executables.get(alias)

        if candidate is None and os.name == "nt" and not alias.endswith(".exe"):
            candidate = self._trusted_executables.get(alias + ".exe")

        if candidate is None:
            raise ExecPermissionError(
                f"Executable is not allowed or unavailable: {alias}"
            )

        return candidate.name.lower(), candidate


def resolve_trusted_executable(
    allowed_executables: Iterable[str],
    executable: str,
) -> Path:
    """Resolve one executable through the same V1.3 trust policy.

    This helper is intended for internal fixed-operation backends that need
    direct argv execution while preserving the exact executable identity
    established by execution.toml. It does not authorize arbitrary commands.
    """
    trusted, unresolved = _build_trusted_executable_map(allowed_executables)
    if unresolved:
        raise ExecConfigurationError(
            "Configured executable(s) could not be resolved to trusted paths: "
            + ", ".join(unresolved)
        )
    alias = executable.strip().lower()
    candidate = trusted.get(alias)
    if candidate is None and os.name == "nt" and not alias.endswith(".exe"):
        candidate = trusted.get(alias + ".exe")
    if candidate is None:
        raise ExecConfigurationError(
            f"Executable is not trusted by V1.3 policy: {executable}"
        )
    return candidate


def _build_trusted_executable_map(
    allowed_executables: Iterable[str],
) -> tuple[dict[str, Path], tuple[str, ...]]:
    trusted: dict[str, Path] = {}
    unresolved: list[str] = []

    for raw_item in allowed_executables:
        if not isinstance(raw_item, str) or not raw_item.strip():
            unresolved.append(repr(raw_item))
            continue

        item = raw_item.strip()
        candidate = _resolve_configured_executable(item)
        if candidate is None:
            unresolved.append(item)
            continue

        alias = Path(item).name.lower()
        basename = candidate.name.lower()
        trusted[alias] = candidate
        trusted.setdefault(basename, candidate)

        if os.name == "nt" and basename.endswith(".exe"):
            trusted.setdefault(basename[:-4], candidate)

    return trusted, tuple(unresolved)


def _resolve_configured_executable(item: str) -> Path | None:
    if _looks_like_path(item):
        try:
            candidate = Path(item).expanduser().resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return candidate if candidate.is_file() else None

    # Prefer the MCP server interpreter directory. This keeps venv tools
    # stable even when the scheduled task launches Python without activating
    # the virtual environment's PATH.
    interpreter_dir = Path(sys.executable).resolve().parent
    names = [item]
    if os.name == "nt" and not item.lower().endswith(".exe"):
        names.insert(0, item + ".exe")

    for name in names:
        candidate = interpreter_dir / name
        if candidate.exists() and candidate.is_file():
            return candidate.resolve()

    discovered = shutil.which(item)
    if not discovered and os.name == "nt" and not item.lower().endswith(".exe"):
        discovered = shutil.which(item + ".exe")

    if not discovered:
        return None

    try:
        candidate = Path(discovered).expanduser().resolve(strict=True)
    except (OSError, RuntimeError):
        return None

    return candidate if candidate.is_file() else None


def _looks_like_path(value: str) -> bool:
    path = Path(value)
    return path.is_absolute() or "/" in value or "\\" in value


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _normalize_permission_decision(
    decision: Any,
    *,
    fallback_path: str,
    denied_message: str,
) -> tuple[bool, str, str]:
    """Accept PermissionDecision as well as lightweight bool test doubles."""

    if isinstance(decision, bool):
        return (
            decision,
            denied_message if not decision else "",
            fallback_path,
        )

    allowed = bool(getattr(decision, "allowed", False))
    reason = str(getattr(decision, "reason", denied_message))
    resolved_path = str(
        getattr(decision, "resolved_path", fallback_path)
        or fallback_path
    )
    return allowed, reason, resolved_path


def _split_command(command: str) -> list[str]:
    """Split a command string without invoking a shell.

    On Windows use CommandLineToArgvW so quoting follows native command-line
    rules. A shlex fallback is retained for non-Windows development/tests.
    """

    if os.name != "nt":
        return shlex.split(command, posix=True)

    import ctypes
    from ctypes import wintypes

    argc = ctypes.c_int()
    command_line_to_argv = ctypes.windll.shell32.CommandLineToArgvW
    command_line_to_argv.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_int),
    ]
    command_line_to_argv.restype = ctypes.POINTER(wintypes.LPWSTR)

    argv_ptr = command_line_to_argv(command, ctypes.byref(argc))
    if not argv_ptr:
        raise OSError("CommandLineToArgvW failed.")

    try:
        return [argv_ptr[index] for index in range(argc.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(argv_ptr)


def _truncate_text(value: str, limit: int) -> tuple[str, bool]:
    if len(value) <= limit:
        return value, False

    suffix = "\n...[output truncated]"
    keep = max(0, limit - len(suffix))
    return value[:keep] + suffix, True


def _sha256_text(value: str) -> str:
    encoded = value.encode("utf-8", errors="replace")
    return hashlib.sha256(encoded).hexdigest()
