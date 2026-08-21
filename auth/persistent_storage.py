from __future__ import annotations

from mcp.server.auth.provider import (
    AccessToken,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
)

from .access_token_registry import (
    SQLiteOAuthAccessTokenRegistry,
)
from .client_registry import (
    SQLiteOAuthClientRegistry,
)
from .models import (
    RegisteredClient,
    StoredAccessToken,
)
from .refresh_token_registry import (
    SQLiteOAuthRefreshTokenRegistry,
)
from .storage import (
    CleanupResult,
    MemoryOAuthStorage,
)


class PersistentClientOAuthStorage(
    MemoryOAuthStorage
):
    """
    Hybrid OAuth storage.

    Persistent:
        Registered OAuth clients
        Access tokens
        Refresh-token families/tokens

    Ephemeral:
        Pending authorizations
        Authorization codes

    Raw access-token and refresh-token bearer secrets are
    never persisted; SQLite stores only SHA-256 digests.
    """

    def __init__(
        self,
        *,
        client_registry:
            SQLiteOAuthClientRegistry,
        refresh_token_registry:
            SQLiteOAuthRefreshTokenRegistry,
        access_token_registry:
            SQLiteOAuthAccessTokenRegistry,
    ) -> None:

        super().__init__()

        self._client_registry = (
            client_registry
        )

        self._refresh_token_registry = (
            refresh_token_registry
        )

        self._access_token_registry = (
            access_token_registry
        )


    @property
    def refresh_token_registry(
        self,
    ) -> SQLiteOAuthRefreshTokenRegistry:

        return (
            self._refresh_token_registry
        )


    @property
    def access_token_registry(
        self,
    ) -> SQLiteOAuthAccessTokenRegistry:

        return (
            self._access_token_registry
        )


    # ========================================================
    # Registered clients
    # ========================================================


    async def save_client(
        self,
        client_info:
            OAuthClientInformationFull,
    ) -> RegisteredClient:

        return await (
            self._client_registry
            .save_client(
                client_info
            )
        )


    async def get_client(
        self,
        client_id: str,
    ) -> RegisteredClient | None:

        return await (
            self._client_registry
            .get_client(
                client_id
            )
        )


    async def remove_client(
        self,
        client_id: str,
    ) -> bool:

        return await (
            self._client_registry
            .remove_client(
                client_id
            )
        )


    # ========================================================
    # Persistent access tokens
    # ========================================================


    async def save_access_token(
        self,
        token: AccessToken,
    ) -> StoredAccessToken:

        return await (
            self._access_token_registry
            .save_access_token(
                token
            )
        )


    async def get_access_token(
        self,
        raw_token: str,
    ) -> AccessToken | None:

        return await (
            self._access_token_registry
            .load_access_token(
                raw_token
            )
        )


    async def revoke_access_token(
        self,
        raw_token: str,
    ) -> bool:

        return await (
            self._access_token_registry
            .revoke_access_token(
                raw_token
            )
        )


    async def revoke_access_tokens_for_refresh_family(
        self,
        family_id: str,
    ) -> int:

        return await (
            self._access_token_registry
            .revoke_access_tokens_for_refresh_family(
                family_id
            )
        )


    # ========================================================
    # Expiration cleanup
    # ========================================================


    async def cleanup_expired(
        self,
        *,
        now: int | float | None = None,
    ) -> CleanupResult:

        # Pending authorizations and authorization codes
        # remain ephemeral and are cleaned by the base
        # in-memory implementation.
        memory_result = await (
            super()
            .cleanup_expired(
                now=now
            )
        )

        persistent_access_tokens = await (
            self._access_token_registry
            .purge_expired_access_tokens(
                now=now
            )
        )

        return CleanupResult(
            pending_authorizations=(
                memory_result
                .pending_authorizations
            ),
            authorization_codes=(
                memory_result
                .authorization_codes
            ),
            access_tokens=(
                memory_result.access_tokens
                +
                persistent_access_tokens
            ),
        )


    # ========================================================
    # Diagnostic information
    # ========================================================


    async def counts(
        self,
    ) -> dict[str, int]:

        memory_counts = await (
            super().counts()
        )

        memory_counts["clients"] = (
            await self._client_registry
            .count_clients()
        )

        memory_counts["access_tokens"] = (
            await self._access_token_registry
            .count_access_tokens()
        )

        return memory_counts
