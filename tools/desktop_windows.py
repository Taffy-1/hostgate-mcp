from __future__ import annotations

from typing import Any

from core.annotations import DESKTOP_INPUT, READ_ONLY
from core.windowing import DesktopWindowService


def register_desktop_window_tools(mcp, *, service: DesktopWindowService | None = None) -> DesktopWindowService:
    service = service or DesktopWindowService()

    @mcp.tool(annotations=READ_ONLY)
    def desktop_windows(visible_only: bool = True, include_untitled: bool = False, max_results: int = 200) -> dict[str, Any]:
        """List top-level desktop windows in top-to-bottom z-order."""
        return service.windows(visible_only=visible_only, include_untitled=include_untitled, max_results=max_results)

    @mcp.tool(annotations=READ_ONLY)
    def desktop_foreground_window() -> dict[str, Any]:
        """Return metadata for the current foreground top-level window."""
        return service.foreground_window()

    @mcp.tool(annotations=DESKTOP_INPUT)
    def desktop_activate_window(hwnd: int = 0, title: str = "", match: str = "contains", restore: bool = True, timeout_ms: int = 1200) -> dict[str, Any]:
        """Activate exactly one top-level window and verify foreground focus."""
        return service.activate_window(hwnd=hwnd, title=title, match=match, restore=restore, timeout_ms=timeout_ms)

    @mcp.tool(annotations=DESKTOP_INPUT)
    def desktop_set_window_bounds(
        left: int,
        top: int,
        width: int,
        height: int,
        hwnd: int = 0,
        title: str = "",
        match: str = "contains",
        restore: bool = True,
        timeout_ms: int = 1200,
    ) -> dict[str, Any]:
        """Set and verify one top-level window's outer bounds in Windows pixels."""
        return service.set_window_bounds(
            hwnd=hwnd,
            title=title,
            match=match,
            left=left,
            top=top,
            width=width,
            height=height,
            restore=restore,
            timeout_ms=timeout_ms,
        )

    return service
