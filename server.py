from __future__ import annotations

from typing import Any

from mcp.server import MCPServer
from mcp.server.apps import Apps
from mcp.server.auth.provider import (
    OAuthAuthorizationServerProvider,
)
from mcp.server.auth.settings import (
    AuthSettings,
)

from core.reloadable_permissions import (
    load_reloadable_permission_manager,
)
from tools import register_all_tools, register_widget_probe_app


def create_mcp(
    *,
    auth: AuthSettings | None = None,
    auth_server_provider:
        OAuthAuthorizationServerProvider[
            Any,
            Any,
            Any,
        ]
        | None = None,
) -> MCPServer:

    permissions = (
        load_reloadable_permission_manager()
    )

    apps = Apps()
    register_widget_probe_app(apps)

    server = MCPServer(
        "Local File System",
        extensions=[apps],
        auth=auth,
        auth_server_provider=(
            auth_server_provider
        ),
    )

    register_all_tools(
        server,
        permissions,
    )

    return server


# Local stdio server.
mcp = create_mcp()


if __name__ == "__main__":
    mcp.run()