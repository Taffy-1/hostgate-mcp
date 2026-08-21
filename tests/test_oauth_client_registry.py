import sqlite3

import pytest

from mcp.shared.auth import (
    OAuthClientInformationFull,
)

from pydantic import AnyUrl

from auth.client_registry import (
    OAuthClientRegistryError,
    SQLiteOAuthClientRegistry,
)


def make_client(
    client_id: str = "client-1",
):

    return OAuthClientInformationFull(
        client_id=client_id,
        client_name="Test Client",
        redirect_uris=[
            AnyUrl(
                "http://localhost:6274/"
                "oauth/callback"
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


@pytest.mark.asyncio
async def test_client_persists_across_registry_instances(
    tmp_path,
):

    db_path = (
        tmp_path
        / "oauth.db"
    )

    first = (
        SQLiteOAuthClientRegistry(
            db_path
        )
    )

    await first.save_client(
        make_client()
    )

    # Simulate server restart:
    # completely new registry instance.
    second = (
        SQLiteOAuthClientRegistry(
            db_path
        )
    )

    loaded = await second.get_client(
        "client-1"
    )

    assert loaded is not None

    assert (
        loaded.client_id
        ==
        "client-1"
    )

    assert (
        loaded.client_info.client_name
        ==
        "Test Client"
    )


@pytest.mark.asyncio
async def test_missing_client_returns_none(
    tmp_path,
):

    registry = (
        SQLiteOAuthClientRegistry(
            tmp_path / "oauth.db"
        )
    )

    assert (
        await registry.get_client(
            "missing"
        )
        is None
    )


@pytest.mark.asyncio
async def test_remove_client_is_persistent(
    tmp_path,
):

    db_path = (
        tmp_path / "oauth.db"
    )

    registry = (
        SQLiteOAuthClientRegistry(
            db_path
        )
    )

    await registry.save_client(
        make_client()
    )

    assert (
        await registry.remove_client(
            "client-1"
        )
        is True
    )

    restarted = (
        SQLiteOAuthClientRegistry(
            db_path
        )
    )

    assert (
        await restarted.get_client(
            "client-1"
        )
        is None
    )


@pytest.mark.asyncio
async def test_client_update_preserves_registration_time(
    tmp_path,
):

    registry = (
        SQLiteOAuthClientRegistry(
            tmp_path / "oauth.db"
        )
    )

    original = await registry.save_client(
        make_client()
    )

    updated_client = (
        OAuthClientInformationFull(
            client_id="client-1",
            client_name="Updated Client",
            redirect_uris=[
                AnyUrl(
                    "http://localhost:6274/"
                    "oauth/callback"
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
    )

    updated = await registry.save_client(
        updated_client
    )

    assert (
        updated.registered_at
        ==
        original.registered_at
    )

    assert (
        updated.client_info.client_name
        ==
        "Updated Client"
    )


@pytest.mark.asyncio
async def test_client_count(
    tmp_path,
):

    registry = (
        SQLiteOAuthClientRegistry(
            tmp_path / "oauth.db"
        )
    )

    await registry.save_client(
        make_client(
            "client-1"
        )
    )

    await registry.save_client(
        make_client(
            "client-2"
        )
    )

    assert (
        await registry.count_clients()
        ==
        2
    )


@pytest.mark.asyncio
async def test_corrupted_client_record_fails_closed(
    tmp_path,
):

    db_path = (
        tmp_path / "oauth.db"
    )

    registry = (
        SQLiteOAuthClientRegistry(
            db_path
        )
    )

    with sqlite3.connect(
        db_path
    ) as db:

        db.execute(
            """
            INSERT INTO oauth_clients (
                client_id,
                client_json,
                registered_at,
                updated_at
            )
            VALUES (?, ?, ?, ?)
            """,
            (
                "bad-client",
                "{ definitely not json",
                1,
                1,
            ),
        )

    with pytest.raises(
        OAuthClientRegistryError
    ):

        await registry.get_client(
            "bad-client"
        )

def test_registry_accepts_shared_database(
    tmp_path,
):

    from auth.database import (
        SQLiteOAuthDatabase,
    )

    database = SQLiteOAuthDatabase(
        tmp_path / "oauth.db"
    )

    registry = SQLiteOAuthClientRegistry(
        database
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

    from auth.schema import (
        CURRENT_SCHEMA_VERSION,
        SCHEMA_VERSION_KEY,
    )

    registry = SQLiteOAuthClientRegistry(
        tmp_path / "oauth.db"
    )

    with registry.database.connection() as db:

        row = db.execute(
            """
            SELECT value
            FROM oauth_metadata
            WHERE key = ?
            """,
            (
                SCHEMA_VERSION_KEY,
            ),
        ).fetchone()

    assert row is not None

    assert (
        row["value"]
        ==
        str(
            CURRENT_SCHEMA_VERSION
        )
    )
