from __future__ import annotations

from typing import Any

from core.annotations import DESKTOP_INPUT, READ_ONLY
from core.desktop_ui import DesktopUIService


def register_desktop_ui_tools(
    mcp,
    *,
    service: DesktopUIService | None = None,
) -> DesktopUIService:
    service = service or DesktopUIService()

    @mcp.tool(annotations=READ_ONLY)
    def desktop_ui_tree(
        hwnd: int,
        max_depth: int = 4,
        max_nodes: int = 300,
    ) -> dict[str, Any]:
        """Return a bounded Windows UI Automation control tree for one window."""
        return service.tree(hwnd=hwnd, max_depth=max_depth, max_nodes=max_nodes)

    @mcp.tool(annotations=READ_ONLY)
    def desktop_find_controls(
        hwnd: int,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
        max_results: int = 50,
    ) -> dict[str, Any]:
        """Find bounded UIA controls inside one top-level window."""
        return service.find_controls(
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
            max_results=max_results,
        )

    @mcp.tool(annotations=DESKTOP_INPUT)
    def desktop_invoke_control(
        hwnd: int,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
    ) -> dict[str, Any]:
        """Invoke exactly one UIA control; ambiguous selectors fail closed."""
        return service.invoke_control(
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
        )

    @mcp.tool(annotations=DESKTOP_INPUT)
    def desktop_set_value(
        hwnd: int,
        value: str,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
    ) -> dict[str, Any]:
        """Set one UIA Value-pattern control without pixel input fallback."""
        return service.set_value(
            hwnd=hwnd,
            value=value,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
        )

    return service
