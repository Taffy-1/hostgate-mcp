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
    LocalRefreshToken,
    PendingAuthorization,
    RegisteredClient,
    StoredAccessToken,
    StoredAuthorizationCode,
    StoredRefreshToken,
    StoredRefreshTokenFamily,
    RefreshTokenRotationResult,
    hash_secret,
    is_expired,
)


# ============================================================
# Secret hashing
# ============================================================


def test_hash_secret_is_deterministic():

    first = hash_secret(
        "secret-value"
    )

    second = hash_secret(
        "secret-value"
    )

    assert first == second


def test_hash_secret_does_not_return_raw_value():

    value = "secret-value"

    result = hash_secret(
        value
    )

    assert result != value

    assert len(result) == 64


def test_hash_secret_rejects_empty_string():

    with pytest.raises(ValueError):

        hash_secret("")


def test_hash_secret_rejects_non_string():

    with pytest.raises(TypeError):

        hash_secret(123) # type: ignore


# ============================================================
# Expiration
# ============================================================


def test_is_expired():

    assert is_expired(
        100,
        now=101,
    ) is True

    assert is_expired(
        100,
        now=100,
    ) is True

    assert is_expired(
        100,
        now=99,
    ) is False


def test_none_expiration_never_expires():

    assert is_expired(
        None,
        now=999999,
    ) is False


# ============================================================
# Registered client
# ============================================================


def test_registered_client():

    client = OAuthClientInformationFull(
        client_id="client-1",
        redirect_uris=[
            AnyUrl(
                "https://example.com/callback"
            )
        ],
        token_endpoint_auth_method="none",
    )

    stored = RegisteredClient(
        client_info=client,
        registered_at=100,
    )

    assert stored.client_id == "client-1"

    assert (
        stored.registered_at
        ==
        100
    )


# ============================================================
# Pending authorization
# ============================================================


def test_pending_authorization_expiration():

    pending = PendingAuthorization(
        request_id_hash=hash_secret(
            "request-123"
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
        expires_at=200,
    )

    assert pending.expired(
        now=199
    ) is False

    assert pending.expired(
        now=200
    ) is True


# ============================================================
# Authorization code
# ============================================================


def test_authorization_code_round_trip():

    sdk_code = AuthorizationCode(
        code="raw-code",
        scopes=[
            "local_file.read"
        ],
        expires_at=500,
        client_id="client-1",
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

    stored = (
        StoredAuthorizationCode
        .from_sdk(
            sdk_code
        )
    )

    assert stored.code_hash != "raw-code"

    assert stored.matches(
        "raw-code"
    )

    assert not stored.matches(
        "wrong-code"
    )

    restored = stored.to_sdk(
        "raw-code"
    )

    assert restored.code == "raw-code"

    assert (
        restored.client_id
        ==
        "client-1"
    )

    assert restored.scopes == [
        "local_file.read"
    ]

    assert (
        restored.subject
        ==
        "owner"
    )


def test_authorization_code_wrong_raw_value():

    sdk_code = AuthorizationCode(
        code="correct",
        scopes=[],
        expires_at=500,
        client_id="client",
        code_challenge="challenge",
        redirect_uri=(
            "https://example.com/callback"
        ), # type: ignore
        redirect_uri_provided_explicitly=True,
    )

    stored = (
        StoredAuthorizationCode
        .from_sdk(
            sdk_code
        )
    )

    with pytest.raises(ValueError):

        stored.to_sdk(
            "wrong"
        )


def test_authorization_code_expiration():

    sdk_code = AuthorizationCode(
        code="code",
        scopes=[],
        expires_at=200,
        client_id="client",
        code_challenge="challenge",
        redirect_uri=(
            "https://example.com/callback"
        ), # type: ignore
        redirect_uri_provided_explicitly=True,
    )

    stored = (
        StoredAuthorizationCode
        .from_sdk(
            sdk_code
        )
    )

    assert stored.expired(
        now=199
    ) is False

    assert stored.expired(
        now=200
    ) is True


# ============================================================
# Access token
# ============================================================


def test_access_token_round_trip():

    sdk_token = AccessToken(
        token="raw-token",
        client_id="client-1",
        scopes=[
            "local_file.read"
        ],
        expires_at=500,
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        claims={
            "issuer": "local-file"
        },
    )

    stored = (
        StoredAccessToken
        .from_sdk(
            sdk_token
        )
    )

    assert (
        stored.token_hash
        !=
        "raw-token"
    )

    assert stored.matches(
        "raw-token"
    )

    assert not stored.matches(
        "wrong-token"
    )

    restored = stored.to_sdk(
        "raw-token"
    )

    assert (
        restored.token
        ==
        "raw-token"
    )

    assert (
        restored.client_id
        ==
        "client-1"
    )

    assert (
        restored.scopes
        ==
        ["local_file.read"]
    )

    assert (
        restored.resource
        ==
        "https://example.com/mcp"
    )


def test_access_token_wrong_raw_value():

    token = AccessToken(
        token="correct",
        client_id="client",
        scopes=[],
    )

    stored = (
        StoredAccessToken
        .from_sdk(
            token
        )
    )

    with pytest.raises(ValueError):

        stored.to_sdk(
            "wrong"
        )


def test_access_token_expiration():

    token = AccessToken(
        token="token",
        client_id="client",
        scopes=[],
        expires_at=200,
    )

    stored = (
        StoredAccessToken
        .from_sdk(
            token
        )
    )

    assert stored.expired(
        now=199
    ) is False

    assert stored.expired(
        now=200
    ) is True


# ============================================================
# Refresh-token family
# ============================================================


def test_refresh_token_family_active():

    family = StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=200,
    )

    assert family.revoked() is False

    assert family.expired(
        now=199
    ) is False

    assert family.active(
        now=199
    ) is True

    assert family.expired(
        now=200
    ) is True

    assert family.active(
        now=200
    ) is False


def test_refresh_token_family_revoked():

    family = StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=500,
        revoked_at=200,
        revoke_reason=(
            "replay_detected"
        ),
    )

    assert family.revoked() is True

    assert family.active(
        now=300
    ) is False


def test_refresh_token_family_requires_reason():

    with pytest.raises(ValueError):

        StoredRefreshTokenFamily(
            family_id="family-1",
            client_id="client-1",
            resource=(
                "https://example.com/mcp"
            ),
            subject="owner",
            created_at=100,
            expires_at=500,
            revoked_at=200,
        )


def test_refresh_token_family_requires_valid_lifetime():

    with pytest.raises(ValueError):

        StoredRefreshTokenFamily(
            family_id="family-1",
            client_id="client-1",
            resource=(
                "https://example.com/mcp"
            ),
            subject="owner",
            created_at=100,
            expires_at=100,
        )


# ============================================================
# Refresh token
# ============================================================


def test_refresh_token_round_trip():

    family = StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=500,
    )

    token = LocalRefreshToken(
        token="raw-refresh-token",
        client_id="client-1",
        scopes=[
            "local_file.read",
            "offline_access",
        ],
        expires_at=500,
        subject="owner",
        resource=(
            "https://example.com/mcp"
        ),
        family_id="family-1",
        generation=0,
        issued_at=100,
        status="active",
    )

    stored = (
        StoredRefreshToken
        .from_sdk(
            token
        )
    )

    assert (
        stored.token_hash
        !=
        "raw-refresh-token"
    )

    assert stored.matches(
        "raw-refresh-token"
    )

    assert not stored.matches(
        "wrong-refresh-token"
    )

    assert stored.active() is True

    restored = stored.to_sdk(
        "raw-refresh-token",
        family=family,
    )

    assert (
        restored.token
        ==
        "raw-refresh-token"
    )

    assert (
        restored.client_id
        ==
        "client-1"
    )

    assert (
        restored.resource
        ==
        "https://example.com/mcp"
    )

    assert (
        restored.family_id
        ==
        "family-1"
    )

    assert (
        restored.generation
        ==
        0
    )

    assert (
        restored.status
        ==
        "active"
    )

    assert (
        restored.expires_at
        ==
        500
    )


def test_refresh_token_wrong_raw_value():

    family = StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=500,
    )

    token = LocalRefreshToken(
        token="correct",
        client_id="client-1",
        scopes=[
            "local_file.read",
            "offline_access",
        ],
        expires_at=500,
        subject="owner",
        resource=(
            "https://example.com/mcp"
        ),
        family_id="family-1",
        generation=0,
        issued_at=100,
    )

    stored = (
        StoredRefreshToken
        .from_sdk(
            token
        )
    )

    with pytest.raises(ValueError):

        stored.to_sdk(
            "wrong",
            family=family,
        )


def test_rotated_refresh_token_is_reconstructable():

    old_raw_token = (
        "old-refresh-token"
    )

    new_raw_token = (
        "new-refresh-token"
    )

    family = StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=500,
    )

    stored = StoredRefreshToken(
        token_hash=hash_secret(
            old_raw_token
        ),
        family_id="family-1",
        generation=0,
        scopes=(
            "local_file.read",
            "offline_access",
        ),
        issued_at=100,
        status="rotated",
        consumed_at=150,
        replaced_by_hash=hash_secret(
            new_raw_token
        ),
    )

    assert stored.rotated() is True

    restored = stored.to_sdk(
        old_raw_token,
        family=family,
    )

    assert (
        restored.status
        ==
        "rotated"
    )

    assert (
        restored.generation
        ==
        0
    )


def test_active_refresh_token_cannot_be_consumed():

    with pytest.raises(ValueError):

        StoredRefreshToken(
            token_hash=hash_secret(
                "refresh-token"
            ),
            family_id="family-1",
            generation=0,
            scopes=(
                "local_file.read",
            ),
            issued_at=100,
            status="active",
            consumed_at=150,
        )


def test_rotated_refresh_token_requires_replacement():

    with pytest.raises(ValueError):

        StoredRefreshToken(
            token_hash=hash_secret(
                "refresh-token"
            ),
            family_id="family-1",
            generation=0,
            scopes=(
                "local_file.read",
            ),
            issued_at=100,
            status="rotated",
            consumed_at=150,
            replaced_by_hash=None,
        )


def test_refresh_token_cannot_replace_itself():

    token_hash = hash_secret(
        "same-token"
    )

    with pytest.raises(ValueError):

        StoredRefreshToken(
            token_hash=token_hash,
            family_id="family-1",
            generation=0,
            scopes=(
                "local_file.read",
            ),
            issued_at=100,
            status="rotated",
            consumed_at=150,
            replaced_by_hash=(
                token_hash
            ),
        )


def test_refresh_token_rejects_duplicate_scopes():

    with pytest.raises(ValueError):

        StoredRefreshToken(
            token_hash=hash_secret(
                "refresh-token"
            ),
            family_id="family-1",
            generation=0,
            scopes=(
                "local_file.read",
                "local_file.read",
            ),
            issued_at=100,
        )


def test_refresh_token_family_mismatch_rejected():

    token = LocalRefreshToken(
        token="refresh-token",
        client_id="client-1",
        scopes=[
            "local_file.read",
        ],
        expires_at=500,
        subject="owner",
        resource=(
            "https://example.com/mcp"
        ),
        family_id="family-1",
        generation=0,
        issued_at=100,
    )

    stored = (
        StoredRefreshToken
        .from_sdk(
            token
        )
    )

    wrong_family = (
        StoredRefreshTokenFamily(
            family_id="family-2",
            client_id="client-1",
            resource=(
                "https://example.com/mcp"
            ),
            subject="owner",
            created_at=100,
            expires_at=500,
        )
    )

    with pytest.raises(ValueError):

        stored.to_sdk(
            "refresh-token",
            family=wrong_family,
        )

# ============================================================
# Refresh-token rotation result
# ============================================================


def make_rotation_family(
    *,
    revoked: bool = False,
) -> StoredRefreshTokenFamily:

    return StoredRefreshTokenFamily(
        family_id="family-1",
        client_id="client-1",
        resource=(
            "https://example.com/mcp"
        ),
        subject="owner",
        created_at=100,
        expires_at=1000,
        revoked_at=(
            300
            if revoked
            else None
        ),
        revoke_reason=(
            "replay_detected"
            if revoked
            else None
        ),
    )


def make_rotated_token(
    *,
    family_id: str = "family-1",
    generation: int = 0,
    issued_at: int = 100,
    consumed_at: int = 200,
    replacement_hash: str | None = None,
) -> StoredRefreshToken:

    if replacement_hash is None:
        replacement_hash = hash_secret(
            "new-refresh-token"
        )

    return StoredRefreshToken(
        token_hash=hash_secret(
            "old-refresh-token"
        ),
        family_id=family_id,
        generation=generation,
        scopes=(
            "local_file.read",
            "offline_access",
        ),
        issued_at=issued_at,
        status="rotated",
        consumed_at=consumed_at,
        replaced_by_hash=(
            replacement_hash
        ),
    )


def make_active_token(
    *,
    raw_token: str = "new-refresh-token",
    family_id: str = "family-1",
    generation: int = 1,
    issued_at: int = 200,
) -> StoredRefreshToken:

    return StoredRefreshToken(
        token_hash=hash_secret(
            raw_token
        ),
        family_id=family_id,
        generation=generation,
        scopes=(
            "local_file.read",
            "offline_access",
        ),
        issued_at=issued_at,
        status="active",
    )


# ============================================================
# Successful rotation
# ============================================================


def test_refresh_token_rotation_result_success():

    family = make_rotation_family()

    issued = make_active_token()

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    result = RefreshTokenRotationResult(
        family=family,
        previous=previous,
        issued=issued,
        outcome="rotated",
    )

    assert (
        result.family
        is family
    )

    assert (
        result.previous
        is previous
    )

    assert (
        result.issued
        is issued
    )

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


def test_successful_rotation_requires_issued_token():

    family = make_rotation_family()

    previous = make_rotated_token()

    with pytest.raises(
        ValueError,
        match=(
            "requires an issued token"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=None,
            outcome="rotated",
        )


def test_successful_rotation_requires_active_issued_token():

    family = make_rotation_family()

    replacement_hash = hash_secret(
        "second-refresh-token"
    )

    issued = StoredRefreshToken(
        token_hash=hash_secret(
            "new-refresh-token"
        ),
        family_id="family-1",
        generation=1,
        scopes=(
            "local_file.read",
        ),
        issued_at=200,
        status="rotated",
        consumed_at=250,
        replaced_by_hash=(
            replacement_hash
        ),
    )

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "Newly issued refresh token "
            "must be active"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


def test_successful_rotation_rejects_revoked_family():

    family = make_rotation_family(
        revoked=True
    )

    issued = make_active_token()

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "cannot return a revoked family"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


# ============================================================
# Generation chain
# ============================================================


def test_rotation_generation_must_increment_by_one():

    family = make_rotation_family()

    issued = make_active_token(
        generation=2
    )

    previous = make_rotated_token(
        generation=0,
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "generation must immediately "
            "follow"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


def test_rotation_generation_chain_allows_later_generation():

    family = make_rotation_family()

    issued = make_active_token(
        raw_token="rt-generation-6",
        generation=6,
        issued_at=600,
    )

    previous = StoredRefreshToken(
        token_hash=hash_secret(
            "rt-generation-5"
        ),
        family_id="family-1",
        generation=5,
        scopes=(
            "local_file.read",
        ),
        issued_at=500,
        status="rotated",
        consumed_at=600,
        replaced_by_hash=(
            issued.token_hash
        ),
    )

    result = RefreshTokenRotationResult(
        family=family,
        previous=previous,
        issued=issued,
        outcome="rotated",
    )

    assert (
        result.previous.generation
        ==
        5
    )

    assert (
        result.issued is not None
    )

    assert (
        result.issued.generation
        ==
        6
    )


# ============================================================
# Replacement chain
# ============================================================


def test_rotation_replacement_hash_must_match_issued_token():

    family = make_rotation_family()

    issued = make_active_token()

    previous = make_rotated_token(
        replacement_hash=hash_secret(
            "different-refresh-token"
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "replacement does not match "
            "the issued token"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


# ============================================================
# Family consistency
# ============================================================


def test_rotation_previous_token_must_belong_to_family():

    family = make_rotation_family()

    issued = make_active_token()

    previous = make_rotated_token(
        family_id="family-2",
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "Previous refresh token does not "
            "belong"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


def test_rotation_issued_token_must_belong_to_family():

    family = make_rotation_family()

    issued = make_active_token(
        family_id="family-2"
    )

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "Issued refresh token does not "
            "belong"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


def test_rotation_previous_token_must_be_rotated():

    family = make_rotation_family()

    previous = make_active_token(
        raw_token="old-refresh-token",
        generation=0,
        issued_at=100,
    )

    issued = make_active_token(
        generation=1,
        issued_at=200,
    )

    with pytest.raises(
        ValueError,
        match=(
            "Previous refresh token must "
            "be rotated"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="rotated",
        )


# ============================================================
# Replay detection
# ============================================================


def test_refresh_token_rotation_result_replay():

    family = make_rotation_family(
        revoked=True
    )

    previous = make_rotated_token()

    result = RefreshTokenRotationResult(
        family=family,
        previous=previous,
        issued=None,
        outcome="replay_detected",
    )

    assert (
        result.outcome
        ==
        "replay_detected"
    )

    assert (
        result.replay_detected
        is True
    )

    assert (
        result.rotated
        is False
    )

    assert (
        result.issued
        is None
    )

    assert (
        result.family.revoked()
        is True
    )


def test_replay_cannot_issue_new_token():

    family = make_rotation_family(
        revoked=True
    )

    issued = make_active_token()

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "replay must not issue "
            "a new token"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="replay_detected",
        )


def test_replay_requires_revoked_family():

    family = make_rotation_family(
        revoked=False
    )

    previous = make_rotated_token()

    with pytest.raises(
        ValueError,
        match=(
            "replay requires the token "
            "family to be revoked"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=None,
            outcome="replay_detected",
        )


# ============================================================
# Invalid outcome
# ============================================================


def test_rotation_result_rejects_invalid_outcome():

    family = make_rotation_family()

    issued = make_active_token()

    previous = make_rotated_token(
        replacement_hash=(
            issued.token_hash
        ),
    )

    with pytest.raises(
        ValueError,
        match=(
            "Invalid refresh-token "
            "rotation outcome"
        ),
    ):

        RefreshTokenRotationResult(
            family=family,
            previous=previous,
            issued=issued,
            outcome="invalid",  # type: ignore
        )
