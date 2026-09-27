from __future__ import annotations

from typing import Any

from core.annotations import DESKTOP_INPUT
from core.desktop import DesktopService


def register_desktop_control_tools(
    mcp,
    *,
    service: DesktopService | None = None,
) -> DesktopService:
    """Register the bounded, audited desktop input surface."""
    service = service or DesktopService()

    @mcp.tool(
        annotations=DESKTOP_INPUT,
    )
    def desktop_control(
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
        """Execute one bounded, audited mouse or keyboard action.

        Supported actions are move, click, double_click, right_click,
        middle_click, mouse_down, mouse_up, drag, scroll, type, set_value,
        key, hotkey, stop and clear_stop. type preserves insertion semantics:
        it uses focused UIA ValuePattern only when the current value is empty,
        otherwise it falls back to keyboard dispatch. set_value explicitly
        replaces the complete focused UIA ValuePattern value and verifies it.

        Coordinates are monitor-local. When x/y come from a downscaled
        desktop_screenshot, pass that image's source_width/source_height so
        they can be mapped back to Windows desktop pixels. monitor=0 refers to
        the complete virtual desktop.

        This tool performs at most one bounded input action per call. Mouse
        actions retain the PyAutoGUI corner failsafe; keyboard actions prefer
        native Win32 SendInput and report dispatch_status/verified separately
        because API dispatch alone cannot prove the target application handled
        the event. For fail-closed automation, pass expected_foreground_hwnd
        and/or expected_focused_automation_id / expected_focused_class_name;
        the action is rejected before dispatch if the live desktop state does
        not match. Use action='hotkey' for combinations such as ctrl+t; action
        'key' accepts one key only. stop/clear_stop provide a software stop
        state. Every attempt is written to the unified mutation audit; typed
        text is represented in the audit only through the request hash, not as
        plaintext.
        """
        return service.control(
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

    return service
