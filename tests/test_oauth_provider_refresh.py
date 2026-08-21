from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlparse

import pytest
from pydantic import AnyUrl

from mcp.server.auth.provider import (
    AuthorizationParams,
    TokenError,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthToken,
)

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
)
from auth.persistent_storage import (
    PersistentClientOAuthStorage,
)
from auth.provider import LocalOAuthProvider
from auth.refresh_token_registry import (
    REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON,
    REFRESH_TOKEN_REPLAY_REVOKE_REASON,
    SQLiteOAuthRefreshTokenRegistry,
)
from core.oauth_config import (
    OFFLINE_ACCESS_SCOPE,
    OAuthSettings,
)


RESOURCE = "https://example.com/mcp"
REDIRECT_URI = "https://chat.example/callback"
READ_SCOPE = "local_file.read"
WRITE_SCOPE = "local_file.write"


def make_settings(
    *,
    scopes: list[str] | None = None,
) -> OAuthSettings:
    return OAuthSettings(
        version=1,
        public_base_url="https://example.com",
        issuer_url="https://example.com",
        resource_url=RESOURCE,
        scopes=list(
            scopes or [READ_SCOPE]
        ),
        access_token_ttl_seconds=3600,
        authorization_code_ttl_seconds=300,
        allow_dynamic_client_registration=True,
        refresh_token_ttl_seconds=86400,
    )


def make_client(
    *,
    client_id: str = "client-1",
    refresh_tokens: bool = True,
    scopes: list[str] | None = None,
) -> OAuthClientInformationFull:
    if scopes is None:
        scopes = [READ_SCOPE]
        if refresh_tokens:
            scopes.append(
                OFFLINE_ACCESS_SCOPE
            )
    else:
        scopes = list(scopes)

    grant_types = [
        "authorization_code"
    ]
    if refresh_tokens:
        grant_types.append(
            "refresh_token"
        )

    return OAuthClientInformationFull(
        client_id=client_id,
        redirect_uris=[
            AnyUrl(REDIRECT_URI)
        ],
        grant_types=grant_types,
        response_types=["code"],
        token_endpoint_auth_method="none",
        scope=" ".join(scopes),
    )


def make_persistent_provider(
    db_path,
    *,
    settings: OAuthSettings | None = None,
):
    settings = (
        settings
        or make_settings()
    )
    database = SQLiteOAuthDatabase(
        db_path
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

    storage = (
        PersistentClientOAuthStorage(
            client_registry=(
                client_registry
            ),
            refresh_token_registry=(
                refresh_registry
            ),
            access_token_registry=(
                access_registry
            ),
        )
    )

    provider = LocalOAuthProvider(
        settings=settings,
        storage=storage,
    )

    return (
        provider,
        storage,
        database,
        refresh_registry,
    )


async def issue_tokens(
    provider: LocalOAuthProvider,
    client: OAuthClientInformationFull,
    *,
    scopes: list[str] | None = None,
) -> OAuthToken:
    await provider.register_client(
        client
    )

    if scopes is None:
        scopes = (
            client.scope.split()
            if client.scope
            else [READ_SCOPE]
        )

    params = AuthorizationParams(
        state="state-1",
        scopes=list(scopes),
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            REDIRECT_URI
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    consent_url = await provider.authorize(
        client,
        params,
    )
    request_id = parse_qs(
        urlparse(
            consent_url
        ).query
    )["request_id"][0]

    redirect = await (
        provider
        .approve_authorization(
            request_id
        )
    )

    raw_code = parse_qs(
        urlparse(
            redirect
        ).query
    )["code"][0]

    code = await (
        provider
        .load_authorization_code(
            client,
            raw_code,
        )
    )

    assert code is not None

    return await (
        provider
        .exchange_authorization_code(
            client,
            code,
        )
    )


@pytest.mark.asyncio
async def test_authorization_code_issues_rt0(
    tmp_path,
):
    settings = make_settings()

    (
        provider,
        _,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db",
        settings=settings,
    )

    client = make_client(
        refresh_tokens=True
    )
    oauth_token = await issue_tokens(
        provider,
        client,
    )

    assert (
        oauth_token.refresh_token
        is not None
    )
    assert (
        oauth_token.scope
        is not None
    )
    assert set(
        oauth_token.scope.split()
    ) == {
        READ_SCOPE,
        OFFLINE_ACCESS_SCOPE,
    }

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            oauth_token.refresh_token,
        )
    )

    assert isinstance(
        rt0,
        LocalRefreshToken,
    )
    assert (
        rt0.client_id
        == client.client_id
    )
    assert rt0.generation == 0
    assert rt0.status == "active"
    assert rt0.resource == RESOURCE
    assert (
        OFFLINE_ACCESS_SCOPE
        in rt0.scopes
    )
    assert (
        rt0.expires_at
        ==
        rt0.issued_at
        + settings.refresh_token_ttl_seconds
    )

    access = await (
        provider
        .load_access_token(
            oauth_token.access_token
        )
    )

    assert access is not None
    assert access.claims is not None
    assert (
        access.claims[
            REFRESH_TOKEN_FAMILY_CLAIM
        ]
        == rt0.family_id
    )

    with database.connection() as db:
        family_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_token_families
            """
        ).fetchone()

        token_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_tokens
            """
        ).fetchone()

        access_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            """
        ).fetchone()

    assert (
        family_count is not None
        and family_count["count"] == 1
    )
    assert (
        token_count is not None
        and token_count["count"] == 1
    )
    assert (
        access_count is not None
        and access_count["count"] == 1
    )


@pytest.mark.asyncio
async def test_access_only_client_does_not_receive_refresh_token(
    tmp_path,
):
    (
        provider,
        _,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client(
        refresh_tokens=False
    )

    oauth_token = await issue_tokens(
        provider,
        client,
    )

    assert (
        oauth_token.refresh_token
        is None
    )
    assert (
        await provider.load_access_token(
            oauth_token.access_token
        )
        is not None
    )

    with database.connection() as db:
        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_token_families
            """
        ).fetchone()

        access_row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            """
        ).fetchone()

    assert (
        row is not None
        and row["count"] == 0
    )
    assert (
        access_row is not None
        and access_row["count"] == 1
    )


@pytest.mark.asyncio
async def test_refresh_grant_without_offline_access_does_not_issue_refresh_token(
    tmp_path,
):
    (
        provider,
        _,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client(
        refresh_tokens=True,
        scopes=[READ_SCOPE],
    )

    oauth_token = await issue_tokens(
        provider,
        client,
        scopes=[READ_SCOPE],
    )

    assert (
        oauth_token.refresh_token
        is None
    )
    assert (
        oauth_token.scope
        == READ_SCOPE
    )
    assert (
        await provider.load_access_token(
            oauth_token.access_token
        )
        is not None
    )

    with database.connection() as db:
        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_token_families
            """
        ).fetchone()

    assert (
        row is not None
        and row["count"] == 0
    )


@pytest.mark.asyncio
async def test_refresh_token_rotation_rt0_to_rt1(
    tmp_path,
):
    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    refreshed = await (
        provider
        .exchange_refresh_token(
            client,
            rt0,
            list(rt0.scopes),
        )
    )

    assert (
        refreshed.refresh_token
        is not None
    )
    assert (
        refreshed.refresh_token
        != initial.refresh_token
    )

    old_rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    rt1 = await (
        provider
        .load_refresh_token(
            client,
            refreshed.refresh_token,
        )
    )

    assert isinstance(
        old_rt0,
        LocalRefreshToken,
    )
    assert (
        old_rt0.status
        == "rotated"
    )
    assert isinstance(
        rt1,
        LocalRefreshToken,
    )
    assert rt1.status == "active"
    assert rt1.generation == 1
    assert (
        rt1.family_id
        == rt0.family_id
    )
    assert (
        OFFLINE_ACCESS_SCOPE
        in rt1.scopes
    )

    new_access = await (
        provider
        .load_access_token(
            refreshed.access_token
        )
    )

    assert new_access is not None
    assert (
        new_access.claims
        is not None
    )
    assert (
        new_access.claims[
            REFRESH_TOKEN_FAMILY_CLAIM
        ]
        == rt0.family_id
    )


@pytest.mark.asyncio
async def test_refresh_token_rotation_rt0_rt1_rt2(
    tmp_path,
):
    (
        provider,
        _,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    first = await (
        provider
        .exchange_refresh_token(
            client,
            rt0,
            list(rt0.scopes),
        )
    )
    assert (
        first.refresh_token
        is not None
    )

    rt1 = await (
        provider
        .load_refresh_token(
            client,
            first.refresh_token,
        )
    )
    assert isinstance(
        rt1,
        LocalRefreshToken,
    )

    second = await (
        provider
        .exchange_refresh_token(
            client,
            rt1,
            list(rt1.scopes),
        )
    )
    assert (
        second.refresh_token
        is not None
    )

    rt2 = await (
        provider
        .load_refresh_token(
            client,
            second.refresh_token,
        )
    )
    assert isinstance(
        rt2,
        LocalRefreshToken,
    )
    assert rt2.generation == 2
    assert (
        OFFLINE_ACCESS_SCOPE
        in rt2.scopes
    )

    with database.connection() as db:
        rows = db.execute(
            """
            SELECT
                generation,
                status
            FROM refresh_tokens
            WHERE family_id = ?
            ORDER BY generation
            """,
            (rt0.family_id,),
        ).fetchall()

    assert [
        (
            row["generation"],
            row["status"],
        )
        for row in rows
    ] == [
        (0, "rotated"),
        (1, "rotated"),
        (2, "active"),
    ]


@pytest.mark.asyncio
async def test_refresh_exchange_allows_scope_narrowing(
    tmp_path,
):
    settings = make_settings(
        scopes=[
            READ_SCOPE,
            WRITE_SCOPE,
        ]
    )

    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db",
        settings=settings,
    )

    client = make_client(
        scopes=[
            READ_SCOPE,
            WRITE_SCOPE,
            OFFLINE_ACCESS_SCOPE,
        ]
    )

    initial = await issue_tokens(
        provider,
        client,
        scopes=[
            READ_SCOPE,
            WRITE_SCOPE,
            OFFLINE_ACCESS_SCOPE,
        ],
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    narrowed = await (
        provider
        .exchange_refresh_token(
            client,
            rt0,
            [
                READ_SCOPE,
                OFFLINE_ACCESS_SCOPE,
            ],
        )
    )

    assert set(
        narrowed.scope.split()
    ) == {
        READ_SCOPE,
        OFFLINE_ACCESS_SCOPE,
    }
    assert (
        narrowed.refresh_token
        is not None
    )

    rt1 = await (
        provider
        .load_refresh_token(
            client,
            narrowed.refresh_token,
        )
    )
    assert isinstance(
        rt1,
        LocalRefreshToken,
    )
    assert set(rt1.scopes) == {
        READ_SCOPE,
        OFFLINE_ACCESS_SCOPE,
    }


@pytest.mark.asyncio
async def test_refresh_exchange_rejects_scope_escalation(
    tmp_path,
):
    settings = make_settings(
        scopes=[
            READ_SCOPE,
            WRITE_SCOPE,
        ]
    )

    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db",
        settings=settings,
    )

    client = make_client(
        scopes=[
            READ_SCOPE,
            WRITE_SCOPE,
            OFFLINE_ACCESS_SCOPE,
        ]
    )

    initial = await issue_tokens(
        provider,
        client,
        scopes=[
            READ_SCOPE,
            OFFLINE_ACCESS_SCOPE,
        ],
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    with pytest.raises(
        TokenError
    ) as error:
        await (
            provider
            .exchange_refresh_token(
                client,
                rt0,
                [
                    READ_SCOPE,
                    WRITE_SCOPE,
                    OFFLINE_ACCESS_SCOPE,
                ],
            )
        )

    assert (
        error.value.error
        == "invalid_scope"
    )

    still_active = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )

    assert isinstance(
        still_active,
        LocalRefreshToken,
    )
    assert (
        still_active.status
        == "active"
    )


@pytest.mark.asyncio
async def test_refresh_token_cannot_cross_clients(
    tmp_path,
):
    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client_1 = make_client(
        client_id="client-1"
    )
    client_2 = make_client(
        client_id="client-2"
    )

    initial = await issue_tokens(
        provider,
        client_1,
    )

    await provider.register_client(
        client_2
    )

    assert (
        initial.refresh_token
        is not None
    )

    assert (
        await provider.load_refresh_token(
            client_2,
            initial.refresh_token,
        )
        is None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client_1,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    with pytest.raises(
        TokenError
    ) as error:
        await (
            provider
            .exchange_refresh_token(
                client_2,
                rt0,
                list(rt0.scopes),
            )
        )

    assert (
        error.value.error
        == "invalid_grant"
    )


@pytest.mark.asyncio
async def test_refresh_token_replay_revokes_family_and_access_tokens(
    tmp_path,
):
    (
        provider,
        _,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    first = await (
        provider
        .exchange_refresh_token(
            client,
            rt0,
            list(rt0.scopes),
        )
    )
    assert (
        first.refresh_token
        is not None
    )

    replayed_rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        replayed_rt0,
        LocalRefreshToken,
    )
    assert (
        replayed_rt0.status
        == "rotated"
    )

    assert (
        await provider.load_access_token(
            initial.access_token
        )
        is not None
    )
    assert (
        await provider.load_access_token(
            first.access_token
        )
        is not None
    )

    with pytest.raises(
        TokenError
    ) as error:
        await (
            provider
            .exchange_refresh_token(
                client,
                replayed_rt0,
                list(
                    replayed_rt0.scopes
                ),
            )
        )

    assert (
        error.value.error
        == "invalid_grant"
    )
    assert (
        await provider.load_refresh_token(
            client,
            first.refresh_token,
        )
        is None
    )
    assert (
        await provider.load_access_token(
            initial.access_token
        )
        is None
    )
    assert (
        await provider.load_access_token(
            first.access_token
        )
        is None
    )

    with database.connection() as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            (rt0.family_id,),
        ).fetchone()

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


@pytest.mark.asyncio
async def test_revoking_refresh_token_revokes_family_and_access_token(
    tmp_path,
):
    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    await provider.revoke_token(
        rt0
    )

    assert (
        await provider.load_refresh_token(
            client,
            initial.refresh_token,
        )
        is None
    )
    assert (
        await provider.load_access_token(
            initial.access_token
        )
        is None
    )


@pytest.mark.asyncio
async def test_revoking_access_token_revokes_refresh_family(
    tmp_path,
):
    (
        provider,
        _,
        _,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    access = await (
        provider
        .load_access_token(
            initial.access_token
        )
    )
    assert access is not None

    await provider.revoke_token(
        access
    )

    assert (
        await provider.load_access_token(
            initial.access_token
        )
        is None
    )
    assert (
        await provider.load_refresh_token(
            client,
            initial.refresh_token,
        )
        is None
    )


@pytest.mark.asyncio
async def test_refresh_and_access_tokens_survive_provider_restart(
    tmp_path,
):
    db_path = tmp_path / "oauth.db"
    settings = make_settings()

    (
        provider_1,
        _,
        _,
        _,
    ) = make_persistent_provider(
        db_path,
        settings=settings,
    )

    client = make_client()

    initial = await issue_tokens(
        provider_1,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    (
        provider_2,
        _,
        _,
        _,
    ) = make_persistent_provider(
        db_path,
        settings=settings,
    )

    persistent_client = await (
        provider_2.get_client(
            client.client_id
        )
    )
    assert (
        persistent_client
        is not None
    )

    # Schema v3 persists opaque access-token digests as
    # well as refresh-token families.
    assert (
        await provider_2.load_access_token(
            initial.access_token
        )
        is not None
    )

    rt0 = await (
        provider_2
        .load_refresh_token(
            persistent_client,
            initial.refresh_token,
        )
    )

    assert isinstance(
        rt0,
        LocalRefreshToken,
    )
    assert (
        OFFLINE_ACCESS_SCOPE
        in rt0.scopes
    )

    refreshed = await (
        provider_2
        .exchange_refresh_token(
            persistent_client,
            rt0,
            list(rt0.scopes),
        )
    )

    assert (
        refreshed.refresh_token
        is not None
    )
    assert (
        await provider_2.load_access_token(
            refreshed.access_token
        )
        is not None
    )


@pytest.mark.asyncio
async def test_initial_access_token_failure_revokes_new_family(
    tmp_path,
    monkeypatch,
):
    (
        provider,
        storage,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()

    async def fail_save_access_token(
        token,
    ):
        raise RuntimeError(
            "simulated access-token failure"
        )

    monkeypatch.setattr(
        storage,
        "save_access_token",
        fail_save_access_token,
    )

    with pytest.raises(
        RuntimeError,
        match=(
            "simulated access-token failure"
        ),
    ):
        await issue_tokens(
            provider,
            client,
        )

    with database.connection() as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            """
        ).fetchone()

    assert family is not None
    assert (
        family["revoked_at"]
        is not None
    )
    assert (
        family["revoke_reason"]
        ==
        REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON
    )


@pytest.mark.asyncio
async def test_refreshed_access_token_failure_revokes_family(
    tmp_path,
    monkeypatch,
):
    (
        provider,
        storage,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    async def fail_save_access_token(
        token,
    ):
        raise RuntimeError(
            "simulated refresh access failure"
        )

    monkeypatch.setattr(
        storage,
        "save_access_token",
        fail_save_access_token,
    )

    with pytest.raises(
        RuntimeError,
        match=(
            "simulated refresh access failure"
        ),
    ):
        await (
            provider
            .exchange_refresh_token(
                client,
                rt0,
                list(rt0.scopes),
            )
        )

    assert (
        await provider.load_access_token(
            initial.access_token
        )
        is None
    )
    assert (
        await provider.load_refresh_token(
            client,
            initial.refresh_token,
        )
        is None
    )

    with database.connection() as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            (rt0.family_id,),
        ).fetchone()

    assert family is not None
    assert (
        family["revoke_reason"]
        ==
        REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON
    )


@pytest.mark.asyncio
async def test_replay_during_access_token_save_cannot_leave_orphan_access_token(
    tmp_path,
    monkeypatch,
):
    (
        provider,
        storage,
        database,
        _,
    ) = make_persistent_provider(
        tmp_path / "oauth.db"
    )

    client = make_client()
    initial = await issue_tokens(
        provider,
        client,
    )
    assert (
        initial.refresh_token
        is not None
    )

    rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )
    assert isinstance(
        rt0,
        LocalRefreshToken,
    )

    original_save = (
        storage.save_access_token
    )
    save_started = asyncio.Event()
    allow_save = asyncio.Event()

    async def delayed_save(
        token,
    ):
        save_started.set()
        await allow_save.wait()
        return await original_save(
            token
        )

    monkeypatch.setattr(
        storage,
        "save_access_token",
        delayed_save,
    )

    task_a = asyncio.create_task(
        provider.exchange_refresh_token(
            client,
            rt0,
            list(rt0.scopes),
        )
    )

    await asyncio.wait_for(
        save_started.wait(),
        timeout=5,
    )

    replayed_rt0 = await (
        provider
        .load_refresh_token(
            client,
            initial.refresh_token,
        )
    )

    assert isinstance(
        replayed_rt0,
        LocalRefreshToken,
    )
    assert (
        replayed_rt0.status
        == "rotated"
    )

    try:
        with pytest.raises(
            TokenError
        ) as replay_error:
            await (
                provider
                .exchange_refresh_token(
                    client,
                    replayed_rt0,
                    list(
                        replayed_rt0.scopes
                    ),
                )
            )

        assert (
            replay_error.value.error
            == "invalid_grant"
        )

    finally:
        allow_save.set()

    with pytest.raises(
        TokenError
    ) as first_error:
        await asyncio.wait_for(
            task_a,
            timeout=5,
        )

    assert (
        first_error.value.error
        == "invalid_grant"
    )

    counts = await storage.counts()

    assert (
        counts["access_tokens"]
        == 0
    )

    with database.connection() as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            (rt0.family_id,),
        ).fetchone()

        tokens = db.execute(
            """
            SELECT
                generation,
                status
            FROM refresh_tokens
            WHERE family_id = ?
            ORDER BY generation
            """,
            (rt0.family_id,),
        ).fetchall()

    assert family is not None
    assert (
        family["revoke_reason"]
        ==
        REFRESH_TOKEN_REPLAY_REVOKE_REASON
    )
    assert [
        row["generation"]
        for row in tokens
    ] == [
        0,
        1,
    ]
    assert (
        tokens[0]["status"]
        == "rotated"
    )
    assert (
        tokens[1]["status"]
        == "active"
    )
