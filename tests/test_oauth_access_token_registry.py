from __future__ import annotations

import pytest

from mcp.server.auth.provider import (
    AccessToken,
)

import auth.access_token_registry as access_registry_module

from auth.access_token_registry import (
    AccessTokenRegistryError,
    SQLiteOAuthAccessTokenRegistry,
)
from auth.client_registry import (
    SQLiteOAuthClientRegistry,
)
from auth.database import (
    SQLiteOAuthDatabase,
)
from auth.migrations import (
    migrate_database,
)
from auth.models import (
    REFRESH_TOKEN_FAMILY_CLAIM,
    StoredAccessToken,
    hash_secret,
    unix_time,
)
from auth.persistent_storage import (
    PersistentClientOAuthStorage,
)
from auth.refresh_token_registry import (
    SQLiteOAuthRefreshTokenRegistry,
)


RESOURCE = "https://example.com/mcp"
READ_SCOPE = "local_file.read"


def make_registry(
    tmp_path,
) -> tuple[
    SQLiteOAuthDatabase,
    SQLiteOAuthAccessTokenRegistry,
]:
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    migrate_database(
        database
    )

    registry = SQLiteOAuthAccessTokenRegistry(
        database
    )

    return database, registry


def make_token(
    *,
    raw_token: str = "access-token-1",
    client_id: str = "client-1",
    scopes: list[str] | None = None,
    expires_at: int | None = None,
    resource: str | None = RESOURCE,
    subject: str | None = "owner",
    claims: dict | None = None,
) -> AccessToken:
    if scopes is None:
        scopes = [
            READ_SCOPE,
        ]

    if expires_at is None:
        expires_at = (
            unix_time()
            +
            3600
        )

    return AccessToken(
        token=raw_token,
        client_id=client_id,
        scopes=scopes,
        expires_at=expires_at,
        resource=resource,
        subject=subject,
        claims=claims,
    )


def insert_family(
    database: SQLiteOAuthDatabase,
    *,
    family_id: str = "family-1",
    created_at: int | None = None,
    expires_at: int | None = None,
    revoked_at: int | None = None,
    revoke_reason: str | None = None,
) -> None:
    if created_at is None:
        created_at = unix_time()

    if expires_at is None:
        expires_at = created_at + 3600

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
                RESOURCE,
                "owner",
                created_at,
                expires_at,
                revoked_at,
                revoke_reason,
            ),
        )


@pytest.mark.asyncio
async def test_access_token_round_trip_and_plaintext_is_not_persisted(
    tmp_path,
):
    database, registry = make_registry(
        tmp_path
    )

    token = make_token(
        raw_token="very-secret-access-token",
        claims={
            "example": "value",
        },
    )

    stored = await registry.save_access_token(
        token
    )

    assert isinstance(
        stored,
        StoredAccessToken,
    )

    assert (
        stored.token_hash
        ==
        hash_secret(token.token)
    )

    assert (
        stored.token_hash
        !=
        token.token
    )

    with database.connection() as db:
        row = db.execute(
            """
            SELECT
                token_hash,
                client_id,
                scopes_json,
                claims_json
            FROM access_tokens
            """
        ).fetchone()

    assert row is not None
    assert row["token_hash"] == hash_secret(token.token)
    assert token.token not in tuple(row)

    loaded = await registry.load_access_token(
        token.token
    )

    assert loaded is not None
    assert loaded.token == token.token
    assert loaded.client_id == token.client_id
    assert loaded.scopes == token.scopes
    assert loaded.expires_at == token.expires_at
    assert str(loaded.resource) == RESOURCE
    assert loaded.subject == "owner"
    assert loaded.claims == {"example": "value"}


@pytest.mark.asyncio
async def test_duplicate_access_token_is_rejected(
    tmp_path,
):
    _, registry = make_registry(
        tmp_path
    )

    token = make_token()

    await registry.save_access_token(
        token
    )

    with pytest.raises(
        AccessTokenRegistryError,
        match="violates the OAuth database constraints",
    ):
        await registry.save_access_token(
            token
        )


@pytest.mark.asyncio
async def test_access_token_requires_expiration(
    tmp_path,
):
    _, registry = make_registry(
        tmp_path
    )

    token = AccessToken(
        token="access-token",
        client_id="client-1",
        scopes=[READ_SCOPE],
        expires_at=None,
        resource=RESOURCE,
    )

    with pytest.raises(
        AccessTokenRegistryError,
        match="must have an expiration",
    ):
        await registry.save_access_token(
            token
        )


@pytest.mark.asyncio
async def test_already_expired_access_token_is_rejected(
    tmp_path,
):
    _, registry = make_registry(
        tmp_path
    )

    token = make_token(
        expires_at=unix_time() - 1
    )

    with pytest.raises(
        AccessTokenRegistryError,
        match="already expired",
    ):
        await registry.save_access_token(
            token
        )


@pytest.mark.asyncio
async def test_family_linked_access_token_requires_existing_family(
    tmp_path,
):
    _, registry = make_registry(
        tmp_path
    )

    token = make_token(
        claims={
            REFRESH_TOKEN_FAMILY_CLAIM:
                "missing-family",
        }
    )

    with pytest.raises(
        AccessTokenRegistryError,
        match="violates the OAuth database constraints",
    ):
        await registry.save_access_token(
            token
        )


@pytest.mark.asyncio
async def test_family_linked_access_token_round_trip(
    tmp_path,
):
    database, registry = make_registry(
        tmp_path
    )

    insert_family(
        database,
        family_id="family-1",
    )

    token = make_token(
        claims={
            REFRESH_TOKEN_FAMILY_CLAIM:
                "family-1",
        }
    )

    await registry.save_access_token(
        token
    )

    loaded = await registry.load_access_token(
        token.token
    )

    assert loaded is not None
    assert loaded.claims is not None
    assert (
        loaded.claims[
            REFRESH_TOKEN_FAMILY_CLAIM
        ]
        ==
        "family-1"
    )


@pytest.mark.asyncio
async def test_revoked_family_invalidates_and_deletes_access_token(
    tmp_path,
):
    database, registry = make_registry(
        tmp_path
    )

    created_at = unix_time()

    insert_family(
        database,
        family_id="family-1",
        created_at=created_at,
        expires_at=created_at + 3600,
    )

    token = make_token(
        claims={
            REFRESH_TOKEN_FAMILY_CLAIM:
                "family-1",
        }
    )

    await registry.save_access_token(
        token
    )

    with database.transaction() as db:
        db.execute(
            """
            UPDATE refresh_token_families
            SET
                revoked_at = ?,
                revoke_reason = ?
            WHERE family_id = ?
            """,
            (
                created_at + 1,
                "manual_revocation",
                "family-1",
            ),
        )

    assert (
        await registry.load_access_token(
            token.token
        )
        is None
    )

    assert (
        await registry.count_access_tokens()
        ==
        0
    )


@pytest.mark.asyncio
async def test_revoke_access_token_returns_boolean_contract(
    tmp_path,
):
    _, registry = make_registry(
        tmp_path
    )

    token = make_token()

    await registry.save_access_token(
        token
    )

    assert (
        await registry.revoke_access_token(
            token.token
        )
        is True
    )

    assert (
        await registry.revoke_access_token(
            token.token
        )
        is False
    )

    assert (
        await registry.revoke_access_token(
            ""
        )
        is False
    )


@pytest.mark.asyncio
async def test_purge_expired_access_tokens_accepts_deterministic_now(
    tmp_path,
    monkeypatch,
):
    _, registry = make_registry(
        tmp_path
    )

    monkeypatch.setattr(
        access_registry_module,
        "unix_time",
        lambda: 50,
    )

    await registry.save_access_token(
        make_token(
            raw_token="expires-100",
            expires_at=100,
        )
    )

    await registry.save_access_token(
        make_token(
            raw_token="expires-200",
            expires_at=200,
        )
    )

    removed = await (
        registry
        .purge_expired_access_tokens(
            now=150
        )
    )

    assert removed == 1
    assert await registry.count_access_tokens() == 1

    assert (
        await registry.load_access_token(
            "expires-100"
        )
        is None
    )

    assert (
        await registry.load_access_token(
            "expires-200"
        )
        is not None
    )


@pytest.mark.asyncio
async def test_access_token_survives_registry_restart(
    tmp_path,
):
    db_path = tmp_path / "oauth.db"

    database_1 = SQLiteOAuthDatabase(
        db_path
    )

    migrate_database(
        database_1
    )

    registry_1 = SQLiteOAuthAccessTokenRegistry(
        database_1
    )

    token = make_token(
        raw_token="persistent-access-token"
    )

    await registry_1.save_access_token(
        token
    )

    database_2 = SQLiteOAuthDatabase(
        db_path
    )

    registry_2 = SQLiteOAuthAccessTokenRegistry(
        database_2
    )

    loaded = await registry_2.load_access_token(
        token.token
    )

    assert loaded is not None
    assert loaded.token == token.token


@pytest.mark.asyncio
async def test_malformed_persistent_metadata_is_rejected(
    tmp_path,
):
    database, registry = make_registry(
        tmp_path
    )

    token = make_token()

    await registry.save_access_token(
        token
    )

    with database.transaction() as db:
        db.execute(
            """
            UPDATE access_tokens
            SET scopes_json = ?
            WHERE token_hash = ?
            """,
            (
                "{}",
                hash_secret(token.token),
            ),
        )

    with pytest.raises(
        AccessTokenRegistryError,
        match="scopes are malformed",
    ):
        await registry.load_access_token(
            token.token
        )


@pytest.mark.asyncio
async def test_persistent_storage_cleanup_passes_now_to_registry(
    tmp_path,
    monkeypatch,
):
    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    client_registry = SQLiteOAuthClientRegistry(
        database
    )

    refresh_registry = SQLiteOAuthRefreshTokenRegistry(
        database
    )

    access_registry = SQLiteOAuthAccessTokenRegistry(
        database
    )

    storage = PersistentClientOAuthStorage(
        client_registry=client_registry,
        refresh_token_registry=refresh_registry,
        access_token_registry=access_registry,
    )

    monkeypatch.setattr(
        access_registry_module,
        "unix_time",
        lambda: 50,
    )

    await storage.save_access_token(
        make_token(
            raw_token="expires-100",
            expires_at=100,
        )
    )

    await storage.save_access_token(
        make_token(
            raw_token="expires-200",
            expires_at=200,
        )
    )

    result = await storage.cleanup_expired(
        now=150
    )

    assert result.access_tokens == 1
    assert result.total == 1

    assert (
        await storage.get_access_token(
            "expires-100"
        )
        is None
    )

    assert (
        await storage.get_access_token(
            "expires-200"
        )
        is not None
    )
