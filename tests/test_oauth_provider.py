from urllib.parse import (
    parse_qs,
    urlparse,
)

import pytest

from mcp.server.auth.provider import (
    AuthorizationParams,
    AuthorizeError,
    TokenError,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
)
from pydantic import AnyUrl

from auth.provider import (
    LocalOAuthProvider,
)
from auth.storage import (
    MemoryOAuthStorage,
)
from core.oauth_config import (
    OFFLINE_ACCESS_SCOPE,
    OAuthSettings,
)

RESOURCE = (
    "https://example.com/mcp"
)


def make_settings():

    return OAuthSettings(
        version=1,
        public_base_url=(
            "https://example.com"
        ),
        issuer_url=(
            "https://example.com"
        ),
        resource_url=RESOURCE,
        scopes=[
            "local_file.read"
        ],
        access_token_ttl_seconds=3600,
        authorization_code_ttl_seconds=300,
        allow_dynamic_client_registration=True,
    )


def make_client():

    return OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[
            AnyUrl(
                "https://chat.example/callback"
            )
        ],
        grant_types=[
            "authorization_code"
        ],
        response_types=[
            "code"
        ],
        token_endpoint_auth_method="none",
        scope="local_file.read",
    )


def make_provider():

    return LocalOAuthProvider(
        settings=make_settings(),
        storage=MemoryOAuthStorage(),
    )


@pytest.mark.asyncio
async def test_register_and_get_client():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    loaded = await provider.get_client(
        "client-1"
    )

    assert loaded is not None
    assert loaded.client_id == "client-1"


@pytest.mark.asyncio
async def test_authorize_creates_pending_request():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    params = AuthorizationParams(
        state="state-1",
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    url = await provider.authorize(
        client,
        params,
    )

    parsed = urlparse(url)

    assert parsed.path == (
        "/oauth/consent"
    )

    request_id = (
        parse_qs(parsed.query)
        ["request_id"][0]
    )

    pending = await (
        provider.storage
        .get_pending_authorization(
            request_id
        )
    )

    assert pending is not None

    assert (
        pending.client_id
        ==
        "client-1"
    )


@pytest.mark.asyncio
async def test_wrong_redirect_uri_rejected():

    provider = make_provider()

    client = make_client()

    params = AuthorizationParams(
        state=None,
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://evil.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    with pytest.raises(
        AuthorizeError
    ):

        await provider.authorize(
            client,
            params,
        )


@pytest.mark.asyncio
async def test_wrong_scope_rejected():

    provider = make_provider()

    client = make_client()

    params = AuthorizationParams(
        state=None,
        scopes=[
            "local_file.write"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    with pytest.raises(
        AuthorizeError
    ):

        await provider.authorize(
            client,
            params,
        )


@pytest.mark.asyncio
async def test_wrong_resource_rejected():

    provider = make_provider()

    client = make_client()

    params = AuthorizationParams(
        state=None,
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=(
            "https://evil.example/mcp"
        ),
    )

    with pytest.raises(
        AuthorizeError
    ):

        await provider.authorize(
            client,
            params,
        )


@pytest.mark.asyncio
async def test_approve_authorization():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    params = AuthorizationParams(
        state="state-1",
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    consent_url = (
        await provider.authorize(
            client,
            params,
        )
    )

    request_id = (
        parse_qs(
            urlparse(
                consent_url
            ).query
        )["request_id"][0]
    )

    redirect = (
        await provider
        .approve_authorization(
            request_id
        )
    )

    parsed = urlparse(
        redirect
    )

    query = parse_qs(
        parsed.query
    )

    assert "code" in query

    assert query["state"] == [
        "state-1"
    ]


@pytest.mark.asyncio
async def test_approval_request_is_single_use():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    params = AuthorizationParams(
        state=None,
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    consent_url = (
        await provider.authorize(
            client,
            params,
        )
    )

    request_id = (
        parse_qs(
            urlparse(
                consent_url
            ).query
        )["request_id"][0]
    )

    await provider.approve_authorization(
        request_id
    )

    with pytest.raises(
        AuthorizeError
    ):

        await provider .approve_authorization(
            request_id
        )


@pytest.mark.asyncio
async def test_code_exchange_and_token_load():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    params = AuthorizationParams(
        state="state",
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    consent_url = (
        await provider.authorize(
            client,
            params,
        )
    )

    request_id = (
        parse_qs(
            urlparse(
                consent_url
            ).query
        )["request_id"][0]
    )

    redirect = (
        await provider
        .approve_authorization(
            request_id
        )
    )

    raw_code = (
        parse_qs(
            urlparse(
                redirect
            ).query
        )["code"][0]
    )

    code = (
        await provider
        .load_authorization_code(
            client,
            raw_code,
        )
    )

    assert code is not None

    oauth_token = (
        await provider
        .exchange_authorization_code(
            client,
            code,
        )
    )

    assert (
        oauth_token.token_type
        ==
        "Bearer"
    )

    assert (
        oauth_token.scope
        ==
        "local_file.read"
    )

    access = (
        await provider
        .load_access_token(
            oauth_token.access_token
        )
    )

    assert access is not None

    assert (
        access.resource
        ==
        RESOURCE
    )

    assert (
        access.subject
        ==
        "owner"
    )


@pytest.mark.asyncio
async def test_authorization_code_single_use():

    provider = make_provider()

    client = make_client()

    await provider.register_client(
        client
    )

    # Reuse the same setup flow as above.
    params = AuthorizationParams(
        state=None,
        scopes=[
            "local_file.read"
        ],
        code_challenge="challenge",
        redirect_uri=AnyUrl(
            "https://chat.example/callback"
        ),
        redirect_uri_provided_explicitly=True,
        resource=RESOURCE,
    )

    consent_url = (
        await provider.authorize(
            client,
            params,
        )
    )

    request_id = (
        parse_qs(
            urlparse(
                consent_url
            ).query
        )["request_id"][0]
    )

    redirect = (
        await provider
        .approve_authorization(
            request_id
        )
    )

    raw_code = (
        parse_qs(
            urlparse(
                redirect
            ).query
        )["code"][0]
    )

    code = (
        await provider
        .load_authorization_code(
            client,
            raw_code,
        )
    )

    assert code is not None

    await provider.exchange_authorization_code(
        client,
        code,
    )

    with pytest.raises(
        TokenError
    ):

        await provider.exchange_authorization_code(
            client,
            code,
        )


@pytest.mark.asyncio
async def test_access_token_revocation():

    provider = make_provider()

    # Directly exercise storage through provider path
    # after a normal token has been created in your
    # full-flow helper if desired.
