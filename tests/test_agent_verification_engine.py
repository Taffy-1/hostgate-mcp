from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

import pytest

from agent_runtime import (
    AgentRuntimeEngine,
    AgentRuntimeStore,
    StepSpec,
    TaskStatus,
)
from agent_runtime.engine import AgentRuntimeEngine as EngineClass
from agent_runtime.errors import EvidenceGateError
from agent_runtime.git_backend import ControlledGitBackend
from agent_runtime.verification_config import (
    VerificationConfig,
    VerificationConfigError,
    VerificationProfile,
)
from agent_runtime.verification_engine import (
    VERIFICATION_OPERATION,
    VerificationEngine,
    VerificationExecutionError,
)
from agent_runtime.workspace import WorkspaceSecurity
from agent_runtime.workspace_provider import GitWorktreeProvider
from core.audit import MutationAuditLogger
from core.execution_config import ExecutionConfig
from core.permissions import PermissionManager
from core.process_runner import ProcessRunResult


def _git() -> str:
    value = shutil.which("git") or shutil.which("git.exe")
    if not value:
        pytest.skip("git is not installed")
    return value


def _run_git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        [_git(), *args],
        cwd=str(repo),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"git setup failed: {args!r}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "source"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "hostgate@example.invalid")
    _run_git(repo, "config", "user.name", "HostGate Test")
    _run_git(repo, "config", "core.autocrlf", "false")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    _run_git(repo, "add", "file.txt")
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _profiles(*, include_timeout: bool = False) -> VerificationConfig:
    profiles = [
        VerificationProfile(
            name="pass",
            executable="python",
            args=("-c", "print('PASS-MARKER')"),
            timeout=20,
            max_output_chars=100_000,
        ),
        VerificationProfile(
            name="fail",
            executable="python",
            args=("-c", "import sys; print('FAIL-MARKER'); sys.exit(3)"),
            timeout=20,
            max_output_chars=100_000,
        ),
        VerificationProfile(
            name="cwd",
            executable="python",
            args=(
                "-c",
                "import os; print(os.getcwd()); print('PYTHONPATH=' + str(os.environ.get('PYTHONPATH')))",
            ),
            timeout=20,
            max_output_chars=100_000,
        ),
    ]
    if include_timeout:
        profiles.append(
            VerificationProfile(
                name="timeout",
                executable="python",
                args=("-c", "import time; time.sleep(5)"),
                timeout=1,
                max_output_chars=100_000,
            )
        )
    return VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=tuple(profiles),
    )


def _runtime(
    tmp_path: Path,
    *,
    required: tuple[str, ...] = ("pass",),
    config: VerificationConfig | None = None,
    execution_allowed: tuple[str, ...] | None = None,
):
    source = _repo(tmp_path)
    store = AgentRuntimeStore(tmp_path / "state.db")
    engine = AgentRuntimeEngine(store)
    created = store.create_task(
        objective="Verify isolated change",
        operation_id="create",
    ).task
    planned = engine.set_plan(
        task_id=created.task_id,
        expected_state_version=created.state_version,
        operation_id="plan",
        steps=(
            StepSpec(
                step_id="S1",
                title="Implement",
                acceptance_criteria=("implementation exists",),
                required_verification=required,
            ),
        ),
    ).task

    audit = MutationAuditLogger(tmp_path / "audit.jsonl")
    managed = tmp_path / "managed"
    managed.mkdir()
    provider = GitWorktreeProvider(
        engine,
        WorkspaceSecurity(managed),
        ControlledGitBackend((_git(),), audit=audit, timeout=20),
        PermissionManager(read_roots=(str(source),)),
    )
    prepared = provider.prepare(
        task_id=planned.task_id,
        expected_state_version=planned.state_version,
        operation_id="prepare",
        source_root=source,
    )
    started = engine.start_next_step(
        task_id=planned.task_id,
        expected_state_version=prepared.task.state_version,
        operation_id="start-step",
    ).task
    verification_config = config or _profiles()
    execution_config = ExecutionConfig(
        version=1,
        config_path=tmp_path / "execution.toml",
        allowed_executables=(execution_allowed or (sys.executable,)),
    )
    verifier = VerificationEngine(
        engine,
        provider,
        verification_config,
        execution_config,
        audit=audit,
    )
    return source, store, engine, provider, verifier, started


def test_pass_profile_transitions_to_verifying_and_records_evidence(tmp_path):
    _, store, engine, provider, verifier, task = _runtime(tmp_path)
    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-pass",
        profile="pass",
    )

    assert result.passed is True
    assert result.return_code == 0
    assert "PASS-MARKER" in result.stdout
    assert result.cwd == str(provider.get_workspace(task.task_id).workspace_path)
    assert result.state_version == task.state_version + 2
    context = engine.task_context(task.task_id)
    assert context.current_step is not None
    assert context.current_step.status.value == "VERIFYING"
    evidence = engine.list_evidence(task.task_id, step_id="S1")
    verification = [item for item in evidence if item.evidence_type.value == "VERIFICATION_RESULT"]
    assert len(verification) == 1
    assert verification[0].payload["profile"] == "pass"
    assert verification[0].payload["passed"] is True
    with store._connection() as db:
        row = db.execute(
            "SELECT status FROM operations WHERE operation_id = ?",
            ("verify-pass",),
        ).fetchone()
    assert row[0] == "COMPLETED"


def test_minimal_environment_exposes_trusted_git_to_verification_child(tmp_path):
    config = VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=(
            VerificationProfile(
                "git-path",
                "python",
                (
                    "-c",
                    "import shutil; path = shutil.which('git'); print(path); assert path",
                ),
                20,
                100000,
            ),
        ),
    )
    _, _, _, _, verifier, task = _runtime(
        tmp_path,
        required=("git-path",),
        config=config,
        execution_allowed=(sys.executable, _git()),
    )

    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-git-path",
        profile="git-path",
    )

    assert result.passed is True
    resolved = Path(result.stdout.strip())
    assert resolved.name.lower() in {"git", "git.exe"}


def test_fail_profile_records_real_fail_and_blocks_review_gate(tmp_path):
    config = VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=(
            VerificationProfile("pass", "python", ("-c", "print('ok')"), 20, 100000),
            VerificationProfile("fail", "python", ("-c", "import sys; sys.exit(7)"), 20, 100000),
        ),
    )
    _, _, engine, _, verifier, task = _runtime(
        tmp_path,
        required=("fail",),
        config=config,
    )
    failed = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-fail",
        profile="fail",
    )
    assert failed.passed is False
    assert failed.return_code == 7

    with pytest.raises(EvidenceGateError, match="missing passing verification"):
        engine.begin_review(
            task_id=task.task_id,
            expected_state_version=failed.state_version,
            operation_id="review-blocked",
        )


def test_latest_fail_overrides_older_pass_for_same_profile(tmp_path):
    _, _, engine, _, verifier, task = _runtime(tmp_path, required=("pass",))
    first = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-1",
        profile="pass",
    )

    original = verifier.config
    verifier.config = VerificationConfig(
        version=1,
        config_path=original.config_path,
        profiles=(
            VerificationProfile(
                name="pass",
                executable="python",
                args=("-c", "import sys; sys.exit(9)"),
                timeout=20,
                max_output_chars=100000,
            ),
        ),
    )
    verifier._executables["pass"] = Path(sys.executable).resolve()
    second = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=first.state_version,
        operation_id="verify-2",
        profile="pass",
    )
    assert second.passed is False
    assert verifier.latest_profile_results(task.task_id, step_id="S1") == {"pass": False}
    with pytest.raises(EvidenceGateError):
        engine.begin_review(
            task_id=task.task_id,
            expected_state_version=second.state_version,
            operation_id="review",
        )


def test_all_required_profiles_must_pass_before_review(tmp_path):
    _, _, engine, _, verifier, task = _runtime(
        tmp_path,
        required=("pass", "cwd"),
    )
    first = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-pass",
        profile="pass",
    )
    with pytest.raises(EvidenceGateError, match="cwd"):
        engine.begin_review(
            task_id=task.task_id,
            expected_state_version=first.state_version,
            operation_id="review-early",
        )

    second = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=first.state_version,
        operation_id="verify-cwd",
        profile="cwd",
    )
    reviewed = engine.begin_review(
        task_id=task.task_id,
        expected_state_version=second.state_version,
        operation_id="review-ok",
    )
    assert reviewed.step.status.value == "REVIEWING"


def test_verification_cwd_is_workspace_and_dangerous_pythonpath_not_inherited(tmp_path):
    _, _, _, provider, verifier, task = _runtime(tmp_path, required=("cwd",))
    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-cwd",
        profile="cwd",
    )
    workspace = provider.get_workspace(task.task_id).workspace_path
    assert str(workspace) in result.stdout
    assert "PYTHONPATH=None" in result.stdout


def test_unknown_profile_is_rejected_without_state_change(tmp_path):
    _, store, _, _, verifier, task = _runtime(tmp_path)
    before = store.get_task(task.task_id)
    with pytest.raises(VerificationConfigError, match="Unknown or disabled"):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="verify-unknown",
            profile="missing",
        )
    after = store.get_task(task.task_id)
    assert after.state_version == before.state_version
    with store._connection() as db:
        row = db.execute(
            "SELECT operation_id FROM operations WHERE operation_id = ?",
            ("verify-unknown",),
        ).fetchone()
    assert row is None


def test_untrusted_profile_executable_fails_engine_construction(tmp_path):
    source, store, engine, provider, _, task = _runtime(tmp_path)
    config = VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=(
            VerificationProfile("bad", "definitely-not-trusted", (), 20, 1000),
        ),
    )
    execution = ExecutionConfig(
        version=1,
        config_path=tmp_path / "execution.toml",
        allowed_executables=(sys.executable,),
    )
    with pytest.raises(VerificationConfigError, match="not trusted"):
        VerificationEngine(engine, provider, config, execution)


def test_verification_operation_replay_does_not_run_twice(tmp_path):
    _, _, engine, _, verifier, task = _runtime(tmp_path)
    first = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-replay",
        profile="pass",
    )
    second = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-replay",
        profile="pass",
    )
    assert second.replayed is True
    assert second.evidence_id == first.evidence_id
    evidence = [
        item
        for item in engine.list_evidence(task.task_id, step_id="S1")
        if item.evidence_type.value == "VERIFICATION_RESULT"
    ]
    assert len(evidence) == 1


def test_live_same_operation_retry_joins_one_execution(
    tmp_path,
    monkeypatch,
):
    from agent_runtime.errors import IdempotencyConflictError

    _, _, _, _, verifier, task = _runtime(tmp_path)
    process_started = threading.Event()
    release_process = threading.Event()
    process_calls: list[int] = []
    results = []
    errors: list[BaseException] = []

    def fake_run(*args, **kwargs):
        process_calls.append(1)
        process_started.set()
        assert release_process.wait(timeout=5)
        return ProcessRunResult(
            return_code=0,
            stdout="joined-ok\n",
            stderr="",
            duration_ms=10,
            output_truncated=False,
        )

    monkeypatch.setattr(
        "agent_runtime.verification_engine.run_bounded_process",
        fake_run,
    )

    request = dict(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-live-join",
        profile="pass",
    )

    def call_verifier():
        try:
            results.append(verifier.run_profile(**request))
        except BaseException as exc:
            errors.append(exc)

    owner = threading.Thread(target=call_verifier)
    owner.start()
    assert process_started.wait(timeout=5)

    with pytest.raises(IdempotencyConflictError):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="verify-live-join",
            profile="cwd",
        )

    joiner = threading.Thread(target=call_verifier)
    joiner.start()
    time.sleep(0.05)
    assert joiner.is_alive()
    assert len(process_calls) == 1

    release_process.set()
    owner.join(timeout=5)
    joiner.join(timeout=5)

    assert owner.is_alive() is False
    assert joiner.is_alive() is False
    assert errors == []
    assert len(process_calls) == 1
    assert len(results) == 2
    assert sorted(result.replayed for result in results) == [False, True]
    assert results[0].evidence_id == results[1].evidence_id


def test_timeout_is_fail_evidence_and_process_tree_is_cleaned(tmp_path):
    marker = tmp_path / "escaped.txt"
    child_code = (
        "import time,pathlib; time.sleep(2); "
        f"pathlib.Path({str(marker)!r}).write_text('escaped')"
    )
    parent_code = (
        "import subprocess,sys,time; "
        f"subprocess.Popen([sys.executable,'-c',{child_code!r}]); "
        "time.sleep(10)"
    )
    config = VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=(
            VerificationProfile("timeout", "python", ("-c", parent_code), 1, 100000),
        ),
    )
    _, _, _, _, verifier, task = _runtime(
        tmp_path,
        required=("timeout",),
        config=config,
    )
    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-timeout",
        profile="timeout",
    )
    assert result.passed is False
    assert result.timed_out is True
    assert result.return_code is None
    time.sleep(2.5)
    assert marker.exists() is False


def test_state_drift_while_verification_runs_rejects_result_and_blocks_task(
    tmp_path,
    monkeypatch,
):
    _, store, engine, _, verifier, task = _runtime(tmp_path)

    def fake_run(*args, **kwargs):
        current = store.get_task(task.task_id)
        engine.record_assumption(
            task_id=task.task_id,
            expected_state_version=current.state_version,
            operation_id="concurrent-assumption",
            summary="Concurrent state change",
            step_id="S1",
        )
        return ProcessRunResult(
            return_code=0,
            stdout="ok\n",
            stderr="",
            duration_ms=1,
            output_truncated=False,
        )

    monkeypatch.setattr(
        "agent_runtime.verification_engine.run_bounded_process",
        fake_run,
    )
    with pytest.raises(VerificationExecutionError, match="state changed"):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="verify-drift",
            profile="pass",
        )
    blocked = store.get_task(task.task_id)
    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.status_reason_code == "verification_state_changed"
    evidence = [
        item
        for item in engine.list_evidence(task.task_id, step_id="S1")
        if item.evidence_type.value == "VERIFICATION_RESULT"
    ]
    assert evidence == []


def test_infrastructure_failure_blocks_task_without_fake_fail_evidence(
    tmp_path,
    monkeypatch,
):
    _, store, engine, _, verifier, task = _runtime(tmp_path)

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic runner failure")

    monkeypatch.setattr(
        "agent_runtime.verification_engine.run_bounded_process",
        broken,
    )
    with pytest.raises(VerificationExecutionError, match="infrastructure failed"):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="verify-broken",
            profile="pass",
        )
    blocked = store.get_task(task.task_id)
    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.status_reason_code == "verification_execution_error"
    assert verifier.latest_profile_results(task.task_id, step_id="S1") == {}


def test_crash_recovery_marks_in_progress_verification_failed_and_blocks(
    tmp_path,
    monkeypatch,
):
    _, store, engine, provider, verifier, task = _runtime(tmp_path)

    def crash(*args, **kwargs):
        raise SystemExit("simulated process crash")

    monkeypatch.setattr(
        "agent_runtime.verification_engine.run_bounded_process",
        crash,
    )
    with pytest.raises(SystemExit):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="verify-crash",
            profile="pass",
        )

    with store._connection() as db:
        row = db.execute(
            "SELECT status FROM operations WHERE operation_id = ?",
            ("verify-crash",),
        ).fetchone()
    assert row[0] == "IN_PROGRESS"

    recovery = verifier.recover_interrupted_verifications()
    assert len(recovery) == 1
    assert recovery[0].operation_id == "verify-crash"
    blocked = store.get_task(task.task_id)
    assert blocked.status is TaskStatus.BLOCKED
    assert blocked.status_reason_code == "verification_interrupted"
    with store._connection() as db:
        row = db.execute(
            "SELECT status, error_code FROM operations WHERE operation_id = ?",
            ("verify-crash",),
        ).fetchone()
    assert tuple(row) == ("FAILED", "VerificationInterrupted")


def test_same_operation_id_with_different_profile_conflicts(tmp_path):
    from agent_runtime.errors import IdempotencyConflictError

    _, _, _, _, verifier, task = _runtime(tmp_path)
    verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="same-operation",
        profile="pass",
    )
    with pytest.raises(IdempotencyConflictError):
        verifier.run_profile(
            task_id=task.task_id,
            expected_state_version=task.state_version,
            operation_id="same-operation",
            profile="fail",
        )


def test_second_concurrent_verification_is_rejected(tmp_path, monkeypatch):
    from agent_runtime.errors import OperationInProgressError

    _, store, _, _, verifier, task = _runtime(tmp_path)
    observed = {"rejected": False}

    def fake_run(*args, **kwargs):
        current = store.get_task(task.task_id)
        with pytest.raises(OperationInProgressError):
            verifier.run_profile(
                task_id=task.task_id,
                expected_state_version=current.state_version,
                operation_id="verify-second",
                profile="cwd",
            )
        observed["rejected"] = True
        return ProcessRunResult(
            return_code=0,
            stdout="ok\n",
            stderr="",
            duration_ms=1,
            output_truncated=False,
        )

    monkeypatch.setattr(
        "agent_runtime.verification_engine.run_bounded_process",
        fake_run,
    )
    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-first",
        profile="pass",
    )
    assert result.passed is True
    assert observed["rejected"] is True


def test_verification_output_limit_is_enforced(tmp_path):
    config = VerificationConfig(
        version=1,
        config_path=Path("verification.toml"),
        profiles=(
            VerificationProfile(
                "bounded",
                "python",
                ("-c", "print('X' * 1000)"),
                20,
                64,
            ),
        ),
    )
    _, _, _, _, verifier, task = _runtime(
        tmp_path,
        required=("bounded",),
        config=config,
    )
    result = verifier.run_profile(
        task_id=task.task_id,
        expected_state_version=task.state_version,
        operation_id="verify-bounded",
        profile="bounded",
    )
    assert result.passed is True
    assert result.output_truncated is True
    assert len(result.stdout) <= 64
