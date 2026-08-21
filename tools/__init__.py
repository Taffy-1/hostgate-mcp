from importlib.util import find_spec

from core.permissions import PermissionManager

from .navigation import register_navigation_tools
from .text import register_text_tools
from .search import register_search_tools
from .tabular import register_tabular_tools
from .write import register_write_tools
from .file_ops import register_file_operation_tools
from .exec_tools import register_exec_tools


def register_all_tools(
    mcp,
    permissions: PermissionManager,
) -> None:
    """Register core tools and any installed optional format tools.

    Optional tool families are intentionally dependency-driven so the
    default HostGate installation does not require heavyweight readers
    such as PyTorch.
    """

    register_navigation_tools(mcp, permissions)
    register_text_tools(mcp, permissions)
    register_search_tools(mcp, permissions)
    register_tabular_tools(mcp, permissions)
    register_write_tools(mcp, permissions)
    register_file_operation_tools(mcp, permissions)
    register_exec_tools(mcp, permissions)

    if find_spec("pypdf") is not None:
        from .pdf import register_pdf_tools
        register_pdf_tools(mcp, permissions)

    if find_spec("PIL") is not None:
        from .images import register_image_tools
        register_image_tools(mcp, permissions)

    if find_spec("torch") is not None:
        from .pytorch import register_pytorch_tools
        register_pytorch_tools(mcp, permissions)
