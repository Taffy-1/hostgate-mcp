from __future__ import annotations

from contextlib import contextmanager
import sqlite3
from pathlib import Path
from typing import Iterator, Literal


# ============================================================
# Transaction mode
# ============================================================


TransactionMode = Literal[
    "DEFERRED",
    "IMMEDIATE",
    "EXCLUSIVE",
]


# ============================================================
# Database errors
# ============================================================


class OAuthDatabaseError(
    RuntimeError
):
    """
    Base error for OAuth SQLite infrastructure.

    This error is reserved for database-infrastructure
    failures such as:

        - opening the database
        - applying required SQLite configuration
        - enabling WAL mode
        - committing or rolling back a transaction

    Normal SQL constraint errors are intentionally allowed
    to remain sqlite3.Error subclasses so higher-level
    registries can interpret them when necessary.
    """

    pass


# ============================================================
# SQLite database
# ============================================================


class SQLiteOAuthDatabase:
    """
    Shared SQLite infrastructure for persistent OAuth state.

    Responsibilities:

        - database-path normalization
        - parent-directory creation
        - SQLite connection creation
        - connection-level PRAGMA configuration
        - WAL initialization
        - explicit transaction management

    This class deliberately does NOT own:

        - table definitions
        - schema versions
        - migrations
        - OAuth client serialization
        - refresh-token business rules

    Those concerns belong to schema.py, migrations.py,
    and the individual persistent registries.

    Connections are intentionally short-lived.

    A connection should be opened, used and closed inside
    the same synchronous worker thread. Async callers should
    therefore execute complete database operations through
    asyncio.to_thread(), rather than passing live SQLite
    connections between threads.
    """

    DEFAULT_TIMEOUT_SECONDS = 5.0

    def __init__(
        self,
        database_path: str | Path,
        *,
        timeout_seconds: float = (
            DEFAULT_TIMEOUT_SECONDS
        ),
    ) -> None:

        if (
            isinstance(
                timeout_seconds,
                bool,
            )
            or
            not isinstance(
                timeout_seconds,
                (int, float),
            )
        ):
            raise TypeError(
                "timeout_seconds must be a number."
            )

        if timeout_seconds <= 0:
            raise ValueError(
                "timeout_seconds must be positive."
            )

        path = Path(
            database_path
        ).expanduser()

        self.database_path = (
            path.resolve()
        )

        self.timeout_seconds = float(
            timeout_seconds
        )

        self.busy_timeout_ms = max(
            1,
            int(
                self.timeout_seconds
                * 1000
            ),
        )

        self.database_path.parent.mkdir(
            parents=True,
            exist_ok=True,
        )

        self._initialize_database()

    # ========================================================
    # Connection creation
    # ========================================================

    def connect(
        self,
    ) -> sqlite3.Connection:
        """
        Create and configure one SQLite connection.

        isolation_level=None disables sqlite3's legacy
        implicit transaction handling.

        Transactions that require atomic multi-statement
        behavior are started explicitly through
        transaction().
        """

        connection: (
            sqlite3.Connection | None
        ) = None

        try:

            connection = sqlite3.connect(
                self.database_path,
                timeout=(
                    self.timeout_seconds
                ),
                isolation_level=None,
            )

            connection.row_factory = (
                sqlite3.Row
            )

            # Foreign-key enforcement is connection-local,
            # so it must be enabled for every connection.
            connection.execute(
                "PRAGMA foreign_keys = ON"
            )

            # Keep SQLite's busy handler aligned with the
            # timeout configured for this database.
            connection.execute(
                "PRAGMA busy_timeout = "
                f"{self.busy_timeout_ms}"
            )

            # NORMAL is a suitable durability/performance
            # tradeoff for a WAL-mode local OAuth database.
            connection.execute(
                "PRAGMA synchronous = NORMAL"
            )

            foreign_keys = (
                connection.execute(
                    "PRAGMA foreign_keys"
                ).fetchone()
            )

            if (
                foreign_keys is None
                or
                int(
                    foreign_keys[0]
                )
                != 1
            ):
                raise OAuthDatabaseError(
                    "SQLite foreign-key "
                    "enforcement could not "
                    "be enabled."
                )

            return connection

        except OAuthDatabaseError:

            if connection is not None:
                connection.close()

            raise

        except sqlite3.Error as exc:

            if connection is not None:
                connection.close()

            raise OAuthDatabaseError(
                "Failed to open OAuth database."
            ) from exc

    # ========================================================
    # Connection context
    # ========================================================

    @contextmanager
    def connection(
        self,
    ) -> Iterator[
        sqlite3.Connection
    ]:
        """
        Open one configured connection and always close it.

        This context does not implicitly start a
        transaction.
        """

        db = self.connect()

        try:
            yield db

        finally:
            db.close()

    # ========================================================
    # Explicit transactions
    # ========================================================

    @contextmanager
    def transaction(
        self,
        *,
        mode: TransactionMode = (
            "DEFERRED"
        ),
    ) -> Iterator[
        sqlite3.Connection
    ]:
        """
        Execute operations inside one explicit transaction.

        DEFERRED:
            Normal transaction. The write lock is acquired
            only when a write is actually attempted.

        IMMEDIATE:
            Acquire the SQLite write transaction at BEGIN.
            This is the preferred mode for security-sensitive
            read-modify-write operations such as refresh-token
            rotation.

        EXCLUSIVE:
            Supported for completeness, but normally not
            required by the OAuth storage layer.
        """

        if mode not in {
            "DEFERRED",
            "IMMEDIATE",
            "EXCLUSIVE",
        }:
            raise ValueError(
                "Invalid SQLite transaction mode."
            )

        with self.connection() as db:

            try:

                db.execute(
                    f"BEGIN {mode}"
                )

                yield db

            except BaseException:

                if db.in_transaction:

                    try:
                        db.rollback()

                    except sqlite3.Error as exc:

                        raise OAuthDatabaseError(
                            "Failed to roll back "
                            "OAuth database "
                            "transaction."
                        ) from exc

                raise

            else:

                try:
                    db.commit()

                except sqlite3.Error as exc:

                    if db.in_transaction:

                        try:
                            db.rollback()

                        except sqlite3.Error as rollback_exc:
                            raise (
                                OAuthDatabaseError(
                                    "OAuth database "
                                    "transaction commit "
                                    "failed and rollback "
                                    "also failed."
                                )
                            ) from rollback_exc # type: ignore

                    raise OAuthDatabaseError(
                        "Failed to commit OAuth "
                        "database transaction."
                    ) from exc

    # ========================================================
    # Persistent database configuration
    # ========================================================

    def _initialize_database(
        self,
    ) -> None:
        """
        Apply persistent database-level SQLite settings.

        WAL journal mode is persistent once successfully
        enabled, so it belongs here rather than in every
        connection setup.
        """

        try:

            with self.connection() as db:

                row = db.execute(
                    "PRAGMA journal_mode = WAL"
                ).fetchone()

        except OAuthDatabaseError:
            raise

        except sqlite3.Error as exc:
            raise OAuthDatabaseError(
                "Failed to initialize OAuth "
                "database."
            ) from exc

        if (
            row is None
            or
            str(
                row[0]
            ).lower()
            != "wal"
        ):
            raise OAuthDatabaseError(
                "OAuth database could not "
                "enter WAL journal mode."
            )
