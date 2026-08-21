from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from typing import TYPE_CHECKING

from .schema import (
    ACCESS_TOKEN_SCHEMA_STATEMENTS,
    BASE_SCHEMA_STATEMENTS,
    CURRENT_SCHEMA_STATEMENTS,
    CURRENT_SCHEMA_VERSION,
    REFRESH_TOKEN_SCHEMA_STATEMENTS,
    SCHEMA_VERSION_KEY,
)

if TYPE_CHECKING:
    from .database import SQLiteOAuthDatabase


class OAuthMigrationError(
    RuntimeError
):
    """
    Raised when the OAuth SQLite database cannot be safely
    created, validated, or migrated.
    """


@dataclass(
    frozen=True,
    slots=True,
)
class MigrationResult:

    from_version: int | None

    to_version: int

    created: bool = False

    migrated: bool = False


def _table_exists(
    db: sqlite3.Connection,
    table_name: str,
) -> bool:

    row = db.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'table'
          AND name = ?
        """,
        (
            table_name,
        ),
    ).fetchone()

    return row is not None


def _index_exists(
    db: sqlite3.Connection,
    index_name: str,
) -> bool:

    row = db.execute(
        """
        SELECT 1
        FROM sqlite_master
        WHERE type = 'index'
          AND name = ?
        """,
        (
            index_name,
        ),
    ).fetchone()

    return row is not None


def _user_tables(
    db: sqlite3.Connection,
) -> set[str]:

    rows = db.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
        """
    ).fetchall()

    return {
        row[0]
        for row in rows
    }


def _read_schema_version(
    db: sqlite3.Connection,
) -> int | None:

    if not _table_exists(
        db,
        "oauth_metadata",
    ):
        return None

    row = db.execute(
        """
        SELECT value
        FROM oauth_metadata
        WHERE key = ?
        """,
        (
            SCHEMA_VERSION_KEY,
        ),
    ).fetchone()

    if row is None:
        raise OAuthMigrationError(
            "OAuth database is missing "
            "the schema_version metadata entry."
        )

    raw = row[0]

    try:
        version = int(raw)
    except (
        TypeError,
        ValueError,
    ) as exc:
        raise OAuthMigrationError(
            "OAuth database schema_version "
            "is not a valid integer."
        ) from exc

    if str(version) != str(raw).strip():
        raise OAuthMigrationError(
            "OAuth database schema_version "
            "has a malformed value."
        )

    if version <= 0:
        raise OAuthMigrationError(
            "OAuth database schema_version "
            "must be positive."
        )

    return version


def _write_schema_version(
    db: sqlite3.Connection,
    version: int,
) -> None:

    db.execute(
        """
        INSERT INTO oauth_metadata (
            key,
            value
        )
        VALUES (?, ?)
        ON CONFLICT(key)
        DO UPDATE SET
            value = excluded.value
        """,
        (
            SCHEMA_VERSION_KEY,
            str(version),
        ),
    )


def _advance_schema_version(
    db: sqlite3.Connection,
    *,
    expected_from: int,
    to_version: int,
) -> None:

    current = _read_schema_version(
        db
    )

    if current != expected_from:
        raise OAuthMigrationError(
            "OAuth database schema changed "
            "during migration."
        )

    _write_schema_version(
        db,
        to_version,
    )


def _execute_statements(
    db: sqlite3.Connection,
    statements: tuple[str, ...],
) -> None:

    for statement in statements:
        db.execute(
            statement
        )


def _validate_database_integrity(
    db: sqlite3.Connection,
) -> None:

    row = db.execute(
        "PRAGMA quick_check"
    ).fetchone()

    if (
        row is None
        or
        row[0] != "ok"
    ):
        raise OAuthMigrationError(
            "SQLite quick_check failed."
        )

    foreign_key_rows = db.execute(
        "PRAGMA foreign_key_check"
    ).fetchall()

    if foreign_key_rows:
        raise OAuthMigrationError(
            "SQLite foreign_key_check failed."
        )


def _validate_v1_structure(
    db: sqlite3.Connection,
) -> None:

    required_tables = {
        "oauth_metadata",
        "oauth_clients",
    }

    missing = {
        table
        for table in required_tables
        if not _table_exists(
            db,
            table,
        )
    }

    if missing:
        raise OAuthMigrationError(
            "OAuth v1 database is missing "
            f"required tables: {sorted(missing)}"
        )


def _validate_v2_structure(
    db: sqlite3.Connection,
) -> None:

    _validate_v1_structure(
        db
    )

    required_tables = {
        "refresh_token_families",
        "refresh_tokens",
    }

    missing = {
        table
        for table in required_tables
        if not _table_exists(
            db,
            table,
        )
    }

    if missing:
        raise OAuthMigrationError(
            "OAuth v2 database is missing "
            f"required tables: {sorted(missing)}"
        )

    required_indexes = {
        "idx_refresh_token_families_client_id",
        "idx_refresh_token_families_expires_at",
    }

    missing_indexes = {
        index
        for index in required_indexes
        if not _index_exists(
            db,
            index,
        )
    }

    if missing_indexes:
        raise OAuthMigrationError(
            "OAuth v2 database is missing "
            f"required indexes: {sorted(missing_indexes)}"
        )


def _validate_v3_structure(
    db: sqlite3.Connection,
) -> None:

    _validate_v2_structure(
        db
    )

    if not _table_exists(
        db,
        "access_tokens",
    ):
        raise OAuthMigrationError(
            "OAuth v3 database is missing "
            "the access_tokens table."
        )

    required_indexes = {
        "idx_access_tokens_client_id",
        "idx_access_tokens_expires_at",
        "idx_access_tokens_refresh_family_id",
    }

    missing_indexes = {
        index
        for index in required_indexes
        if not _index_exists(
            db,
            index,
        )
    }

    if missing_indexes:
        raise OAuthMigrationError(
            "OAuth v3 database is missing "
            f"required indexes: {sorted(missing_indexes)}"
        )


def _validate_structure_for_version(
    db: sqlite3.Connection,
    version: int,
) -> None:

    if version == 1:
        _validate_v1_structure(
            db
        )
        return

    if version == 2:
        _validate_v2_structure(
            db
        )
        return

    if version == 3:
        _validate_v3_structure(
            db
        )
        return

    raise OAuthMigrationError(
        "Unsupported OAuth database "
        f"schema version: {version}"
    )


def _create_current_schema(
    db: sqlite3.Connection,
) -> None:

    _execute_statements(
        db,
        CURRENT_SCHEMA_STATEMENTS,
    )

    _write_schema_version(
        db,
        CURRENT_SCHEMA_VERSION,
    )

    _validate_v3_structure(
        db
    )


def _migrate_v1_to_v2(
    db: sqlite3.Connection,
) -> None:

    _validate_v1_structure(
        db
    )

    _execute_statements(
        db,
        REFRESH_TOKEN_SCHEMA_STATEMENTS,
    )

    _advance_schema_version(
        db,
        expected_from=1,
        to_version=2,
    )

    _validate_v2_structure(
        db
    )


def _migrate_v2_to_v3(
    db: sqlite3.Connection,
) -> None:

    _validate_v2_structure(
        db
    )

    # Existing v2 databases have no persistent access-token
    # state to migrate. v3 only adds the new table/indexes.
    _execute_statements(
        db,
        ACCESS_TOKEN_SCHEMA_STATEMENTS,
    )

    _advance_schema_version(
        db,
        expected_from=2,
        to_version=3,
    )

    _validate_v3_structure(
        db
    )


def migrate_database(
    database: SQLiteOAuthDatabase,
) -> MigrationResult:
    """
    Bring the OAuth SQLite database to CURRENT_SCHEMA_VERSION.

    Supported transitions:
        empty -> v3
        v1    -> v2 -> v3
        v2    -> v3
        v3    -> no-op

    Every create/migration is atomic.
    """

    with database.connection() as db:

        db.execute(
            "PRAGMA foreign_keys = ON"
        )

        existing_tables = _user_tables(
            db
        )

        if not existing_tables:

            try:
                db.execute(
                    "BEGIN IMMEDIATE"
                )

                _create_current_schema(
                    db
                )

                _validate_database_integrity(
                    db
                )

                db.commit()

            except BaseException:
                db.rollback()
                raise

            return MigrationResult(
                from_version=None,
                to_version=(
                    CURRENT_SCHEMA_VERSION
                ),
                created=True,
                migrated=False,
            )

        version = _read_schema_version(
            db
        )

        if version is None:
            raise OAuthMigrationError(
                "OAuth database contains tables "
                "but has no oauth_metadata table."
            )

        if version > CURRENT_SCHEMA_VERSION:
            raise OAuthMigrationError(
                "OAuth database schema version "
                f"{version} is newer than supported "
                f"version {CURRENT_SCHEMA_VERSION}."
            )

        _validate_structure_for_version(
            db,
            version,
        )

        if version == CURRENT_SCHEMA_VERSION:

            _validate_database_integrity(
                db
            )

            return MigrationResult(
                from_version=version,
                to_version=version,
                created=False,
                migrated=False,
            )

        original_version = version

        try:
            db.execute(
                "BEGIN IMMEDIATE"
            )

            if version == 1:
                _migrate_v1_to_v2(
                    db
                )
                version = 2

            if version == 2:
                _migrate_v2_to_v3(
                    db
                )
                version = 3

            if version != CURRENT_SCHEMA_VERSION:
                raise OAuthMigrationError(
                    "OAuth database migration "
                    "did not reach the current "
                    "schema version."
                )

            _validate_database_integrity(
                db
            )

            db.commit()

        except BaseException:
            db.rollback()
            raise

        return MigrationResult(
            from_version=original_version,
            to_version=(
                CURRENT_SCHEMA_VERSION
            ),
            created=False,
            migrated=True,
        )
