from __future__ import annotations

import asyncio
from dataclasses import dataclass

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
)

from .models import (
    PendingAuthorization,
    RegisteredClient,
    StoredAccessToken,
    StoredAuthorizationCode,
    REFRESH_TOKEN_FAMILY_CLAIM,
    hash_secret,
    unix_time,
)


@dataclass(
    frozen=True,
    slots=True,
)
class CleanupResult:
    """
    Number of expired OAuth objects removed
    during one cleanup pass.
    """

    pending_authorizations: int = 0
    authorization_codes: int = 0
    access_tokens: int = 0

    @property
    def total(self) -> int:
        return (
            self.pending_authorizations
            + self.authorization_codes
            + self.access_tokens
        )


class MemoryOAuthStorage:
    """
    In-memory OAuth state storage.

    Security properties:

    - authorization codes are indexed by SHA-256 digest
    - access tokens are indexed by SHA-256 digest
    - pending request IDs are indexed by SHA-256 digest
    - raw bearer tokens are never stored
    - authorization codes can be consumed atomically
    - pending authorization requests can be consumed atomically
    - expired objects are rejected and removed
    - all operations are protected by one asyncio.Lock

    This storage is intentionally ephemeral.

    Restarting the process removes:
        clients
        pending authorizations
        authorization codes
        access tokens
    """

    def __init__(self) -> None:

        self._clients: dict[
            str,
            RegisteredClient,
        ] = {}

        self._pending_authorizations: dict[
            str,
            PendingAuthorization,
        ] = {}

        self._authorization_codes: dict[
            str,
            StoredAuthorizationCode,
        ] = {}

        self._access_tokens: dict[
            str,
            StoredAccessToken,
        ] = {}

        self._lock = asyncio.Lock()

    # ========================================================
    # Registered clients
    # ========================================================

    async def save_client(
        self,
        client_info: OAuthClientInformationFull,
    ) -> RegisteredClient:
        """
        Store or replace one OAuth client.
        """

        if not client_info.client_id:
            raise ValueError(
                "client_id cannot be empty."
            )

        record = RegisteredClient(
            client_info=client_info,
            registered_at=unix_time(),
        )

        async with self._lock:

            self._clients[
                client_info.client_id
            ] = record

        return record

    async def get_client(
        self,
        client_id: str,
    ) -> RegisteredClient | None:
        """
        Load a registered OAuth client.
        """

        if not isinstance(client_id, str):
            raise TypeError(
                "client_id must be a string."
            )

        if not client_id:
            return None

        async with self._lock:

            return self._clients.get(
                client_id
            )

    async def remove_client(
        self,
        client_id: str,
    ) -> bool:
        """
        Remove a registered client.

        Returns True if a record existed.
        """

        async with self._lock:

            return (
                self._clients.pop(
                    client_id,
                    None,
                )
                is not None
            )

    # ========================================================
    # Pending authorization requests
    # ========================================================

    async def save_pending_authorization(
        self,
        raw_request_id: str,
        pending: PendingAuthorization,
    ) -> None:
        """
        Store a pending authorization request.

        The supplied raw request ID must correspond to the
        request_id_hash inside PendingAuthorization.
        """

        request_hash = hash_secret(
            raw_request_id
        )

        if (
            request_hash
            != pending.request_id_hash
        ):
            raise ValueError(
                "Pending authorization request ID "
                "does not match stored hash."
            )

        async with self._lock:

            self._pending_authorizations[
                request_hash
            ] = pending

    async def get_pending_authorization(
        self,
        raw_request_id: str,
    ) -> PendingAuthorization | None:
        """
        Load a pending authorization without consuming it.

        Expired records are deleted automatically.
        """

        request_hash = hash_secret(
            raw_request_id
        )

        async with self._lock:

            pending = (
                self._pending_authorizations
                .get(request_hash)
            )

            if pending is None:
                return None

            if pending.expired():

                self._pending_authorizations.pop(
                    request_hash,
                    None,
                )

                return None

            return pending

    async def consume_pending_authorization(
        self,
        raw_request_id: str,
    ) -> PendingAuthorization | None:
        """
        Atomically consume one pending authorization.

        After a successful call the request cannot be
        consumed again.
        """

        request_hash = hash_secret(
            raw_request_id
        )

        async with self._lock:

            pending = (
                self._pending_authorizations
                .pop(
                    request_hash,
                    None,
                )
            )

            if pending is None:
                return None

            if pending.expired():
                return None

            return pending

    # ========================================================
    # Authorization codes
    # ========================================================

    async def save_authorization_code(
        self,
        code: AuthorizationCode,
    ) -> StoredAuthorizationCode:
        """
        Store an authorization code without retaining
        its raw secret value.
        """

        record = (
            StoredAuthorizationCode
            .from_sdk(code)
        )

        async with self._lock:

            self._authorization_codes[
                record.code_hash
            ] = record

        return record

    async def get_authorization_code(
        self,
        raw_code: str,
        *,
        client_id: str | None = None,
    ) -> AuthorizationCode | None:
        """
        Read an authorization code without consuming it.

        Normally Provider.load_authorization_code() uses this
        before the actual exchange occurs.
        """

        code_hash = hash_secret(
            raw_code
        )

        async with self._lock:

            record = (
                self._authorization_codes
                .get(code_hash)
            )

            if record is None:
                return None

            if record.expired():

                self._authorization_codes.pop(
                    code_hash,
                    None,
                )

                return None

            if (
                client_id is not None
                and record.client_id
                != client_id
            ):
                return None

            return record.to_sdk(
                raw_code
            )

    async def consume_authorization_code(
        self,
        raw_code: str,
        *,
        client_id: str | None = None,
    ) -> AuthorizationCode | None:
        """
        Atomically consume an authorization code.

        This is the operation the token exchange should
        ultimately use.

        Once successfully consumed, the same code cannot
        be exchanged again.
        """

        code_hash = hash_secret(
            raw_code
        )

        async with self._lock:

            record = (
                self._authorization_codes
                .get(code_hash)
            )

            if record is None:
                return None

            # Do not consume a valid code belonging to
            # another client.
            if (
                client_id is not None
                and record.client_id
                != client_id
            ):
                return None

            # From this point onward the record is consumed
            # regardless of whether it has expired.
            self._authorization_codes.pop(
                code_hash,
                None,
            )

            if record.expired():
                return None

            return record.to_sdk(
                raw_code
            )

    # ========================================================
    # Access tokens
    # ========================================================

    async def save_access_token(
        self,
        token: AccessToken,
    ) -> StoredAccessToken:
        """
        Store an access token by digest.

        The raw bearer token is not retained.
        """

        record = (
            StoredAccessToken
            .from_sdk(token)
        )

        async with self._lock:

            self._access_tokens[
                record.token_hash
            ] = record

        return record

    async def get_access_token(
        self,
        raw_token: str,
    ) -> AccessToken | None:
        """
        Resolve a bearer token.

        Expired tokens are removed automatically.
        """

        token_hash = hash_secret(
            raw_token
        )

        async with self._lock:

            record = (
                self._access_tokens
                .get(token_hash)
            )

            if record is None:
                return None

            if record.expired():

                self._access_tokens.pop(
                    token_hash,
                    None,
                )

                return None

            return record.to_sdk(
                raw_token
            )

    async def revoke_access_token(
        self,
        raw_token: str,
    ) -> bool:
        """
        Revoke one bearer token.

        Returns True if a token existed.
        """

        token_hash = hash_secret(
            raw_token
        )

        async with self._lock:

            return (
                self._access_tokens.pop(
                    token_hash,
                    None,
                )
                is not None
            )

    async def revoke_access_tokens_for_refresh_family(
        self,
        family_id: str,
    ) -> int:
        """
        Revoke every in-memory access token associated with
        one persistent refresh-token family.

        Returns the number of access tokens removed.
        """

        if not isinstance(
            family_id,
            str,
        ):
            raise TypeError(
                "family_id must be a string."
            )

        if not family_id:
            return 0

        async with self._lock:

            token_hashes = [
                token_hash

                for (
                    token_hash,
                    record,
                )
                in self._access_tokens.items()

                if (
                    record.claims
                    is not None
                    and
                    record.claims.get(
                        REFRESH_TOKEN_FAMILY_CLAIM
                    )
                    ==
                    family_id
                )
            ]

            for token_hash in token_hashes:

                self._access_tokens.pop(
                    token_hash,
                    None,
                )

            return len(
                token_hashes
            )

    # ========================================================
    # Expiration cleanup
    # ========================================================

    async def cleanup_expired(
        self,
        *,
        now: int | float | None = None,
    ) -> CleanupResult:
        """
        Delete expired ephemeral OAuth records.

        Registered clients do not currently expire.
        """

        if now is None:
            now = unix_time()

        async with self._lock:

            expired_pending = [
                key
                for key, value
                in self._pending_authorizations.items()
                if value.expired(
                    now=now
                )
            ]

            expired_codes = [
                key
                for key, value
                in self._authorization_codes.items()
                if value.expired(
                    now=now
                )
            ]

            expired_tokens = [
                key
                for key, value
                in self._access_tokens.items()
                if value.expired(
                    now=now
                )
            ]

            for key in expired_pending:
                self._pending_authorizations.pop(
                    key,
                    None,
                )

            for key in expired_codes:
                self._authorization_codes.pop(
                    key,
                    None,
                )

            for key in expired_tokens:
                self._access_tokens.pop(
                    key,
                    None,
                )

            return CleanupResult(
                pending_authorizations=len(
                    expired_pending
                ),
                authorization_codes=len(
                    expired_codes
                ),
                access_tokens=len(
                    expired_tokens
                ),
            )

    # ========================================================
    # Diagnostic information
    # ========================================================

    async def counts(
        self,
    ) -> dict[str, int]:
        """
        Return non-secret storage counts.

        Intended for tests and local diagnostics only.
        """

        async with self._lock:

            return {
                "clients": len(
                    self._clients
                ),
                "pending_authorizations": len(
                    self._pending_authorizations
                ),
                "authorization_codes": len(
                    self._authorization_codes
                ),
                "access_tokens": len(
                    self._access_tokens
                ),
            }
