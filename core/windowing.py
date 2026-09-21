from __future__ import annotations

import ctypes
from ctypes import wintypes
import hashlib
import json
import os
import threading
import time
from typing import Any, Protocol

from core.audit import (
    MutationAuditLogger,
    create_default_mutation_audit_logger,
)


class WindowingError(RuntimeError):
    """Base error for desktop window operations."""


class WindowActivationError(WindowingError):
    """Windows did not move the requested window to the foreground."""


class WindowGeometryError(WindowingError):
    """Windows did not apply the requested top-level window bounds."""


class _WindowBackend(Protocol):
    def list_windows(
        self,
        *,
        visible_only: bool,
        include_untitled: bool,
    ) -> list[dict[str, Any]]: ...

    def get_window(self, hwnd: int) -> dict[str, Any] | None: ...

    def foreground_hwnd(self) -> int: ...

    def activate(
        self,
        hwnd: int,
        *,
        restore: bool,
        timeout_ms: int,
    ) -> bool: ...

    def set_bounds(
        self,
        hwnd: int,
        *,
        left: int,
        top: int,
        width: int,
        height: int,
        restore: bool,
        timeout_ms: int,
    ) -> bool: ...


class _Win32WindowBackend:
    """Small ctypes-only Win32 top-level-window adapter."""

    SW_RESTORE = 9
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010

    def __init__(self) -> None:
        if os.name != "nt":
            raise WindowingError(
                "Desktop window management is only available on Windows."
            )

        self.user32 = ctypes.WinDLL("user32", use_last_error=True)
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._enum_proc_type = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HWND,
            wintypes.LPARAM,
        )
        self._configure_signatures()

    def _configure_signatures(self) -> None:
        user32 = self.user32

        user32.EnumWindows.argtypes = [
            self._enum_proc_type,
            wintypes.LPARAM,
        ]
        user32.EnumWindows.restype = wintypes.BOOL

        user32.IsWindow.argtypes = [wintypes.HWND]
        user32.IsWindow.restype = wintypes.BOOL

        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL

        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL

        user32.IsZoomed.argtypes = [wintypes.HWND]
        user32.IsZoomed.restype = wintypes.BOOL

        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int

        user32.GetWindowTextW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetWindowTextW.restype = ctypes.c_int

        user32.GetClassNameW.argtypes = [
            wintypes.HWND,
            wintypes.LPWSTR,
            ctypes.c_int,
        ]
        user32.GetClassNameW.restype = ctypes.c_int

        user32.GetWindowRect.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.RECT),
        ]
        user32.GetWindowRect.restype = wintypes.BOOL

        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND,
            ctypes.POINTER(wintypes.DWORD),
        ]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD

        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND

        user32.ShowWindow.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
        ]
        user32.ShowWindow.restype = wintypes.BOOL

        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL

        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL

        user32.SetWindowPos.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL

        user32.AttachThreadInput.argtypes = [
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.BOOL,
        ]
        user32.AttachThreadInput.restype = wintypes.BOOL

        self.kernel32.GetCurrentThreadId.argtypes = []
        self.kernel32.GetCurrentThreadId.restype = wintypes.DWORD

    def list_windows(
        self,
        *,
        visible_only: bool,
        include_untitled: bool,
    ) -> list[dict[str, Any]]:
        windows: list[dict[str, Any]] = []

        @self._enum_proc_type
        def callback(
            hwnd: wintypes.HWND,
            _lparam: wintypes.LPARAM,
        ) -> wintypes.BOOL:
            numeric_hwnd = int(hwnd)
            if visible_only and not self.user32.IsWindowVisible(hwnd):
                return True

            item = self._window_record(numeric_hwnd)
            if item is None:
                return True
            if not include_untitled and not item["title"]:
                return True

            item["z_order"] = len(windows)
            windows.append(item)
            return True

        if not self.user32.EnumWindows(callback, 0):
            error = ctypes.get_last_error()
            if error:
                raise OSError(
                    error,
                    "EnumWindows failed.",
                )

        return windows

    def get_window(self, hwnd: int) -> dict[str, Any] | None:
        hwnd = self._require_hwnd(hwnd)
        if not self.user32.IsWindow(hwnd):
            return None
        return self._window_record(hwnd)

    def foreground_hwnd(self) -> int:
        hwnd = self.user32.GetForegroundWindow()
        return int(hwnd) if hwnd else 0

    def activate(
        self,
        hwnd: int,
        *,
        restore: bool,
        timeout_ms: int,
    ) -> bool:
        hwnd = self._require_hwnd(hwnd)
        if not self.user32.IsWindow(hwnd):
            raise ValueError(
                f"Unknown or expired window handle: {hwnd}."
            )

        if restore and self.user32.IsIconic(hwnd):
            self.user32.ShowWindow(
                hwnd,
                self.SW_RESTORE,
            )

        timeout_ms = max(100, min(int(timeout_ms), 5000))
        deadline = time.monotonic() + timeout_ms / 1000

        self.user32.BringWindowToTop(hwnd)
        self.user32.SetForegroundWindow(hwnd)
        if self._wait_for_foreground(hwnd, min(deadline, time.monotonic() + 0.15)):
            return True

        foreground_hwnd = self.foreground_hwnd()
        foreground_thread = 0
        if foreground_hwnd:
            foreground_thread = int(
                self.user32.GetWindowThreadProcessId(
                    foreground_hwnd,
                    None,
                )
            )
        current_thread = int(
            self.kernel32.GetCurrentThreadId()
        )

        attached = False
        try:
            if (
                foreground_thread
                and foreground_thread != current_thread
            ):
                attached = bool(
                    self.user32.AttachThreadInput(
                        current_thread,
                        foreground_thread,
                        True,
                    )
                )

            self.user32.BringWindowToTop(hwnd)
            self.user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                self.user32.AttachThreadInput(
                    current_thread,
                    foreground_thread,
                    False,
                )

        return self._wait_for_foreground(
            hwnd,
            deadline,
        )

    def set_bounds(
        self,
        hwnd: int,
        *,
        left: int,
        top: int,
        width: int,
        height: int,
        restore: bool,
        timeout_ms: int,
    ) -> bool:
        hwnd = self._require_hwnd(hwnd)
        if not self.user32.IsWindow(hwnd):
            raise ValueError(
                f"Unknown or expired window handle: {hwnd}."
            )

        if restore and (
            self.user32.IsIconic(hwnd)
            or self.user32.IsZoomed(hwnd)
        ):
            self.user32.ShowWindow(hwnd, self.SW_RESTORE)

        ok = self.user32.SetWindowPos(
            hwnd,
            0,
            int(left),
            int(top),
            int(width),
            int(height),
            self.SWP_NOZORDER | self.SWP_NOACTIVATE,
        )
        if not ok:
            error = ctypes.get_last_error()
            raise OSError(error, "SetWindowPos failed.")

        timeout_ms = max(100, min(int(timeout_ms), 5000))
        deadline = time.monotonic() + timeout_ms / 1000
        return self._wait_for_bounds(
            hwnd,
            left=int(left),
            top=int(top),
            width=int(width),
            height=int(height),
            deadline=deadline,
        )

    def _wait_for_bounds(
        self,
        hwnd: int,
        *,
        left: int,
        top: int,
        width: int,
        height: int,
        deadline: float,
    ) -> bool:
        while time.monotonic() < deadline:
            item = self.get_window(hwnd)
            if item is not None and self._bounds_match(
                item,
                left=left,
                top=top,
                width=width,
                height=height,
            ):
                return True
            time.sleep(0.025)
        item = self.get_window(hwnd)
        return item is not None and self._bounds_match(
            item,
            left=left,
            top=top,
            width=width,
            height=height,
        )

    @staticmethod
    def _bounds_match(
        item: dict[str, Any],
        *,
        left: int,
        top: int,
        width: int,
        height: int,
        tolerance: int = 2,
    ) -> bool:
        return (
            abs(int(item["left"]) - left) <= tolerance
            and abs(int(item["top"]) - top) <= tolerance
            and abs(int(item["width"]) - width) <= tolerance
            and abs(int(item["height"]) - height) <= tolerance
        )

    def _wait_for_foreground(
        self,
        hwnd: int,
        deadline: float,
    ) -> bool:
        while time.monotonic() < deadline:
            if self.foreground_hwnd() == hwnd:
                return True
            time.sleep(0.025)
        return self.foreground_hwnd() == hwnd

    def _window_record(
        self,
        hwnd: int,
    ) -> dict[str, Any] | None:
        hwnd = self._require_hwnd(hwnd)
        if not self.user32.IsWindow(hwnd):
            return None

        title_length = max(
            0,
            int(self.user32.GetWindowTextLengthW(hwnd)),
        )
        title_buffer = ctypes.create_unicode_buffer(
            title_length + 1
        )
        if title_length:
            self.user32.GetWindowTextW(
                hwnd,
                title_buffer,
                title_length + 1,
            )
        title = title_buffer.value

        class_buffer = ctypes.create_unicode_buffer(256)
        self.user32.GetClassNameW(
            hwnd,
            class_buffer,
            len(class_buffer),
        )

        rect = wintypes.RECT()
        if not self.user32.GetWindowRect(
            hwnd,
            ctypes.byref(rect),
        ):
            return None

        process_id = wintypes.DWORD()
        thread_id = int(
            self.user32.GetWindowThreadProcessId(
                hwnd,
                ctypes.byref(process_id),
            )
        )

        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)

        return {
            "hwnd": hwnd,
            "title": title,
            "class_name": class_buffer.value,
            "pid": int(process_id.value),
            "thread_id": thread_id,
            "left": left,
            "top": top,
            "right": right,
            "bottom": bottom,
            "width": max(0, right - left),
            "height": max(0, bottom - top),
            "visible": bool(
                self.user32.IsWindowVisible(hwnd)
            ),
            "minimized": bool(
                self.user32.IsIconic(hwnd)
            ),
            "maximized": bool(
                self.user32.IsZoomed(hwnd)
            ),
        }

    @staticmethod
    def _require_hwnd(hwnd: int) -> int:
        if not isinstance(hwnd, int) or isinstance(hwnd, bool):
            raise TypeError("hwnd must be an integer.")
        if hwnd <= 0:
            raise ValueError("hwnd must be a positive integer.")
        return hwnd


class DesktopWindowService:
    """Read top-level windows and activate one bounded target window."""

    def __init__(
        self,
        audit: MutationAuditLogger | None = None,
        *,
        backend: _WindowBackend | None = None,
    ) -> None:
        self.audit = audit or create_default_mutation_audit_logger()
        self._backend = backend or _Win32WindowBackend()
        self._lock = threading.RLock()

    def windows(
        self,
        *,
        visible_only: bool = True,
        include_untitled: bool = False,
        max_results: int = 200,
    ) -> dict[str, Any]:
        max_results = self._bounded_max_results(max_results)
        foreground = self._backend.foreground_hwnd()
        items = self._backend.list_windows(
            visible_only=bool(visible_only),
            include_untitled=bool(include_untitled),
        )

        total = len(items)
        bounded = items[:max_results]
        for item in bounded:
            item["foreground"] = (
                int(item["hwnd"]) == foreground
            )

        return {
            "ok": True,
            "foreground_hwnd": foreground or None,
            "windows": bounded,
            "count": len(bounded),
            "total_count": total,
            "truncated": total > len(bounded),
            "order": "top-to-bottom z-order",
        }

    def foreground_window(self) -> dict[str, Any]:
        hwnd = self._backend.foreground_hwnd()
        if not hwnd:
            return {
                "ok": True,
                "window": None,
            }

        item = self._backend.get_window(hwnd)
        if item is None:
            return {
                "ok": True,
                "window": None,
            }

        item["foreground"] = True
        return {
            "ok": True,
            "window": item,
        }

    def activate_window(
        self,
        *,
        hwnd: int = 0,
        title: str = "",
        match: str = "contains",
        restore: bool = True,
        timeout_ms: int = 1200,
    ) -> dict[str, Any]:
        request_hash = self._request_hash(
            hwnd=hwnd,
            title=title,
            match=match,
            restore=bool(restore),
            timeout_ms=int(timeout_ms),
        )
        event_id = self.audit.new_event_id()
        operation = "desktop_activate_window"
        audit_path = "desktop://window"
        target_hwnd: int | None = None
        attempt_recorded = False

        try:
            target = self._resolve_target(
                hwnd=hwnd,
                title=title,
                match=match,
            )
            target_hwnd = int(target["hwnd"])
            audit_path = f"desktop://window/{target_hwnd}"

            self.audit.record_attempt(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                sha256_before=request_hash,
            )
            attempt_recorded = True

            previous = self.foreground_window()["window"]
            with self._lock:
                activated = self._backend.activate(
                    target_hwnd,
                    restore=bool(restore),
                    timeout_ms=timeout_ms,
                )

            current = self.foreground_window()["window"]
            if (
                not activated
                or current is None
                or int(current["hwnd"]) != target_hwnd
            ):
                current_hwnd = (
                    None
                    if current is None
                    else int(current["hwnd"])
                )
                raise WindowActivationError(
                    "Windows did not grant foreground focus to "
                    f"hwnd={target_hwnd}; current foreground is "
                    f"{current_hwnd}."
                )

            self.audit.record_success(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                bytes_written=0,
                sha256_before=request_hash,
                sha256_after=request_hash,
            )

            return {
                "ok": True,
                "hwnd": target_hwnd,
                "target": target,
                "previous_foreground": previous,
                "foreground": current,
                "audit_id": event_id,
            }
        except Exception as exc:
            if attempt_recorded:
                try:
                    self.audit.record_failure(
                        event_id=event_id,
                        operation=operation,
                        path=audit_path,
                        error=exc,
                        sha256_before=request_hash,
                    )
                except Exception:
                    pass
            return {
                "ok": False,
                "hwnd": target_hwnd,
                "error_code": type(exc).__name__,
                "error": str(exc),
                "audit_id": event_id,
            }

    def set_window_bounds(
        self,
        *,
        hwnd: int = 0,
        title: str = "",
        match: str = "contains",
        left: int,
        top: int,
        width: int,
        height: int,
        restore: bool = True,
        timeout_ms: int = 1200,
    ) -> dict[str, Any]:
        for name, value in {
            "left": left,
            "top": top,
            "width": width,
            "height": height,
        }.items():
            if not isinstance(value, int) or isinstance(value, bool):
                raise TypeError(f"{name} must be an integer.")
        if not 100 <= width <= 16384:
            raise ValueError("width must be between 100 and 16384 pixels.")
        if not 80 <= height <= 16384:
            raise ValueError("height must be between 80 and 16384 pixels.")
        if not -32768 <= left <= 32767:
            raise ValueError("left is outside the supported desktop range.")
        if not -32768 <= top <= 32767:
            raise ValueError("top is outside the supported desktop range.")

        request_hash = self._request_hash(
            hwnd=hwnd,
            title=title,
            match=match,
            left=left,
            top=top,
            width=width,
            height=height,
            restore=bool(restore),
            timeout_ms=int(timeout_ms),
        )
        event_id = self.audit.new_event_id()
        operation = "desktop_set_window_bounds"
        audit_path = "desktop://window"
        target_hwnd: int | None = None
        attempt_recorded = False

        try:
            target = self._resolve_target(
                hwnd=hwnd,
                title=title,
                match=match,
            )
            target_hwnd = int(target["hwnd"])
            audit_path = f"desktop://window/{target_hwnd}"

            self.audit.record_attempt(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                sha256_before=request_hash,
            )
            attempt_recorded = True

            with self._lock:
                applied = self._backend.set_bounds(
                    target_hwnd,
                    left=left,
                    top=top,
                    width=width,
                    height=height,
                    restore=bool(restore),
                    timeout_ms=timeout_ms,
                )

            current = self._backend.get_window(target_hwnd)
            if not applied or current is None:
                raise WindowGeometryError(
                    f"Windows did not apply bounds to hwnd={target_hwnd}."
                )

            requested = {
                "left": left,
                "top": top,
                "width": width,
                "height": height,
            }
            if any(
                abs(int(current[name]) - value) > 2
                for name, value in requested.items()
            ):
                raise WindowGeometryError(
                    "Window bounds verification failed; "
                    f"requested={requested!r}, actual="
                    f"{{'left': {current['left']}, 'top': {current['top']}, "
                    f"'width': {current['width']}, 'height': {current['height']}}}."
                )

            self.audit.record_success(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                bytes_written=0,
                sha256_before=request_hash,
                sha256_after=request_hash,
            )
            return {
                "ok": True,
                "hwnd": target_hwnd,
                "before": target,
                "requested": requested,
                "window": current,
                "audit_id": event_id,
            }
        except Exception as exc:
            if attempt_recorded:
                try:
                    self.audit.record_failure(
                        event_id=event_id,
                        operation=operation,
                        path=audit_path,
                        error=exc,
                        sha256_before=request_hash,
                    )
                except Exception:
                    pass
            return {
                "ok": False,
                "hwnd": target_hwnd,
                "error_code": type(exc).__name__,
                "error": str(exc),
                "audit_id": event_id,
            }

    def _resolve_target(
        self,
        *,
        hwnd: int,
        title: str,
        match: str,
    ) -> dict[str, Any]:
        if not isinstance(hwnd, int) or isinstance(hwnd, bool):
            raise TypeError("hwnd must be an integer.")
        if not isinstance(title, str):
            raise TypeError("title must be a string.")

        title = title.strip()
        if bool(hwnd) == bool(title):
            raise ValueError(
                "Provide exactly one selector: hwnd or title."
            )

        if hwnd:
            if hwnd <= 0:
                raise ValueError(
                    "hwnd must be a positive integer."
                )
            item = self._backend.get_window(hwnd)
            if item is None:
                raise ValueError(
                    f"Unknown or expired window handle: {hwnd}."
                )
            return item

        match = match.strip().lower()
        if match not in {"contains", "exact"}:
            raise ValueError(
                "match must be 'contains' or 'exact'."
            )

        needle = title.casefold()
        candidates = self._backend.list_windows(
            visible_only=True,
            include_untitled=False,
        )
        if match == "exact":
            matches = [
                item
                for item in candidates
                if item["title"].casefold() == needle
            ]
        else:
            matches = [
                item
                for item in candidates
                if needle in item["title"].casefold()
            ]

        if not matches:
            raise ValueError(
                f"No visible top-level window matched title={title!r}."
            )
        if len(matches) > 1:
            sample = [
                {
                    "hwnd": int(item["hwnd"]),
                    "title": item["title"],
                }
                for item in matches[:8]
            ]
            raise ValueError(
                "Window title selector is ambiguous; "
                f"matched {len(matches)} windows. "
                "Use hwnd or a more specific title. "
                f"Sample matches: {sample!r}"
            )

        return matches[0]

    @staticmethod
    def _bounded_max_results(max_results: int) -> int:
        if (
            not isinstance(max_results, int)
            or isinstance(max_results, bool)
        ):
            raise TypeError(
                "max_results must be an integer."
            )
        return max(1, min(max_results, 1000))

    @staticmethod
    def _request_hash(**values: Any) -> str:
        payload = json.dumps(
            values,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()
