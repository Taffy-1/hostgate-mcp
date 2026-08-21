from __future__ import annotations

import asyncio
import sqlite3
from pathlib import Path

from mcp.shared.auth import (
    OAuthClientInformationFull,
)

from .database import (
    OAuthDatabaseError,
    SQLiteOAuthDatabase,
)

from .migrations import (
    OAuthMigrationError,
    migrate_database,
)

from .models import (
    RegisteredClient,
    unix_time,
)


# ============================================================
# Registry errors
# ============================================================


class OAuthClientRegistryError(
    RuntimeError
):
    """
    Raised when persistent OAuth client storage cannot
    safely complete an operation.
    """

    pass


# ============================================================
# SQLite OAuth client registry
# ============================================================


class SQLiteOAuthClientRegistry:
    """
    Persistent OAuth client registry.

    Database infrastructure and schema management are
    delegated to:

        SQLiteOAuthDatabase
        migrate_database()

    This registry owns only OAuth-client serialization
    and CRUD behavior.

    The constructor accepts either:

        - a database path
        - an existing SQLiteOAuthDatabase

    Accepting an existing database allows future OAuth
    registries, including refresh-token storage, to share
    the same database infrastructure.
    """

    def __init__(
        self,
        database_path:
            str
            | Path
            | SQLiteOAuthDatabase,
    ) -> None:

        if isinstance(
            database_path,
            SQLiteOAuthDatabase,
        ):

            database = database_path

        else:

            database = SQLiteOAuthDatabase(
                database_path
            )

        self._database = database

        # Preserve the original public attribute used by
        # existing callers/tests.
        self.database_path = (
            database.database_path
        )

        try:

            migrate_database(
                database
            )

        except (
            OAuthDatabaseError,
            OAuthMigrationError,
        ) as exc:

            raise OAuthClientRegistryError(
                "Failed to initialize OAuth "
                "client registry."
            ) from exc

    # ========================================================
    # Database access
    # ========================================================

    @property
    def database(
        self,
    ) -> SQLiteOAuthDatabase:
        """
        Shared SQLite database used by this registry.

        Exposing the database object allows other persistent
        OAuth registries to use exactly the same database
        infrastructure without reconstructing it from a
        path.
        """

        return self._database

    # ========================================================
    # Public async API
    # ========================================================

    async def save_client(
        self,
        client_info:
            OAuthClientInformationFull,
    ) -> RegisteredClient:

        if not client_info.client_id:
            raise ValueError(
                "client_id cannot be empty."
            )

        return await asyncio.to_thread(
            self._save_client_sync,
            client_info,
        )

    async def get_client(
        self,
        client_id: str,
    ) -> RegisteredClient | None:

        if not isinstance(
            client_id,
            str,
        ):
            raise TypeError(
                "client_id must be a string."
            )

        if not client_id:
            return None

        return await asyncio.to_thread(
            self._get_client_sync,
            client_id,
        )

    async def remove_client(
        self,
        client_id: str,
    ) -> bool:

        if not isinstance(
            client_id,
            str,
        ):
            raise TypeError(
                "client_id must be a string."
            )

        if not client_id:
            return False

        return await asyncio.to_thread(
            self._remove_client_sync,
            client_id,
        )

    async def count_clients(
        self,
    ) -> int:

        return await asyncio.to_thread(
            self._count_clients_sync
        )

    # ========================================================
    # Synchronous database operations
    # ========================================================

    def _save_client_sync(
        self,
        client_info:
            OAuthClientInformationFull,
    ) -> RegisteredClient:

        now = unix_time()

        # OAuthClientInformationFull is a Pydantic model.
        #
        # Persist the complete object rather than selecting
        # individual fields so future SDK metadata is not
        # silently lost.
        payload = (
            client_info.model_dump_json(
                exclude_none=False
            )
        )

        try:

            # INSERT + SELECT form one logical operation.
            #
            # The explicit transaction guarantees that the
            # registration timestamp we return belongs to
            # the state produced/observed by this operation.
            with self._database.transaction() as db:

                db.execute(
                    """
                    INSERT INTO oauth_clients (
                        client_id,
                        client_json,
                        registered_at,
                        updated_at
                    )
                    VALUES (?, ?, ?, ?)

                    ON CONFLICT(client_id)
                    DO UPDATE SET
                        client_json =
                            excluded.client_json,
                        updated_at =
                            excluded.updated_at
                    """,
                    (
                        client_info.client_id,
                        payload,
                        now,
                        now,
                    ),
                )

                row = db.execute(
                    """
                    SELECT registered_at
                    FROM oauth_clients
                    WHERE client_id = ?
                    """,
                    (
                        client_info.client_id,
                    ),
                ).fetchone()

                if row is None:
                    raise OAuthClientRegistryError(
                        "OAuth client was not stored."
                    )

                registered_at = int(
                    row["registered_at"]
                )

        except OAuthClientRegistryError:
            raise

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthClientRegistryError(
                "Failed to store OAuth client."
            ) from exc

        return RegisteredClient(
            client_info=client_info,
            registered_at=registered_at,
        )

    def _get_client_sync(
        self,
        client_id: str,
    ) -> RegisteredClient | None:

        try:

            with self._database.connection() as db:

                row = db.execute(
                    """
                    SELECT
                        client_json,
                        registered_at

                    FROM oauth_clients

                    WHERE client_id = ?
                    """,
                    (
                        client_id,
                    ),
                ).fetchone()

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthClientRegistryError(
                "Failed to load OAuth client."
            ) from exc

        if row is None:
            return None

        try:

            client_info = (
                OAuthClientInformationFull
                .model_validate_json(
                    row["client_json"]
                )
            )

        except Exception as exc:

            # Fail closed.
            #
            # Invalid persistent metadata must never be
            # interpreted as an unregistered client because
            # that could trigger unintended re-registration.
            raise OAuthClientRegistryError(
                "Stored OAuth client metadata "
                "is invalid."
            ) from exc

        if (
            client_info.client_id
            !=
            client_id
        ):
            raise OAuthClientRegistryError(
                "Stored OAuth client ID does "
                "not match database key."
            )

        return RegisteredClient(
            client_info=client_info,
            registered_at=int(
                row["registered_at"]
            ),
        )

    def _remove_client_sync(
        self,
        client_id: str,
    ) -> bool:

        try:

            with self._database.transaction() as db:

                cursor = db.execute(
                    """
                    DELETE FROM oauth_clients
                    WHERE client_id = ?
                    """,
                    (
                        client_id,
                    ),
                )

                removed = (
                    cursor.rowcount
                    >
                    0
                )

            return removed

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthClientRegistryError(
                "Failed to remove OAuth client."
            ) from exc

    def _count_clients_sync(
        self,
    ) -> int:

        try:

            with self._database.connection() as db:

                row = db.execute(
                    """
                    SELECT COUNT(*) AS count
                    FROM oauth_clients
                    """
                ).fetchone()

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthClientRegistryError(
                "Failed to count OAuth clients."
            ) from exc

        if row is None:
            return 0

        return int(
            row["count"]
        )
