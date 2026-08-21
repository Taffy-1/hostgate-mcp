from __future__ import annotations

import asyncio
import json
import sqlite3

from mcp.server.auth.provider import (
    AccessToken,
)

from .database import (
    SQLiteOAuthDatabase,
)

from .models import (
    REFRESH_TOKEN_FAMILY_CLAIM,
    StoredAccessToken,
    hash_secret,
    unix_time,
)


class AccessTokenRegistryError(
    RuntimeError
):
    """
    Raised when persistent access-token state cannot be
    safely stored or decoded.
    """


class SQLiteOAuthAccessTokenRegistry:
    """
    Persistent opaque access-token registry.

    Security properties:

    - bearer token plaintext is never persisted
    - only SHA-256 token hashes are stored
    - expired access tokens are rejected and removed
    - tokens linked to a revoked refresh family are rejected
    - family cleanup is supported by refresh_family_id
    """

    def __init__(
        self,
        database: SQLiteOAuthDatabase,
    ) -> None:

        self.database = database


    async def save_access_token(
        self,
        token: AccessToken,
    ) -> StoredAccessToken:

        return await asyncio.to_thread(
            self._save_access_token_sync,
            token,
        )


    def _save_access_token_sync(
        self,
        token: AccessToken,
    ) -> StoredAccessToken:

        if not token.token:
            raise AccessTokenRegistryError(
                "Access token cannot be empty."
            )

        if not token.client_id:
            raise AccessTokenRegistryError(
                "Access token client_id "
                "cannot be empty."
            )

        if not token.scopes:
            raise AccessTokenRegistryError(
                "Access token must contain "
                "at least one scope."
            )

        if token.expires_at is None:
            raise AccessTokenRegistryError(
                "Persistent access tokens "
                "must have an expiration."
            )

        if not token.resource:
            raise AccessTokenRegistryError(
                "Persistent access tokens "
                "must be resource-bound."
            )

        now = unix_time()

        if token.expires_at <= now:
            raise AccessTokenRegistryError(
                "Cannot persist an already "
                "expired access token."
            )

        claims = dict(
            token.claims
            or {}
        )

        family_id = claims.get(
            REFRESH_TOKEN_FAMILY_CLAIM
        )

        if family_id is not None:

            if (
                not isinstance(
                    family_id,
                    str,
                )
                or
                not family_id
            ):
                raise AccessTokenRegistryError(
                    "Invalid refresh-token "
                    "family claim."
                )

        try:
            scopes_json = json.dumps(
                list(
                    token.scopes
                ),
                separators=(
                    ",",
                    ":",
                ),
            )

            claims_json = json.dumps(
                claims,
                separators=(
                    ",",
                    ":",
                ),
                sort_keys=True,
            )

        except (
            TypeError,
            ValueError,
        ) as exc:
            raise AccessTokenRegistryError(
                "Access-token metadata is "
                "not JSON serializable."
            ) from exc

        token_hash = hash_secret(
            token.token
        )

        record = StoredAccessToken.from_sdk(
            token
        )

        try:

            with self.database.connection() as db:

                db.execute(
                    "BEGIN IMMEDIATE"
                )

                db.execute(
                    """
                    INSERT INTO access_tokens (
                        token_hash,
                        client_id,
                        scopes_json,
                        expires_at,
                        resource,
                        subject,
                        claims_json,
                        created_at,
                        refresh_family_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        token_hash,
                        token.client_id,
                        scopes_json,
                        int(
                            token.expires_at
                        ),
                        str(
                            token.resource
                        ),
                        token.subject,
                        claims_json,
                        now,
                        family_id,
                    ),
                )

                db.commit()

        except sqlite3.IntegrityError as exc:
            raise AccessTokenRegistryError(
                "Access token could not be "
                "persisted because its state "
                "violates the OAuth database "
                "constraints."
            ) from exc

        return record


    async def load_access_token(
        self,
        raw_token: str,
    ) -> AccessToken | None:

        return await asyncio.to_thread(
            self._load_access_token_sync,
            raw_token,
        )


    def _load_access_token_sync(
        self,
        raw_token: str,
    ) -> AccessToken | None:

        if not raw_token:
            return None

        token_hash = hash_secret(
            raw_token
        )

        now = unix_time()

        with self.database.connection() as db:

            row = db.execute(
                """
                SELECT
                    a.client_id,
                    a.scopes_json,
                    a.expires_at,
                    a.resource,
                    a.subject,
                    a.claims_json,
                    a.refresh_family_id,
                    f.revoked_at AS family_revoked_at,
                    f.expires_at AS family_expires_at

                FROM access_tokens AS a

                LEFT JOIN refresh_token_families AS f
                    ON f.family_id
                    =
                    a.refresh_family_id

                WHERE a.token_hash = ?
                """,
                (
                    token_hash,
                ),
            ).fetchone()

            if row is None:
                return None

            if (
                row["expires_at"]
                <=
                now
            ):
                db.execute(
                    """
                    DELETE FROM access_tokens
                    WHERE token_hash = ?
                    """,
                    (
                        token_hash,
                    ),
                )
                db.commit()
                return None

            family_id = row[
                "refresh_family_id"
            ]

            if family_id is not None:

                # A family-linked access token must never
                # outlive or bypass the authoritative family.
                if (
                    row["family_revoked_at"]
                    is not None
                    or
                    row["family_expires_at"]
                    is None
                    or
                    row["family_expires_at"]
                    <=
                    now
                ):
                    db.execute(
                        """
                        DELETE FROM access_tokens
                        WHERE token_hash = ?
                        """,
                        (
                            token_hash,
                        ),
                    )
                    db.commit()
                    return None

            try:
                scopes = json.loads(
                    row["scopes_json"]
                )

                claims = json.loads(
                    row["claims_json"]
                )

            except (
                TypeError,
                ValueError,
                json.JSONDecodeError,
            ) as exc:
                raise AccessTokenRegistryError(
                    "Stored access-token "
                    "metadata is malformed."
                ) from exc

            if (
                not isinstance(
                    scopes,
                    list,
                )
                or
                not all(
                    isinstance(
                        scope,
                        str,
                    )
                    for scope in scopes
                )
            ):
                raise AccessTokenRegistryError(
                    "Stored access-token "
                    "scopes are malformed."
                )

            if not isinstance(
                claims,
                dict,
            ):
                raise AccessTokenRegistryError(
                    "Stored access-token "
                    "claims are malformed."
                )

            return AccessToken(
                token=raw_token,
                client_id=(
                    row["client_id"]
                ),
                scopes=scopes,
                expires_at=(
                    row["expires_at"]
                ),
                resource=(
                    row["resource"]
                ),
                subject=(
                    row["subject"]
                ),
                claims=claims,
            )


    async def revoke_access_token(
        self,
        raw_token: str,
    ) -> bool:

        return await asyncio.to_thread(
            self._revoke_access_token_sync,
            raw_token,
        )


    def _revoke_access_token_sync(
        self,
        raw_token: str,
    ) -> bool:

        if not raw_token:
            return False

        token_hash = hash_secret(
            raw_token
        )

        with self.database.connection() as db:

            cursor = db.execute(
                """
                DELETE FROM access_tokens
                WHERE token_hash = ?
                """,
                (
                    token_hash,
                ),
            )

            db.commit()

            return (
                cursor.rowcount
                >
                0
            )


    async def revoke_access_tokens_for_refresh_family(
        self,
        family_id: str,
    ) -> int:

        return await asyncio.to_thread(
            self._revoke_access_tokens_for_refresh_family_sync,
            family_id,
        )


    def _revoke_access_tokens_for_refresh_family_sync(
        self,
        family_id: str,
    ) -> int:

        if not family_id:
            return 0

        with self.database.connection() as db:

            cursor = db.execute(
                """
                DELETE FROM access_tokens
                WHERE refresh_family_id = ?
                """,
                (
                    family_id,
                ),
            )

            db.commit()

            return int(
                cursor.rowcount
            )


    async def purge_expired_access_tokens(
        self,
        *,
        now: int | float | None = None,
    ) -> int:

        return await asyncio.to_thread(
            self._purge_expired_access_tokens_sync,
            now,
        )


    def _purge_expired_access_tokens_sync(
        self,
        now: int | float | None = None,
    ) -> int:

        if now is None:
            now = unix_time()

        with self.database.connection() as db:

            cursor = db.execute(
                """
                DELETE FROM access_tokens
                WHERE expires_at <= ?
                """,
                (
                    now,
                ),
            )

            db.commit()

            return int(
                cursor.rowcount
            )


    async def count_access_tokens(
        self,
    ) -> int:

        return await asyncio.to_thread(
            self._count_access_tokens_sync
        )


    def _count_access_tokens_sync(
        self,
    ) -> int:

        with self.database.connection() as db:

            row = db.execute(
                """
                SELECT COUNT(*) AS count
                FROM access_tokens
                """
            ).fetchone()

        if row is None:
            return 0

        return int(
            row["count"]
        )
