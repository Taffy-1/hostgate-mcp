from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

import httpx
import pytest

from mcp.server import MCPServer
from mcp.server.auth.settings import AuthSettings

from auth.access_token_registry import (
    SQLiteOAuthAccessTokenRegistry,
)
from auth.client_registry import (
    SQLiteOAuthClientRegistry,
)
from auth.consent import (
    register_consent_routes,
)
from auth.database import SQLiteOAuthDatabase
from auth.models import hash_secret
from auth.passwords import (
    hash_owner_password,
)
from auth.persistent_storage import (
    PersistentClientOAuthStorage,
)
from auth.provider import LocalOAuthProvider
from auth.refresh_token_registry import (
    REFRESH_TOKEN_MANUAL_REVOKE_REASON,
    REFRESH_TOKEN_REPLAY_REVOKE_REASON,
    SQLiteOAuthRefreshTokenRegistry,
)
from core.oauth_config import (
    OFFLINE_ACCESS_SCOPE,
    OAuthSettings,
)


BASE_URL = "https://example.com"
RESOURCE = "https://example.com/mcp"
REDIRECT_URI = "https://client.example/callback"
OWNER_PASSWORD = "test-owner-password"

SCOPE = "local_file.read"

AUTHORIZATION_SCOPES = [
    SCOPE,
    OFFLINE_ACCESS_SCOPE,
]
AUTHORIZATION_SCOPE = " ".join(
    AUTHORIZATION_SCOPES
)

CODE_VERIFIER = "A" * 64


@dataclass(
    frozen=True,
    slots=True,
)
class OAuthHTTPHarness:
    app: object
    provider: LocalOAuthProvider
    storage: PersistentClientOAuthStorage
    database: SQLiteOAuthDatabase
    refresh_registry: (
        SQLiteOAuthRefreshTokenRegistry
    )
    access_registry: (
        SQLiteOAuthAccessTokenRegistry
    )


def make_pkce_challenge(
    verifier: str,
) -> str:
    digest = hashlib.sha256(
        verifier.encode("ascii")
    ).digest()

    return (
        base64.urlsafe_b64encode(
            digest
        )
        .decode("ascii")
        .rstrip("=")
    )


@pytest.fixture
def oauth_http(
    tmp_path,
) -> OAuthHTTPHarness:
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

    storage = (
        PersistentClientOAuthStorage(
            client_registry=client_registry,
            refresh_token_registry=(
                refresh_registry
            ),
            access_token_registry=(
                access_registry
            ),
        )
    )

    oauth_settings = OAuthSettings(
        version=1,
        public_base_url=BASE_URL,
        issuer_url=BASE_URL,
        resource_url=RESOURCE,
        scopes=[SCOPE],
        access_token_ttl_seconds=3600,
        authorization_code_ttl_seconds=300,
        allow_dynamic_client_registration=True,
        refresh_token_ttl_seconds=86400,
    )

    provider = LocalOAuthProvider(
        settings=oauth_settings,
        storage=storage,
    )

    auth_settings = (
        AuthSettings.model_validate(
            {
                "issuer_url":
                    BASE_URL,

                "resource_server_url":
                    RESOURCE,

                # Resource-server permissions only.
                "required_scopes": [
                    SCOPE,
                ],

                # Authorization-server capabilities.
                "client_registration_options": {
                    "enabled": True,
                    "valid_scopes":
                        list(
                            AUTHORIZATION_SCOPES
                        ),
                    "default_scopes":
                        list(
                            AUTHORIZATION_SCOPES
                        ),
                },

                "revocation_options": {
                    "enabled": True,
                },
            }
        )
    )

    # HTTP OAuth tests do not need the real Local File
    # permission configuration or tool registry.
    mcp = MCPServer(
        "OAuth HTTP Test Server",
        auth=auth_settings,
        auth_server_provider=provider,
    )

    owner_password_hash = (
        hash_owner_password(
            OWNER_PASSWORD,
            iterations=1000,
        )
    )

    register_consent_routes(
        mcp,
        provider=provider,
        owner_password_hash=(
            owner_password_hash
        ),
    )

    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        host="example.com",
    )

    return OAuthHTTPHarness(
        app=app,
        provider=provider,
        storage=storage,
        database=database,
        refresh_registry=refresh_registry,
        access_registry=access_registry,
    )


async def register_client(
    http: httpx.AsyncClient,
    *,
    refresh_tokens: bool = True,
) -> dict:
    grant_types = [
        "authorization_code",
    ]
    registered_scope = SCOPE

    if refresh_tokens:
        grant_types.append(
            "refresh_token"
        )
        registered_scope = (
            AUTHORIZATION_SCOPE
        )

    response = await http.post(
        "/register",
        json={
            "redirect_uris": [
                REDIRECT_URI,
            ],
            "grant_types":
                grant_types,
            "response_types": [
                "code",
            ],
            "token_endpoint_auth_method":
                "none",
            "scope":
                registered_scope,
        },
    )

    assert response.status_code == 201

    body = response.json()

    assert body["client_id"]

    return body


async def authorize_and_approve(
    http: httpx.AsyncClient,
    *,
    client_id: str,
    offline_access: bool = True,
) -> str:
    requested_scope = (
        AUTHORIZATION_SCOPE
        if offline_access
        else SCOPE
    )

    challenge = make_pkce_challenge(
        CODE_VERIFIER
    )

    authorize = await http.get(
        "/authorize",
        params={
            "client_id":
                client_id,
            "redirect_uri":
                REDIRECT_URI,
            "response_type":
                "code",
            "code_challenge":
                challenge,
            "code_challenge_method":
                "S256",
            "state":
                "test-state",
            "scope":
                requested_scope,
            "resource":
                RESOURCE,
        },
        follow_redirects=False,
    )

    assert authorize.status_code == 302

    consent_url = (
        authorize.headers[
            "location"
        ]
    )

    parsed_consent = httpx.URL(
        consent_url
    )

    assert (
        parsed_consent.path
        == "/oauth/consent"
    )

    request_id = (
        parsed_consent.params[
            "request_id"
        ]
    )
    assert request_id

    consent_page = await http.get(
        "/oauth/consent",
        params={
            "request_id":
                request_id,
        },
    )

    assert (
        consent_page.status_code
        == 200
    )
    assert (
        "Local File MCP authorization"
        in consent_page.text
    )

    consent = await http.post(
        "/oauth/consent",
        data={
            "request_id":
                request_id,
            "password":
                OWNER_PASSWORD,
            "action":
                "allow",
        },
        follow_redirects=False,
    )

    assert consent.status_code == 303

    redirect = httpx.URL(
        consent.headers[
            "location"
        ]
    )

    assert (
        str(
            redirect.copy_with(
                query=None
            )
        ).rstrip("?")
        == REDIRECT_URI
    )
    assert (
        redirect.params["state"]
        == "test-state"
    )

    raw_code = (
        redirect.params["code"]
    )
    assert raw_code

    return raw_code


async def exchange_authorization_code(
    http: httpx.AsyncClient,
    *,
    client_id: str,
    raw_code: str,
) -> dict:
    response = await http.post(
        "/token",
        data={
            "grant_type":
                "authorization_code",
            "code":
                raw_code,
            "redirect_uri":
                REDIRECT_URI,
            "client_id":
                client_id,
            "code_verifier":
                CODE_VERIFIER,
            "resource":
                RESOURCE,
        },
    )

    assert response.status_code == 200
    assert (
        response.headers[
            "cache-control"
        ]
        == "no-store"
    )

    body = response.json()

    assert body["access_token"]
    assert (
        body["token_type"]
        == "Bearer"
    )

    return body


async def exchange_refresh_token(
    http: httpx.AsyncClient,
    *,
    client_id: str,
    refresh_token: str,
) -> httpx.Response:
    # Deliberately omit scope. The SDK inherits the
    # refresh token's scope, matching normal auto-renewal.
    return await http.post(
        "/token",
        data={
            "grant_type":
                "refresh_token",
            "refresh_token":
                refresh_token,
            "client_id":
                client_id,
            "resource":
                RESOURCE,
        },
    )


async def issue_initial_tokens(
    http: httpx.AsyncClient,
) -> tuple[dict, dict]:
    registered = await register_client(
        http,
        refresh_tokens=True,
    )

    raw_code = await (
        authorize_and_approve(
            http,
            client_id=(
                registered[
                    "client_id"
                ]
            ),
            offline_access=True,
        )
    )

    tokens = await (
        exchange_authorization_code(
            http,
            client_id=(
                registered[
                    "client_id"
                ]
            ),
            raw_code=raw_code,
        )
    )

    return (
        registered,
        tokens,
    )


def test_http_oauth_uses_temporary_database(
    oauth_http,
    tmp_path,
):
    assert (
        oauth_http
        .database
        .database_path
        == tmp_path / "oauth.db"
    )


@pytest.mark.asyncio
async def test_oauth_metadata_advertises_offline_access(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        response = await http.get(
            "/.well-known/"
            "oauth-authorization-server"
        )

    assert response.status_code == 200

    metadata = response.json()

    assert (
        metadata["issuer"]
        == BASE_URL
    )
    assert set(
        metadata[
            "grant_types_supported"
        ]
    ) >= {
        "authorization_code",
        "refresh_token",
    }
    assert set(
        metadata[
            "scopes_supported"
        ]
    ) == set(
        AUTHORIZATION_SCOPES
    )
    assert (
        metadata[
            "code_challenge_methods_supported"
        ]
        == ["S256"]
    )
    assert (
        "registration_endpoint"
        in metadata
    )
    assert (
        "revocation_endpoint"
        in metadata
    )


@pytest.mark.asyncio
async def test_protected_resource_metadata_excludes_offline_access(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        response = await http.get(
            "/.well-known/"
            "oauth-protected-resource/mcp"
        )

    assert response.status_code == 200

    metadata = response.json()

    assert (
        metadata["resource"]
        == RESOURCE
    )
    assert (
        metadata["scopes_supported"]
        == [SCOPE]
    )
    assert (
        OFFLINE_ACCESS_SCOPE
        not in metadata[
            "scopes_supported"
        ]
    )


@pytest.mark.asyncio
async def test_dynamic_client_registration_is_isolated(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        registered = await (
            register_client(http)
        )

    client = await (
        oauth_http.provider.get_client(
            registered[
                "client_id"
            ]
        )
    )

    assert client is not None
    assert (
        client.client_id
        == registered["client_id"]
    )
    assert (
        client.grant_types
        == [
            "authorization_code",
            "refresh_token",
        ]
    )
    assert client.scope is not None
    assert set(
        client.scope.split()
    ) == set(
        AUTHORIZATION_SCOPES
    )


@pytest.mark.asyncio
async def test_http_authorization_code_exchange_issues_refresh_token(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        (
            registered,
            tokens,
        ) = await issue_initial_tokens(
            http
        )

    assert set(
        tokens["scope"].split()
    ) == set(
        AUTHORIZATION_SCOPES
    )
    assert tokens.get(
        "refresh_token"
    )

    raw_refresh_token = (
        tokens["refresh_token"]
    )

    client = await (
        oauth_http
        .provider
        .get_client(
            registered[
                "client_id"
            ]
        )
    )
    assert client is not None

    loaded = await (
        oauth_http
        .provider
        .load_refresh_token(
            client,
            raw_refresh_token,
        )
    )

    assert loaded is not None
    assert loaded.generation == 0
    assert loaded.status == "active"
    assert (
        OFFLINE_ACCESS_SCOPE
        in loaded.scopes
    )

    access = await (
        oauth_http
        .provider
        .load_access_token(
            tokens["access_token"]
        )
    )
    assert access is not None

    with (
        oauth_http
        .database
        .connection()
    ) as db:
        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            """
        ).fetchone()

    assert row is not None
    assert row["count"] == 1


@pytest.mark.asyncio
async def test_http_refresh_token_requires_offline_access(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        registered = await register_client(
            http,
            refresh_tokens=True,
        )

        raw_code = await (
            authorize_and_approve(
                http,
                client_id=(
                    registered[
                        "client_id"
                    ]
                ),
                offline_access=False,
            )
        )

        tokens = await (
            exchange_authorization_code(
                http,
                client_id=(
                    registered[
                        "client_id"
                    ]
                ),
                raw_code=raw_code,
            )
        )

    assert (
        tokens.get(
            "refresh_token"
        )
        is None
    )
    assert (
        tokens["scope"]
        == SCOPE
    )
    assert (
        await oauth_http
        .provider
        .load_access_token(
            tokens["access_token"]
        )
        is not None
    )

    with (
        oauth_http
        .database
        .connection()
    ) as db:
        row = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM refresh_token_families
            """
        ).fetchone()

    assert row is not None
    assert row["count"] == 0


@pytest.mark.asyncio
async def test_http_refresh_token_rotation_preserves_offline_access(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        (
            registered,
            initial,
        ) = await issue_initial_tokens(
            http
        )

        rt0 = initial[
            "refresh_token"
        ]

        refreshed = await (
            exchange_refresh_token(
                http,
                client_id=(
                    registered[
                        "client_id"
                    ]
                ),
                refresh_token=rt0,
            )
        )

        assert (
            refreshed.status_code
            == 200
        )

        body = refreshed.json()

    assert body["access_token"]
    assert body["refresh_token"]
    assert set(
        body["scope"].split()
    ) == set(
        AUTHORIZATION_SCOPES
    )

    rt1 = body[
        "refresh_token"
    ]
    assert rt1 != rt0

    with (
        oauth_http
        .database
        .connection()
    ) as db:
        rows = db.execute(
            """
            SELECT
                generation,
                status
            FROM refresh_tokens
            ORDER BY generation
            """
        ).fetchall()

        access_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            """
        ).fetchone()

    assert [
        (
            row["generation"],
            row["status"],
        )
        for row in rows
    ] == [
        (0, "rotated"),
        (1, "active"),
    ]

    # Both AT0 and AT1 remain valid until the family is
    # revoked or their individual TTL expires.
    assert access_count is not None
    assert access_count["count"] == 2


@pytest.mark.asyncio
async def test_http_replaying_rt0_revokes_complete_family(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        (
            registered,
            initial,
        ) = await issue_initial_tokens(
            http
        )

        client_id = registered[
            "client_id"
        ]
        at0 = initial[
            "access_token"
        ]
        rt0 = initial[
            "refresh_token"
        ]

        with (
            oauth_http
            .database
            .connection()
        ) as db:
            row = db.execute(
                """
                SELECT family_id
                FROM refresh_tokens
                WHERE token_hash = ?
                """,
                (
                    hash_secret(rt0),
                ),
            ).fetchone()

        assert row is not None

        family_id = row[
            "family_id"
        ]

        first_refresh = await (
            exchange_refresh_token(
                http,
                client_id=client_id,
                refresh_token=rt0,
            )
        )

        assert (
            first_refresh.status_code
            == 200
        )

        first_body = (
            first_refresh.json()
        )

        at1 = first_body[
            "access_token"
        ]
        rt1 = first_body[
            "refresh_token"
        ]

        assert (
            await oauth_http
            .provider
            .load_access_token(
                at0
            )
            is not None
        )
        assert (
            await oauth_http
            .provider
            .load_access_token(
                at1
            )
            is not None
        )

        replay = await (
            exchange_refresh_token(
                http,
                client_id=client_id,
                refresh_token=rt0,
            )
        )

        assert (
            replay.status_code
            == 400
        )
        assert (
            replay.json()["error"]
            == "invalid_grant"
        )

        rt1_attempt = await (
            exchange_refresh_token(
                http,
                client_id=client_id,
                refresh_token=rt1,
            )
        )

        assert (
            rt1_attempt.status_code
            == 400
        )
        assert (
            rt1_attempt.json()["error"]
            == "invalid_grant"
        )

    assert (
        await oauth_http
        .provider
        .load_access_token(
            at0
        )
        is None
    )
    assert (
        await oauth_http
        .provider
        .load_access_token(
            at1
        )
        is None
    )

    with (
        oauth_http
        .database
        .connection()
    ) as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            (family_id,),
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
            (family_id,),
        ).fetchall()

        access_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            WHERE refresh_family_id = ?
            """,
            (family_id,),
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
    assert access_count is not None
    assert access_count["count"] == 0


@pytest.mark.asyncio
async def test_http_revoke_refresh_token_revokes_family_and_access_token(
    oauth_http,
):
    transport = httpx.ASGITransport(
        app=oauth_http.app
    )

    async with httpx.AsyncClient(
        transport=transport,
        base_url=BASE_URL,
    ) as http:
        (
            registered,
            initial,
        ) = await issue_initial_tokens(
            http
        )

        client_id = registered[
            "client_id"
        ]
        access_token = initial[
            "access_token"
        ]
        refresh_token = initial[
            "refresh_token"
        ]

        with (
            oauth_http
            .database
            .connection()
        ) as db:
            row = db.execute(
                """
                SELECT family_id
                FROM refresh_tokens
                WHERE token_hash = ?
                """,
                (
                    hash_secret(
                        refresh_token
                    ),
                ),
            ).fetchone()

        assert row is not None

        family_id = row[
            "family_id"
        ]

        revoke = await http.post(
            "/revoke",
            data={
                "token":
                    refresh_token,
                "token_type_hint":
                    "refresh_token",
                "client_id":
                    client_id,

                # Current MCP SDK model allows None as a
                # value but still requires this field.
                "client_secret":
                    "",
            },
        )

        assert (
            revoke.status_code
            == 200
        )
        assert (
            revoke.headers[
                "cache-control"
            ]
            == "no-store"
        )

        refresh_attempt = await (
            exchange_refresh_token(
                http,
                client_id=client_id,
                refresh_token=(
                    refresh_token
                ),
            )
        )

        assert (
            refresh_attempt.status_code
            == 400
        )
        assert (
            refresh_attempt.json()[
                "error"
            ]
            == "invalid_grant"
        )

    assert (
        await oauth_http
        .provider
        .load_access_token(
            access_token
        )
        is None
    )

    with (
        oauth_http
        .database
        .connection()
    ) as db:
        family = db.execute(
            """
            SELECT
                revoked_at,
                revoke_reason
            FROM refresh_token_families
            WHERE family_id = ?
            """,
            (family_id,),
        ).fetchone()

        access_count = db.execute(
            """
            SELECT COUNT(*) AS count
            FROM access_tokens
            WHERE refresh_family_id = ?
            """,
            (family_id,),
        ).fetchone()

    assert family is not None
    assert (
        family["revoked_at"]
        is not None
    )
    assert (
        family["revoke_reason"]
        ==
        REFRESH_TOKEN_MANUAL_REVOKE_REASON
    )
    assert access_count is not None
    assert access_count["count"] == 0
