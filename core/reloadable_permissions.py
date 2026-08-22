from __future__ import annotations

import os
from pathlib import Path
import threading
import time

from .constants import DEFAULT_PERMISSION_CONFIG
from .permission_config import load_permission_manager
from .permissions import PermissionDecision, PermissionManager


class ReloadablePermissionManager(PermissionManager):
    """Thread-safe permission proxy with fail-closed configuration reloads.

    All MCP tools keep a reference to this proxy. When permissions.toml changes,
    the proxy validates and atomically swaps its internal PermissionManager.
    Invalid replacements activate a deny-all manager until a valid config is
    written again.
    """

    def __init__(
        self,
        config_path: str | Path = DEFAULT_PERMISSION_CONFIG,
        *,
        poll_interval_seconds: float = 0.25,
    ) -> None:
        self.config_path = Path(config_path).expanduser().absolute()
        self.poll_interval_seconds = max(0.0, float(poll_interval_seconds))
        self._lock = threading.RLock()
        self._manager = load_permission_manager(self.config_path)
        self._signature = self._file_signature()
        self._last_checked = 0.0
        self._last_reload_error: str | None = None

    @property
    def last_reload_error(self) -> str | None:
        self._ensure_current()
        with self._lock:
            return self._last_reload_error

    @property
    def read_roots(self) -> tuple[Path, ...]:
        return self._current().read_roots

    @property
    def write_roots(self) -> tuple[Path, ...]:
        return self._current().write_roots

    @property
    def denied_paths(self) -> tuple[Path, ...]:
        return self._current().denied_paths

    @property
    def reject_symlink_writes(self) -> bool:
        return self._current().reject_symlink_writes

    def check_read(self, path: str) -> PermissionDecision:
        return self._current().check_read(path)

    def check_write(self, path: str) -> PermissionDecision:
        return self._current().check_write(path)

    def can_read(self, path: str) -> bool:
        return self.check_read(path).allowed

    def can_write(self, path: str) -> bool:
        return self.check_write(path).allowed

    def require_read(self, path: str) -> Path:
        return self._current().require_read(path)

    def require_write(self, path: str) -> Path:
        return self._current().require_write(path)

    def force_reload(self) -> bool:
        """Reload immediately. Returns True when a valid policy is active."""
        with self._lock:
            self._last_checked = 0.0
        self._ensure_current(force=True)
        with self._lock:
            return self._last_reload_error is None

    def _current(self) -> PermissionManager:
        self._ensure_current()
        with self._lock:
            return self._manager

    def _ensure_current(self, *, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if (
                not force
                and self.poll_interval_seconds > 0
                and now - self._last_checked < self.poll_interval_seconds
            ):
                return
            self._last_checked = now

            try:
                signature = self._file_signature()
            except OSError as exc:
                self._activate_deny_all(f"Unable to stat permission config: {exc}")
                return

            if not force and signature == self._signature:
                return

            try:
                manager = load_permission_manager(self.config_path)
            except Exception as exc:
                self._signature = signature
                self._activate_deny_all(
                    f"Permission reload failed: {type(exc).__name__}: {exc}"
                )
                return

            self._manager = manager
            self._signature = signature
            self._last_reload_error = None

    def _activate_deny_all(self, error: str) -> None:
        self._manager = PermissionManager()
        self._last_reload_error = error

    def _file_signature(self) -> tuple[int, int, int]:
        stat = os.stat(self.config_path)
        return (int(stat.st_mtime_ns), int(stat.st_size), int(stat.st_ctime_ns))


def load_reloadable_permission_manager(
    config_path: str | Path = DEFAULT_PERMISSION_CONFIG,
    *,
    poll_interval_seconds: float = 0.25,
) -> ReloadablePermissionManager:
    return ReloadablePermissionManager(
        config_path,
        poll_interval_seconds=poll_interval_seconds,
    )
