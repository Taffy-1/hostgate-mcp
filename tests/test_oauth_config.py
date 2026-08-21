from core.oauth_config import (
    OFFLINE_ACCESS_SCOPE,
    OAuthSettings,
    load_oauth_config,
)

import pytest



def test_valid_oauth_config(tmp_path):

    file = tmp_path / "oauth.toml"


    file.write_text(
        """
version = 1

[oauth]

public_base_url="https://example.com"
issuer_url="https://example.com"
resource_url="https://example.com/mcp"

scopes=["local_file.read"]

access_token_ttl_seconds=3600

authorization_code_ttl_seconds=300

allow_dynamic_client_registration=true
"""
    )


    config = load_oauth_config(
        file
    )


    assert config.version == 1

    assert (
        config.scopes
        ==
        ["local_file.read"]
    )

    assert (
        config.authorization_scopes
        ==
        [
            "local_file.read",
            OFFLINE_ACCESS_SCOPE,
        ]
    )

    assert (
        config.refresh_token_ttl_seconds
        ==
        30 * 24 * 60 * 60
    )

def test_missing_oauth_file():

    with pytest.raises(
        FileNotFoundError
    ):

        load_oauth_config(
            "missing.toml"
        )

def test_explicit_refresh_token_ttl(
    tmp_path,
):

    file = tmp_path / "oauth.toml"

    file.write_text(
        """
version = 1

[oauth]

public_base_url="https://example.com"
issuer_url="https://example.com"
resource_url="https://example.com/mcp"

scopes=["local_file.read"]

access_token_ttl_seconds=3600
authorization_code_ttl_seconds=300
refresh_token_ttl_seconds=86400

allow_dynamic_client_registration=true
"""
    )

    config = load_oauth_config(
        file
    )

    assert (
        config.refresh_token_ttl_seconds
        ==
        86400
    )


def test_invalid_refresh_token_ttl_rejected(
    tmp_path,
):

    file = tmp_path / "oauth.toml"

    file.write_text(
        """
version = 1

[oauth]

public_base_url="https://example.com"
issuer_url="https://example.com"
resource_url="https://example.com/mcp"

scopes=["local_file.read"]

access_token_ttl_seconds=3600
authorization_code_ttl_seconds=300
refresh_token_ttl_seconds=0

allow_dynamic_client_registration=true
"""
    )

    with pytest.raises(
        ValueError,
        match=(
            "refresh_token_ttl_seconds"
        ),
    ):

        load_oauth_config(
            file
        )

def test_offline_access_cannot_be_resource_scope(
    tmp_path,
):

    file = tmp_path / "oauth.toml"

    file.write_text(
        """
version = 1

[oauth]

public_base_url="https://example.com"
issuer_url="https://example.com"
resource_url="https://example.com/mcp"

scopes=[
    "local_file.read",
    "offline_access"
]

access_token_ttl_seconds=3600
authorization_code_ttl_seconds=300
refresh_token_ttl_seconds=86400

allow_dynamic_client_registration=true
"""
    )

    with pytest.raises(
        ValueError,
        match="offline_access",
    ):

        load_oauth_config(
            file
        )

def test_authorization_scopes_include_offline_access(
    tmp_path,
):

    file = tmp_path / "oauth.toml"

    file.write_text(
        """
version = 1

[oauth]

public_base_url="https://example.com"
issuer_url="https://example.com"
resource_url="https://example.com/mcp"

scopes=[
    "local_file.read"
]

access_token_ttl_seconds=3600
authorization_code_ttl_seconds=300

allow_dynamic_client_registration=true
"""
    )


    config = load_oauth_config(
        file
    )


    assert (
        config.scopes
        ==
        [
            "local_file.read"
        ]
    )


    assert (
        config.authorization_scopes
        ==
        [
            "local_file.read",
            OFFLINE_ACCESS_SCOPE,
        ]
    )



def test_direct_settings_cannot_include_offline_access():

    with pytest.raises(
        ValueError,
        match="offline_access",
    ):

        OAuthSettings(

            version=1,

            public_base_url=(
                "https://example.com"
            ),

            issuer_url=(
                "https://example.com"
            ),

            resource_url=(
                "https://example.com/mcp"
            ),

            scopes=[
                "local_file.read",
                OFFLINE_ACCESS_SCOPE,
            ],

            access_token_ttl_seconds=3600,

            authorization_code_ttl_seconds=300,

            allow_dynamic_client_registration=True,
        )
