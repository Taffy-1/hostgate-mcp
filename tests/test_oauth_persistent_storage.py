import pytest

from mcp.server.auth.provider import AccessToken

from auth.access_token_registry import (
    SQLiteOAuthAccessTokenRegistry,
)
from auth.client_registry import (
    SQLiteOAuthClientRegistry,
)
from auth.database import SQLiteOAuthDatabase
from auth.models import (
    LocalRefreshToken,
    REFRESH_TOKEN_FAMILY_CLAIM,
    unix_time,
)
from auth.persistent_storage import (
    PersistentClientOAuthStorage,
)
from auth.refresh_token_registry import (
    SQLiteOAuthRefreshTokenRegistry,
)
from tests.test_oauth_client_registry import (
    make_client,
)


RESOURCE = "https://example.com/mcp"
READ_SCOPE = "local_file.read"


# ============================================================
# Helpers
# ============================================================


def make_refresh_token(
    *,
    raw_token: str = "refresh-token-0",
    family_id: str = "family-1",
    client_id: str = "client-1",
) -> LocalRefreshToken:
    now = unix_time()

    return LocalRefreshToken(
        token=raw_token,
        client_id=client_id,
        scopes=[
            READ_SCOPE,
            "offline_access",
        ],
        expires_at=now + 3600,
        subject="owner",
        resource=RESOURCE,
        family_id=family_id,
        generation=0,
        issued_at=now - 10,
        status="active",
    )


def make_access_token(
    *,
    raw_token: str = "access-token",
    client_id: str = "client-1",
    family_id: str | None = None,
) -> AccessToken:
    claims = {}

    if family_id is not None:
        claims[
            REFRESH_TOKEN_FAMILY_CLAIM
        ] = family_id

    return AccessToken(
        token=raw_token,
        client_id=client_id,
        scopes=[READ_SCOPE],
        expires_at=unix_time() + 3600,
        resource=RESOURCE,
        subject="owner",
        claims=claims,
    )


def make_storage(
    database: SQLiteOAuthDatabase,
) -> PersistentClientOAuthStorage:
    client_registry = (
        SQLiteOAuthClientRegistry(
            database
        )
    )
    refresh_token_registry = (
        SQLiteOAuthRefreshTokenRegistry(
            database
        )
    )
    access_token_registry = (
        SQLiteOAuthAccessTokenRegistry(
            database
        )
    )

    return PersistentClientOAuthStorage(
        client_registry=client_registry,
        refresh_token_registry=(
            refresh_token_registry
        ),
        access_token_registry=(
            access_token_registry
        ),
    )


# ============================================================
# Construction
# ============================================================


def test_storage_accepts_shared_registries(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    client_registry = (
        SQLiteOAuthClientRegistry(
            database
        )
    )
    refresh_registry = (
        SQLiteOAuthRefreshTokenRegistry(
            database
        )
    )
    access_registry = (
        SQLiteOAuthAccessTokenRegistry(
            database
        )
    )

    storage = PersistentClientOAuthStorage(
        client_registry=client_registry,
        refresh_token_registry=(
            refresh_registry
        ),
        access_token_registry=(
            access_registry
        ),
    )

    assert (
        storage.refresh_token_registry
        is refresh_registry
    )
    assert (
        storage.access_token_registry
        is access_registry
    )
    assert (
        client_registry.database
        is database
    )
    assert (
        refresh_registry.database
        is database
    )
    assert (
        access_registry.database
        is database
    )


def test_all_registries_share_database(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)

    assert (
        storage
        .refresh_token_registry
        .database_path
        == database.database_path
    )
    assert (
        storage
        .access_token_registry
        .database
        .database_path
        == database.database_path
    )


# ============================================================
# Client delegation
# ============================================================


@pytest.mark.asyncio
async def test_persistent_storage_saves_and_loads_client(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    client_info = make_client()

    stored = await storage.save_client(
        client_info
    )
    loaded = await storage.get_client(
        client_info.client_id
    )

    assert stored is not None
    assert loaded is not None
    assert (
        loaded.client_info.client_id
        == client_info.client_id
    )
    assert (
        loaded.registered_at
        == stored.registered_at
    )


@pytest.mark.asyncio
async def test_persistent_storage_removes_client(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    client_info = make_client()

    await storage.save_client(
        client_info
    )

    removed = await storage.remove_client(
        client_info.client_id
    )

    assert removed is True
    assert (
        await storage.get_client(
            client_info.client_id
        )
        is None
    )


@pytest.mark.asyncio
async def test_remove_missing_client_returns_false(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)

    removed = await storage.remove_client(
        "missing-client"
    )

    assert removed is False


# ============================================================
# Persistent OAuth state
# ============================================================


@pytest.mark.asyncio
async def test_client_and_refresh_token_survive_restart(
    tmp_path,
):
    db_path = tmp_path / "oauth.db"

    database_1 = SQLiteOAuthDatabase(
        db_path
    )
    storage_1 = make_storage(
        database_1
    )
    client_info = make_client()

    await storage_1.save_client(
        client_info
    )

    refresh_token = make_refresh_token(
        client_id=client_info.client_id
    )

    await (
        storage_1
        .refresh_token_registry
        .create_family(
            refresh_token
        )
    )

    database_2 = SQLiteOAuthDatabase(
        db_path
    )
    storage_2 = make_storage(
        database_2
    )

    loaded_client = (
        await storage_2.get_client(
            client_info.client_id
        )
    )
    loaded_refresh_token = (
        await storage_2
        .refresh_token_registry
        .load_refresh_token(
            refresh_token.token,
            client_id=(
                client_info.client_id
            ),
        )
    )

    assert loaded_client is not None
    assert (
        loaded_client
        .client_info
        .client_id
        == client_info.client_id
    )
    assert loaded_refresh_token is not None
    assert (
        loaded_refresh_token.token
        == refresh_token.token
    )
    assert (
        loaded_refresh_token.family_id
        == refresh_token.family_id
    )
    assert (
        loaded_refresh_token.generation
        == 0
    )


@pytest.mark.asyncio
async def test_access_token_survives_restart(
    tmp_path,
):
    db_path = tmp_path / "oauth.db"

    database_1 = SQLiteOAuthDatabase(
        db_path
    )
    storage_1 = make_storage(
        database_1
    )

    token = make_access_token(
        raw_token="persistent-access-token"
    )

    await storage_1.save_access_token(
        token
    )

    assert (
        await storage_1.get_access_token(
            token.token
        )
        is not None
    )

    database_2 = SQLiteOAuthDatabase(
        db_path
    )
    storage_2 = make_storage(
        database_2
    )

    loaded = await (
        storage_2.get_access_token(
            token.token
        )
    )

    assert loaded is not None
    assert loaded.token == token.token
    assert (
        loaded.client_id
        == token.client_id
    )
    assert loaded.scopes == token.scopes
    assert (
        str(loaded.resource)
        == str(token.resource)
    )


@pytest.mark.asyncio
async def test_client_refresh_and_access_state_survive_restart(
    tmp_path,
):
    db_path = tmp_path / "oauth.db"

    database_1 = SQLiteOAuthDatabase(
        db_path
    )
    storage_1 = make_storage(
        database_1
    )

    client_info = make_client()

    await storage_1.save_client(
        client_info
    )

    refresh_token = make_refresh_token(
        raw_token="persistent-refresh-token",
        family_id="persistent-family",
        client_id=client_info.client_id,
    )

    await (
        storage_1
        .refresh_token_registry
        .create_family(
            refresh_token
        )
    )

    access_token = make_access_token(
        raw_token="persistent-access-token",
        client_id=client_info.client_id,
        family_id=refresh_token.family_id,
    )

    await storage_1.save_access_token(
        access_token
    )

    database_2 = SQLiteOAuthDatabase(
        db_path
    )
    storage_2 = make_storage(
        database_2
    )

    client = await storage_2.get_client(
        client_info.client_id
    )
    refresh = await (
        storage_2
        .refresh_token_registry
        .load_refresh_token(
            refresh_token.token,
            client_id=(
                client_info.client_id
            ),
        )
    )
    access = await (
        storage_2.get_access_token(
            access_token.token
        )
    )

    assert client is not None
    assert refresh is not None
    assert access is not None
    assert access.claims is not None
    assert (
        access.claims[
            REFRESH_TOKEN_FAMILY_CLAIM
        ]
        == refresh_token.family_id
    )


# ============================================================
# Registry exposure
# ============================================================


@pytest.mark.asyncio
async def test_refresh_token_registry_can_create_family_through_storage(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    token = make_refresh_token()

    family = await (
        storage
        .refresh_token_registry
        .create_family(
            token
        )
    )

    assert (
        family.family_id
        == token.family_id
    )

    loaded = await (
        storage
        .refresh_token_registry
        .load_refresh_token(
            token.token,
            client_id=token.client_id,
        )
    )

    assert loaded is not None
    assert (
        loaded.family_id
        == family.family_id
    )


@pytest.mark.asyncio
async def test_access_token_registry_is_used_through_storage(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    token = make_access_token()

    await storage.save_access_token(
        token
    )

    loaded = await (
        storage.get_access_token(
            token.token
        )
    )

    assert loaded is not None
    assert loaded.token == token.token

    with database.connection() as db:
        row = db.execute(
            """
            SELECT token_hash
            FROM access_tokens
            """
        ).fetchone()

    assert row is not None
    assert row["token_hash"] != token.token


# ============================================================
# Diagnostic counts
# ============================================================


@pytest.mark.asyncio
async def test_counts_use_persistent_registries(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    client = make_client()

    await storage.save_client(
        client
    )
    await storage.save_access_token(
        make_access_token(
            client_id=client.client_id
        )
    )

    counts = await storage.counts()

    assert counts["clients"] == 1
    assert counts["access_tokens"] == 1
    assert (
        counts["pending_authorizations"]
        == 0
    )
    assert (
        counts["authorization_codes"]
        == 0
    )


@pytest.mark.asyncio
async def test_counts_do_not_report_refresh_tokens_yet(
    tmp_path,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )
    storage = make_storage(database)
    token = make_refresh_token()

    await (
        storage
        .refresh_token_registry
        .create_family(
            token
        )
    )

    counts = await storage.counts()

    assert (
        "refresh_tokens"
        not in counts
    )
    assert (
        "refresh_token_families"
        not in counts
    )
