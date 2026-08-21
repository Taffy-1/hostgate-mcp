from __future__ import annotations

from dataclasses import dataclass
import os
import signal
import subprocess
import threading
import time
from typing import Mapping, Sequence


_READ_CHUNK_CHARS = 4096
_TRUNCATION_SUFFIX = "\n...[output truncated]"
_CREATE_SUSPENDED = 0x00000004


class ProcessRunnerError(RuntimeError):
    """Base class for bounded process-runner failures."""


class ProcessContainmentError(ProcessRunnerError):
    """The child process could not be placed in the required process boundary."""


class ProcessTimeoutError(ProcessRunnerError):
    """The process tree exceeded its configured runtime limit."""


@dataclass(frozen=True, slots=True)
class ProcessRunResult:
    return_code: int
    stdout: str
    stderr: str
    duration_ms: int
    output_truncated: bool


class _BoundedTextCollector:
    """Drain an entire text stream while retaining only a bounded prefix."""

    def __init__(self, limit: int) -> None:
        self.limit = limit
        self._parts: list[str] = []
        self._stored_chars = 0
        self.truncated = False

    def add(self, chunk: str) -> None:
        if not chunk:
            return

        remaining = self.limit - self._stored_chars
        if remaining > 0:
            kept = chunk[:remaining]
            self._parts.append(kept)
            self._stored_chars += len(kept)

        if len(chunk) > max(remaining, 0):
            self.truncated = True

    def render(self) -> str:
        value = "".join(self._parts)
        if not self.truncated:
            return value

        keep = max(0, self.limit - len(_TRUNCATION_SUFFIX))
        return value[:keep] + _TRUNCATION_SUFFIX[: self.limit - keep]


def _drain_stream(stream, collector: _BoundedTextCollector) -> None:
    try:
        while True:
            chunk = stream.read(_READ_CHUNK_CHARS)
            if not chunk:
                break
            collector.add(chunk)
    finally:
        try:
            stream.close()
        except Exception:
            pass


def _resume_windows_process(process: subprocess.Popen[str]) -> None:
    """Resume the primary thread of a process created with CREATE_SUSPENDED.

    The process is assigned to its Job Object before this function is called.
    Thread enumeration uses documented Win32 Toolhelp APIs so no user-mode code
    can run before the containment boundary is active.
    """

    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPTHREAD = 0x00000004
    THREAD_SUSPEND_RESUME = 0x0002
    INVALID_SUSPEND_COUNT = 0xFFFFFFFF
    invalid_handle_value = ctypes.c_void_p(-1).value

    class THREADENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ThreadID", wintypes.DWORD),
            ("th32OwnerProcessID", wintypes.DWORD),
            ("tpBasePri", wintypes.LONG),
            ("tpDeltaPri", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateToolhelp32Snapshot.argtypes = [
        wintypes.DWORD,
        wintypes.DWORD,
    ]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Thread32First.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(THREADENTRY32),
    ]
    kernel32.Thread32First.restype = wintypes.BOOL
    kernel32.Thread32Next.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(THREADENTRY32),
    ]
    kernel32.Thread32Next.restype = wintypes.BOOL
    kernel32.OpenThread.argtypes = [
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.OpenThread.restype = wintypes.HANDLE
    kernel32.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel32.ResumeThread.restype = wintypes.DWORD
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    snapshot = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
    if not snapshot or int(snapshot) == invalid_handle_value:
        raise ProcessContainmentError(
            "CreateToolhelp32Snapshot failed with "
            f"WinError {ctypes.get_last_error()}."
        )

    entry = THREADENTRY32()
    entry.dwSize = ctypes.sizeof(THREADENTRY32)
    found = False

    try:
        ok = kernel32.Thread32First(snapshot, ctypes.byref(entry))
        if not ok:
            raise ProcessContainmentError(
                "Thread32First failed with "
                f"WinError {ctypes.get_last_error()}."
            )

        while ok:
            if entry.th32OwnerProcessID == process.pid:
                thread = kernel32.OpenThread(
                    THREAD_SUSPEND_RESUME,
                    False,
                    entry.th32ThreadID,
                )
                if not thread:
                    raise ProcessContainmentError(
                        "OpenThread failed with "
                        f"WinError {ctypes.get_last_error()}."
                    )

                try:
                    previous = int(kernel32.ResumeThread(thread))
                    if previous == INVALID_SUSPEND_COUNT:
                        raise ProcessContainmentError(
                            "ResumeThread failed with "
                            f"WinError {ctypes.get_last_error()}."
                        )
                    if previous == 0:
                        raise ProcessContainmentError(
                            "CREATE_SUSPENDED invariant failed: primary thread "
                            "was already running before resume."
                        )

                    while previous > 1:
                        previous = int(kernel32.ResumeThread(thread))
                        if previous == INVALID_SUSPEND_COUNT:
                            raise ProcessContainmentError(
                                "ResumeThread failed with "
                                f"WinError {ctypes.get_last_error()}."
                            )
                finally:
                    kernel32.CloseHandle(thread)

                found = True
                break

            ok = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        kernel32.CloseHandle(snapshot)

    if not found:
        raise ProcessContainmentError(
            f"No primary thread found for suspended process {process.pid}."
        )


class _WindowsJob:
    """Windows Job Object that kills the complete child tree when closed."""

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        self._extended_info_type = JOBOBJECT_EXTENDED_LIMIT_INFORMATION

        self._kernel32.CreateJobObjectW.argtypes = [
            wintypes.LPVOID,
            wintypes.LPCWSTR,
        ]
        self._kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        self._kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        self._kernel32.SetInformationJobObject.restype = wintypes.BOOL
        self._kernel32.AssignProcessToJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.HANDLE,
        ]
        self._kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        self._kernel32.TerminateJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.UINT,
        ]
        self._kernel32.TerminateJobObject.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL

        handle = self._kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise ProcessContainmentError(
                f"CreateJobObjectW failed with WinError {ctypes.get_last_error()}."
            )

        self._handle = handle
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (
            self.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )

        ok = self._kernel32.SetInformationJobObject(
            self._handle,
            self.JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
            ctypes.byref(info),
            ctypes.sizeof(info),
        )
        if not ok:
            error = ctypes.get_last_error()
            self.close()
            raise ProcessContainmentError(
                f"SetInformationJobObject failed with WinError {error}."
            )

    def assign(self, process: subprocess.Popen[str]) -> None:
        process_handle = self._wintypes.HANDLE(int(process._handle))  # type: ignore[attr-defined]
        ok = self._kernel32.AssignProcessToJobObject(
            self._handle,
            process_handle,
        )
        if not ok:
            raise ProcessContainmentError(
                "AssignProcessToJobObject failed with "
                f"WinError {self._ctypes.get_last_error()}."
            )

    def terminate(self) -> None:
        if self._handle:
            self._kernel32.TerminateJobObject(self._handle, 1)

    def close(self) -> None:
        handle = getattr(self, "_handle", None)
        if handle:
            self._kernel32.CloseHandle(handle)
            self._handle = None


class _ProcessBoundary:
    """Contain descendants so one exec call cannot leave background children."""

    def __init__(self, process: subprocess.Popen[str]) -> None:
        self.process = process
        self._windows_job: _WindowsJob | None = None

        if os.name == "nt":
            job = _WindowsJob()
            try:
                job.assign(process)
            except Exception:
                job.close()
                raise
            self._windows_job = job

    def terminate_tree(self) -> None:
        if os.name == "nt":
            if self._windows_job is not None:
                self._windows_job.terminate()
            elif self.process.poll() is None:
                self.process.kill()
            return

        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def close(self) -> None:
        if os.name == "nt":
            if self._windows_job is not None:
                self._windows_job.close()
                self._windows_job = None
            return

        # The direct process has completed. Kill any descendants that remain
        # in the dedicated process group so successful calls cannot daemonize.
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def run_bounded_process(
    argv: Sequence[str],
    *,
    cwd: str,
    timeout: int,
    max_output_chars: int,
    env: Mapping[str, str] | None = None,
) -> ProcessRunResult:
    """Run one direct process with bounded retained output and tree lifetime.

    Programs execute with the OS privileges of the MCP server account. The
    boundary controls lifetime and retained stdout/stderr; it is not a
    filesystem sandbox and does not restrict what the authorized program may
    access while it is running.
    """

    stdout_collector = _BoundedTextCollector(max_output_chars)
    stderr_collector = _BoundedTextCollector(max_output_chars)

    popen_kwargs: dict[str, object] = {}
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | _CREATE_SUSPENDED
        )
    else:
        popen_kwargs["start_new_session"] = True

    started = time.monotonic()
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        shell=False,
        env=None if env is None else dict(env),
        **popen_kwargs,
    )

    boundary: _ProcessBoundary | None = None
    stdout_thread: threading.Thread | None = None
    stderr_thread: threading.Thread | None = None

    try:
        try:
            boundary = _ProcessBoundary(process)
        except Exception:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
            raise

        if os.name == "nt":
            try:
                _resume_windows_process(process)
            except Exception:
                boundary.terminate_tree()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                raise

        assert process.stdout is not None
        assert process.stderr is not None

        stdout_thread = threading.Thread(
            target=_drain_stream,
            args=(process.stdout, stdout_collector),
            name="exec-stdout-drain",
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=_drain_stream,
            args=(process.stderr, stderr_collector),
            name="exec-stderr-drain",
            daemon=True,
        )
        stdout_thread.start()
        stderr_thread.start()

        try:
            return_code = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            boundary.terminate_tree()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            raise ProcessTimeoutError(
                f"Command exceeded timeout of {timeout} seconds."
            ) from exc
        finally:
            # Closing a Windows Job Object configured with
            # KILL_ON_JOB_CLOSE terminates any descendants that survived the
            # direct process. POSIX uses a dedicated process group.
            boundary.close()

        stdout_thread.join(timeout=5)
        stderr_thread.join(timeout=5)

        if stdout_thread.is_alive() or stderr_thread.is_alive():
            raise ProcessRunnerError(
                "stdout/stderr drain did not finish after process-tree cleanup."
            )

        duration_ms = int((time.monotonic() - started) * 1000)
        return ProcessRunResult(
            return_code=return_code,
            stdout=stdout_collector.render(),
            stderr=stderr_collector.render(),
            duration_ms=duration_ms,
            output_truncated=(
                stdout_collector.truncated
                or stderr_collector.truncated
            ),
        )
    finally:
        if boundary is not None:
            boundary.close()
