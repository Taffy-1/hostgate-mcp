import sqlite3

import pytest

import auth.migrations as migrations_module

from auth.database import SQLiteOAuthDatabase
from auth.migrations import (
    MigrationResult,
    OAuthMigrationError,
    migrate_database,
)
from auth.schema import (
    BASE_SCHEMA_STATEMENTS,
    CURRENT_SCHEMA_VERSION,
    REFRESH_TOKEN_SCHEMA_STATEMENTS,
    SCHEMA_VERSION_KEY,
)


TOKEN_A = "a" * 64
ACCESS_TOKEN_A = "d" * 64


CREATE_V1_METADATA_TABLE = """
CREATE TABLE oauth_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""


CREATE_V1_CLIENTS_TABLE = """
CREATE TABLE oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_json TEXT NOT NULL,
    registered_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""


# ============================================================
# Helpers
# ============================================================


def create_v1_database(
    database: SQLiteOAuthDatabase,
    *,
    version: object | None = "1",
    include_clients_table: bool = True,
) -> None:
    with database.transaction(
        mode="IMMEDIATE"
    ) as db:
        db.execute(CREATE_V1_METADATA_TABLE)

        if include_clients_table:
            db.execute(CREATE_V1_CLIENTS_TABLE)

        if version is not None:
            db.execute(
                """
                INSERT INTO oauth_metadata (
                    key,
                    value
                )
                VALUES (?, ?)
                """,
                (
                    SCHEMA_VERSION_KEY,
                    version,
                ),
            )


def create_v2_database(
    database: SQLiteOAuthDatabase,
) -> None:
    """
    Create an exact schema-v2 database: base client tables,
    refresh-token tables/indexes, and schema_version=2.
    """
    with database.transaction(
        mode="IMMEDIATE"
    ) as db:
        for statement in (
            BASE_SCHEMA_STATEMENTS
            + REFRESH_TOKEN_SCHEMA_STATEMENTS
        ):
            db.execute(statement)

        db.execute(
            """
            INSERT INTO oauth_metadata (
                key,
                value
            )
            VALUES (?, ?)
            """,
            (
                SCHEMA_VERSION_KEY,
                "2",
            ),
        )


def insert_v1_client(
    database: SQLiteOAuthDatabase,
    *,
    client_id: str,
    client_json: str,
    registered_at: int,
    updated_at: int,
) -> None:
    with database.transaction() as db:
        db.execute(
            """
            INSERT INTO oauth_clients (
                client_id,
                client_json,
                registered_at,
                updated_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                client_id,
                client_json,
                registered_at,
                updated_at,
            ),
        )


def insert_refresh_state(
    database: SQLiteOAuthDatabase,
    *,
    family_id: str = "family-1",
    token_hash: str = TOKEN_A,
) -> None:
    with database.transaction() as db:
        db.execute(
            """
            INSERT INTO refresh_token_families (
                family_id,
                client_id,
                resource,
                subject,
                created_at,
                expires_at,
                revoked_at,
                revoke_reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                family_id,
                "client-1",
                "https://example.com/mcp",
                "owner",
                100,
                1000,
                None,
                None,
            ),
        )

        db.execute(
            """
            INSERT INTO refresh_tokens (
                token_hash,
                family_id,
                generation,
                scopes_json,
                issued_at,
                status,
                consumed_at,
                replaced_by_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                token_hash,
                family_id,
                0,
                '["local_file.read"]',
                100,
                "active",
                None,
                None,
            ),
        )


def get_user_tables(
    database: SQLiteOAuthDatabase,
) -> set[str]:
    with database.connection() as db:
        rows = db.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE
                type = 'table'
                AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()

    return {
        str(row["name"])
        for row in rows
    }


def get_indexes(
    database: SQLiteOAuthDatabase,
) -> set[str]:
    with database.connection() as db:
        rows = db.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE
                type = 'index'
                AND name NOT LIKE 'sqlite_%'
            """
        ).fetchall()

    return {
        str(row["name"])
        for row in rows
    }


def get_schema_version(
    database: SQLiteOAuthDatabase,
) -> str | None:
    with database.connection() as db:
        row = db.execute(
            """
            SELECT value
            FROM oauth_metadata
            WHERE key = ?
            """,
            (SCHEMA_VERSION_KEY,),
        ).fetchone()

    if row is None:
        return None

    return str(row["value"])


# ============================================================
# Fresh database
# ============================================================


def test_empty_database_created_at_current_version(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    result = migrate_database(database)

    assert result == MigrationResult(
        from_version=None,
        to_version=CURRENT_SCHEMA_VERSION,
        created=True,
        migrated=False,
    )
    assert (
        get_schema_version(database)
        == str(CURRENT_SCHEMA_VERSION)
    )


def test_empty_database_creates_all_tables(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)

    assert get_user_tables(database) == {
        "oauth_metadata",
        "oauth_clients",
        "refresh_token_families",
        "refresh_tokens",
        "access_tokens",
    }


def test_empty_database_creates_required_indexes(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)
    indexes = get_indexes(database)

    assert {
        "idx_refresh_token_families_client_id",
        "idx_refresh_token_families_expires_at",
        "idx_access_tokens_client_id",
        "idx_access_tokens_expires_at",
        "idx_access_tokens_refresh_family_id",
    }.issubset(indexes)


# ============================================================
# v1 -> current migration
# ============================================================


def test_v1_database_migrates_to_current_version(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(database)

    result = migrate_database(database)

    assert result == MigrationResult(
        from_version=1,
        to_version=CURRENT_SCHEMA_VERSION,
        created=False,
        migrated=True,
    )
    assert (
        get_schema_version(database)
        == str(CURRENT_SCHEMA_VERSION)
    )

    tables = get_user_tables(database)

    assert "refresh_token_families" in tables
    assert "refresh_tokens" in tables
    assert "access_tokens" in tables


def test_v1_client_data_is_preserved(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(database)

    insert_v1_client(
        database,
        client_id="client-1",
        client_json=(
            '{"client_id":"client-1",'
            '"client_name":"First Client"}'
        ),
        registered_at=100,
        updated_at=110,
    )
    insert_v1_client(
        database,
        client_id="client-2",
        client_json=(
            '{"client_id":"client-2",'
            '"client_name":"Second Client"}'
        ),
        registered_at=200,
        updated_at=220,
    )

    migrate_database(database)

    with database.connection() as db:
        rows = db.execute(
            """
            SELECT
                client_id,
                client_json,
                registered_at,
                updated_at
            FROM oauth_clients
            ORDER BY client_id
            """
        ).fetchall()

    assert len(rows) == 2
    assert rows[0]["client_id"] == "client-1"
    assert rows[0]["registered_at"] == 100
    assert rows[0]["updated_at"] == 110
    assert rows[1]["client_id"] == "client-2"
    assert rows[1]["registered_at"] == 200
    assert rows[1]["updated_at"] == 220


# ============================================================
# v2 -> v3 migration
# ============================================================


def test_v2_database_migrates_to_v3(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v2_database(database)

    result = migrate_database(database)

    assert result == MigrationResult(
        from_version=2,
        to_version=3,
        created=False,
        migrated=True,
    )
    assert get_schema_version(database) == "3"
    assert "access_tokens" in get_user_tables(
        database
    )


def test_v2_migration_preserves_refresh_token_data(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v2_database(database)
    insert_refresh_state(database)

    result = migrate_database(database)

    assert result == MigrationResult(
        from_version=2,
        to_version=3,
        created=False,
        migrated=True,
    )

    with database.connection() as db:
        row = db.execute(
            """
            SELECT
                token_hash,
                family_id,
                generation,
                status
            FROM refresh_tokens
            WHERE token_hash = ?
            """,
            (TOKEN_A,),
        ).fetchone()

    assert row is not None
    assert row["family_id"] == "family-1"
    assert row["generation"] == 0
    assert row["status"] == "active"


# ============================================================
# Current-version no-op
# ============================================================


def test_current_database_is_noop(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    first = migrate_database(database)
    second = migrate_database(database)

    assert first.created is True

    assert second == MigrationResult(
        from_version=CURRENT_SCHEMA_VERSION,
        to_version=CURRENT_SCHEMA_VERSION,
        created=False,
        migrated=False,
    )


def test_current_noop_preserves_refresh_and_access_data(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)
    insert_refresh_state(database)

    with database.transaction() as db:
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
                ACCESS_TOKEN_A,
                "client-1",
                '["local_file.read"]',
                900,
                "https://example.com/mcp",
                "owner",
                "{}",
                100,
                None,
            ),
        )

    result = migrate_database(database)

    assert result == MigrationResult(
        from_version=3,
        to_version=3,
        created=False,
        migrated=False,
    )

    with database.connection() as db:
        refresh = db.execute(
            """
            SELECT token_hash
            FROM refresh_tokens
            WHERE token_hash = ?
            """,
            (TOKEN_A,),
        ).fetchone()

        access = db.execute(
            """
            SELECT token_hash
            FROM access_tokens
            WHERE token_hash = ?
            """,
            (ACCESS_TOKEN_A,),
        ).fetchone()

    assert refresh is not None
    assert access is not None


# ============================================================
# Missing metadata
# ============================================================


def test_existing_database_without_metadata_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.transaction() as db:
        db.execute(
            """
            CREATE TABLE unrelated_table (
                id INTEGER PRIMARY KEY
            )
            """
        )

    with pytest.raises(
        OAuthMigrationError,
        match="has no oauth_metadata table",
    ):
        migrate_database(database)


def test_metadata_without_schema_version_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(
        database,
        version=None,
    )

    with pytest.raises(
        OAuthMigrationError,
        match="missing the schema_version metadata entry",
    ):
        migrate_database(database)


# ============================================================
# Invalid schema versions
# ============================================================


@pytest.mark.parametrize(
    "version",
    [
        "abc",
        "01",
        "+1",
        "0",
        "-1",
    ],
)
def test_invalid_schema_version_rejected(
    tmp_path,
    version,
):
    database = SQLiteOAuthDatabase(
        tmp_path
        / f"oauth-{abs(hash(version))}.db"
    )

    create_v1_database(
        database,
        version=version,
    )

    with pytest.raises(
        OAuthMigrationError
    ):
        migrate_database(database)


def test_schema_version_allows_surrounding_whitespace(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(
        database,
        version=" 1 ",
    )

    result = migrate_database(database)

    assert result.from_version == 1
    assert result.to_version == CURRENT_SCHEMA_VERSION
    assert get_schema_version(database) == "3"


def test_non_text_schema_version_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(
        database,
        version=sqlite3.Binary(b"1"),
    )

    with pytest.raises(
        OAuthMigrationError,
        match="schema_version has a malformed value",
    ):
        migrate_database(database)


def test_future_schema_version_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(
        database,
        version=str(
            CURRENT_SCHEMA_VERSION + 1
        ),
    )

    with pytest.raises(
        OAuthMigrationError,
        match="newer than supported version",
    ):
        migrate_database(database)


# ============================================================
# Damaged legacy structures
# ============================================================


def test_v1_missing_clients_table_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(
        database,
        include_clients_table=False,
    )

    with pytest.raises(
        OAuthMigrationError,
        match="missing required tables",
    ):
        migrate_database(database)


def test_v2_missing_refresh_tokens_table_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v2_database(database)

    with database.transaction() as db:
        db.execute(
            "DROP TABLE refresh_tokens"
        )

    with pytest.raises(
        OAuthMigrationError,
        match="missing required tables",
    ):
        migrate_database(database)


def test_v2_missing_required_index_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v2_database(database)

    with database.transaction() as db:
        db.execute(
            """
            DROP INDEX
            idx_refresh_token_families_client_id
            """
        )

    with pytest.raises(
        OAuthMigrationError,
        match="missing required indexes",
    ):
        migrate_database(database)


def test_v3_missing_access_tokens_table_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)

    with database.transaction() as db:
        db.execute(
            "DROP TABLE access_tokens"
        )

    with pytest.raises(
        OAuthMigrationError,
        match="missing the access_tokens table",
    ):
        migrate_database(database)


def test_v3_missing_access_token_index_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)

    with database.transaction() as db:
        db.execute(
            """
            DROP INDEX
            idx_access_tokens_refresh_family_id
            """
        )

    with pytest.raises(
        OAuthMigrationError,
        match="missing required indexes",
    ):
        migrate_database(database)


# ============================================================
# Foreign-key integrity
# ============================================================


def test_foreign_key_violation_rejected(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(database)

    # Bypass SQLiteOAuthDatabase deliberately so FK
    # enforcement is disabled while corrupting the file.
    with sqlite3.connect(
        database.database_path
    ) as raw_db:
        raw_db.execute(
            "PRAGMA foreign_keys = OFF"
        )
        raw_db.execute(
            """
            INSERT INTO refresh_tokens (
                token_hash,
                family_id,
                generation,
                scopes_json,
                issued_at,
                status,
                consumed_at,
                replaced_by_hash
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                TOKEN_A,
                "missing-family",
                0,
                '["local_file.read"]',
                100,
                "active",
                None,
                None,
            ),
        )

    with pytest.raises(
        OAuthMigrationError,
        match="SQLite foreign_key_check failed",
    ):
        migrate_database(database)


# ============================================================
# Atomic migration rollback
# ============================================================


def test_failed_v1_migration_rolls_back(
    tmp_path,
    monkeypatch,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(database)

    insert_v1_client(
        database,
        client_id="client-1",
        client_json='{"client_id":"client-1"}',
        registered_at=100,
        updated_at=100,
    )

    original_statements = (
        migrations_module
        .REFRESH_TOKEN_SCHEMA_STATEMENTS
    )

    monkeypatch.setattr(
        migrations_module,
        "REFRESH_TOKEN_SCHEMA_STATEMENTS",
        (
            original_statements[0],
            "THIS IS NOT VALID SQL",
        ),
    )

    # migrate_database currently preserves the underlying
    # sqlite3 error while still rolling the transaction back.
    with pytest.raises(
        sqlite3.OperationalError
    ):
        migrate_database(database)

    assert get_schema_version(database) == "1"

    tables = get_user_tables(database)

    assert "refresh_token_families" not in tables
    assert "refresh_tokens" not in tables
    assert "access_tokens" not in tables

    with database.connection() as db:
        row = db.execute(
            """
            SELECT
                client_id,
                registered_at,
                updated_at
            FROM oauth_clients
            WHERE client_id = ?
            """,
            ("client-1",),
        ).fetchone()

    assert row is not None
    assert row["client_id"] == "client-1"
    assert row["registered_at"] == 100


# ============================================================
# Migration idempotency
# ============================================================


def test_repeated_migration_remains_stable(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    create_v1_database(database)

    first = migrate_database(database)
    second = migrate_database(database)
    third = migrate_database(database)

    assert first == MigrationResult(
        from_version=1,
        to_version=CURRENT_SCHEMA_VERSION,
        created=False,
        migrated=True,
    )

    assert second == MigrationResult(
        from_version=CURRENT_SCHEMA_VERSION,
        to_version=CURRENT_SCHEMA_VERSION,
        created=False,
        migrated=False,
    )

    assert third == second

    assert (
        get_schema_version(database)
        == str(CURRENT_SCHEMA_VERSION)
    )
