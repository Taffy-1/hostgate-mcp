import asyncio
import sqlite3

import pytest

from auth.database import (
    SQLiteOAuthDatabase,
)

from auth.models import (
    LocalRefreshToken,
    RefreshTokenRotationResult,
    StoredRefreshToken,
    StoredRefreshTokenFamily,
    hash_secret,
    unix_time,
)

from auth.refresh_token_registry import (
    OAuthRefreshTokenRegistryError,
    SQLiteOAuthRefreshTokenRegistry,
)

from auth.refresh_token_registry import (
    REFRESH_TOKEN_REPLAY_REVOKE_REASON,
    OAuthRefreshTokenRegistryError,
    SQLiteOAuthRefreshTokenRegistry,
)

# ============================================================
# Helpers
# ============================================================


def make_refresh_token(
    *,
    raw_token: str = "raw-refresh-token",
    family_id: str = "family-1",
    client_id: str = "client-1",
    resource: str = (
        "https://example.com/mcp"
    ),
    subject: str | None = "owner",
    scopes: list[str] | None = None,
    generation: int = 0,
    issued_at: int | None = None,
    expires_at: int | None = None,
    status: str = "active",
) -> LocalRefreshToken:

    now = unix_time()

    if issued_at is None:
        issued_at = now - 10

    if expires_at is None:
        expires_at = now + 3600

    if scopes is None:
        scopes = [
            "local_file.read",
            "offline_access",
        ]

    return LocalRefreshToken(
        token=raw_token,
        client_id=client_id,
        scopes=scopes,
        expires_at=expires_at,
        subject=subject,
        resource=resource,
        family_id=family_id,
        generation=generation,
        issued_at=issued_at,
        status=status,  # type: ignore
    )


@pytest.fixture
def database(
    tmp_path,
):

    return SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )


@pytest.fixture
def registry(
    database,
):

    return (
        SQLiteOAuthRefreshTokenRegistry(
            database
        )
    )


# ============================================================
# Registry initialization
# ============================================================


def test_registry_accepts_shared_database(
    database,
):

    registry = (
        SQLiteOAuthRefreshTokenRegistry(
            database
        )
    )

    assert (
        registry.database
        is
        database
    )

    assert (
        registry.database_path
        ==
        database.database_path
    )


def test_registry_initializes_current_schema(
    tmp_path,
):

    registry = (
        SQLiteOAuthRefreshTokenRegistry(
            tmp_path / "oauth.db"
        )
    )

    with registry.database.connection() as db:

        tables = {
            row["name"]
            for row in db.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                """
            ).fetchall()
        }

    assert (
        "refresh_token_families"
        in tables
    )

    assert (
        "refresh_tokens"
        in tables
    )


# ============================================================
# Family creation
# ============================================================


@pytest.mark.asyncio
async def test_create_refresh_token_family(
    registry,
):

    token = make_refresh_token()

    family = await registry.create_family(
        token
    )

    assert (
        family.family_id
        ==
        "family-1"
    )

    assert (
        family.client_id
        ==
        "client-1"
    )

    assert (
        family.resource
        ==
        "https://example.com/mcp"
    )

    assert (
        family.subject
        ==
        "owner"
    )

    assert (
        family.created_at
        ==
        token.issued_at
    )

    assert (
        family.expires_at
        ==
        token.expires_at
    )

    assert (
        family.revoked()
        is False
    )


@pytest.mark.asyncio
async def test_create_family_persists_generation_zero(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    with registry.database.connection() as db:

        row = db.execute(
            """
            SELECT
                token_hash,
                family_id,
                generation,
                scopes_json,
                issued_at,
                status,
                consumed_at,
                replaced_by_hash

            FROM refresh_tokens
            """
        ).fetchone()

    assert row is not None

    assert (
        row["token_hash"]
        ==
        hash_secret(
            token.token
        )
    )

    assert (
        row["family_id"]
        ==
        token.family_id
    )

    assert (
        row["generation"]
        ==
        0
    )

    assert (
        row["issued_at"]
        ==
        token.issued_at
    )

    assert (
        row["status"]
        ==
        "active"
    )

    assert (
        row["consumed_at"]
        is None
    )

    assert (
        row["replaced_by_hash"]
        is None
    )

    assert (
        row["scopes_json"]
        ==
        (
            '["local_file.read",'
            '"offline_access"]'
        )
    )


# ============================================================
# Raw-token secrecy
# ============================================================


@pytest.mark.asyncio
async def test_raw_refresh_token_is_not_stored(
    registry,
):

    raw_token = (
        "VERY-SECRET-RAW-REFRESH-TOKEN-"
        "DO-NOT-PERSIST"
    )

    token = make_refresh_token(
        raw_token=raw_token
    )

    await registry.create_family(
        token
    )

    with registry.database.connection() as db:

        row = db.execute(
            """
            SELECT
                token_hash,
                scopes_json

            FROM refresh_tokens
            """
        ).fetchone()

    assert row is not None

    assert (
        row["token_hash"]
        !=
        raw_token
    )

    assert (
        row["token_hash"]
        ==
        hash_secret(
            raw_token
        )
    )

    assert (
        raw_token
        not in row["scopes_json"]
    )


@pytest.mark.asyncio
async def test_raw_refresh_token_not_present_in_database_files(
    registry,
):

    raw_token = (
        "UNIQUE-RAW-REFRESH-TOKEN-"
        "MUST-NEVER-HIT-DISK"
    )

    await registry.create_family(
        make_refresh_token(
            raw_token=raw_token
        )
    )

    raw_bytes = raw_token.encode(
        "utf-8"
    )

    database_path = (
        registry.database_path
    )

    candidates = [
        database_path,
        database_path.with_name(
            database_path.name
            + "-wal"
        ),
    ]

    for path in candidates:

        if path.exists():

            assert (
                raw_bytes
                not in
                path.read_bytes()
            )


# ============================================================
# Family/token atomicity
# ============================================================


@pytest.mark.asyncio
async def test_family_and_generation_zero_are_atomic(
    registry,
):

    raw_token = (
        "same-refresh-token"
    )

    first = make_refresh_token(
        raw_token=raw_token,
        family_id="family-1",
    )

    await registry.create_family(
        first
    )

    # Different family, but exactly the same raw token.
    #
    # The family INSERT succeeds first, while the token
    # INSERT then conflicts on token_hash.
    #
    # The entire second transaction must roll back.
    second = make_refresh_token(
        raw_token=raw_token,
        family_id="family-2",
    )

    with pytest.raises(
        OAuthRefreshTokenRegistryError
    ):

        await registry.create_family(
            second
        )

    with registry.database.connection() as db:

        family_rows = db.execute(
            """
            SELECT family_id
            FROM refresh_token_families
            ORDER BY family_id
            """
        ).fetchall()

        token_rows = db.execute(
            """
            SELECT
                token_hash,
                family_id
            FROM refresh_tokens
            """
        ).fetchall()

    assert (
        [
            row["family_id"]
            for row in family_rows
        ]
        ==
        [
            "family-1"
        ]
    )

    assert len(
        token_rows
    ) == 1

    assert (
        token_rows[0]["family_id"]
        ==
        "family-1"
    )


@pytest.mark.asyncio
async def test_duplicate_family_rejected(
    registry,
):

    await registry.create_family(
        make_refresh_token(
            raw_token="token-1",
            family_id="family-1",
        )
    )

    with pytest.raises(
        OAuthRefreshTokenRegistryError
    ):

        await registry.create_family(
            make_refresh_token(
                raw_token="token-2",
                family_id="family-1",
            )
        )

    with registry.database.connection() as db:

        token_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_tokens
            """
        ).fetchone()

    assert token_count is not None

    assert (
        token_count["count"]
        ==
        1
    )


# ============================================================
# Initial-token validation
# ============================================================


@pytest.mark.asyncio
async def test_initial_token_requires_generation_zero(
    registry,
):

    token = make_refresh_token(
        generation=1
    )

    with pytest.raises(
        ValueError,
        match=(
            "generation 0"
        ),
    ):

        await registry.create_family(
            token
        )


@pytest.mark.asyncio
async def test_initial_token_requires_active_status(
    registry,
):

    token = make_refresh_token(
        status="rotated"
    )

    with pytest.raises(
        ValueError,
        match=(
            "must be active"
        ),
    ):

        await registry.create_family(
            token
        )


@pytest.mark.asyncio
async def test_family_requires_expiration(
    registry,
):

    token = LocalRefreshToken(
        token="refresh-token",
        client_id="client-1",
        scopes=[
            "local_file.read",
        ],
        expires_at=None,
        subject="owner",
        resource=(
            "https://example.com/mcp"
        ),
        family_id="family-1",
        generation=0,
        issued_at=unix_time(),
        status="active",
    )

    with pytest.raises(
        ValueError,
        match=(
            "requires an expiration"
        ),
    ):

        await registry.create_family(
            token
        )


@pytest.mark.asyncio
async def test_create_family_rejects_wrong_type(
    registry,
):

    with pytest.raises(
        TypeError,
        match="LocalRefreshToken",
    ):

        await registry.create_family(
            object()  # type: ignore
        )


# ============================================================
# Refresh-token lookup
# ============================================================


@pytest.mark.asyncio
async def test_load_refresh_token(
    registry,
):

    original = make_refresh_token()

    await registry.create_family(
        original
    )

    loaded = (
        await registry
        .load_refresh_token(
            original.token
        )
    )

    assert loaded is not None

    assert (
        loaded.token
        ==
        original.token
    )

    assert (
        loaded.client_id
        ==
        original.client_id
    )

    assert (
        loaded.family_id
        ==
        original.family_id
    )

    assert (
        loaded.generation
        ==
        0
    )

    assert (
        loaded.status
        ==
        "active"
    )

    assert (
        loaded.scopes
        ==
        original.scopes
    )

    assert (
        loaded.resource
        ==
        original.resource
    )

    assert (
        loaded.subject
        ==
        original.subject
    )

    assert (
        loaded.expires_at
        ==
        original.expires_at
    )


@pytest.mark.asyncio
async def test_missing_refresh_token_returns_none(
    registry,
):

    result = (
        await registry
        .load_refresh_token(
            "does-not-exist"
        )
    )

    assert result is None


@pytest.mark.asyncio
async def test_empty_refresh_token_returns_none(
    registry,
):

    assert (
        await registry
        .load_refresh_token("")
        is None
    )


@pytest.mark.asyncio
async def test_load_refresh_token_rejects_non_string(
    registry,
):

    with pytest.raises(
        TypeError,
        match=(
            "raw_token must be a string"
        ),
    ):

        await registry.load_refresh_token(
            123  # type: ignore
        )


# ============================================================
# Persistence across registry instances
# ============================================================


@pytest.mark.asyncio
async def test_refresh_token_persists_across_registry_instances(
    tmp_path,
):

    db_path = (
        tmp_path / "oauth.db"
    )

    first = (
        SQLiteOAuthRefreshTokenRegistry(
            db_path
        )
    )

    token = make_refresh_token()

    await first.create_family(
        token
    )

    # Simulate process/registry reconstruction.
    second = (
        SQLiteOAuthRefreshTokenRegistry(
            db_path
        )
    )

    loaded = (
        await second
        .load_refresh_token(
            token.token
        )
    )

    assert loaded is not None

    assert (
        loaded.family_id
        ==
        token.family_id
    )

    assert (
        loaded.token
        ==
        token.token
    )


# ============================================================
# Client binding
# ============================================================


@pytest.mark.asyncio
async def test_load_refresh_token_with_correct_client(
    registry,
):

    token = make_refresh_token(
        client_id="client-1"
    )

    await registry.create_family(
        token
    )

    loaded = (
        await registry
        .load_refresh_token(
            token.token,
            client_id="client-1",
        )
    )

    assert loaded is not None


@pytest.mark.asyncio
async def test_load_refresh_token_wrong_client_returns_none(
    registry,
):

    token = make_refresh_token(
        client_id="client-1"
    )

    await registry.create_family(
        token
    )

    loaded = (
        await registry
        .load_refresh_token(
            token.token,
            client_id="client-2",
        )
    )

    assert loaded is None


@pytest.mark.asyncio
async def test_empty_client_id_returns_none(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    loaded = (
        await registry
        .load_refresh_token(
            token.token,
            client_id="",
        )
    )

    assert loaded is None


@pytest.mark.asyncio
async def test_non_string_client_id_rejected(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    with pytest.raises(
        TypeError,
        match=(
            "client_id must be a string"
        ),
    ):

        await registry.load_refresh_token(
            token.token,
            client_id=123,  # type: ignore
        )


# ============================================================
# Rotated-token lookup
# ============================================================


@pytest.mark.asyncio
async def test_rotated_refresh_token_remains_loadable(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    replacement_hash = hash_secret(
        "replacement-refresh-token"
    )

    consumed_at = unix_time()

    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_tokens

            SET
                status = 'rotated',
                consumed_at = ?,
                replaced_by_hash = ?

            WHERE token_hash = ?
            """,
            (
                consumed_at,
                replacement_hash,
                hash_secret(
                    token.token
                ),
            ),
        )

    loaded = (
        await registry
        .load_refresh_token(
            token.token
        )
    )

    assert loaded is not None

    assert (
        loaded.status
        ==
        "rotated"
    )

    assert (
        loaded.generation
        ==
        0
    )


# ============================================================
# Expired / revoked family
# ============================================================


@pytest.mark.asyncio
async def test_expired_family_token_returns_none(
    registry,
):

    now = unix_time()

    token = make_refresh_token(
        issued_at=now - 100,
        expires_at=now + 3600,
    )

    await registry.create_family(
        token
    )

    # Make the family expired while preserving:
    #
    # expires_at > created_at
    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_token_families

            SET expires_at = ?

            WHERE family_id = ?
            """,
            (
                now - 1,
                token.family_id,
            ),
        )

    loaded = (
        await registry
        .load_refresh_token(
            token.token
        )
    )

    assert loaded is None


@pytest.mark.asyncio
async def test_revoked_family_token_returns_none(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    revoked_at = unix_time()

    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_token_families

            SET
                revoked_at = ?,
                revoke_reason = ?

            WHERE family_id = ?
            """,
            (
                revoked_at,
                "manual_revocation",
                token.family_id,
            ),
        )

    loaded = (
        await registry
        .load_refresh_token(
            token.token
        )
    )

    assert loaded is None


# ============================================================
# Corrupted persistent state
# ============================================================


@pytest.mark.asyncio
async def test_invalid_scopes_json_fails_closed(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    # schema.py deliberately leaves JSON semantic validation
    # to the Python registry layer.
    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_tokens

            SET scopes_json = ?

            WHERE token_hash = ?
            """,
            (
                "definitely-not-json",
                hash_secret(
                    token.token
                ),
            ),
        )

    with pytest.raises(
        OAuthRefreshTokenRegistryError,
        match=(
            "Stored refresh-token state "
            "is invalid"
        ),
    ):

        await registry.load_refresh_token(
            token.token
        )


@pytest.mark.asyncio
async def test_non_array_scopes_json_fails_closed(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_tokens

            SET scopes_json = ?

            WHERE token_hash = ?
            """,
            (
                '{"scope":"local_file.read"}',
                hash_secret(
                    token.token
                ),
            ),
        )

    with pytest.raises(
        OAuthRefreshTokenRegistryError
    ):

        await registry.load_refresh_token(
            token.token
        )


@pytest.mark.asyncio
async def test_duplicate_persisted_scopes_fail_closed(
    registry,
):

    token = make_refresh_token()

    await registry.create_family(
        token
    )

    with registry.database.transaction() as db:

        db.execute(
            """
            UPDATE refresh_tokens

            SET scopes_json = ?

            WHERE token_hash = ?
            """,
            (
                (
                    '["local_file.read",'
                    '"local_file.read"]'
                ),
                hash_secret(
                    token.token
                ),
            ),
        )

    with pytest.raises(
        OAuthRefreshTokenRegistryError
    ):

        await registry.load_refresh_token(
            token.token
        )

# ============================================================
# Rotation helpers
# ============================================================


def make_replacement_token(
    previous: LocalRefreshToken,
    *,
    raw_token: str = "replacement-refresh-token",
    scopes: list[str] | None = None,
    generation: int | None = None,
    issued_at: int | None = None,
    family_id: str | None = None,
    client_id: str | None = None,
    resource: str | None = None,
    subject: str | None = None,
    expires_at: int | None = None,
    status: str = "active",
) -> LocalRefreshToken:

    if scopes is None:
        scopes = list(
            previous.scopes
        )

    if generation is None:
        generation = (
            previous.generation
            + 1
        )

    if issued_at is None:
        issued_at = max(
            unix_time(),
            previous.issued_at + 1,
        )

    if family_id is None:
        family_id = (
            previous.family_id
        )

    if client_id is None:
        client_id = (
            previous.client_id
        )

    if resource is None:
        resource = (
            previous.resource
        )

    if subject is None:
        subject = (
            previous.subject
        )

    if expires_at is None:
        expires_at = (
            previous.expires_at
        )

    return LocalRefreshToken(
        token=raw_token,
        client_id=client_id,
        scopes=scopes,
        expires_at=expires_at,
        subject=subject,
        resource=resource,
        family_id=family_id,
        generation=generation,
        issued_at=issued_at,
        status=status,  # type: ignore
    )


# ============================================================
# Basic rotation
# ============================================================


@pytest.mark.asyncio
async def test_rotate_refresh_token(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    result = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )
    )

    assert result is not None

    assert (
        result.outcome
        ==
        "rotated"
    )

    assert (
        result.rotated
        is True
    )

    assert (
        result.replay_detected
        is False
    )

    assert (
        result.previous.generation
        ==
        0
    )

    assert (
        result.previous.status
        ==
        "rotated"
    )

    assert result.issued is not None

    assert (
        result.issued.generation
        ==
        1
    )

    assert (
        result.issued.status
        ==
        "active"
    )

    assert (
        result.previous.replaced_by_hash
        ==
        result.issued.token_hash
    )


@pytest.mark.asyncio
async def test_rotation_persists_both_generations(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    await registry.rotate_refresh_token(
        rt0.token,
        rt1,
        client_id=rt0.client_id,
    )

    with registry.database.connection() as db:

        rows = db.execute(
            """
            SELECT
                token_hash,
                generation,
                status,
                consumed_at,
                replaced_by_hash

            FROM refresh_tokens

            WHERE family_id = ?

            ORDER BY generation
            """,
            (
                rt0.family_id,
            ),
        ).fetchall()

    assert len(
        rows
    ) == 2

    assert (
        rows[0]["generation"]
        ==
        0
    )

    assert (
        rows[0]["status"]
        ==
        "rotated"
    )

    assert (
        rows[0]["consumed_at"]
        is not None
    )

    assert (
        rows[0]["replaced_by_hash"]
        ==
        hash_secret(
            rt1.token
        )
    )

    assert (
        rows[1]["generation"]
        ==
        1
    )

    assert (
        rows[1]["status"]
        ==
        "active"
    )

    assert (
        rows[1]["consumed_at"]
        is None
    )

    assert (
        rows[1]["replaced_by_hash"]
        is None
    )


@pytest.mark.asyncio
async def test_rotated_old_token_and_new_token_are_loadable(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    await registry.rotate_refresh_token(
        rt0.token,
        rt1,
        client_id=rt0.client_id,
    )

    old_loaded = (
        await registry
        .load_refresh_token(
            rt0.token
        )
    )

    new_loaded = (
        await registry
        .load_refresh_token(
            rt1.token
        )
    )

    assert old_loaded is not None

    assert (
        old_loaded.status
        ==
        "rotated"
    )

    assert new_loaded is not None

    assert (
        new_loaded.status
        ==
        "active"
    )

    assert (
        new_loaded.generation
        ==
        1
    )


# ============================================================
# Multiple generations
# ============================================================


@pytest.mark.asyncio
async def test_multiple_refresh_token_rotations(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    first = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )
    )

    assert first is not None

    rt2 = make_replacement_token(
        rt1,
        raw_token="rt-2",
    )

    second = (
        await registry
        .rotate_refresh_token(
            rt1.token,
            rt2,
            client_id=rt1.client_id,
        )
    )

    assert second is not None

    assert (
        second.outcome
        ==
        "rotated"
    )

    assert (
        second.previous.generation
        ==
        1
    )

    assert second.issued is not None

    assert (
        second.issued.generation
        ==
        2
    )

    with registry.database.connection() as db:

        rows = db.execute(
            """
            SELECT
                generation,
                status

            FROM refresh_tokens

            WHERE family_id = ?

            ORDER BY generation
            """,
            (
                rt0.family_id,
            ),
        ).fetchall()

    assert [
        (
            row["generation"],
            row["status"],
        )
        for row in rows
    ] == [
        (
            0,
            "rotated",
        ),
        (
            1,
            "rotated",
        ),
        (
            2,
            "active",
        ),
    ]


# ============================================================
# Scope handling
# ============================================================


@pytest.mark.asyncio
async def test_rotation_allows_scope_narrowing(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0",
        scopes=[
            "local_file.read",
            "local_file.write",
            "offline_access",
        ],
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
        scopes=[
            "local_file.read",
            "offline_access",
        ],
    )

    result = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )
    )

    assert result is not None

    assert result.issued is not None

    assert (
        result.issued.scopes
        ==
        (
            "local_file.read",
            "offline_access",
        )
    )


@pytest.mark.asyncio
async def test_rotation_rejects_scope_escalation(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0",
        scopes=[
            "local_file.read",
        ],
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
        scopes=[
            "local_file.read",
            "local_file.write",
        ],
    )

    with pytest.raises(
        ValueError,
        match=(
            "cannot increase granted scopes"
        ),
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )

    # Validation failure must leave RT-0 untouched.
    loaded = (
        await registry
        .load_refresh_token(
            rt0.token
        )
    )

    assert loaded is not None

    assert (
        loaded.status
        ==
        "active"
    )

    with registry.database.connection() as db:

        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_tokens
            WHERE family_id = ?
            """,
            (
                rt0.family_id,
            ),
        ).fetchone()

    assert row is not None

    assert (
        row["count"]
        ==
        1
    )


# ============================================================
# Replacement binding validation
# ============================================================


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "field",
        "value",
        "message",
    ),
    [
        (
            "family_id",
            "other-family",
            "same family",
        ),
        (
            "client_id",
            "other-client",
            "client_id",
        ),
        (
            "resource",
            "https://evil.example/mcp",
            "resource",
        ),
    ],
)
async def test_rotation_rejects_changed_security_binding(
    registry,
    field,
    value,
    message,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    kwargs = {
        field: value,
    }

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
        **kwargs,
    )

    with pytest.raises(
        ValueError,
        match=message,
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )


@pytest.mark.asyncio
async def test_rotation_rejects_changed_subject(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0",
        subject="owner",
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
        subject="different-owner",
    )

    with pytest.raises(
        ValueError,
        match="subject",
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )


@pytest.mark.asyncio
async def test_rotation_rejects_changed_family_expiration(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    assert (
        rt0.expires_at
        is not None
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
        expires_at=(
            rt0.expires_at + 100
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "preserve family expiration"
        ),
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )


@pytest.mark.asyncio
async def test_rotation_requires_next_generation(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt2 = make_replacement_token(
        rt0,
        raw_token="rt-2",
        generation=2,
    )

    with pytest.raises(
        ValueError,
        match=(
            "generation must immediately "
            "follow"
        ),
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt2,
            client_id=rt0.client_id,
        )


@pytest.mark.asyncio
async def test_rotation_rejects_reusing_same_secret(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="same-secret"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="same-secret",
    )

    with pytest.raises(
        ValueError,
        match=(
            "must use a new secret"
        ),
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )


# ============================================================
# Rotation lookup / client binding
# ============================================================


@pytest.mark.asyncio
async def test_rotation_unknown_token_returns_none(
    registry,
):

    replacement = make_refresh_token(
        raw_token="replacement",
        generation=1,
    )

    result = (
        await registry
        .rotate_refresh_token(
            "unknown-refresh-token",
            replacement,
            client_id="client-1",
        )
    )

    assert result is None


@pytest.mark.asyncio
async def test_rotation_wrong_client_returns_none_without_revocation(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0",
        client_id="client-1",
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    result = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            rt1,
            client_id="client-2",
        )
    )

    assert result is None

    with registry.database.connection() as db:

        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason

            FROM refresh_token_families

            WHERE family_id = ?
            """,
            (
                rt0.family_id,
            ),
        ).fetchone()

        token = db.execute(
            """
            SELECT status
            FROM refresh_tokens
            WHERE token_hash = ?
            """,
            (
                hash_secret(
                    rt0.token
                ),
            ),
        ).fetchone()

    assert family is not None

    assert (
        family["revoked_at"]
        is None
    )

    assert (
        family["revoke_reason"]
        is None
    )

    assert token is not None

    assert (
        token["status"]
        ==
        "active"
    )


# ============================================================
# Replay detection
# ============================================================


@pytest.mark.asyncio
async def test_replaying_rotated_token_revokes_family(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    first = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            rt1,
            client_id=rt0.client_id,
        )
    )

    assert first is not None

    # Candidate supplied during replay must never be
    # persisted.
    replay_candidate = (
        make_replacement_token(
            rt0,
            raw_token="rt-1-replay-candidate",
        )
    )

    replay = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            replay_candidate,
            client_id=rt0.client_id,
        )
    )

    assert replay is not None

    assert (
        replay.outcome
        ==
        "replay_detected"
    )

    assert (
        replay.replay_detected
        is True
    )

    assert (
        replay.issued
        is None
    )

    assert (
        replay.family.revoked()
        is True
    )

    assert (
        replay.family.revoke_reason
        ==
        REFRESH_TOKEN_REPLAY_REVOKE_REASON
    )


@pytest.mark.asyncio
async def test_replay_revocation_makes_entire_family_unusable(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    await registry.rotate_refresh_token(
        rt0.token,
        rt1,
        client_id=rt0.client_id,
    )

    replay_candidate = (
        make_replacement_token(
            rt0,
            raw_token="unused-replay-candidate",
        )
    )

    replay = (
        await registry
        .rotate_refresh_token(
            rt0.token,
            replay_candidate,
            client_id=rt0.client_id,
        )
    )

    assert replay is not None

    assert (
        replay.replay_detected
        is True
    )

    # Both the replayed RT-0 and the newer RT-1 become
    # unusable because revocation is family-level.
    assert (
        await registry
        .load_refresh_token(
            rt0.token
        )
        is None
    )

    assert (
        await registry
        .load_refresh_token(
            rt1.token
        )
        is None
    )


@pytest.mark.asyncio
async def test_replay_does_not_persist_candidate_token(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    rt1 = make_replacement_token(
        rt0,
        raw_token="rt-1",
    )

    await registry.rotate_refresh_token(
        rt0.token,
        rt1,
        client_id=rt0.client_id,
    )

    replay_candidate = (
        make_replacement_token(
            rt0,
            raw_token="never-persist-this",
        )
    )

    await registry.rotate_refresh_token(
        rt0.token,
        replay_candidate,
        client_id=rt0.client_id,
    )

    with registry.database.connection() as db:

        candidate = db.execute(
            """
            SELECT token_hash
            FROM refresh_tokens
            WHERE token_hash = ?
            """,
            (
                hash_secret(
                    replay_candidate.token
                ),
            ),
        ).fetchone()

        rows = db.execute(
            """
            SELECT
                generation,
                status

            FROM refresh_tokens

            WHERE family_id = ?

            ORDER BY generation
            """,
            (
                rt0.family_id,
            ),
        ).fetchall()

    assert candidate is None

    # Only RT-0 and the legitimate RT-1 exist.
    assert len(
        rows
    ) == 2

    assert (
        rows[0]["status"]
        ==
        "rotated"
    )

    # Family revocation does not falsify the actual token
    # rotation chain. RT-1 remains locally "active" while
    # the family makes it globally unusable.
    assert (
        rows[1]["status"]
        ==
        "active"
    )


# ============================================================
# Rotation transaction rollback
# ============================================================


@pytest.mark.asyncio
async def test_failed_replacement_insert_rolls_back_old_token(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="family-1-rt-0",
        family_id="family-1",
    )

    await registry.create_family(
        rt0
    )

    # Occupy the token_hash that the replacement will try
    # to use.
    collision = make_refresh_token(
        raw_token="collision-secret",
        family_id="family-2",
        client_id="client-2",
    )

    await registry.create_family(
        collision
    )

    replacement = (
        make_replacement_token(
            rt0,
            raw_token="collision-secret",
        )
    )

    # Inside rotation:
    #
    #   UPDATE RT-0 -> rotated       succeeds
    #   INSERT replacement           fails UNIQUE(token_hash)
    #
    # The UPDATE must roll back.
    with pytest.raises(
        OAuthRefreshTokenRegistryError,
        match=(
            "Failed to rotate refresh token"
        ),
    ):

        await registry.rotate_refresh_token(
            rt0.token,
            replacement,
            client_id=rt0.client_id,
        )

    loaded = (
        await registry
        .load_refresh_token(
            rt0.token
        )
    )

    assert loaded is not None

    assert (
        loaded.status
        ==
        "active"
    )

    with registry.database.connection() as db:

        row = db.execute(
            """
            SELECT
                status,
                consumed_at,
                replaced_by_hash

            FROM refresh_tokens

            WHERE token_hash = ?
            """,
            (
                hash_secret(
                    rt0.token
                ),
            ),
        ).fetchone()

    assert row is not None

    assert (
        row["status"]
        ==
        "active"
    )

    assert (
        row["consumed_at"]
        is None
    )

    assert (
        row["replaced_by_hash"]
        is None
    )


# ============================================================
# Concurrent rotation
# ============================================================


@pytest.mark.asyncio
async def test_concurrent_rotation_allows_one_winner_and_detects_replay(
    registry,
):

    rt0 = make_refresh_token(
        raw_token="rt-0"
    )

    await registry.create_family(
        rt0
    )

    candidate_a = (
        make_replacement_token(
            rt0,
            raw_token="rt-1-a",
        )
    )

    candidate_b = (
        make_replacement_token(
            rt0,
            raw_token="rt-1-b",
        )
    )

    results = await asyncio.gather(
        registry.rotate_refresh_token(
            rt0.token,
            candidate_a,
            client_id=rt0.client_id,
        ),
        registry.rotate_refresh_token(
            rt0.token,
            candidate_b,
            client_id=rt0.client_id,
        ),
    )

    assert all(
        result is not None
        for result in results
    )

    outcomes = sorted(
        result.outcome
        for result in results
        if result is not None
    )

    assert outcomes == [
        "replay_detected",
        "rotated",
    ]

    successful = next(
        result
        for result in results
        if (
            result is not None
            and
            result.rotated
        )
    )

    replay = next(
        result
        for result in results
        if (
            result is not None
            and
            result.replay_detected
        )
    )

    assert successful.issued is not None

    assert (
        replay.family.revoked()
        is True
    )

    with registry.database.connection() as db:

        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason

            FROM refresh_token_families

            WHERE family_id = ?
            """,
            (
                rt0.family_id,
            ),
        ).fetchone()

        rows = db.execute(
            """
            SELECT
                token_hash,
                generation,
                status

            FROM refresh_tokens

            WHERE family_id = ?

            ORDER BY generation
            """,
            (
                rt0.family_id,
            ),
        ).fetchall()

    assert family is not None

    assert (
        family["revoked_at"]
        is not None
    )

    assert (
        family["revoke_reason"]
        ==
        REFRESH_TOKEN_REPLAY_REVOKE_REASON
    )

    # There must be exactly one generation-1 token.
    #
    # The losing concurrent candidate must never be
    # inserted.
    assert len(
        rows
    ) == 2

    assert [
        row["generation"]
        for row in rows
    ] == [
        0,
        1,
    ]

    assert (
        rows[0]["status"]
        ==
        "rotated"
    )

    assert (
        rows[1]["status"]
        ==
        "active"
    )

    assert (
        rows[1]["token_hash"]
        ==
        successful.issued.token_hash
    )

    # The successful RT-1 is nevertheless unusable after
    # the second request detects replay and revokes the
    # complete family.
    winner_raw_token = (
        candidate_a.token
        if (
            hash_secret(
                candidate_a.token
            )
            ==
            successful.issued.token_hash
        )
        else
        candidate_b.token
    )

    assert (
        await registry
        .load_refresh_token(
            winner_raw_token
        )
        is None
    )


# ============================================================
# Public rotation API validation
# ============================================================


@pytest.mark.asyncio
async def test_rotate_rejects_non_string_raw_token(
    registry,
):

    replacement = make_refresh_token(
        generation=1
    )

    with pytest.raises(
        TypeError,
        match=(
            "raw_token must be a string"
        ),
    ):

        await registry.rotate_refresh_token(
            123,  # type: ignore
            replacement,
            client_id="client-1",
        )


@pytest.mark.asyncio
async def test_rotate_empty_raw_token_returns_none(
    registry,
):

    replacement = make_refresh_token(
        generation=1
    )

    assert (
        await registry
        .rotate_refresh_token(
            "",
            replacement,
            client_id="client-1",
        )
        is None
    )


@pytest.mark.asyncio
async def test_rotate_rejects_invalid_replacement_type(
    registry,
):

    with pytest.raises(
        TypeError,
        match="replacement",
    ):

        await registry.rotate_refresh_token(
            "rt-0",
            object(),  # type: ignore
            client_id="client-1",
        )


@pytest.mark.asyncio
async def test_rotate_rejects_non_string_client_id(
    registry,
):

    replacement = make_refresh_token(
        generation=1
    )

    with pytest.raises(
        TypeError,
        match=(
            "client_id must be a string"
        ),
    ):

        await registry.rotate_refresh_token(
            "rt-0",
            replacement,
            client_id=123,  # type: ignore
        )


@pytest.mark.asyncio
async def test_rotate_empty_client_id_returns_none(
    registry,
):

    replacement = make_refresh_token(
        generation=1
    )

    assert (
        await registry
        .rotate_refresh_token(
            "rt-0",
            replacement,
            client_id="",
        )
        is None
    )
