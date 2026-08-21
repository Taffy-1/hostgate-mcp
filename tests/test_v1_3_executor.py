from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

import pytest

from core.audit import MutationAuditLogger
from core.executor import ExecConfigurationError, ExecPermissionError, ExecService


class AllowAllPermissions:
    def check_read(self, path):
        return True

    def check_write(self, path):
        return True


class DenyWritePermissions:
    def check_read(self, path):
        return True

    def check_write(self, path):
        return False


def _command(*argv: str) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline(list(argv))
    return shlex.join(argv)


def _service(tmp_path: Path) -> ExecService:
    return ExecService(
        permissions=AllowAllPermissions(),
        audit=MutationAuditLogger(tmp_path / "exec-audit.jsonl"),
        allowed_executables=[sys.executable],
    )


def test_exec_success_uses_exact_trusted_path(tmp_path):
    service = _service(tmp_path)

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", "print('EXEC_OK')"),
        cwd=str(tmp_path),
    )

    assert result["ok"] is True
    assert result["process_succeeded"] is True
    assert result["return_code"] == 0
    assert result["stdout"].strip() == "EXEC_OK"
    assert Path(result["executable_path"]).resolve() == Path(sys.executable).resolve()


def test_nonzero_exit_is_completed_invocation_not_policy_failure(tmp_path):
    service = _service(tmp_path)

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", "raise SystemExit(7)"),
        cwd=str(tmp_path),
    )

    assert result["ok"] is True
    assert result["process_succeeded"] is False
    assert result["return_code"] == 7


def test_same_basename_at_untrusted_path_is_rejected(tmp_path):
    service = _service(tmp_path)
    fake_dir = tmp_path / "fake"
    fake_dir.mkdir()
    fake = fake_dir / Path(sys.executable).name
    fake.write_bytes(b"not an executable")

    result = service.exec_command(
        _command(str(fake), "--version"),
        cwd=str(tmp_path),
    )

    assert result["ok"] is False
    assert result["error_code"] == "ExecPermissionError"
    assert "not trusted" in result["error"].lower()


def test_cwd_still_requires_write_authorization(tmp_path):
    service = ExecService(
        permissions=DenyWritePermissions(),
        audit=MutationAuditLogger(tmp_path / "exec-audit.jsonl"),
        allowed_executables=[sys.executable],
    )

    result = service.exec_command(
        _command(Path(sys.executable).name, "--version"),
        cwd=str(tmp_path),
    )

    assert result["ok"] is False
    assert result["error_code"] == "ExecPermissionError"
    assert "not writable" in result["error"].lower()


def test_retained_output_is_bounded_while_process_is_drained(tmp_path):
    service = _service(tmp_path)

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", "print('X' * 200000)"),
        cwd=str(tmp_path),
        max_output_chars=80,
    )

    assert result["ok"] is True
    assert result["process_succeeded"] is True
    assert result["output_truncated"] is True
    assert len(result["stdout"]) <= 80
    assert "output truncated" in result["stdout"]


def test_timeout_cleans_up_descendant_process_tree(tmp_path):
    service = _service(tmp_path)
    marker = tmp_path / "descendant-survived.txt"

    child_code = (
        "import time; from pathlib import Path; "
        f"time.sleep(2); Path({str(marker)!r}).write_text('survived', encoding='utf-8')"
    )
    parent_code = (
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        "time.sleep(10)"
    )

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", parent_code),
        cwd=str(tmp_path),
        timeout=1,
    )

    assert result["ok"] is False
    assert result["error_code"] == "ExecTimeoutError"

    time.sleep(2.5)
    assert not marker.exists(), "descendant process survived the exec timeout"


def test_exec_audit_contains_attempt_and_success(tmp_path):
    audit_path = tmp_path / "exec-audit.jsonl"
    service = ExecService(
        permissions=AllowAllPermissions(),
        audit=MutationAuditLogger(audit_path),
        allowed_executables=[sys.executable],
    )

    result = service.exec_command(
        _command(Path(sys.executable).name, "--version"),
        cwd=str(tmp_path),
    )

    assert result["ok"] is True
    text = audit_path.read_text(encoding="utf-8")
    assert '"phase":"attempt"' in text
    assert '"phase":"success"' in text
    assert '"operation":"exec_command:' in text


def test_successful_call_cleans_up_descendant_process_tree(tmp_path):
    service = _service(tmp_path)
    marker = tmp_path / "descendant-survived-success.txt"

    child_code = (
        "import time; from pathlib import Path; "
        f"time.sleep(2); Path({str(marker)!r}).write_text('survived', encoding='utf-8')"
    )
    parent_code = (
        "import subprocess, sys; "
        f"subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        "print('parent-exit')"
    )

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", parent_code),
        cwd=str(tmp_path),
        timeout=10,
    )

    assert result["ok"] is True
    assert result["process_succeeded"] is True
    time.sleep(2.5)
    assert not marker.exists(), "descendant process survived successful exec"


def test_output_limit_applies_per_stream(tmp_path):
    service = _service(tmp_path)
    code = (
        "import sys; "
        "print('O' * 200); "
        "print('E' * 200, file=sys.stderr)"
    )

    result = service.exec_command(
        _command(Path(sys.executable).name, "-c", code),
        cwd=str(tmp_path),
        max_output_chars=80,
    )

    assert result["ok"] is True
    assert result["output_truncated"] is True
    assert len(result["stdout"]) <= 80
    assert len(result["stderr"]) <= 80
    assert "output truncated" in result["stdout"]
    assert "output truncated" in result["stderr"]


def test_unresolved_configured_executable_fails_closed(tmp_path):
    audit = MutationAuditLogger(tmp_path / "exec-audit.jsonl")

    with pytest.raises(ExecConfigurationError) as exc_info:
        ExecService(
            permissions=AllowAllPermissions(),
            audit=audit,
            allowed_executables=[
                sys.executable,
                "definitely-not-installed-v13-tool",
            ],
        )

    message = str(exc_info.value)
    assert "could not be resolved" in message
    assert "definitely-not-installed-v13-tool" in message


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object hardening")
def test_windows_assigns_job_before_resuming_process(tmp_path, monkeypatch):
    import core.process_runner as process_runner

    events: list[str] = []
    original_popen = process_runner.subprocess.Popen
    original_boundary = process_runner._ProcessBoundary
    original_resume = process_runner._resume_windows_process

    def tracking_popen(*args, **kwargs):
        flags = int(kwargs.get("creationflags", 0))
        assert flags & process_runner._CREATE_SUSPENDED
        events.append("created-suspended")
        return original_popen(*args, **kwargs)

    class TrackingBoundary(original_boundary):
        def __init__(self, process):
            super().__init__(process)
            events.append("assigned-job")

    def tracking_resume(process):
        events.append("resume")
        return original_resume(process)

    monkeypatch.setattr(process_runner.subprocess, "Popen", tracking_popen)
    monkeypatch.setattr(process_runner, "_ProcessBoundary", TrackingBoundary)
    monkeypatch.setattr(process_runner, "_resume_windows_process", tracking_resume)

    result = process_runner.run_bounded_process(
        [sys.executable, "-c", "print('ORDER_OK')"],
        cwd=str(tmp_path),
        timeout=5,
        max_output_chars=1000,
    )

    assert result.return_code == 0
    assert result.stdout.strip() == "ORDER_OK"
    assert events[:3] == ["created-suspended", "assigned-job", "resume"]
