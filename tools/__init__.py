from core.permissions import PermissionManager

from .navigation import register_navigation_tools
from .text import register_text_tools
from .search import register_search_tools
from .tabular import register_tabular_tools
from .pdf import register_pdf_tools
from .images import register_image_tools
from .desktop_observe import register_desktop_observation_tools
from .desktop_control import register_desktop_control_tools
from .desktop_windows import register_desktop_window_tools
from .desktop_ui import register_desktop_ui_tools
from .pytorch import register_pytorch_tools
from .write import register_write_tools
from .file_ops import register_file_operation_tools
from .exec_tools import register_exec_tools
from .agent import register_agent_tools
from .widget_probe import register_widget_probe_app, register_widget_probe_tools


def register_all_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    register_navigation_tools(
        mcp,
        permissions,
    )

    register_text_tools(
        mcp,
        permissions,
    )

    register_search_tools(
        mcp,
        permissions,
    )

    register_tabular_tools(
        mcp,
        permissions,
    )

    register_pdf_tools(
        mcp,
        permissions,
    )

    register_image_tools(
        mcp,
        permissions,
    )

    desktop_service = register_desktop_observation_tools(
        mcp,
    )

    register_desktop_control_tools(
        mcp,
        service=desktop_service,
    )

    register_desktop_window_tools(
        mcp,
    )

    register_desktop_ui_tools(
        mcp,
    )

    register_pytorch_tools(
        mcp,
        permissions,
    )

    register_write_tools(
        mcp,
        permissions,
    )

    register_file_operation_tools(
        mcp,
        permissions,
    )

    register_exec_tools(
        mcp,
        permissions,
    )

    register_agent_tools(
        mcp,
        permissions,
    )

    register_widget_probe_tools(
        mcp,
    )
