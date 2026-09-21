from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import Image

from core.annotations import READ_ONLY
from core.desktop import DesktopService


def register_desktop_observation_tools(
    mcp,
    *,
    service: DesktopService | None = None,
) -> DesktopService:
    service = service or DesktopService()

    @mcp.tool(
        annotations=READ_ONLY,
    )
    def desktop_monitors(
        max_dimension: int = 1280,
    ) -> dict[str, Any]:
        """List monitor geometry and screenshot-space dimensions."""
        return service.monitors(
            max_dimension=max_dimension,
        )

    @mcp.tool(
        annotations=READ_ONLY,
    )
    def desktop_cursor_position() -> dict[str, Any]:
        """Return the current mouse cursor position in Windows pixels."""
        return service.cursor_position()

    @mcp.tool(
        annotations=READ_ONLY,
    )
    def desktop_status() -> dict[str, Any]:
        """Return desktop safety state and current cursor information."""
        return service.status()

    @mcp.tool(
        annotations=READ_ONLY,
        structured_output=False,
    )
    def desktop_screenshot(
        monitor: int = 0,
        max_dimension: int = 1280,
        output_format: str = "png",
        quality: int = 85,
    ) -> Image:
        """Capture the current desktop as a bounded image.

        monitor=0 captures the complete virtual desktop. desktop_monitors
        reports the coordinate geometry and output image dimensions.
        """
        data, image_format = service.capture(
            monitor=monitor,
            max_dimension=max_dimension,
            output_format=output_format,
            quality=quality,
        )
        return Image(
            data=data,
            format=image_format,
        )

    return service
