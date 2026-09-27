from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import hashlib
import json
import math
import threading
from typing import Any, Callable

import mss
from PIL import Image as PILImage
import pyautogui

from core.audit import (
    MutationAuditLogger,
    create_default_mutation_audit_logger,
)
from core.focused_text import (
    FocusedTextError,
    FocusedValueBackend,
    PywinautoFocusedValueBackend,
)
from core.keyboard_input import (
    KeyboardBackend,
    create_keyboard_backend,
)


class DesktopSafetyError(RuntimeError):
    pass


def _win32_foreground_hwnd() -> int:
    try:
        import ctypes

        hwnd = ctypes.windll.user32.GetForegroundWindow()
    except Exception as exc:
        raise DesktopSafetyError(
            f"Unable to read the foreground window: {exc}"
        ) from exc
    return int(hwnd or 0)


@dataclass(frozen=True, slots=True)
class ScreenGeometry:
    index: int
    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height


def _capture_size(
    width: int,
    height: int,
    max_dimension: int,
) -> tuple[int, int]:
    max_dimension = max(320, min(int(max_dimension), 4096))
    if width <= max_dimension and height <= max_dimension:
        return width, height
    scale = max_dimension / max(width, height)
    return (
        max(1, math.floor(width * scale)),
        max(1, math.floor(height * scale)),
    )


class DesktopService:
    """Windows desktop observation and bounded input control."""

    def __init__(
        self,
        audit: MutationAuditLogger | None = None,
        keyboard_backend: KeyboardBackend | None = None,
        focused_value_backend: FocusedValueBackend | None = None,
        foreground_hwnd_getter: Callable[[], int] | None = None,
    ) -> None:
        self.audit = audit or create_default_mutation_audit_logger()
        self.keyboard_backend = keyboard_backend or create_keyboard_backend()
        self.focused_value_backend = (
            focused_value_backend or PywinautoFocusedValueBackend()
        )
        self.foreground_hwnd_getter = (
            foreground_hwnd_getter or _win32_foreground_hwnd
        )
        self._lock = threading.RLock()
        self._stopped = False
        self._stop_reason: str | None = None

        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.04

    def monitors(
        self,
        *,
        max_dimension: int = 1280,
    ) -> dict[str, Any]:
        with mss.mss() as sct:
            screens = []
            for index, item in enumerate(sct.monitors):
                width = int(item["width"])
                height = int(item["height"])
                capture_width, capture_height = _capture_size(
                    width,
                    height,
                    max_dimension,
                )
                screens.append(
                    {
                        "index": index,
                        "left": int(item["left"]),
                        "top": int(item["top"]),
                        "width": width,
                        "height": height,
                        "right": int(item["left"]) + width,
                        "bottom": int(item["top"]) + height,
                        "capture_width": capture_width,
                        "capture_height": capture_height,
                        "virtual_desktop": index == 0,
                    }
                )

        return {
            "ok": True,
            "monitors": screens,
            "coordinate_rule": (
                "monitor 0 is the virtual desktop; x/y are monitor-local. "
                "Provide source_width/source_height when using coordinates "
                "from a downscaled screenshot."
            ),
        }

    def cursor_position(self) -> dict[str, Any]:
        point = pyautogui.position()
        return {
            "ok": True,
            "x": int(point.x),
            "y": int(point.y),
        }

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "stopped": self._stopped,
            "stop_reason": self._stop_reason,
            "cursor": self.cursor_position(),
            "pyautogui_failsafe": bool(pyautogui.FAILSAFE),
            "keyboard_backend": self.keyboard_backend.name,
            "keyboard_backend_diagnostic": self.keyboard_backend.diagnostic,
            "focused_value_backend": self.focused_value_backend.name,
            "focused_value_backend_diagnostic": self.focused_value_backend.diagnostic,
        }

    def capture(
        self,
        *,
        monitor: int = 0,
        max_dimension: int = 1280,
        output_format: str = "png",
        quality: int = 85,
    ) -> tuple[bytes, str]:
        output_format = output_format.strip().lower()
        if output_format not in {"png", "jpeg"}:
            raise ValueError("output_format must be 'png' or 'jpeg'.")

        with mss.mss() as sct:
            geometry = self._geometry_from_mss(sct, monitor)
            shot = sct.grab(
                {
                    "left": geometry.left,
                    "top": geometry.top,
                    "width": geometry.width,
                    "height": geometry.height,
                }
            )

        image = PILImage.frombytes(
            "RGB",
            shot.size,
            shot.rgb,
        )
        target = _capture_size(
            image.width,
            image.height,
            max_dimension,
        )
        if target != image.size:
            image = image.resize(
                target,
                PILImage.Resampling.LANCZOS,
            )

        buffer = BytesIO()
        if output_format == "jpeg":
            image.save(
                buffer,
                format="JPEG",
                quality=max(40, min(int(quality), 95)),
                optimize=True,
            )
        else:
            image.save(
                buffer,
                format="PNG",
                optimize=True,
            )
        return buffer.getvalue(), output_format

    def control(
        self,
        *,
        action: str,
        monitor: int = 0,
        x: int | None = None,
        y: int | None = None,
        end_x: int | None = None,
        end_y: int | None = None,
        source_width: int = 0,
        source_height: int = 0,
        button: str = "left",
        clicks: int = 1,
        amount: int = 0,
        text: str = "",
        keys: str = "",
        duration_ms: int = 0,
        interval_ms: int = 0,
        expected_foreground_hwnd: int = 0,
        expected_focused_automation_id: str = "",
        expected_focused_class_name: str = "",
    ) -> dict[str, Any]:
        action = action.strip().lower()
        allowed = {
            "move",
            "click",
            "double_click",
            "right_click",
            "middle_click",
            "mouse_down",
            "mouse_up",
            "drag",
            "scroll",
            "type",
            "set_value",
            "key",
            "hotkey",
            "stop",
            "clear_stop",
        }
        if action not in allowed:
            raise ValueError(
                "Unsupported action: " + action
            )

        request_hash = self._request_hash(
            action=action,
            monitor=monitor,
            x=x,
            y=y,
            end_x=end_x,
            end_y=end_y,
            source_width=source_width,
            source_height=source_height,
            button=button,
            clicks=clicks,
            amount=amount,
            text=text,
            keys=keys,
            duration_ms=duration_ms,
            interval_ms=interval_ms,
            expected_foreground_hwnd=expected_foreground_hwnd,
            expected_focused_automation_id=expected_focused_automation_id,
            expected_focused_class_name=expected_focused_class_name,
        )
        event_id = self.audit.new_event_id()
        operation = f"desktop_control:{action}"

        try:
            self.audit.record_attempt(
                event_id=event_id,
                operation=operation,
                path="desktop://input",
                sha256_before=request_hash,
            )
            with self._lock:
                result = self._execute(
                    action=action,
                    monitor=monitor,
                    x=x,
                    y=y,
                    end_x=end_x,
                    end_y=end_y,
                    source_width=source_width,
                    source_height=source_height,
                    button=button,
                    clicks=clicks,
                    amount=amount,
                    text=text,
                    keys=keys,
                    duration_ms=duration_ms,
                    interval_ms=interval_ms,
                    expected_foreground_hwnd=expected_foreground_hwnd,
                    expected_focused_automation_id=expected_focused_automation_id,
                    expected_focused_class_name=expected_focused_class_name,
                )

            self.audit.record_success(
                event_id=event_id,
                operation=operation,
                path="desktop://input",
                bytes_written=0,
                sha256_before=request_hash,
                sha256_after=request_hash,
            )
            result["audit_id"] = event_id
            return result
        except Exception as exc:
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=operation,
                    path="desktop://input",
                    error=exc,
                    sha256_before=request_hash,
                )
            except Exception:
                pass
            return {
                "ok": False,
                "action": action,
                "error_code": type(exc).__name__,
                "error": str(exc),
                "audit_id": event_id,
            }

    def _execute(
        self,
        *,
        action: str,
        monitor: int,
        x: int | None,
        y: int | None,
        end_x: int | None,
        end_y: int | None,
        source_width: int,
        source_height: int,
        button: str,
        clicks: int,
        amount: int,
        text: str,
        keys: str,
        duration_ms: int,
        interval_ms: int,
        expected_foreground_hwnd: int,
        expected_focused_automation_id: str,
        expected_focused_class_name: str,
    ) -> dict[str, Any]:
        if action == "stop":
            self._stopped = True
            self._stop_reason = "desktop_control stop requested"
            return {
                "ok": True,
                "action": action,
                "stopped": True,
            }

        if action == "clear_stop":
            self._stopped = False
            self._stop_reason = None
            return {
                "ok": True,
                "action": action,
                "stopped": False,
            }

        if self._stopped:
            raise DesktopSafetyError(
                self._stop_reason or "Desktop input is stopped."
            )

        preconditions = self._verify_input_preconditions(
            expected_foreground_hwnd=expected_foreground_hwnd,
            expected_focused_automation_id=expected_focused_automation_id,
            expected_focused_class_name=expected_focused_class_name,
        )

        duration = max(0, min(int(duration_ms), 10_000)) / 1000
        interval = max(0, min(int(interval_ms), 1000)) / 1000

        with mss.mss() as sct:
            geometry = self._geometry_from_mss(sct, monitor)

        target: tuple[int, int] | None = None
        if x is not None or y is not None:
            if x is None or y is None:
                raise ValueError("x and y must be provided together.")
            target = self._map_coordinate(
                geometry,
                x,
                y,
                source_width=source_width,
                source_height=source_height,
            )

        if action == "move":
            self._require_target(target, action)
            pyautogui.moveTo(
                target[0],
                target[1],
                duration=duration,
            )

        elif action in {
            "click",
            "double_click",
            "right_click",
            "middle_click",
        }:
            if target is not None:
                pyautogui.moveTo(
                    target[0],
                    target[1],
                    duration=duration,
                )
            resolved_button = {
                "right_click": "right",
                "middle_click": "middle",
            }.get(action, button)
            resolved_clicks = 2 if action == "double_click" else clicks
            pyautogui.click(
                button=resolved_button,
                clicks=max(1, min(int(resolved_clicks), 3)),
                interval=0.08,
            )

        elif action in {"mouse_down", "mouse_up"}:
            if target is not None:
                pyautogui.moveTo(
                    target[0],
                    target[1],
                    duration=duration,
                )
            if action == "mouse_down":
                pyautogui.mouseDown(button=button)
            else:
                pyautogui.mouseUp(button=button)

        elif action == "drag":
            self._require_target(target, action)
            if end_x is None or end_y is None:
                raise ValueError("drag requires end_x and end_y.")
            end_target = self._map_coordinate(
                geometry,
                end_x,
                end_y,
                source_width=source_width,
                source_height=source_height,
            )
            pyautogui.moveTo(target[0], target[1])
            pyautogui.dragTo(
                end_target[0],
                end_target[1],
                duration=max(duration, 0.2),
                button=button,
            )

        elif action == "scroll":
            if target is not None:
                pyautogui.moveTo(target[0], target[1])
            amount = max(-100, min(int(amount), 100))
            if amount == 0:
                raise ValueError("scroll requires non-zero amount.")
            pyautogui.scroll(amount)

        keyboard_dispatch: dict[str, Any] | None = None

        if action in {"type", "set_value"}:
            if not isinstance(text, str):
                raise TypeError("text must be a string.")
            if len(text) > 10_000:
                raise ValueError("text exceeds 10000 characters.")

            focused_result: dict[str, Any]
            try:
                focused_result = self.focused_value_backend.set_value(
                    text,
                    require_empty=(action == "type"),
                )
            except FocusedTextError as exc:
                if action == "set_value":
                    raise
                focused_result = {
                    "applied": False,
                    "verified": False,
                    "backend": self.focused_value_backend.name,
                    "reason": "focused_value_error",
                    "error_code": type(exc).__name__,
                }

            if focused_result.get("applied"):
                keyboard_dispatch = {
                    "dispatch_status": "applied",
                    "verified": bool(
                        focused_result.get("verified")
                    ),
                    "text_backend": focused_result.get(
                        "backend",
                        self.focused_value_backend.name,
                    ),
                    "events_submitted": 0,
                    "previous_length": focused_result.get(
                        "previous_length"
                    ),
                    "new_length": focused_result.get(
                        "new_length"
                    ),
                    "focused_control": focused_result.get(
                        "control"
                    ),
                }
            elif action == "set_value":
                reason = str(
                    focused_result.get("reason")
                    or "focused_value_unavailable"
                )
                raise ValueError(
                    "Focused control cannot be set through UIA "
                    f"ValuePattern: {reason}."
                )
            else:
                sent = self.keyboard_backend.type_text(
                    text,
                    interval=interval,
                )
                keyboard_dispatch = {
                    "dispatch_status": "dispatched",
                    "verified": False,
                    "keyboard_backend": self.keyboard_backend.name,
                    "text_backend": self.keyboard_backend.name,
                    "events_submitted": sent,
                    "focused_value_reason": focused_result.get(
                        "reason"
                    ),
                }
                if focused_result.get("error_code"):
                    keyboard_dispatch[
                        "focused_value_error_code"
                    ] = focused_result["error_code"]

        elif action == "key":
            key = keys.strip().lower()
            if not key:
                raise ValueError("key requires keys.")
            parts = [
                item.strip()
                for item in key.split("+")
                if item.strip()
            ]
            if len(parts) >= 2:
                raise ValueError(
                    "key accepts exactly one key; use action='hotkey' "
                    "with '+'-separated keys for combinations, for example "
                    "keys='ctrl+t'."
                )
            sent = self.keyboard_backend.press_key(key)
            keyboard_dispatch = {
                "dispatch_status": "dispatched",
                "verified": False,
                "keyboard_backend": self.keyboard_backend.name,
                "events_submitted": sent,
            }

        elif action == "hotkey":
            parts = [
                item.strip().lower()
                for item in keys.split("+")
                if item.strip()
            ]
            if len(parts) < 2 or len(parts) > 5:
                raise ValueError(
                    "hotkey requires 2..5 '+'-separated keys."
                )
            sent = self.keyboard_backend.hotkey(parts)
            keyboard_dispatch = {
                "dispatch_status": "dispatched",
                "verified": False,
                "keyboard_backend": self.keyboard_backend.name,
                "events_submitted": sent,
            }

        cursor = self.cursor_position()
        result: dict[str, Any] = {
            "ok": True,
            "action": action,
            "cursor": {
                "x": cursor["x"],
                "y": cursor["y"],
            },
            "stopped": self._stopped,
        }
        if keyboard_dispatch is not None:
            result.update(keyboard_dispatch)
        if preconditions:
            result["preconditions"] = preconditions
        return result

    def _verify_input_preconditions(
        self,
        *,
        expected_foreground_hwnd: int,
        expected_focused_automation_id: str,
        expected_focused_class_name: str,
    ) -> dict[str, Any]:
        verified: dict[str, Any] = {}

        if isinstance(expected_foreground_hwnd, bool):
            raise TypeError(
                "expected_foreground_hwnd must be an integer."
            )
        expected_hwnd = int(expected_foreground_hwnd)
        if expected_hwnd < 0:
            raise ValueError(
                "expected_foreground_hwnd must be >= 0."
            )
        if expected_hwnd:
            actual_hwnd = int(self.foreground_hwnd_getter() or 0)
            if actual_hwnd != expected_hwnd:
                raise DesktopSafetyError(
                    "Foreground window precondition failed: "
                    f"expected hwnd {expected_hwnd}, "
                    f"actual {actual_hwnd or 'none'}."
                )
            verified["foreground_hwnd"] = actual_hwnd

        if not isinstance(expected_focused_automation_id, str):
            raise TypeError(
                "expected_focused_automation_id must be a string."
            )
        if not isinstance(expected_focused_class_name, str):
            raise TypeError(
                "expected_focused_class_name must be a string."
            )

        automation_id = expected_focused_automation_id.strip()
        class_name = expected_focused_class_name.strip()
        if automation_id or class_name:
            try:
                focused = self.focused_value_backend.focused_control()
            except FocusedTextError as exc:
                raise DesktopSafetyError(
                    "Focused control precondition could not be verified: "
                    f"{exc}"
                ) from exc

            control = focused.get("control")
            if (
                not focused.get("available")
                or not isinstance(control, dict)
            ):
                reason = str(
                    focused.get("reason")
                    or "focused_control_unavailable"
                )
                raise DesktopSafetyError(
                    "Focused control precondition failed: "
                    f"{reason}."
                )

            actual_automation_id = str(
                control.get("automation_id") or ""
            )
            actual_class_name = str(
                control.get("class_name") or ""
            )
            if (
                automation_id
                and actual_automation_id != automation_id
            ):
                raise DesktopSafetyError(
                    "Focused control precondition failed: "
                    "automation_id mismatch; "
                    f"expected {automation_id!r}, "
                    f"actual {actual_automation_id!r}."
                )
            if (
                class_name
                and actual_class_name.casefold()
                != class_name.casefold()
            ):
                raise DesktopSafetyError(
                    "Focused control precondition failed: "
                    "class_name mismatch; "
                    f"expected {class_name!r}, "
                    f"actual {actual_class_name!r}."
                )
            verified["focused_control"] = control

        return verified

    @staticmethod
    def _require_target(
        target: tuple[int, int] | None,
        action: str,
    ) -> None:
        if target is None:
            raise ValueError(
                f"{action} requires x and y."
            )

    @staticmethod
    def _geometry_from_mss(
        sct: mss.mss,
        monitor: int,
    ) -> ScreenGeometry:
        if not isinstance(monitor, int) or isinstance(monitor, bool):
            raise TypeError("monitor must be an integer.")
        if monitor < 0 or monitor >= len(sct.monitors):
            raise ValueError(
                f"Unknown monitor {monitor}; valid range is "
                f"0..{len(sct.monitors) - 1}."
            )
        item = sct.monitors[monitor]
        return ScreenGeometry(
            index=monitor,
            left=int(item["left"]),
            top=int(item["top"]),
            width=int(item["width"]),
            height=int(item["height"]),
        )

    @staticmethod
    def _map_coordinate(
        geometry: ScreenGeometry,
        x: int,
        y: int,
        *,
        source_width: int,
        source_height: int,
    ) -> tuple[int, int]:
        source_width = int(source_width)
        source_height = int(source_height)
        if bool(source_width) != bool(source_height):
            raise ValueError(
                "source_width and source_height must both be zero "
                "or both be positive."
            )

        x = int(x)
        y = int(y)
        if source_width > 0:
            if not (
                0 <= x < source_width
                and 0 <= y < source_height
            ):
                raise ValueError(
                    "Coordinate lies outside the source image."
                )
            local_x = math.floor(
                x * geometry.width / source_width
            )
            local_y = math.floor(
                y * geometry.height / source_height
            )
        else:
            if not (
                0 <= x < geometry.width
                and 0 <= y < geometry.height
            ):
                raise ValueError(
                    "Coordinate lies outside the selected monitor."
                )
            local_x = x
            local_y = y

        return (
            geometry.left + local_x,
            geometry.top + local_y,
        )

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
