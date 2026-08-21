import sqlite3

import pytest

import auth.database as database_module

from auth.database import (
    OAuthDatabaseError,
    SQLiteOAuthDatabase,
)


# ============================================================
# Database path
# ============================================================


def test_database_creates_parent_directory(
    tmp_path,
):

    db_path = (
        tmp_path
        / "nested"
        / "auth"
        / "oauth.db"
    )

    assert (
        db_path.parent.exists()
        is False
    )

    database = SQLiteOAuthDatabase(
        db_path
    )

    assert (
        database.database_path
        ==
        db_path.resolve()
    )

    assert (
        db_path.parent.is_dir()
    )

    assert (
        db_path.is_file()
    )


# ============================================================
# Timeout validation
# ============================================================


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        "5",
        None,
    ],
)
def test_database_rejects_non_numeric_timeout(
    tmp_path,
    value,
):

    with pytest.raises(TypeError):

        SQLiteOAuthDatabase(
            tmp_path / "oauth.db",
            timeout_seconds=value,
        )


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        -0.5,
    ],
)
def test_database_rejects_non_positive_timeout(
    tmp_path,
    value,
):

    with pytest.raises(ValueError):

        SQLiteOAuthDatabase(
            tmp_path / "oauth.db",
            timeout_seconds=value,
        )


def test_database_normalizes_timeout(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db",
        timeout_seconds=0.25,
    )

    assert (
        database.timeout_seconds
        ==
        0.25
    )

    assert (
        database.busy_timeout_ms
        ==
        250
    )


# ============================================================
# Connection configuration
# ============================================================


def test_connection_configuration(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db",
        timeout_seconds=0.25,
    )

    with database.connection() as db:

        assert (
            db.row_factory
            is sqlite3.Row
        )

        assert (
            db.isolation_level
            is None
        )

        foreign_keys = (
            db.execute(
                "PRAGMA foreign_keys"
            ).fetchone()
        )

        busy_timeout = (
            db.execute(
                "PRAGMA busy_timeout"
            ).fetchone()
        )

        synchronous = (
            db.execute(
                "PRAGMA synchronous"
            ).fetchone()
        )

        assert foreign_keys is not None

        assert (
            int(
                foreign_keys[0]
            )
            ==
            1
        )

        assert busy_timeout is not None

        assert (
            int(
                busy_timeout[0]
            )
            ==
            250
        )

        assert synchronous is not None

        # SQLite:
        #
        # 0 = OFF
        # 1 = NORMAL
        # 2 = FULL
        # 3 = EXTRA
        assert (
            int(
                synchronous[0]
            )
            ==
            1
        )


def test_connection_context_closes_connection(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.connection() as db:

        row = db.execute(
            "SELECT 1"
        ).fetchone()

        assert row is not None

        assert row[0] == 1

    with pytest.raises(
        sqlite3.ProgrammingError
    ):

        db.execute(
            "SELECT 1"
        )


# ============================================================
# WAL mode
# ============================================================


def test_database_uses_wal_journal_mode(
    tmp_path,
):

    db_path = (
        tmp_path
        / "oauth.db"
    )

    SQLiteOAuthDatabase(
        db_path
    )

    # Open a completely independent raw SQLite connection.
    #
    # WAL is persistent database state, so a new connection
    # must still observe WAL mode without SQLiteOAuthDatabase
    # applying the PRAGMA again.
    with sqlite3.connect(
        db_path
    ) as db:

        row = db.execute(
            "PRAGMA journal_mode"
        ).fetchone()

    assert row is not None

    assert (
        str(
            row[0]
        ).lower()
        ==
        "wal"
    )


# ============================================================
# Foreign-key enforcement
# ============================================================


def test_foreign_keys_are_actually_enforced(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.connection() as db:

        db.execute(
            """
            CREATE TABLE parent (
                id INTEGER PRIMARY KEY
            )
            """
        )

        db.execute(
            """
            CREATE TABLE child (
                id INTEGER PRIMARY KEY,
                parent_id INTEGER NOT NULL,

                FOREIGN KEY(parent_id)
                REFERENCES parent(id)
            )
            """
        )

    with pytest.raises(
        sqlite3.IntegrityError
    ):

        with database.transaction() as db:

            db.execute(
                """
                INSERT INTO child (
                    id,
                    parent_id
                )
                VALUES (?, ?)
                """,
                (
                    1,
                    999,
                ),
            )


# ============================================================
# Transaction commit
# ============================================================


def test_transaction_commits_on_success(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.transaction() as db:

        assert (
            db.in_transaction
            is True
        )

        db.execute(
            """
            CREATE TABLE test_items (
                id INTEGER PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

        db.execute(
            """
            INSERT INTO test_items (
                id,
                value
            )
            VALUES (?, ?)
            """,
            (
                1,
                "committed",
            ),
        )

    with database.connection() as db:

        row = db.execute(
            """
            SELECT
                id,
                value
            FROM test_items
            WHERE id = ?
            """,
            (
                1,
            ),
        ).fetchone()

    assert row is not None

    assert row["id"] == 1

    assert (
        row["value"]
        ==
        "committed"
    )


# ============================================================
# Transaction rollback
# ============================================================


def test_transaction_rolls_back_on_exception(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.connection() as db:

        db.execute(
            """
            CREATE TABLE test_items (
                id INTEGER PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

    with pytest.raises(
        RuntimeError,
        match="force rollback",
    ):

        with database.transaction() as db:

            db.execute(
                """
                INSERT INTO test_items (
                    id,
                    value
                )
                VALUES (?, ?)
                """,
                (
                    1,
                    "must disappear",
                ),
            )

            raise RuntimeError(
                "force rollback"
            )

    with database.connection() as db:

        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM test_items
            """
        ).fetchone()

    assert row is not None

    assert (
        row["count"]
        ==
        0
    )


# ============================================================
# SQL errors
# ============================================================


def test_normal_sql_errors_are_not_wrapped(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with database.connection() as db:

        db.execute(
            """
            CREATE TABLE unique_items (
                id INTEGER PRIMARY KEY,
                value TEXT NOT NULL UNIQUE
            )
            """
        )

        db.execute(
            """
            INSERT INTO unique_items (
                value
            )
            VALUES (?)
            """,
            (
                "same-value",
            ),
        )

    # Higher-level registries may need to distinguish
    # constraint violations from infrastructure failures.
    #
    # Therefore ordinary SQL errors must remain sqlite3
    # exception subclasses.
    with pytest.raises(
        sqlite3.IntegrityError
    ):

        with database.transaction() as db:

            db.execute(
                """
                INSERT INTO unique_items (
                    value
                )
                VALUES (?)
                """,
                (
                    "same-value",
                ),
            )


# ============================================================
# Transaction modes
# ============================================================


@pytest.mark.parametrize(
    "mode",
    [
        "DEFERRED",
        "IMMEDIATE",
        "EXCLUSIVE",
    ],
)
def test_valid_transaction_modes(
    tmp_path,
    mode,
):

    database = SQLiteOAuthDatabase(
        tmp_path
        / f"{mode.lower()}.db"
    )

    with database.transaction(
        mode=mode,  # type: ignore
    ) as db:

        assert (
            db.in_transaction
            is True
        )

        db.execute(
            """
            CREATE TABLE test_items (
                id INTEGER PRIMARY KEY
            )
            """
        )


def test_invalid_transaction_mode_rejected(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    with pytest.raises(
        ValueError,
        match=(
            "Invalid SQLite "
            "transaction mode"
        ),
    ):

        with database.transaction(
            mode="INVALID",  # type: ignore
        ):
            pass


# ============================================================
# BEGIN IMMEDIATE
# ============================================================


def test_immediate_transaction_reserves_writer(
    tmp_path,
):

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db",
        timeout_seconds=0.05,
    )

    with database.connection() as db:

        db.execute(
            """
            CREATE TABLE test_items (
                id INTEGER PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )

    with database.transaction(
        mode="IMMEDIATE"
    ) as first:

        assert (
            first.in_transaction
            is True
        )

        # BEGIN IMMEDIATE has already acquired the SQLite
        # write transaction.
        #
        # A second writer therefore cannot begin writing
        # before the first transaction completes.
        with database.connection() as second:

            with pytest.raises(
                sqlite3.OperationalError,
                match="locked",
            ):

                second.execute(
                    """
                    INSERT INTO test_items (
                        value
                    )
                    VALUES (?)
                    """,
                    (
                        "second writer",
                    ),
                )

        first.execute(
            """
            INSERT INTO test_items (
                value
            )
            VALUES (?)
            """,
            (
                "first writer",
            ),
        )

    with database.connection() as db:

        rows = db.execute(
            """
            SELECT value
            FROM test_items
            ORDER BY id
            """
        ).fetchall()

    assert (
        [
            row["value"]
            for row in rows
        ]
        ==
        [
            "first writer"
        ]
    )


# ============================================================
# Infrastructure errors
# ============================================================


def test_connection_failure_is_wrapped(
    tmp_path,
    monkeypatch,
):

    def fail_connect(
        *args,
        **kwargs,
    ):

        raise sqlite3.OperationalError(
            "simulated connection failure"
        )

    monkeypatch.setattr(
        database_module.sqlite3,
        "connect",
        fail_connect,
    )

    with pytest.raises(
        OAuthDatabaseError,
        match=(
            "Failed to open "
            "OAuth database"
        ),
    ) as exc_info:

        SQLiteOAuthDatabase(
            tmp_path / "oauth.db"
        )

    assert isinstance(
        exc_info.value.__cause__,
        sqlite3.OperationalError,
    )
