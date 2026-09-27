from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from agent_runtime.git_backend import (
    ControlledGitBackend,
    GitBackendError,
    GitSecurityError,
)
from core.executor import ExecConfigurationError


def _git() -> str:
    value = shutil.which("git") or shutil.which("git.exe")
    if not value:
        pytest.skip("git is not installed")
    return value


def _run_git(repo: Path | None, *args: str) -> str:
    command = [_git(), *args]
    result = subprocess.run(
        command,
        cwd=None if repo is None else str(repo),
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
            f"git setup failed: {command!r}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.email", "hostgate@example.invalid")
    _run_git(repo, "config", "user.name", "HostGate Test")
    _run_git(repo, "config", "core.autocrlf", "false")
    (repo / "file.txt").write_text("base\n", encoding="utf-8")
    _run_git(repo, "add", "file.txt")
    _run_git(repo, "commit", "-m", "initial")
    return repo


def _backend() -> ControlledGitBackend:
    return ControlledGitBackend((_git(),), timeout=20)


def test_git_backend_requires_git_in_trusted_execution_policy():
    with pytest.raises(ExecConfigurationError, match="not trusted"):
        ControlledGitBackend((os.sys.executable,))


def test_repo_info_reads_head_branch_and_clean_status(tmp_path):
    repo = _repo(tmp_path)
    backend = _backend()

    info = backend.repo_info(repo)

    assert info.repo_root == repo.resolve()
    assert len(info.head) >= 40
    assert info.branch is not None
    assert info.detached is False
    assert info.dirty is False
    assert info.tracked_changes_count == 0
    assert info.untracked_count == 0


def test_repo_info_counts_dirty_without_modifying_source(tmp_path):
    repo = _repo(tmp_path)
    backend = _backend()
    original_head = backend.head(repo)
    (repo / "file.txt").write_text("changed\n", encoding="utf-8")
    (repo / "untracked.txt").write_text("new\n", encoding="utf-8")

    info = backend.repo_info(repo)

    assert info.dirty is True
    assert info.tracked_changes_count == 1
    assert info.untracked_count == 1
    assert backend.head(repo) == original_head
    assert (repo / "file.txt").read_text(encoding="utf-8") == "changed\n"
    assert (repo / "untracked.txt").exists()


def test_repo_info_requires_repository_root_not_nested_directory(tmp_path):
    repo = _repo(tmp_path)
    nested = repo / "nested"
    nested.mkdir()

    with pytest.raises(GitBackendError, match="root"):
        _backend().repo_info(nested)


def test_dangerous_filter_config_is_fail_closed(tmp_path):
    repo = _repo(tmp_path)
    _run_git(repo, "config", "filter.evil.smudge", "python marker.py")
    backend = _backend()

    risks = backend.scan_execution_risk(repo)
    assert "filter.evil.smudge" in risks

    with pytest.raises(GitSecurityError, match="filter.evil.smudge"):
        backend.require_safe_repository(repo)


def test_alias_and_fsmonitor_config_are_fail_closed(tmp_path):
    repo = _repo(tmp_path)
    _run_git(repo, "config", "alias.pwn", "!echo pwn")
    _run_git(repo, "config", "core.fsmonitor", "evil-monitor.exe")
    backend = _backend()

    risks = backend.scan_execution_risk(repo)
    assert "alias.pwn" in risks
    assert "core.fsmonitor" in risks


def test_worktree_add_uses_resolved_commit_and_keeps_source_dirty_state(tmp_path):
    repo = _repo(tmp_path)
    backend = _backend()
    base = backend.head(repo)
    (repo / "file.txt").write_text("dirty source\n", encoding="utf-8")
    target = tmp_path / "managed" / "task"
    target.parent.mkdir()

    result = backend.worktree_add(
        source_root=repo,
        workspace_path=target,
        base_ref="HEAD",
    )

    assert result.base_commit == base
    assert result.current_head == base
    assert result.detached is True
    assert target.is_dir()
    assert (target / "file.txt").read_text(encoding="utf-8") == "base\n"
    assert (repo / "file.txt").read_text(encoding="utf-8") == "dirty source\n"

    backend.worktree_remove(source_root=repo, workspace_path=target)
    assert target.exists() is False


def test_worktree_add_rejects_existing_target(tmp_path):
    repo = _repo(tmp_path)
    target = tmp_path / "target"
    target.mkdir()

    with pytest.raises(GitBackendError, match="already exists"):
        _backend().worktree_add(
            source_root=repo,
            workspace_path=target,
        )


def test_worktree_add_suppresses_default_post_checkout_hook(tmp_path):
    if os.name != "nt":
        pytest.skip("V1.5-B hook dynamic acceptance is Windows-first")

    repo = _repo(tmp_path)
    marker = tmp_path / "HOOK_EXECUTED.txt"
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "post-checkout"
    hook.write_text(
        "#!/bin/sh\n"
        f"echo executed > '{marker.as_posix()}'\n",
        encoding="utf-8",
    )
    target = tmp_path / "managed" / "hook-test"
    target.parent.mkdir()
    backend = _backend()

    result = backend.worktree_add(
        source_root=repo,
        workspace_path=target,
    )

    assert result.workspace_path == target.resolve()
    assert marker.exists() is False

    backend.worktree_remove(source_root=repo, workspace_path=target)


def test_worktree_remove_refuses_dirty_workspace_by_default(tmp_path):
    repo = _repo(tmp_path)
    target = tmp_path / "managed" / "dirty"
    target.parent.mkdir()
    backend = _backend()
    backend.worktree_add(source_root=repo, workspace_path=target)
    (target / "file.txt").write_text("workspace change\n", encoding="utf-8")

    with pytest.raises(GitBackendError):
        backend.worktree_remove(source_root=repo, workspace_path=target)

    assert target.exists()
    _run_git(target, "restore", "file.txt")
    backend.worktree_remove(source_root=repo, workspace_path=target)


def test_worktree_remove_force_removes_dirty_workspace(tmp_path):
    repo = _repo(tmp_path)
    target = tmp_path / "managed" / "dirty-force"
    target.parent.mkdir()
    backend = _backend()
    backend.worktree_add(source_root=repo, workspace_path=target)
    (target / "file.txt").write_text("workspace change\n", encoding="utf-8")
    (target / "untracked.txt").write_text("probe\n", encoding="utf-8")

    backend.worktree_remove(
        source_root=repo,
        workspace_path=target,
        force=True,
    )

    assert target.exists() is False
