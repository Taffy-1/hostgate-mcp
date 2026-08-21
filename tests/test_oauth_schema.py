import sqlite3

import pytest

from auth.database import SQLiteOAuthDatabase
from auth.schema import (
    ACCESS_TOKEN_SCHEMA_STATEMENTS,
    BASE_SCHEMA_STATEMENTS,
    CURRENT_SCHEMA_STATEMENTS,
    CURRENT_SCHEMA_VERSION,
    REFRESH_TOKEN_SCHEMA_STATEMENTS,
    SCHEMA_VERSION_KEY,
)


TOKEN_A = "a" * 64
TOKEN_B = "b" * 64
TOKEN_C = "c" * 64
ACCESS_TOKEN_A = "d" * 64


def apply_schema(database: SQLiteOAuthDatabase) -> None:
    with database.transaction(mode="IMMEDIATE") as db:
        for statement in CURRENT_SCHEMA_STATEMENTS:
            db.execute(statement)


def insert_family(db: sqlite3.Connection, **overrides) -> None:
    values = {
        "family_id": "family-1",
        "client_id": "client-1",
        "resource": "https://example.com/mcp",
        "subject": "owner",
        "created_at": 100,
        "expires_at": 1000,
        "revoked_at": None,
        "revoke_reason": None,
    }
    values.update(overrides)
    db.execute(
        """
        INSERT INTO refresh_token_families (
            family_id, client_id, resource, subject,
            created_at, expires_at, revoked_at, revoke_reason
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            values["family_id"],
            values["client_id"],
            values["resource"],
            values["subject"],
            values["created_at"],
            values["expires_at"],
            values["revoked_at"],
            values["revoke_reason"],
        ),
    )


def insert_refresh_token(db: sqlite3.Connection, **overrides) -> None:
    values = {
        "token_hash": TOKEN_A,
        "family_id": "family-1",
        "generation": 0,
        "scopes_json": '["local_file.read"]',
        "issued_at": 100,
        "status": "active",
        "consumed_at": None,
        "replaced_by_hash": None,
    }
    values.update(overrides)
    db.execute(
        """
        INSERT INTO refresh_tokens (
            token_hash, family_id, generation, scopes_json,
            issued_at, status, consumed_at, replaced_by_hash
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            values["token_hash"],
            values["family_id"],
            values["generation"],
            values["scopes_json"],
            values["issued_at"],
            values["status"],
            values["consumed_at"],
            values["replaced_by_hash"],
        ),
    )


def insert_access_token(db: sqlite3.Connection, **overrides) -> None:
    values = {
        "token_hash": ACCESS_TOKEN_A,
        "client_id": "client-1",
        "scopes_json": '["local_file.read"]',
        "expires_at": 500,
        "resource": "https://example.com/mcp",
        "subject": "owner",
        "claims_json": "{}",
        "created_at": 100,
        "refresh_family_id": None,
    }
    values.update(overrides)
    db.execute(
        """
        INSERT INTO access_tokens (
            token_hash, client_id, scopes_json, expires_at,
            resource, subject, claims_json, created_at,
            refresh_family_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            values["token_hash"],
            values["client_id"],
            values["scopes_json"],
            values["expires_at"],
            values["resource"],
            values["subject"],
            values["claims_json"],
            values["created_at"],
            values["refresh_family_id"],
        ),
    )


@pytest.fixture
def database(tmp_path):
    database = SQLiteOAuthDatabase(tmp_path / "oauth.db")
    apply_schema(database)
    return database


# ============================================================
# Schema metadata and composition
# ============================================================


def test_current_schema_version():
    assert CURRENT_SCHEMA_VERSION == 3
    assert SCHEMA_VERSION_KEY == "schema_version"


def test_schema_statement_groups():
    assert CURRENT_SCHEMA_STATEMENTS == (
        BASE_SCHEMA_STATEMENTS
        + REFRESH_TOKEN_SCHEMA_STATEMENTS
        + ACCESS_TOKEN_SCHEMA_STATEMENTS
    )


def test_schema_does_not_write_version_record(database):
    with database.connection() as db:
        row = db.execute(
            "SELECT value FROM oauth_metadata WHERE key = ?",
            (SCHEMA_VERSION_KEY,),
        ).fetchone()
    assert row is None


# ============================================================
# Schema creation
# ============================================================


def test_schema_creates_expected_tables(database):
    with database.connection() as db:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    names = {row["name"] for row in rows}
    assert {
        "oauth_metadata",
        "oauth_clients",
        "refresh_token_families",
        "refresh_tokens",
        "access_tokens",
    }.issubset(names)


def test_schema_creates_expected_indexes(database):
    with database.connection() as db:
        rows = db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        ).fetchall()
    names = {row["name"] for row in rows}
    assert {
        "idx_refresh_token_families_client_id",
        "idx_refresh_token_families_expires_at",
        "idx_access_tokens_client_id",
        "idx_access_tokens_expires_at",
        "idx_access_tokens_refresh_family_id",
    }.issubset(names)


def test_schema_is_idempotent(database):
    apply_schema(database)
    apply_schema(database)
    with database.connection() as db:
        refresh_row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM sqlite_master
            WHERE type = 'table' AND name = 'refresh_tokens'
            """
        ).fetchone()
        access_row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM sqlite_master
            WHERE type = 'table' AND name = 'access_tokens'
            """
        ).fetchone()
    assert refresh_row is not None and refresh_row["count"] == 1
    assert access_row is not None and access_row["count"] == 1


# ============================================================
# Refresh-token family
# ============================================================


def test_valid_refresh_token_family(database):
    with database.transaction() as db:
        insert_family(db)
    with database.connection() as db:
        row = db.execute(
            "SELECT * FROM refresh_token_families WHERE family_id = ?",
            ("family-1",),
        ).fetchone()
    assert row is not None
    assert row["client_id"] == "client-1"
    assert row["revoked_at"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"family_id": ""},
        {"family_id": "   "},
        {"client_id": ""},
        {"client_id": "   "},
        {"resource": ""},
        {"resource": "   "},
        {"created_at": -1},
        {"expires_at": 100},
        {"expires_at": 99},
        {"revoked_at": 200, "revoke_reason": None},
        {"revoked_at": None, "revoke_reason": "manual_revocation"},
        {"revoked_at": 99, "revoke_reason": "manual_revocation"},
        {"revoked_at": 200, "revoke_reason": ""},
        {"revoked_at": 200, "revoke_reason": "   "},
    ],
)
def test_invalid_refresh_token_family_rejected(database, overrides):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db, **overrides)


def test_family_id_cannot_be_null(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db, family_id=None)


# ============================================================
# Refresh tokens
# ============================================================


def test_valid_active_refresh_token(database):
    with database.transaction() as db:
        insert_family(db)
        insert_refresh_token(db)
    with database.connection() as db:
        row = db.execute(
            "SELECT * FROM refresh_tokens WHERE token_hash = ?",
            (TOKEN_A,),
        ).fetchone()
    assert row is not None
    assert row["status"] == "active"
    assert row["generation"] == 0


def test_refresh_token_hash_cannot_be_null(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, token_hash=None)


@pytest.mark.parametrize(
    "token_hash",
    [
        "",
        "a" * 63,
        "a" * 65,
        "g" * 64,
        "A" * 64,
        ("a" * 63) + "-",
    ],
)
def test_invalid_refresh_token_hash_rejected(database, token_hash):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, token_hash=token_hash)


def test_negative_generation_rejected(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, generation=-1)


@pytest.mark.parametrize("scopes_json", ["", "   "])
def test_empty_refresh_scopes_rejected(database, scopes_json):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, scopes_json=scopes_json)


def test_negative_refresh_issued_at_rejected(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, issued_at=-1)


def test_invalid_refresh_token_status_rejected(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, status="invalid")


@pytest.mark.parametrize(
    "consumed_at,replaced_by_hash",
    [
        (150, None),
        (None, TOKEN_B),
        (150, TOKEN_B),
    ],
)
def test_active_token_cannot_have_rotation_state(
    database,
    consumed_at,
    replaced_by_hash,
):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                status="active",
                consumed_at=consumed_at,
                replaced_by_hash=replaced_by_hash,
            )


@pytest.mark.parametrize(
    "consumed_at,replaced_by_hash",
    [
        (None, None),
        (150, None),
        (None, TOKEN_B),
    ],
)
def test_rotated_token_requires_complete_state(
    database,
    consumed_at,
    replaced_by_hash,
):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                status="rotated",
                consumed_at=consumed_at,
                replaced_by_hash=replaced_by_hash,
            )


def test_valid_rotated_token(database):
    with database.transaction() as db:
        insert_family(db)
        insert_refresh_token(
            db,
            status="rotated",
            consumed_at=150,
            replaced_by_hash=TOKEN_B,
        )


def test_consumed_at_cannot_precede_issued_at(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                issued_at=100,
                status="rotated",
                consumed_at=99,
                replaced_by_hash=TOKEN_B,
            )


def test_refresh_token_cannot_replace_itself(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                token_hash=TOKEN_A,
                status="rotated",
                consumed_at=150,
                replaced_by_hash=TOKEN_A,
            )


@pytest.mark.parametrize(
    "replacement",
    [
        "",
        "b" * 63,
        "b" * 65,
        "G" * 64,
        "B" * 64,
    ],
)
def test_invalid_replacement_hash_rejected(database, replacement):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                status="rotated",
                consumed_at=150,
                replaced_by_hash=replacement,
            )


def test_generation_unique_within_family(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(db, token_hash=TOKEN_A, generation=0)
            insert_refresh_token(db, token_hash=TOKEN_B, generation=0)


def test_same_generation_allowed_in_different_families(database):
    with database.transaction() as db:
        insert_family(db, family_id="family-1")
        insert_family(db, family_id="family-2")
        insert_refresh_token(
            db,
            token_hash=TOKEN_A,
            family_id="family-1",
            generation=0,
        )
        insert_refresh_token(
            db,
            token_hash=TOKEN_B,
            family_id="family-2",
            generation=0,
        )


def test_replacement_hash_is_unique(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_family(db)
            insert_refresh_token(
                db,
                token_hash=TOKEN_A,
                generation=0,
                status="rotated",
                consumed_at=150,
                replaced_by_hash=TOKEN_C,
            )
            insert_refresh_token(
                db,
                token_hash=TOKEN_B,
                generation=1,
                issued_at=110,
                status="rotated",
                consumed_at=160,
                replaced_by_hash=TOKEN_C,
            )


# ============================================================
# Access tokens
# ============================================================


def test_valid_standalone_access_token(database):
    with database.transaction() as db:
        insert_access_token(db)
    with database.connection() as db:
        row = db.execute(
            "SELECT * FROM access_tokens WHERE token_hash = ?",
            (ACCESS_TOKEN_A,),
        ).fetchone()
    assert row is not None
    assert row["client_id"] == "client-1"
    assert row["refresh_family_id"] is None


def test_valid_family_linked_access_token(database):
    with database.transaction() as db:
        insert_family(db)
        insert_access_token(
            db,
            refresh_family_id="family-1",
        )


@pytest.mark.parametrize(
    "token_hash",
    [
        None,
        "",
        "d" * 63,
        "d" * 65,
        "G" * 64,
        "D" * 64,
    ],
)
def test_invalid_access_token_hash_rejected(database, token_hash):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_access_token(db, token_hash=token_hash)


@pytest.mark.parametrize(
    "field,value",
    [
        ("client_id", ""),
        ("client_id", "   "),
        ("scopes_json", ""),
        ("scopes_json", "   "),
        ("resource", ""),
        ("resource", "   "),
        ("claims_json", ""),
        ("claims_json", "   "),
        ("refresh_family_id", ""),
        ("refresh_family_id", "   "),
    ],
)
def test_empty_access_token_fields_rejected(
    database,
    field,
    value,
):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_access_token(
                db,
                **{field: value},
            )


@pytest.mark.parametrize(
    "created_at,expires_at",
    [
        (-1, 500),
        (100, 100),
        (100, 99),
    ],
)
def test_invalid_access_token_lifetime_rejected(
    database,
    created_at,
    expires_at,
):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_access_token(
                db,
                created_at=created_at,
                expires_at=expires_at,
            )


def test_family_linked_access_token_requires_family(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_access_token(
                db,
                refresh_family_id="missing-family",
            )


# ============================================================
# Foreign-key behavior
# ============================================================


def test_refresh_token_requires_existing_family(database):
    with pytest.raises(sqlite3.IntegrityError):
        with database.transaction() as db:
            insert_refresh_token(
                db,
                family_id="missing-family",
            )


def test_deleting_family_cascades_refresh_and_access_tokens(database):
    with database.transaction() as db:
        insert_family(db)
        insert_refresh_token(db)
        insert_access_token(
            db,
            refresh_family_id="family-1",
        )

    with database.transaction() as db:
        db.execute(
            "DELETE FROM refresh_token_families WHERE family_id = ?",
            ("family-1",),
        )

    with database.connection() as db:
        refresh_count = db.execute(
            "SELECT COUNT(*) AS count FROM refresh_tokens"
        ).fetchone()
        access_count = db.execute(
            "SELECT COUNT(*) AS count FROM access_tokens"
        ).fetchone()

    assert refresh_count is not None and refresh_count["count"] == 0
    assert access_count is not None and access_count["count"] == 0


# ============================================================
# OAuth client separation
# ============================================================


def test_family_does_not_require_client_row(database):
    with database.transaction() as db:
        insert_family(
            db,
            client_id="missing-client",
        )


def test_access_token_does_not_require_client_row(database):
    with database.transaction() as db:
        insert_access_token(
            db,
            client_id="missing-client",
        )


def test_deleting_client_does_not_delete_family_or_access_token(database):
    with database.transaction() as db:
        db.execute(
            """
            INSERT INTO oauth_clients (
                client_id, client_json, registered_at, updated_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                "client-1",
                "{}",
                100,
                100,
            ),
        )
        insert_family(
            db,
            client_id="client-1",
        )
        insert_access_token(
            db,
            client_id="client-1",
        )
        db.execute(
            "DELETE FROM oauth_clients WHERE client_id = ?",
            ("client-1",),
        )

    with database.connection() as db:
        family = db.execute(
            """
            SELECT family_id
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            ("family-1",),
        ).fetchone()
        access = db.execute(
            """
            SELECT token_hash
            FROM access_tokens
            WHERE token_hash = ?
            """,
            (ACCESS_TOKEN_A,),
        ).fetchone()

    assert family is not None
    assert access is not None


# ============================================================
# Serialization boundary
# ============================================================


def test_schema_does_not_validate_json_semantics(database):
    with database.transaction() as db:
        insert_family(db)
        insert_refresh_token(
            db,
            scopes_json="not-json",
        )
        insert_access_token(
            db,
            scopes_json="not-json",
            claims_json="also-not-json",
        )
