import asyncio

import pytest

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
)
from pydantic import AnyUrl

from auth.models import (
    PendingAuthorization,
    hash_secret,
)
from auth.storage import (
    MemoryOAuthStorage,
)


# ============================================================
# Client storage
# ============================================================


@pytest.mark.asyncio
async def test_client_round_trip():

    storage = MemoryOAuthStorage()

    client = OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[
            AnyUrl(
                "https://example.com/callback"
            )
        ],
        token_endpoint_auth_method="none",
    )

    await storage.save_client(
        client
    )

    loaded = await storage.get_client(
        "client-1"
    )

    assert loaded is not None

    assert loaded.client_id == "client-1"

    assert (
        loaded.client_info
        .token_endpoint_auth_method
        ==
        "none"
    )


@pytest.mark.asyncio
async def test_missing_client_returns_none():

    storage = MemoryOAuthStorage()

    assert (
        await storage.get_client(
            "missing"
        )
        is None
    )


@pytest.mark.asyncio
async def test_remove_client():

    storage = MemoryOAuthStorage()

    client = OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[
            AnyUrl(
                "https://example.com/callback"
            )
        ],
        token_endpoint_auth_method="none",
    )

    await storage.save_client(
        client
    )

    assert (
        await storage.remove_client(
            "client-1"
        )
        is True
    )

    assert (
        await storage.get_client(
            "client-1"
        )
        is None
    )


# ============================================================
# Pending authorization
# ============================================================


def make_pending(
    request_id: str,
    *,
    expires_at: int = 1000,
):

    return PendingAuthorization(
        request_id_hash=hash_secret(
            request_id
        ),
        client_id="client-1",
        redirect_uri=(
            "https://example.com/callback"
        ),
        redirect_uri_provided_explicitly=True,
        state="state-1",
        scopes=(
            "local_file.read",
        ),
        code_challenge="challenge",
        resource=(
            "https://example.com/mcp"
        ),
        created_at=100,
        expires_at=expires_at,
    )


@pytest.mark.asyncio
async def test_pending_round_trip(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    pending = make_pending(
        "request-1"
    )

    await storage.save_pending_authorization(
        "request-1",
        pending,
    )

    loaded = (
        await storage
        .get_pending_authorization(
            "request-1"
        )
    )

    assert loaded == pending


@pytest.mark.asyncio
async def test_pending_hash_mismatch_rejected():

    storage = MemoryOAuthStorage()

    pending = make_pending(
        "correct"
    )

    with pytest.raises(ValueError):

        await storage.save_pending_authorization(
            "wrong",
            pending,
        )


@pytest.mark.asyncio
async def test_pending_consumed_once(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    pending = make_pending(
        "request-1"
    )

    await storage.save_pending_authorization(
        "request-1",
        pending,
    )

    first = (
        await storage
        .consume_pending_authorization(
            "request-1"
        )
    )

    second = (
        await storage
        .consume_pending_authorization(
            "request-1"
        )
    )

    assert first is not None
    assert second is None


# ============================================================
# Authorization codes
# ============================================================


def make_code(
    *,
    code: str = "raw-code",
    client_id: str = "client-1",
    expires_at: float = 1000,
):

    return AuthorizationCode(
        code=code,
        scopes=[
            "local_file.read"
        ],
        expires_at=expires_at,
        client_id=client_id,
        code_challenge="challenge",
        redirect_uri=(
            "https://example.com/callback"
        ), # type: ignore
        redirect_uri_provided_explicitly=True,
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
    )


@pytest.mark.asyncio
async def test_authorization_code_round_trip(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_authorization_code(
        make_code()
    )

    loaded = (
        await storage
        .get_authorization_code(
            "raw-code",
            client_id="client-1",
        )
    )

    assert loaded is not None
    assert loaded.code == "raw-code"


@pytest.mark.asyncio
async def test_authorization_code_wrong_client_does_not_consume(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_authorization_code(
        make_code()
    )

    wrong = (
        await storage
        .consume_authorization_code(
            "raw-code",
            client_id="attacker",
        )
    )

    assert wrong is None

    legitimate = (
        await storage
        .consume_authorization_code(
            "raw-code",
            client_id="client-1",
        )
    )

    assert legitimate is not None


@pytest.mark.asyncio
async def test_authorization_code_consumed_once(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_authorization_code(
        make_code()
    )

    first = (
        await storage
        .consume_authorization_code(
            "raw-code",
            client_id="client-1",
        )
    )

    second = (
        await storage
        .consume_authorization_code(
            "raw-code",
            client_id="client-1",
        )
    )

    assert first is not None
    assert second is None


@pytest.mark.asyncio
async def test_expired_authorization_code_rejected(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 500,
    )

    await storage.save_authorization_code(
        make_code(
            expires_at=400
        )
    )

    loaded = (
        await storage
        .get_authorization_code(
            "raw-code"
        )
    )

    assert loaded is None


# ============================================================
# Access tokens
# ============================================================


def make_token(
    *,
    token: str = "raw-token",
    expires_at: int | None = 1000,
):

    return AccessToken(
        token=token,
        client_id="client-1",
        scopes=[
            "local_file.read"
        ],
        expires_at=expires_at,
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
    )


@pytest.mark.asyncio
async def test_access_token_round_trip(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_access_token(
        make_token()
    )

    loaded = (
        await storage
        .get_access_token(
            "raw-token"
        )
    )

    assert loaded is not None

    assert (
        loaded.client_id
        ==
        "client-1"
    )


@pytest.mark.asyncio
async def test_access_token_can_be_used_more_than_once(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_access_token(
        make_token()
    )

    first = await storage.get_access_token(
        "raw-token"
    )

    second = await storage.get_access_token(
        "raw-token"
    )

    assert first is not None
    assert second is not None


@pytest.mark.asyncio
async def test_access_token_revoke():

    storage = MemoryOAuthStorage()

    await storage.save_access_token(
        make_token(
            expires_at=None
        )
    )

    assert (
        await storage.revoke_access_token(
            "raw-token"
        )
        is True
    )

    assert (
        await storage.get_access_token(
            "raw-token"
        )
        is None
    )


@pytest.mark.asyncio
async def test_expired_access_token_rejected(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 500,
    )

    await storage.save_access_token(
        make_token(
            expires_at=400
        )
    )

    assert (
        await storage.get_access_token(
            "raw-token"
        )
        is None
    )


# ============================================================
# Cleanup
# ============================================================


@pytest.mark.asyncio
async def test_cleanup_expired():

    storage = MemoryOAuthStorage()

    pending = make_pending(
        "pending",
        expires_at=100,
    )

    await storage.save_pending_authorization(
        "pending",
        pending,
    )

    await storage.save_authorization_code(
        make_code(
            expires_at=100
        )
    )

    await storage.save_access_token(
        make_token(
            expires_at=100
        )
    )

    result = await storage.cleanup_expired(
        now=200
    )

    assert result.pending_authorizations == 1
    assert result.authorization_codes == 1
    assert result.access_tokens == 1
    assert result.total == 3


# ============================================================
# Counts
# ============================================================


@pytest.mark.asyncio
async def test_counts():

    storage = MemoryOAuthStorage()

    client = OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[
            AnyUrl(
                "https://example.com/callback"
            )
        ],
        token_endpoint_auth_method="none",
    )

    await storage.save_client(
        client
    )

    await storage.save_access_token(
        make_token(
            expires_at=None
        )
    )

    counts = await storage.counts()

    assert counts == {
        "clients": 1,
        "pending_authorizations": 0,
        "authorization_codes": 0,
        "access_tokens": 1,
    }


# ============================================================
# Concurrent one-time consumption
# ============================================================


@pytest.mark.asyncio
async def test_authorization_code_concurrent_consume(
    monkeypatch,
):

    storage = MemoryOAuthStorage()

    monkeypatch.setattr(
        "auth.models.time.time",
        lambda: 200,
    )

    await storage.save_authorization_code(
        make_code()
    )

    async def consume():

        return await (
            storage
            .consume_authorization_code(
                "raw-code",
                client_id="client-1",
            )
        )

    results = await asyncio.gather(
        consume(),
        consume(),
        consume(),
        consume(),
    )

    successes = [
        result
        for result in results
        if result is not None
    ]

    assert len(successes) == 1
