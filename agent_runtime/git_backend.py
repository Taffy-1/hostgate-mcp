from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
from typing import Iterable

from core.audit import MutationAuditLogger, create_default_mutation_audit_logger
from core.executor import resolve_trusted_executable
from core.process_runner import ProcessTimeoutError, run_bounded_process

from .errors import AgentRuntimeError, AgentRuntimeValidationError


class GitBackendError(AgentRuntimeError):
    """Controlled Git backend operation failed."""


class GitSecurityError(GitBackendError):
    """Repository Git configuration exposes an unsafe execution surface."""


@dataclass(frozen=True, slots=True)
class GitRepoInfo:
    repo_root: Path
    head: str
    branch: str | None
    detached: bool
    dirty: bool
    tracked_changes_count: int
    untracked_count: int


@dataclass(frozen=True, slots=True)
class GitWorktreeResult:
    source_root: Path
    workspace_path: Path
    base_commit: str
    current_head: str
    branch: str | None
    detached: bool


class ControlledGitBackend:
    """Fixed-operation Git backend for V1.5-B.

    The backend accepts structured operation parameters, never an arbitrary Git
    command line. All calls execute the exact git.exe trusted by V1.3 policy,
    use shell=False through the existing bounded process runner, disable hooks,
    strip Git-sensitive environment variables, and fail closed on effective
    repository config that can launch external programs during the supported
    workflow.
    """

    DEFAULT_TIMEOUT_SECONDS = 30
    DEFAULT_MAX_OUTPUT_CHARS = 200_000

    _COMMIT_RE = re.compile(r"^[0-9a-fA-F]{40,64}$")
    _DANGEROUS_KEYS = (
        re.compile(r"^alias\.", re.IGNORECASE),
        re.compile(r"^filter\.", re.IGNORECASE),
        re.compile(r"^diff\..*\.command$", re.IGNORECASE),
        re.compile(r"^difftool\..*\.cmd$", re.IGNORECASE),
        re.compile(r"^merge\..*\.driver$", re.IGNORECASE),
        re.compile(r"^mergetool\..*\.cmd$", re.IGNORECASE),
        re.compile(r"^core\.hookspath$", re.IGNORECASE),
        re.compile(r"^core\.fsmonitor$", re.IGNORECASE),
        re.compile(r"^core\.worktree$", re.IGNORECASE),
        re.compile(r"^core\.sshcommand$", re.IGNORECASE),
        re.compile(r"^interactive\.difffilter$", re.IGNORECASE),
        re.compile(r"^pager\.", re.IGNORECASE),
    )

    def __init__(
        self,
        allowed_executables: Iterable[str],
        *,
        audit: MutationAuditLogger | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    ) -> None:
        if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout <= 0:
            raise ValueError("timeout must be a positive integer.")
        if (
            not isinstance(max_output_chars, int)
            or isinstance(max_output_chars, bool)
            or max_output_chars <= 0
        ):
            raise ValueError("max_output_chars must be a positive integer.")
        self.git_path = resolve_trusted_executable(
            allowed_executables,
            "git",
        )
        self.audit = audit or create_default_mutation_audit_logger()
        self.timeout = timeout
        self.max_output_chars = max_output_chars

    def repo_info(self, source_root: str | Path) -> GitRepoInfo:
        root = self._require_directory(source_root)
        canonical = Path(
            self._run_checked(
                "repo_info:root",
                root,
                ("rev-parse", "--show-toplevel"),
            ).strip()
        ).resolve()
        if canonical != root.resolve():
            raise GitBackendError(
                "Source path must be the Git worktree root, not a nested directory."
            )
        head = self.resolve_commit(root, "HEAD")
        branch = self.branch(root)
        tracked, untracked = self.status_counts(root)
        return GitRepoInfo(
            repo_root=canonical,
            head=head,
            branch=branch,
            detached=branch is None,
            dirty=(tracked > 0 or untracked > 0),
            tracked_changes_count=tracked,
            untracked_count=untracked,
        )

    def scan_execution_risk(self, repo_root: str | Path) -> tuple[str, ...]:
        root = self._require_directory(repo_root)
        output = self._run_checked(
            "config_scan",
            root,
            (
                "config",
                "--includes",
                "--null",
                "--name-only",
                "--list",
            ),
            apply_safe_overrides=False,
        )
        keys = tuple(item for item in output.split("\0") if item)
        dangerous = tuple(
            sorted(
                {
                    key
                    for key in keys
                    if any(pattern.match(key) for pattern in self._DANGEROUS_KEYS)
                },
                key=str.casefold,
            )
        )
        return dangerous

    def require_safe_repository(self, repo_root: str | Path) -> None:
        dangerous = self.scan_execution_risk(repo_root)
        if dangerous:
            raise GitSecurityError(
                "Repository Git configuration contains external-program or "
                "workflow-control settings that V1.5-B refuses to execute: "
                + ", ".join(dangerous)
            )

    def resolve_commit(self, repo_root: str | Path, ref: str = "HEAD") -> str:
        root = self._require_directory(repo_root)
        ref_value = self._validate_ref(ref)
        output = self._run_checked(
            "resolve_commit",
            root,
            (
                "rev-parse",
                "--verify",
                "--end-of-options",
                f"{ref_value}^{{commit}}",
            ),
        ).strip()
        if not self._COMMIT_RE.fullmatch(output):
            raise GitBackendError(
                f"Git returned an invalid commit object id: {output!r}"
            )
        return output.lower()

    def head(self, repo_root: str | Path) -> str:
        return self.resolve_commit(repo_root, "HEAD")

    def branch(self, repo_root: str | Path) -> str | None:
        root = self._require_directory(repo_root)
        result = self._run(
            "branch",
            root,
            ("symbolic-ref", "--quiet", "--short", "HEAD"),
        )
        if result[0] == 0:
            value = result[1].strip()
            return value or None
        if result[0] == 1:
            return None
        raise GitBackendError(
            "Git branch inspection failed: " + (result[2].strip() or "unknown error")
        )

    def diff(self, repo_root: str | Path, *, cached: bool = False) -> str:
        root = self._require_directory(repo_root)
        args = ["diff", "--no-ext-diff", "--no-color"]
        if cached:
            args.append("--cached")
        args.append("--")
        return self._run_checked(
            "diff:cached" if cached else "diff",
            root,
            tuple(args),
        )

    def changed_paths(
        self,
        repo_root: str | Path,
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        root = self._require_directory(repo_root)
        unstaged = self._nul_paths(
            self._run_checked(
                "status:unstaged-paths",
                root,
                ("diff", "--no-ext-diff", "--name-only", "-z"),
            )
        )
        staged = self._nul_paths(
            self._run_checked(
                "status:staged-paths",
                root,
                ("diff", "--cached", "--no-ext-diff", "--name-only", "-z"),
            )
        )
        untracked = self._nul_paths(
            self._run_checked(
                "status:untracked-paths",
                root,
                ("ls-files", "--others", "--exclude-standard", "-z"),
            )
        )
        return (
            tuple(sorted(set(unstaged) | set(staged))),
            tuple(sorted(set(untracked))),
        )

    def status_counts(self, repo_root: str | Path) -> tuple[int, int]:
        root = self._require_directory(repo_root)
        unstaged = self._nul_paths(
            self._run_checked(
                "status:unstaged",
                root,
                ("diff", "--no-ext-diff", "--name-only", "-z"),
            )
        )
        staged = self._nul_paths(
            self._run_checked(
                "status:staged",
                root,
                ("diff", "--cached", "--no-ext-diff", "--name-only", "-z"),
            )
        )
        untracked = self._nul_paths(
            self._run_checked(
                "status:untracked",
                root,
                ("ls-files", "--others", "--exclude-standard", "-z"),
            )
        )
        return len(set(unstaged) | set(staged)), len(untracked)

    def worktree_add(
        self,
        *,
        source_root: str | Path,
        workspace_path: str | Path,
        base_ref: str = "HEAD",
    ) -> GitWorktreeResult:
        source = self._require_directory(source_root)
        target = Path(workspace_path).expanduser().absolute()
        if target.exists():
            raise GitBackendError(
                f"Workspace target already exists: {target}"
            )
        self.require_safe_repository(source)
        base_commit = self.resolve_commit(source, base_ref)
        self._run_checked(
            "worktree_add",
            source,
            (
                "worktree",
                "add",
                "--detach",
                str(target),
                base_commit,
            ),
            git_optional_locks=False,
        )
        if not target.exists() or not target.is_dir():
            raise GitBackendError(
                "git worktree add returned success but the workspace is missing."
            )
        current_head = self.head(target)
        if current_head != base_commit:
            raise GitBackendError(
                "Created worktree HEAD does not match the resolved base commit."
            )
        branch = self.branch(target)
        return GitWorktreeResult(
            source_root=source.resolve(),
            workspace_path=target.resolve(),
            base_commit=base_commit,
            current_head=current_head,
            branch=branch,
            detached=branch is None,
        )

    def worktree_remove(
        self,
        *,
        source_root: str | Path,
        workspace_path: str | Path,
        force: bool = False,
    ) -> None:
        if not isinstance(force, bool):
            raise AgentRuntimeValidationError("force must be a boolean.")
        source = self._require_directory(source_root)
        target = Path(workspace_path).expanduser().absolute()
        self.require_safe_repository(source)
        args = (
            ("worktree", "remove", "--force", str(target))
            if force
            else ("worktree", "remove", str(target))
        )
        self._run_checked(
            "worktree_remove",
            source,
            args,
            git_optional_locks=False,
        )

    def worktree_list_porcelain(self, repo_root: str | Path) -> str:
        root = self._require_directory(repo_root)
        return self._run_checked(
            "worktree_list",
            root,
            ("worktree", "list", "--porcelain"),
        )

    def worktree_paths(self, repo_root: str | Path) -> tuple[Path, ...]:
        output = self.worktree_list_porcelain(repo_root)
        paths: list[Path] = []
        for line in output.splitlines():
            if not line.startswith("worktree " ):
                continue
            raw = line[len("worktree " ):].strip()
            if raw:
                paths.append(Path(raw).expanduser().resolve())
        return tuple(paths)

    def is_registered_worktree(
        self,
        repo_root: str | Path,
        workspace_path: str | Path,
    ) -> bool:
        target = Path(workspace_path).expanduser().resolve()
        return target in set(self.worktree_paths(repo_root))

    def _run_checked(
        self,
        operation: str,
        cwd: Path,
        args: tuple[str, ...],
        *,
        apply_safe_overrides: bool = True,
        git_optional_locks: bool = True,
    ) -> str:
        return_code, stdout, stderr = self._run(
            operation,
            cwd,
            args,
            apply_safe_overrides=apply_safe_overrides,
            git_optional_locks=git_optional_locks,
        )
        if return_code != 0:
            detail = stderr.strip() or stdout.strip() or f"exit code {return_code}"
            raise GitBackendError(f"Git {operation} failed: {detail}")
        return stdout

    def _run(
        self,
        operation: str,
        cwd: Path,
        args: tuple[str, ...],
        *,
        apply_safe_overrides: bool = True,
        git_optional_locks: bool = True,
    ) -> tuple[int, str, str]:
        root = self._require_directory(cwd)
        argv: list[str] = [str(self.git_path)]
        if apply_safe_overrides:
            argv.extend(
                [
                    "-c",
                    f"core.hooksPath={os.devnull}",
                    "-c",
                    "core.fsmonitor=false",
                    "-c",
                    "diff.external=",
                    "-c",
                    "interactive.diffFilter=",
                    "-c",
                    "core.pager=cat",
                ]
            )
        argv.extend(args)

        env = self._minimal_git_environment(
            optional_locks=git_optional_locks,
        )
        event_id = self.audit.new_event_id()
        argv_digest = hashlib.sha256(
            "\0".join(argv).encode("utf-8")
        ).hexdigest()
        audit_operation = f"agent_git:{operation}"
        self.audit.record_attempt(
            event_id=event_id,
            operation=audit_operation,
            path=str(root),
            sha256_before=argv_digest,
        )
        try:
            result = run_bounded_process(
                argv,
                cwd=str(root),
                timeout=self.timeout,
                max_output_chars=self.max_output_chars,
                env=env,
            )
        except ProcessTimeoutError as exc:
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=audit_operation,
                    path=str(root),
                    error=exc,
                    sha256_before=argv_digest,
                )
            finally:
                raise GitBackendError(str(exc)) from exc
        except Exception as exc:
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=audit_operation,
                    path=str(root),
                    error=exc,
                    sha256_before=argv_digest,
                )
            finally:
                raise

        self.audit.record_success(
            event_id=event_id,
            operation=audit_operation,
            path=str(root),
            bytes_written=len((result.stdout + result.stderr).encode("utf-8")),
            sha256_before=argv_digest,
            sha256_after=argv_digest,
        )
        return result.return_code, result.stdout, result.stderr

    def _minimal_git_environment(self, *, optional_locks: bool) -> dict[str, str]:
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

        system_root = source.get("SystemRoot") or source.get("WINDIR")
        path_parts = [str(self.git_path.parent)]
        if system_root:
            path_parts.append(str(Path(system_root) / "System32"))
        env["PATH"] = os.pathsep.join(path_parts)
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_TERMINAL_PROMPT"] = "0"
        env["GIT_PAGER"] = "cat"
        env["GIT_OPTIONAL_LOCKS"] = "1" if optional_locks else "0"
        return env

    @staticmethod
    def _require_directory(value: str | Path) -> Path:
        path = Path(value).expanduser().resolve()
        if not path.exists() or not path.is_dir():
            raise GitBackendError(f"Git cwd must be an existing directory: {path}")
        return path

    @staticmethod
    def _validate_ref(ref: str) -> str:
        if not isinstance(ref, str):
            raise AgentRuntimeValidationError("Git ref must be a string.")
        value = ref.strip()
        if not value or len(value) > 500:
            raise AgentRuntimeValidationError("Git ref is empty or too long.")
        if value.startswith("-") or any(ord(char) < 32 for char in value):
            raise AgentRuntimeValidationError("Git ref contains unsafe characters.")
        return value

    @staticmethod
    def _nul_paths(output: str) -> tuple[str, ...]:
        return tuple(item for item in output.split("\0") if item)
