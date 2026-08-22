from __future__ import annotations

import sqlite3

from .errors import SchemaVersionError


SCHEMA_VERSION = 2
SCHEMA_VERSION_KEY = "schema_version"


SCHEMA_STATEMENTS = (
    """
    CREATE TABLE schema_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE tasks (
        task_id TEXT PRIMARY KEY,
        objective TEXT NOT NULL,
        status TEXT NOT NULL,
        clarification_policy TEXT NOT NULL,
        state_version INTEGER NOT NULL CHECK (state_version >= 1),
        current_plan_revision INTEGER,
        current_step_id TEXT,
        completion_criteria_json TEXT NOT NULL DEFAULT '[]',
        max_steps INTEGER NOT NULL CHECK (max_steps >= 1),
        max_retries_per_step INTEGER NOT NULL CHECK (max_retries_per_step >= 0),
        max_replans INTEGER NOT NULL CHECK (max_replans >= 0),
        max_tool_calls INTEGER NOT NULL CHECK (max_tool_calls >= 1),
        max_execution_time_seconds INTEGER NOT NULL CHECK (max_execution_time_seconds >= 1),
        replans_used INTEGER NOT NULL DEFAULT 0 CHECK (replans_used >= 0),
        tool_calls_used INTEGER NOT NULL DEFAULT 0 CHECK (tool_calls_used >= 0),
        status_reason_code TEXT,
        status_summary TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE plan_revisions (
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        revision INTEGER NOT NULL CHECK (revision >= 1),
        plan_id TEXT NOT NULL,
        reason TEXT,
        change_summary_json TEXT,
        is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
        created_at TEXT NOT NULL,
        PRIMARY KEY (task_id, revision)
    )
    """,
    """
    CREATE TABLE steps (
        task_id TEXT NOT NULL,
        plan_revision INTEGER NOT NULL,
        step_id TEXT NOT NULL,
        position INTEGER NOT NULL CHECK (position >= 0),
        title TEXT NOT NULL,
        intent TEXT,
        status TEXT NOT NULL,
        dependencies_json TEXT NOT NULL,
        acceptance_criteria_json TEXT NOT NULL,
        required_verification_json TEXT NOT NULL,
        retry_count INTEGER NOT NULL DEFAULT 0 CHECK (retry_count >= 0),
        last_failure_reason TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        PRIMARY KEY (task_id, plan_revision, step_id),
        FOREIGN KEY (task_id, plan_revision)
            REFERENCES plan_revisions(task_id, revision)
            ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE assumptions (
        assumption_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        step_id TEXT,
        status TEXT NOT NULL,
        summary TEXT NOT NULL,
        reason TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE evidence (
        evidence_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        step_id TEXT,
        type TEXT NOT NULL,
        summary TEXT NOT NULL,
        payload_json TEXT,
        digest TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE clarifications (
        clarification_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        step_id TEXT,
        status TEXT NOT NULL,
        question TEXT NOT NULL,
        reason TEXT,
        options_json TEXT NOT NULL,
        answer TEXT,
        created_at TEXT NOT NULL,
        resolved_at TEXT
    )
    """,
    """
    CREATE TABLE events (
        event_id TEXT PRIMARY KEY,
        sequence INTEGER NOT NULL CHECK (sequence >= 1),
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        step_id TEXT,
        timestamp TEXT NOT NULL,
        type TEXT NOT NULL,
        summary TEXT NOT NULL,
        reason_code TEXT,
        evidence_id TEXT,
        metadata_json TEXT,
        UNIQUE (task_id, sequence)
    )
    """,
    """
    CREATE TABLE operations (
        operation_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
        step_id TEXT,
        operation_type TEXT NOT NULL,
        request_digest TEXT NOT NULL,
        status TEXT NOT NULL,
        result_json TEXT,
        error_code TEXT,
        created_at TEXT NOT NULL,
        completed_at TEXT
    )
    """,
    """
    CREATE TABLE workspaces (
        workspace_id TEXT PRIMARY KEY,
        task_id TEXT NOT NULL UNIQUE REFERENCES tasks(task_id) ON DELETE CASCADE,
        provider TEXT NOT NULL,
        source_root TEXT NOT NULL,
        workspace_root TEXT NOT NULL,
        status TEXT NOT NULL,
        metadata_json TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    "CREATE INDEX idx_events_task_sequence ON events(task_id, sequence)",
    "CREATE INDEX idx_operations_task ON operations(task_id)",
    "CREATE INDEX idx_steps_task_revision_position ON steps(task_id, plan_revision, position)",
    "CREATE INDEX idx_assumptions_task ON assumptions(task_id)",
    "CREATE INDEX idx_evidence_task_step ON evidence(task_id, step_id)",
    "CREATE INDEX idx_clarifications_task_status ON clarifications(task_id, status)",
)


REQUIRED_TABLES = frozenset(
    {
        "schema_meta",
        "tasks",
        "plan_revisions",
        "steps",
        "assumptions",
        "evidence",
        "clarifications",
        "events",
        "operations",
        "workspaces",
    }
)


def _user_tables(connection: sqlite3.Connection) -> set[str]:
    rows = connection.execute(
        """
        SELECT name
        FROM sqlite_master
        WHERE type = 'table'
          AND name NOT LIKE 'sqlite_%'
        """
    ).fetchall()
    return {str(row[0]) for row in rows}


def read_schema_version(connection: sqlite3.Connection) -> int:
    tables = _user_tables(connection)
    if "schema_meta" not in tables:
        raise SchemaVersionError(
            "Agent Runtime database has no schema_meta table."
        )

    row = connection.execute(
        "SELECT value FROM schema_meta WHERE key = ?",
        (SCHEMA_VERSION_KEY,),
    ).fetchone()
    if row is None:
        raise SchemaVersionError(
            "Agent Runtime database has no schema version."
        )

    try:
        return int(row[0])
    except (TypeError, ValueError) as exc:
        raise SchemaVersionError(
            "Agent Runtime schema version is invalid."
        ) from exc


def _set_schema_version(
    connection: sqlite3.Connection,
    version: int,
) -> None:
    connection.execute(
        "UPDATE schema_meta SET value = ? WHERE key = ?",
        (str(version), SCHEMA_VERSION_KEY),
    )
    connection.execute(f"PRAGMA user_version = {version}")


def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        ALTER TABLE tasks
        ADD COLUMN completion_criteria_json TEXT NOT NULL DEFAULT '[]'
        """
    )
    connection.execute(
        """
        CREATE TABLE clarifications (
            clarification_id TEXT PRIMARY KEY,
            task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
            step_id TEXT,
            status TEXT NOT NULL,
            question TEXT NOT NULL,
            reason TEXT,
            options_json TEXT NOT NULL,
            answer TEXT,
            created_at TEXT NOT NULL,
            resolved_at TEXT
        )
        """
    )
    connection.execute(
        """
        CREATE INDEX idx_clarifications_task_status
        ON clarifications(task_id, status)
        """
    )
    _set_schema_version(connection, 2)


MIGRATIONS = {
    1: _migrate_v1_to_v2,
}


def migrate_schema(connection: sqlite3.Connection) -> int:
    version = read_schema_version(connection)
    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            "Agent Runtime database uses a newer schema "
            f"version ({version}) than this runtime "
            f"supports ({SCHEMA_VERSION})."
        )

    while version < SCHEMA_VERSION:
        migration = MIGRATIONS.get(version)
        if migration is None:
            raise SchemaVersionError(
                "Agent Runtime database requires migration from "
                f"schema version {version} to {SCHEMA_VERSION}; "
                "no migration path is implemented."
            )
        try:
            connection.execute("BEGIN IMMEDIATE")
            migration(connection)
            connection.commit()
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        version = read_schema_version(connection)

    return version


def validate_schema(connection: sqlite3.Connection) -> int:
    version = read_schema_version(connection)

    if version > SCHEMA_VERSION:
        raise SchemaVersionError(
            "Agent Runtime database uses a newer schema "
            f"version ({version}) than this runtime "
            f"supports ({SCHEMA_VERSION})."
        )
    if version < SCHEMA_VERSION:
        raise SchemaVersionError(
            "Agent Runtime database requires migration from "
            f"schema version {version} to {SCHEMA_VERSION}."
        )

    tables = _user_tables(connection)
    missing = sorted(REQUIRED_TABLES - tables)
    if missing:
        raise SchemaVersionError(
            "Agent Runtime database schema is incomplete; "
            "missing tables: " + ", ".join(missing)
        )

    task_columns = {
        str(row[1])
        for row in connection.execute("PRAGMA table_info(tasks)").fetchall()
    }
    if "completion_criteria_json" not in task_columns:
        raise SchemaVersionError(
            "Agent Runtime tasks table is missing completion_criteria_json."
        )

    return version


def initialize_or_validate_schema(
    connection: sqlite3.Connection,
) -> int:
    tables = _user_tables(connection)

    if tables:
        version = read_schema_version(connection)
        if version < SCHEMA_VERSION:
            migrate_schema(connection)
        return validate_schema(connection)

    try:
        connection.execute("BEGIN IMMEDIATE")
        for statement in SCHEMA_STATEMENTS:
            connection.execute(statement)
        connection.execute(
            "INSERT INTO schema_meta(key, value) VALUES (?, ?)",
            (SCHEMA_VERSION_KEY, str(SCHEMA_VERSION)),
        )
        connection.execute(
            f"PRAGMA user_version = {SCHEMA_VERSION}"
        )
        connection.commit()
    except BaseException:
        if connection.in_transaction:
            connection.rollback()
        raise

    return validate_schema(connection)
