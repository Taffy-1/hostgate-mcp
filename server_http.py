from urllib.parse import urlparse

from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import (
    TransportSecuritySettings,
)

from auth import (
    LocalOAuthProvider,
    PersistentClientOAuthStorage,
    SQLiteOAuthAccessTokenRegistry,
    SQLiteOAuthClientRegistry,
    SQLiteOAuthRefreshTokenRegistry,
    migrate_database,
    register_consent_routes,
)
from auth.database import SQLiteOAuthDatabase
from core.constants import OAUTH_DATABASE
from core.oauth_config import load_oauth_config
from core.secrets import get_owner_password_hash
from server import create_mcp


oauth_settings = load_oauth_config()

oauth_database = SQLiteOAuthDatabase(
    OAUTH_DATABASE
)

# 自动把生产数据库升级/校验到当前 schema。
migrate_database(
    oauth_database
)

client_registry = SQLiteOAuthClientRegistry(
    oauth_database
)

refresh_token_registry = (
    SQLiteOAuthRefreshTokenRegistry(
        oauth_database
    )
)

access_token_registry = (
    SQLiteOAuthAccessTokenRegistry(
        oauth_database
    )
)

storage = PersistentClientOAuthStorage(
    client_registry=client_registry,
    refresh_token_registry=refresh_token_registry,
    access_token_registry=access_token_registry,
)

provider = LocalOAuthProvider(
    settings=oauth_settings,
    storage=storage,
)


auth_settings = AuthSettings.model_validate(
    {
        "issuer_url":
            oauth_settings.issuer_url,

        "resource_server_url":
            oauth_settings.resource_url,

        # MCP resource permissions only.
        #
        # offline_access must not be required to call
        # Local File MCP tools.
        "required_scopes":
            list(
                oauth_settings.scopes
            ),

        "client_registration_options": {
            "enabled": (
                oauth_settings
                .allow_dynamic_client_registration
            ),

            # OAuth authorization-server scopes.
            #
            # This includes offline_access so discovery
            # metadata and DCR advertise persistent
            # refresh-token capability.
            "valid_scopes":
                oauth_settings
                .authorization_scopes,

            "default_scopes":
                oauth_settings
                .authorization_scopes,
        },

        "revocation_options": {
            "enabled": True,
        },
    }
)


mcp = create_mcp(
    auth=auth_settings,
    auth_server_provider=provider,
)


register_consent_routes(
    mcp,
    provider=provider,
    owner_password_hash=(
        get_owner_password_hash()
    ),
)


parsed_public_url = urlparse(
    oauth_settings.public_base_url
)

public_host = parsed_public_url.hostname

if not public_host:
    raise RuntimeError(
        "OAuth public_base_url has no hostname."
    )


transport_security = (
    TransportSecuritySettings(
        enable_dns_rebinding_protection=True,

        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
            public_host,
            f"{public_host}:*",
        ],

        allowed_origins=[
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
            f"https://{public_host}",
            f"https://{public_host}:*",
        ],
    )
)


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=8000,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=transport_security,
    )
