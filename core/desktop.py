from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import hashlib
import json
import math
import threading
import time
from typing import Any

import mss
from PIL import Image as PILImage
import pyautogui
import pyperclip

from core.audit import (
    MutationAuditLogger,
    create_default_mutation_audit_logger,
)


class DesktopSafetyError(RuntimeError):
    pass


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
    ) -> None:
        self.audit = audit or create_default_mutation_audit_logger()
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

        elif action == "type":
            if not isinstance(text, str):
                raise TypeError("text must be a string.")
            if len(text) > 10_000:
                raise ValueError("text exceeds 10000 characters.")
            self._paste_text(text, interval=interval)

        elif action == "key":
            key = keys.strip().lower()
            if not key:
                raise ValueError("key requires keys.")
            pyautogui.press(key)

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
            pyautogui.hotkey(*parts)

        cursor = self.cursor_position()
        return {
            "ok": True,
            "action": action,
            "cursor": {
                "x": cursor["x"],
                "y": cursor["y"],
            },
            "stopped": self._stopped,
        }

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
    def _paste_text(
        text: str,
        *,
        interval: float,
    ) -> None:
        if not text:
            return

        old_clipboard: str | None
        try:
            old_clipboard = pyperclip.paste()
        except Exception:
            old_clipboard = None

        try:
            pyperclip.copy(text)
            pyautogui.hotkey("ctrl", "v")
            if interval:
                time.sleep(interval)
        finally:
            if old_clipboard is not None:
                try:
                    pyperclip.copy(old_clipboard)
                except Exception:
                    pass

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
