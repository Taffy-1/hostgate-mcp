from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import time
from typing import Any, Literal

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    RefreshToken,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
)


OWNER_SUBJECT = "owner"

REFRESH_TOKEN_FAMILY_CLAIM = (
    "local_refresh_token_family_id"
)

# ============================================================
# Secret identifiers
# ============================================================


def hash_secret(
    value: str,
) -> str:
    """
    Hash a high-entropy OAuth secret.

    Intended for:
        authorization codes
        access tokens
        refresh tokens
        temporary request IDs

    NOT intended for human passwords.
    """

    if not isinstance(value, str):
        raise TypeError(
            "Secret value must be a string."
        )

    if not value:
        raise ValueError(
            "Secret value cannot be empty."
        )

    return sha256(
        value.encode("utf-8")
    ).hexdigest()


# ============================================================
# Time helpers
# ============================================================


def unix_time() -> int:
    """
    Current Unix time in seconds.
    """

    return int(time.time())


def is_expired(
    expires_at: int | float | None,
    *,
    now: int | float | None = None,
) -> bool:
    """
    Return whether an OAuth object has expired.

    None means no explicit expiration.
    """

    if expires_at is None:
        return False

    if now is None:
        now = time.time()

    return now >= expires_at


# ============================================================
# Registered OAuth client
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class RegisteredClient:
    """
    Locally stored OAuth client registration.

    The actual OAuth client metadata comes directly from
    MCP SDK's OAuthClientInformationFull.
    """

    client_info: OAuthClientInformationFull

    registered_at: int

    @property
    def client_id(self) -> str:
        return self.client_info.client_id


# ============================================================
# Pending owner authorization
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class PendingAuthorization:
    """
    Authorization request waiting for the owner to approve it.

    This object exists between:

        GET /authorize
              ↓
        owner login/consent
              ↓
        authorization code creation

    request_id_hash is stored instead of the raw request ID.
    """

    request_id_hash: str

    client_id: str

    redirect_uri: str

    redirect_uri_provided_explicitly: bool

    state: str | None

    scopes: tuple[str, ...]

    code_challenge: str

    resource: str | None

    created_at: int

    expires_at: int

    def expired(
        self,
        *,
        now: int | float | None = None,
    ) -> bool:

        return is_expired(
            self.expires_at,
            now=now,
        )


# ============================================================
# Stored authorization code
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class StoredAuthorizationCode:
    """
    Storage representation of an OAuth authorization code.

    The raw authorization code is never stored here.
    """

    code_hash: str

    client_id: str

    scopes: tuple[str, ...]

    expires_at: float

    code_challenge: str

    redirect_uri: str

    redirect_uri_provided_explicitly: bool

    resource: str | None

    subject: str | None

    @classmethod
    def from_sdk(
        cls,
        code: AuthorizationCode,
    ) -> StoredAuthorizationCode:

        return cls(
            code_hash=hash_secret(
                code.code
            ),
            client_id=code.client_id,
            scopes=tuple(
                code.scopes
            ),
            expires_at=code.expires_at,
            code_challenge=(
                code.code_challenge
            ),
            redirect_uri=str(
                code.redirect_uri
            ),
            redirect_uri_provided_explicitly=(
                code.redirect_uri_provided_explicitly
            ),
            resource=code.resource,
            subject=code.subject,
        )

    def matches(
        self,
        raw_code: str,
    ) -> bool:

        return (
            hash_secret(raw_code)
            ==
            self.code_hash
        )

    def expired(
        self,
        *,
        now: int | float | None = None,
    ) -> bool:

        return is_expired(
            self.expires_at,
            now=now,
        )

    def to_sdk(
        self,
        raw_code: str,
    ) -> AuthorizationCode:
        """
        Reconstruct the SDK AuthorizationCode after
        successfully locating it by its raw value.
        """

        if not self.matches(raw_code):
            raise ValueError(
                "Authorization code does not match "
                "stored record."
            )

        return AuthorizationCode(
            code=raw_code,
            scopes=list(
                self.scopes
            ),
            expires_at=self.expires_at,
            client_id=self.client_id,
            code_challenge=(
                self.code_challenge
            ),
            redirect_uri=(
                self.redirect_uri
            ), # type: ignore
            redirect_uri_provided_explicitly=(
                self.redirect_uri_provided_explicitly
            ),
            resource=self.resource,
            subject=self.subject,
        )


# ============================================================
# Stored access token
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class StoredAccessToken:
    """
    Storage representation of an OAuth access token.

    The raw bearer token is not stored in this record.
    """

    token_hash: str

    client_id: str

    scopes: tuple[str, ...]

    expires_at: int | None

    resource: str | None

    subject: str | None

    claims: dict[str, Any] | None

    @classmethod
    def from_sdk(
        cls,
        token: AccessToken,
    ) -> StoredAccessToken:

        claims = (
            dict(token.claims)
            if token.claims is not None
            else None
        )

        return cls(
            token_hash=hash_secret(
                token.token
            ),
            client_id=token.client_id,
            scopes=tuple(
                token.scopes
            ),
            expires_at=token.expires_at,
            resource=token.resource,
            subject=token.subject,
            claims=claims,
        )

    def matches(
        self,
        raw_token: str,
    ) -> bool:

        return (
            hash_secret(raw_token)
            ==
            self.token_hash
        )

    def expired(
        self,
        *,
        now: int | float | None = None,
    ) -> bool:

        return is_expired(
            self.expires_at,
            now=now,
        )

    def to_sdk(
        self,
        raw_token: str,
    ) -> AccessToken:
        """
        Reconstruct an SDK AccessToken after successful
        bearer-token lookup.
        """

        if not self.matches(raw_token):
            raise ValueError(
                "Access token does not match "
                "stored record."
            )

        claims = (
            dict(self.claims)
            if self.claims is not None
            else None
        )

        return AccessToken(
            token=raw_token,
            client_id=self.client_id,
            scopes=list(
                self.scopes
            ),
            expires_at=self.expires_at,
            resource=self.resource,
            subject=self.subject,
            claims=claims,
        )


# ============================================================
# Refresh token status
# ============================================================


RefreshTokenStatus = Literal[
    "active",
    "rotated",
]


# ============================================================
# SDK-facing refresh token
# ============================================================


class LocalRefreshToken(
    RefreshToken
):
    """
    Refresh token used by LocalOAuthProvider.

    MCP SDK's RefreshToken contains the OAuth-facing
    fields only.

    These additional fields carry our internal security
    state required for:

        - resource binding
        - refresh-token family tracking
        - generation tracking
        - rotation / replay detection

    Raw refresh-token values exist only temporarily in
    this object. Persistent storage stores only SHA-256
    digests.
    """

    # A refresh token is always bound to exactly one MCP
    # resource in this authorization server.
    resource: str

    # Identifies the complete rotation chain:
    #
    # RT-0 -> RT-1 -> RT-2 -> ...
    family_id: str

    # Initial token is generation 0.
    generation: int

    # Unix timestamp at which this generation was issued.
    issued_at: int

    # "rotated" tokens must still be reconstructable so
    # exchange_refresh_token() can detect replay and revoke
    # the entire family.
    status: RefreshTokenStatus = "active"


# ============================================================
# Stored refresh-token family
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class StoredRefreshTokenFamily:
    """
    Persistent refresh-token family.

    Family-level properties are intentionally stored only
    once rather than copied into every token generation.

    The family owns:

        client identity
        resource binding
        resource-owner subject
        absolute expiration
        family revocation

    A family is revoked as one unit when refresh-token
    replay is detected.
    """

    family_id: str

    client_id: str

    resource: str

    subject: str | None

    created_at: int

    expires_at: int

    revoked_at: int | None = None

    revoke_reason: str | None = None

    def __post_init__(
        self,
    ) -> None:

        if not isinstance(
            self.family_id,
            str,
        ) or not self.family_id:
            raise ValueError(
                "family_id cannot be empty."
            )

        if not isinstance(
            self.client_id,
            str,
        ) or not self.client_id:
            raise ValueError(
                "client_id cannot be empty."
            )

        if not isinstance(
            self.resource,
            str,
        ) or not self.resource:
            raise ValueError(
                "resource cannot be empty."
            )

        if self.created_at < 0:
            raise ValueError(
                "created_at cannot be negative."
            )

        if (
            self.expires_at
            <=
            self.created_at
        ):
            raise ValueError(
                "Refresh-token family expiration "
                "must be later than creation time."
            )

        if (
            self.revoked_at is None
            and
            self.revoke_reason is not None
        ):
            raise ValueError(
                "revoke_reason requires revoked_at."
            )

        if (
            self.revoked_at is not None
            and
            self.revoke_reason is None
        ):
            raise ValueError(
                "revoked_at requires revoke_reason."
            )

        if (
            self.revoked_at is not None
            and
            self.revoked_at
            <
            self.created_at
        ):
            raise ValueError(
                "revoked_at cannot be earlier "
                "than created_at."
            )

        if (
            self.revoke_reason is not None
            and
            not self.revoke_reason.strip()
        ):
            raise ValueError(
                "revoke_reason cannot be empty."
            )

    def expired(
        self,
        *,
        now: int | float | None = None,
    ) -> bool:

        return is_expired(
            self.expires_at,
            now=now,
        )

    def revoked(
        self,
    ) -> bool:

        return (
            self.revoked_at
            is not None
        )

    def active(
        self,
        *,
        now: int | float | None = None,
    ) -> bool:

        return (
            not self.revoked()
            and
            not self.expired(
                now=now
            )
        )


# ============================================================
# Stored refresh token
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class StoredRefreshToken:
    """
    Persistent representation of one refresh-token
    generation.

    The raw refresh token is never persisted.

    Only its SHA-256 digest is stored.

    Family-level properties such as client_id, resource,
    subject, expiration and revocation are intentionally
    not duplicated here.
    """

    token_hash: str

    family_id: str

    generation: int

    scopes: tuple[str, ...]

    issued_at: int

    status: RefreshTokenStatus = "active"

    consumed_at: int | None = None

    replaced_by_hash: str | None = None

    def __post_init__(
        self,
    ) -> None:

        if not isinstance(
            self.token_hash,
            str,
        ) or len(
            self.token_hash
        ) != 64:
            raise ValueError(
                "token_hash must be a SHA-256 "
                "hex digest."
            )

        try:

            int(
                self.token_hash,
                16,
            )

        except ValueError as exc:

            raise ValueError(
                "token_hash must be a SHA-256 "
                "hex digest."
            ) from exc

        if not isinstance(
            self.family_id,
            str,
        ) or not self.family_id:
            raise ValueError(
                "family_id cannot be empty."
            )

        if self.generation < 0:
            raise ValueError(
                "generation cannot be negative."
            )

        if self.issued_at < 0:
            raise ValueError(
                "issued_at cannot be negative."
            )

        if not self.scopes:
            raise ValueError(
                "Refresh token must contain "
                "at least one scope."
            )

        if any(
            (
                not isinstance(
                    scope,
                    str,
                )
                or
                not scope.strip()
            )
            for scope in self.scopes
        ):
            raise ValueError(
                "Refresh-token scopes must "
                "be non-empty strings."
            )

        if (
            len(
                set(
                    self.scopes
                )
            )
            !=
            len(
                self.scopes
            )
        ):
            raise ValueError(
                "Refresh-token scopes "
                "cannot contain duplicates."
            )

        if self.status == "active":

            if (
                self.consumed_at
                is not None
            ):
                raise ValueError(
                    "Active refresh token "
                    "cannot have consumed_at."
                )

            if (
                self.replaced_by_hash
                is not None
            ):
                raise ValueError(
                    "Active refresh token "
                    "cannot have replaced_by_hash."
                )

        elif self.status == "rotated":

            if (
                self.consumed_at
                is None
            ):
                raise ValueError(
                    "Rotated refresh token "
                    "requires consumed_at."
                )

            if (
                self.replaced_by_hash
                is None
            ):
                raise ValueError(
                    "Rotated refresh token "
                    "requires replaced_by_hash."
                )

            if (
                self.consumed_at
                <
                self.issued_at
            ):
                raise ValueError(
                    "consumed_at cannot be "
                    "earlier than issued_at."
                )

            if (
                len(
                    self.replaced_by_hash
                )
                != 64
            ):
                raise ValueError(
                    "replaced_by_hash must be "
                    "a SHA-256 hex digest."
                )

            try:

                int(
                    self.replaced_by_hash,
                    16,
                )

            except ValueError as exc:

                raise ValueError(
                    "replaced_by_hash must be "
                    "a SHA-256 hex digest."
                ) from exc

            if (
                self.replaced_by_hash
                ==
                self.token_hash
            ):
                raise ValueError(
                    "A refresh token cannot "
                    "replace itself."
                )

        else:
            # Runtime protection even if type checking
            # is bypassed.
            raise ValueError(
                "Invalid refresh-token status."
            )

    @classmethod
    def from_sdk(
        cls,
        token: LocalRefreshToken,
    ) -> StoredRefreshToken:
        """
        Create a new persistent ACTIVE token record.

        Rotated state is produced only by the registry's
        atomic rotation transaction, never by issuing a
        fresh SDK token.
        """

        if (
            token.status
            !=
            "active"
        ):
            raise ValueError(
                "Only active refresh tokens "
                "can be stored as newly issued tokens."
            )

        return cls(
            token_hash=hash_secret(
                token.token
            ),
            family_id=(
                token.family_id
            ),
            generation=(
                token.generation
            ),
            scopes=tuple(
                token.scopes
            ),
            issued_at=(
                token.issued_at
            ),
            status="active",
        )

    def matches(
        self,
        raw_token: str,
    ) -> bool:

        return (
            hash_secret(
                raw_token
            )
            ==
            self.token_hash
        )

    def active(
        self,
    ) -> bool:

        return (
            self.status
            ==
            "active"
        )

    def rotated(
        self,
    ) -> bool:

        return (
            self.status
            ==
            "rotated"
        )

    def to_sdk(
        self,
        raw_token: str,
        *,
        family: StoredRefreshTokenFamily,
    ) -> LocalRefreshToken:
        """
        Reconstruct LocalRefreshToken after successful
        digest lookup.

        A rotated token is deliberately reconstructable.
        The Provider needs to receive it so reuse can be
        recognized as replay and the family can be revoked.
        """

        if not self.matches(
            raw_token
        ):
            raise ValueError(
                "Refresh token does not match "
                "stored record."
            )

        if (
            family.family_id
            !=
            self.family_id
        ):
            raise ValueError(
                "Refresh-token family does not "
                "match stored token."
            )

        if (
            self.issued_at
            >=
            family.expires_at
        ):
            raise ValueError(
                "Refresh token was issued after "
                "its family expiration."
            )

        return LocalRefreshToken(
            token=raw_token,
            client_id=(
                family.client_id
            ),
            scopes=list(
                self.scopes
            ),
            expires_at=(
                family.expires_at
            ),
            subject=(
                family.subject
            ),
            resource=(
                family.resource
            ),
            family_id=(
                family.family_id
            ),
            generation=(
                self.generation
            ),
            issued_at=(
                self.issued_at
            ),
            status=(
                self.status
            ),
        )

# ============================================================
# Refresh-token rotation result
# ============================================================


RefreshTokenRotationOutcome = Literal[
    "rotated",
    "replay_detected",
]


@dataclass(
    frozen=True,
    slots=True,
)
class RefreshTokenRotationResult:
    """
    Result of one atomic refresh-token rotation attempt.

    A successful rotation has the form:

        RT-N (rotated)
            ->
        RT-N+1 (active)

    A replay result has the form:

        previously rotated RT-N reused
            ->
        entire token family revoked

    The previous token represents its persisted state AFTER
    the rotation transaction has completed. Therefore it is
    always expected to have status="rotated".

    issued is present only for a successful rotation.

    No new token is issued when replay is detected.
    """

    family: StoredRefreshTokenFamily

    previous: StoredRefreshToken

    issued: StoredRefreshToken | None

    outcome: RefreshTokenRotationOutcome

    def __post_init__(
        self,
    ) -> None:

        # ----------------------------------------------------
        # Family consistency
        # ----------------------------------------------------

        if (
            self.previous.family_id
            !=
            self.family.family_id
        ):
            raise ValueError(
                "Previous refresh token does not "
                "belong to the result family."
            )

        # The token that was submitted for exchange must
        # have become / already been rotated by the time a
        # rotation result is produced.
        if not self.previous.rotated():
            raise ValueError(
                "Previous refresh token must be "
                "rotated in a rotation result."
            )

        # ----------------------------------------------------
        # Successful rotation
        # ----------------------------------------------------

        if self.outcome == "rotated":

            if self.issued is None:
                raise ValueError(
                    "Successful refresh-token rotation "
                    "requires an issued token."
                )

            if (
                self.family.revoked()
            ):
                raise ValueError(
                    "Successful refresh-token rotation "
                    "cannot return a revoked family."
                )

            if (
                self.issued.family_id
                !=
                self.family.family_id
            ):
                raise ValueError(
                    "Issued refresh token does not "
                    "belong to the result family."
                )

            if not self.issued.active():
                raise ValueError(
                    "Newly issued refresh token must "
                    "be active."
                )

            if (
                self.issued.generation
                !=
                self.previous.generation
                + 1
            ):
                raise ValueError(
                    "Issued refresh token generation "
                    "must immediately follow the "
                    "previous generation."
                )

            if (
                self.previous.replaced_by_hash
                !=
                self.issued.token_hash
            ):
                raise ValueError(
                    "Previous refresh token replacement "
                    "does not match the issued token."
                )

        # ----------------------------------------------------
        # Replay detection
        # ----------------------------------------------------

        elif (
            self.outcome
            ==
            "replay_detected"
        ):

            if self.issued is not None:
                raise ValueError(
                    "Refresh-token replay must not "
                    "issue a new token."
                )

            if not self.family.revoked():
                raise ValueError(
                    "Refresh-token replay requires "
                    "the token family to be revoked."
                )

        else:
            # Runtime protection if static type checking
            # is bypassed.
            raise ValueError(
                "Invalid refresh-token rotation outcome."
            )

    @property
    def replay_detected(
        self,
    ) -> bool:
        """
        Convenience predicate for Provider logic.
        """

        return (
            self.outcome
            ==
            "replay_detected"
        )

    @property
    def rotated(
        self,
    ) -> bool:
        """
        Return whether a new refresh-token generation was
        successfully issued.
        """

        return (
            self.outcome
            ==
            "rotated"
        )
