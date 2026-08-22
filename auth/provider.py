from __future__ import annotations

import secrets
from urllib.parse import urlencode, urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    IdentityAssertionParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
)
from mcp.shared.auth import (
    OAuthClientInformationFull,
    OAuthToken,
)

from core.oauth_config import (
    OFFLINE_ACCESS_SCOPE,
    OAuthSettings,
)

from .models import (
    OWNER_SUBJECT,
    REFRESH_TOKEN_FAMILY_CLAIM,
    LocalRefreshToken,
    PendingAuthorization,
    hash_secret,
    unix_time,
)

from .refresh_token_registry import (
    REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON,
    SQLiteOAuthRefreshTokenRegistry,
)

from .storage import MemoryOAuthStorage


class LocalOAuthProvider(
    OAuthAuthorizationServerProvider[
        AuthorizationCode,
        RefreshToken,
        AccessToken,
    ]
):
    """
    Embedded OAuth authorization server for Local File MCP.

    Security model:

    - Authorization Code flow
    - PKCE S256
    - opaque access tokens
    - persistent rotating refresh-token families
    - offline_access-gated initial refresh-token issuance
    - refresh-token replay detection
    - family-level refresh-token revocation
    - exact redirect URI validation
    - exact resource binding
    - OAuth scope allowlist
    - ephemeral access tokens
    - persistent registered clients and refresh tokens
    """

    def __init__(
        self,
        *,
        settings: OAuthSettings,
        storage: MemoryOAuthStorage,
    ) -> None:

        self.settings = settings
        self.storage = storage

        # Scopes required by the MCP resource server.
        #
        # offline_access must never become a required
        # resource permission.
        self._resource_scopes = frozenset(
            settings.scopes
        )

        # Scopes the OAuth authorization server accepts.
        self._allowed_scopes = frozenset(
            settings.authorization_scopes
        )

        self._resource_url = (
            settings.resource_url
        )

        self._issuer_url = (
            settings.issuer_url
        )

        self._public_base_url = (
            settings.public_base_url
            .rstrip("/")
        )

    # ========================================================
    # Client registration
    # ========================================================

    async def get_client(
        self,
        client_id: str,
    ) -> OAuthClientInformationFull | None:
        """
        Load a dynamically registered OAuth client.
        """

        stored = await self.storage.get_client(
            client_id
        )

        if stored is None:
            return None

        return stored.client_info

    async def register_client(
        self,
        client_info: OAuthClientInformationFull,
    ) -> None:
        """
        Store a dynamically registered client.

        The SDK registration handler constructs the
        OAuthClientInformationFull object. We still enforce
        our own policy before accepting it.
        """

        if (
            not self.settings
            .allow_dynamic_client_registration
        ):
            raise NotImplementedError(
                "Dynamic client registration "
                "is disabled."
            )

        self._validate_client_registration(
            client_info
        )

        await self.storage.save_client(
            client_info
        )

    # ========================================================
    # Authorization endpoint
    # ========================================================

    async def authorize(
        self,
        client: OAuthClientInformationFull,
        params: AuthorizationParams,
    ) -> str:
        """
        Validate an authorization request and redirect
        the browser to our local owner-consent page.

        No authorization code is issued here.

        The consent route implemented later will:
            1. verify Owner Password
            2. consume PendingAuthorization
            3. call approve_authorization()
        """

        self._validate_client_identity(
            client
        )

        self._validate_redirect_uri(
            client,
            str(params.redirect_uri),
        )

        scopes = self._resolve_scopes(
            params.scopes
        )

        self._validate_resource(
            params.resource
        )

        if not params.code_challenge:
            raise AuthorizeError(
                error="invalid_request",
                error_description=(
                    "PKCE code_challenge "
                    "is required."
                ),
            )

        # 256 bits of randomness.
        raw_request_id = (
            secrets.token_urlsafe(32)
        )

        now = unix_time()

        pending = PendingAuthorization(
            request_id_hash=hash_secret(
                raw_request_id
            ),
            client_id=client.client_id,
            redirect_uri=str(
                params.redirect_uri
            ),
            redirect_uri_provided_explicitly=(
                params
                .redirect_uri_provided_explicitly
            ),
            state=params.state,
            scopes=tuple(scopes),
            code_challenge=(
                params.code_challenge
            ),
            resource=params.resource,
            created_at=now,
            expires_at=(
                now
                + self.settings
                .authorization_code_ttl_seconds
            ),
        )

        await (
            self.storage
            .save_pending_authorization(
                raw_request_id,
                pending,
            )
        )

        query = urlencode(
            {
                "request_id":
                    raw_request_id,
            }
        )

        return (
            f"{self._public_base_url}"
            f"/oauth/consent?{query}"
        )

    # ========================================================
    # Owner consent completion
    # ========================================================

    async def approve_authorization(
        self,
        raw_request_id: str,
    ) -> str:
        """
        Complete an already authenticated owner-consent
        request.

        IMPORTANT:
        This method does NOT verify Owner Password itself.

        It must only be called by the internal consent route
        after successful owner authentication.

        Returns the client's registered redirect URI with
        code + state.
        """

        pending = await (
            self.storage
            .get_pending_authorization(
                raw_request_id
            )
        )

        if pending is None:
            raise AuthorizeError(
                error="invalid_request",
                error_description=(
                    "Authorization request is "
                    "invalid or expired."
                ),
            )

        client = await self.get_client(
            pending.client_id
        )

        if client is None:
            raise AuthorizeError(
                error="unauthorized_client",
                error_description=(
                    "OAuth client no longer exists."
                ),
            )

        self._validate_redirect_uri( # type: ignore
        client,
        pending.redirect_uri,
        )

        self._validate_resource( # type: ignore
            pending.resource
        )

        self._validate_scopes( # type: ignore
            list(pending.scopes)
        )

        raw_code = secrets.token_urlsafe(
            32
        )

        code = AuthorizationCode(
            code=raw_code,
            scopes=list(
                pending.scopes
            ),
            expires_at=(
                unix_time()
                + self.settings
                .authorization_code_ttl_seconds
            ),
            client_id=pending.client_id,
            code_challenge=(
                pending.code_challenge
            ),
            redirect_uri=(
                pending.redirect_uri
            ), # type: ignore
            redirect_uri_provided_explicitly=(
                pending
                .redirect_uri_provided_explicitly
            ),
            resource=pending.resource,
            subject=OWNER_SUBJECT,
        )

        consumed = await (
            self.storage
            .consume_pending_authorization(
                raw_request_id
            )
        )

        if consumed is None:
            raise AuthorizeError(
                error="invalid_request",
                error_description=(
                    "Authorization request was "
                    "already used or expired."
                ),
            )

        await (
            self.storage
            .save_authorization_code(
                code
            )
        )

        return self._build_redirect(
            pending.redirect_uri,
            code=raw_code,
            state=pending.state,
        )

    async def deny_authorization(
        self,
        raw_request_id: str,
    ) -> str:
        """
        Reject an owner-consent request.

        Pending state is consumed so the request cannot
        later be approved.
        """

        pending = await (
            self.storage
            .consume_pending_authorization(
                raw_request_id
            )
        )

        if pending is None:
            raise AuthorizeError(
                error="invalid_request",
                error_description=(
                    "Authorization request is "
                    "invalid or expired."
                ),
            )

        return self._build_redirect(
            pending.redirect_uri,
            error="access_denied",
            state=pending.state,
        )

    # ========================================================
    # Authorization code loading
    # ========================================================

    async def load_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: str,
    ) -> AuthorizationCode | None:
        """
        Load an authorization code for PKCE validation.

        Loading does NOT consume the code.
        """

        if not client.client_id:
            return None

        return await (
            self.storage
            .get_authorization_code(
                authorization_code,
                client_id=client.client_id,
            )
        )

    # ========================================================
    # Authorization code exchange
    # ========================================================

    async def exchange_authorization_code(
        self,
        client: OAuthClientInformationFull,
        authorization_code: AuthorizationCode,
    ) -> OAuthToken:
        """
        Atomically consume an authorization code and issue
        an opaque bearer access token.

        PKCE verification is performed by the SDK's token
        endpoint before this method is reached.
        """

        if (
            authorization_code.client_id
            != client.client_id
        ):
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Authorization code does not "
                    "belong to this client."
                ),
            )

        self._validate_resource_for_token(
            authorization_code.resource
        )

        self._validate_token_scopes(
            authorization_code.scopes
        )

        consumed = await (
            self.storage
            .consume_authorization_code(
                authorization_code.code,
                client_id=client.client_id,
            )
        )

        if consumed is None:
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Authorization code is invalid, "
                    "expired, or already used."
                ),
            )

        # Important:
        # use the consumed record as the authoritative
        # source, not the argument object.
        self._validate_resource_for_token(
            consumed.resource
        )

        self._validate_token_scopes(
            consumed.scopes
        )

        now = unix_time()

        # ----------------------------------------------------
        # Optional refresh-token family
        # ----------------------------------------------------

        refresh_token: LocalRefreshToken | None = None

        refresh_registry = (
            self._get_refresh_token_registry()
        )

        if (
            self._should_issue_refresh_token(
                client,
                consumed.scopes,
            )
        ):

            if refresh_registry is None:
                raise RuntimeError(
                    "Refresh-token grant is enabled "
                    "for the client but persistent "
                    "refresh-token storage is not "
                    "configured."
                )

            raw_refresh_token = (
                secrets.token_urlsafe(
                    48
                )
            )

            family_id = (
                secrets.token_urlsafe(
                    32
                )
            )

            refresh_token = (
                LocalRefreshToken(
                    token=(
                        raw_refresh_token
                    ),
                    client_id=(
                        client.client_id
                    ),
                    scopes=list(
                        consumed.scopes
                    ),
                    expires_at=(
                        now
                        +
                        self.settings
                        .refresh_token_ttl_seconds # type: ignore
                    ),
                    subject=(
                        consumed.subject
                        or OWNER_SUBJECT
                    ),
                    resource=(
                        consumed.resource
                    ), # type: ignore
                    family_id=(
                        family_id
                    ),
                    generation=0,
                    issued_at=now,
                    status="active",
                )
            )

            await (
                refresh_registry
                .create_family(
                    refresh_token
                )
            )

        # ----------------------------------------------------
        # Access token
        # ----------------------------------------------------

        raw_access_token = (
            secrets.token_urlsafe(
                32
            )
        )

        claims: dict[str, str] = {
            "iss": self._issuer_url,
        }

        if refresh_token is not None:

            claims[
                REFRESH_TOKEN_FAMILY_CLAIM
            ] = (
                refresh_token.family_id
            )

        access_token = AccessToken(
            token=raw_access_token,
            client_id=client.client_id,
            scopes=list(
                consumed.scopes
            ),
            expires_at=(
                now
                +
                self.settings
                .access_token_ttl_seconds
            ),
            resource=(
                consumed.resource
            ),
            subject=(
                consumed.subject
                or OWNER_SUBJECT
            ),
            claims=claims,
        )

        try:

            await (
                self.storage
                .save_access_token(
                    access_token
                )
            )

        except BaseException:

            # Refresh family was already persisted.
            #
            # If access-token issuance cannot complete,
            # invalidate the unreachable refresh secret.
            if (
                refresh_token is not None
                and
                refresh_registry is not None
            ):

                await (
                    refresh_registry
                    .revoke_family(
                        refresh_token.family_id,
                        reason=(
                            REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON
                        ),
                    )
                )

            raise



        return OAuthToken(
            access_token=(
                raw_access_token
            ),
            token_type="Bearer",
            expires_in=(
                self.settings
                .access_token_ttl_seconds
            ),
            scope=" ".join(
                consumed.scopes
            ),
            refresh_token=(
                refresh_token.token
                if refresh_token
                is not None
                else None
            ),
        )

    # ========================================================
    # Refresh tokens
    # ========================================================

    async def load_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: str,
    ) -> RefreshToken | None:

        if not client.client_id:
            return None

        if not (
            self._client_supports_refresh_tokens(
                client
            )
        ):
            return None

        registry = (
            self._get_refresh_token_registry()
        )

        if registry is None:
            return None

        token = await (
            registry.load_refresh_token(
                refresh_token,
                client_id=(
                    client.client_id
                ),
            )
        )

        if token is None:
            return None

        # Defense in depth.
        if (
            token.resource
            !=
            self._resource_url
        ):
            return None

        scopes = set(
            token.scopes
        )

        if (
            not scopes
            or
            not scopes.issubset(
                self._allowed_scopes
            )
        ):
            return None

        return token

    # ========================================================
    # Access token verification
    # ========================================================

    async def load_access_token(
        self,
        token: str,
    ) -> AccessToken | None:
        """
        Called for Bearer token validation.
        """

        access_token = (
            await self.storage
            .get_access_token(token)
        )

        if access_token is None:
            return None

        # Defense in depth:
        # a token in storage must still be bound to the
        # configured MCP resource.
        if (
            access_token.resource
            != self._resource_url
        ):
            return None

        if not self._required_scope_set(
            access_token.scopes
        ):
            return None

        return access_token

    # ========================================================
    # Revocation
    # ========================================================

    async def revoke_token(
        self,
        token: AccessToken | RefreshToken,
    ) -> None:
        """
        Revoke an OAuth token.

        Refresh-token revocation operates at family level.
        Access tokens linked to the same refresh family are
        also revoked.
        """

        registry = (
            self._get_refresh_token_registry()
        )

        # ----------------------------------------------------
        # Access token
        # ----------------------------------------------------

        if isinstance(
            token,
            AccessToken,
        ):

            await (
                self.storage
                .revoke_access_token(
                    token.token
                )
            )

            claims = (
                token.claims
                or {}
            )

            family_id = claims.get(
                REFRESH_TOKEN_FAMILY_CLAIM
            )

            if (
                isinstance(
                    family_id,
                    str,
                )
                and family_id
                and registry
                is not None
            ):

                await registry.revoke_family(
                    family_id
                )

                await (
                    self.storage
                    .revoke_access_tokens_for_refresh_family( # type: ignore
                        family_id
                    )
                )

            return

        # ----------------------------------------------------
        # Refresh token
        # ----------------------------------------------------

        if isinstance(
            token,
            LocalRefreshToken,
        ):

            if registry is None:
                return

            await registry.revoke_family(
                token.family_id
            )

            await (
                self.storage
                .revoke_access_tokens_for_refresh_family( # type: ignore
                    token.family_id
                )
            )

    # ========================================================
    # Refresh-token exchange
    # ========================================================

    async def exchange_refresh_token(
        self,
        client: OAuthClientInformationFull,
        refresh_token: RefreshToken,
        scopes: list[str],
    ) -> OAuthToken:

        if not isinstance(
            refresh_token,
            LocalRefreshToken,
        ):
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Invalid refresh token."
                ),
            )

        if (
            refresh_token.client_id
            !=
            client.client_id
        ):
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh token does not "
                    "belong to this client."
                ),
            )

        self._validate_resource_for_token(
            refresh_token.resource
        )

        self._validate_token_scopes(
            scopes
        )

        requested_scopes = set(
            scopes
        )

        original_scopes = set(
            refresh_token.scopes
        )

        if not (
            requested_scopes
            <=
            original_scopes
        ):
            raise TokenError(
                error="invalid_scope",
                error_description=(
                    "Refresh request cannot "
                    "increase granted scopes."
                ),
            )

        registry = (
            self._get_refresh_token_registry()
        )

        if registry is None:
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh-token storage "
                    "is unavailable."
                ),
            )

        if (
            refresh_token.expires_at
            is None
        ):
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh-token family has "
                    "no expiration."
                ),
            )

        now = unix_time()

        # ----------------------------------------------------
        # Candidate RT-N+1
        # ----------------------------------------------------

        raw_replacement = (
            secrets.token_urlsafe(
                48
            )
        )

        replacement = LocalRefreshToken(
            token=raw_replacement,
            client_id=(
                refresh_token.client_id
            ),
            scopes=list(
                scopes
            ),
            expires_at=(
                refresh_token.expires_at
            ),
            subject=(
                refresh_token.subject
            ),
            resource=(
                refresh_token.resource
            ),
            family_id=(
                refresh_token.family_id
            ),
            generation=(
                refresh_token.generation
                + 1
            ),
            issued_at=now,
            status="active",
        )

        # ----------------------------------------------------
        # Atomic persistent rotation
        # ----------------------------------------------------

        result = await (
            registry.rotate_refresh_token(
                refresh_token.token,
                replacement,
                client_id=(
                    client.client_id
                ),
            )
        )

        if result is None:
            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh token is invalid, "
                    "expired, or revoked."
                ),
            )

        # ----------------------------------------------------
        # Replay
        # ----------------------------------------------------

        if result.replay_detected:

            # Registry already revoked the persistent family.
            #
            # Remove any access tokens that were previously
            # issued from that family.
            await (
                self.storage
                .revoke_access_tokens_for_refresh_family( # type: ignore
                    refresh_token.family_id
                )
            )

            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh-token reuse detected; "
                    "the token family was revoked."
                ),
            )

        if result.issued is None:
            raise RuntimeError(
                "Successful refresh-token rotation "
                "did not produce a new token."
            )

        # ----------------------------------------------------
        # New access token
        # ----------------------------------------------------

        raw_access_token = (
            secrets.token_urlsafe(
                32
            )
        )

        access_token = AccessToken(
            token=raw_access_token,
            client_id=(
                client.client_id
            ),
            scopes=list(
                result.issued.scopes
            ),
            expires_at=(
                now
                +
                self.settings
                .access_token_ttl_seconds
            ),
            resource=(
                result.family.resource
            ),
            subject=(
                result.family.subject
            ),
            claims={
                "iss": self._issuer_url,

                REFRESH_TOKEN_FAMILY_CLAIM:
                    result.family.family_id,
            },
        )

        try:

            await (
                self.storage
                .save_access_token(
                    access_token
                )
            )

        except BaseException:

            # RT-N has already been rotated.
            #
            # Without a corresponding access-token response,
            # fail closed and kill the entire family rather
            # than leave RT-N+1 unreachable but active.
            await registry.revoke_family(
                result.family.family_id,
                reason=(
                    REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON
                ),
            )

            await (
                self.storage
                .revoke_access_tokens_for_refresh_family( # type: ignore
                    result.family.family_id
                )
            )

            raise

        # ----------------------------------------------------
        # Post-save family revalidation
        # ----------------------------------------------------
        #
        # Refresh-token state lives in SQLite while access
        # tokens live in memory. Another concurrent request
        # may detect replay and revoke the family between
        # rotation commit and access-token persistence.
        #
        # Re-check after saving the access token so either
        # interleaving fails closed.

        try:

            confirmed = await (
                registry.load_refresh_token(
                    replacement.token,
                    client_id=(
                        client.client_id
                    ),
                )
            )

        except BaseException:

            await (
                self.storage
                .revoke_access_tokens_for_refresh_family(
                    result.family.family_id
                )
            )

            raise

        if (
            confirmed is None
            or
            confirmed.status
            !=
            "active"
            or
            confirmed.family_id
            !=
            result.family.family_id
            or
            confirmed.generation
            !=
            replacement.generation
        ):

            await (
                self.storage
                .revoke_access_tokens_for_refresh_family(
                    result.family.family_id
                )
            )

            raise TokenError(
                error="invalid_grant",
                error_description=(
                    "Refresh-token family was "
                    "revoked during exchange."
                ),
            )

        return OAuthToken(
            access_token=(
                raw_access_token
            ),
            token_type="Bearer",
            expires_in=(
                self.settings
                .access_token_ttl_seconds
            ),
            scope=" ".join(
                result.issued.scopes
            ),
            refresh_token=(
                replacement.token
            ),
        )

    # ========================================================
    # Refresh-token helpers
    # ========================================================

    def _get_refresh_token_registry(
        self,
    ) -> SQLiteOAuthRefreshTokenRegistry | None:
        """
        MemoryOAuthStorage is still supported by isolated
        unit tests.

        Production PersistentClientOAuthStorage exposes the
        refresh-token registry.
        """

        registry = getattr(
            self.storage,
            "refresh_token_registry",
            None,
        )

        if isinstance(
            registry,
            SQLiteOAuthRefreshTokenRegistry,
        ):
            return registry

        return None

    @staticmethod
    def _client_supports_refresh_tokens(
        client: OAuthClientInformationFull,
    ) -> bool:

        return (
            "refresh_token"
            in
            (
                client.grant_types
                or []
            )
        )

    def _should_issue_refresh_token(
        self,
        client: OAuthClientInformationFull,
        scopes: list[str],
    ) -> bool:
        """
        Initial refresh-token issuance requires both:

            1. refresh_token grant capability
            2. offline_access in this authorization grant

        Merely registering refresh_token support must not
        silently create a persistent refresh-token family.
        """

        return (
            self._client_supports_refresh_tokens(
                client
            )
            and
            OFFLINE_ACCESS_SCOPE
            in scopes
        )


    # ========================================================
    # Validation helpers
    # ========================================================

    def _validate_client_registration(
        self,
        client: OAuthClientInformationFull,
    ) -> None:

        if not client.client_id:
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description=(
                    "client_id cannot be empty."
                ),
            )

        if not client.redirect_uris:
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description=(
                    "At least one redirect URI "
                    "is required."
                ),
            )

        for uri in client.redirect_uris:

            self._validate_registered_redirect_uri(
                str(uri)
            )

        grant_types = set(
            client.grant_types
            or []
        )

        supported_grants = {
            "authorization_code",
            "refresh_token",
        }

        if (
            "authorization_code"
            not in grant_types
        ):
            raise RegistrationError(
                error=(
                    "invalid_client_metadata"
                ),
                error_description=(
                    "authorization_code grant "
                    "is required."
                ),
            )

        unsupported_grants = (
            grant_types
            -
            supported_grants
        )

        if unsupported_grants:

            raise RegistrationError(
                error=(
                    "invalid_client_metadata"
                ),
                error_description=(
                    "Supported grant types are "
                    "authorization_code and "
                    "refresh_token."
                ),
            )
        response_types = (
            client.response_types or []
        )

        if (
            response_types
            and "code"
            not in response_types
        ):
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description=(
                    "Only response_type=code "
                    "is supported."
                ),
            )

        method = (
            client.token_endpoint_auth_method
            or "none"
        )

        if method not in {
            "none",
            "client_secret_post",
            "client_secret_basic",
        }:
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description=(
                    "Unsupported token endpoint "
                    "authentication method."
                ),
            )

        if client.scope:

            scopes = (
                client.scope.split()
            )

            try:
                self._validate_scopes(
                    scopes
                )

            except AuthorizeError as exc:

                raise RegistrationError(
                    error=(
                        "invalid_client_metadata"
                    ),
                    error_description=(
                        exc.error_description
                    ),
                ) from exc

    def _validate_client_identity(
        self,
        client: OAuthClientInformationFull,
    ) -> None:

        if not client.client_id:
            raise AuthorizeError(
                error="unauthorized_client",
                error_description=(
                    "Invalid OAuth client."
                ),
            )

    def _validate_registered_redirect_uri(
        self,
        uri: str,
    ) -> None:
        """
        Allow:
            HTTPS redirects
            HTTP loopback redirects

        Reject arbitrary insecure HTTP origins.
        """

        parsed = urlparse(uri)

        if parsed.scheme == "https":
            return

        if (
            parsed.scheme == "http"
            and parsed.hostname
            in {
                "127.0.0.1",
                "localhost",
                "::1",
            }
        ):
            return

        raise RegistrationError(
            error="invalid_redirect_uri",
            error_description=(
                "Redirect URI must use HTTPS "
                "or an HTTP loopback address."
            ),
        )

    def _validate_redirect_uri(
        self,
        client: OAuthClientInformationFull,
        redirect_uri: str,
    ) -> None:
        """
        OAuth redirect URIs are exact-match only.
        """

        registered = {
            str(uri)
            for uri in client.redirect_uris # type: ignore
        }

        if redirect_uri not in registered:
            raise AuthorizeError(
                error="invalid_request",
                error_description=(
                    "redirect_uri does not match "
                    "the registered client."
                ),
            )

    def _resolve_scopes(
        self,
        scopes: list[str] | None,
    ) -> list[str]:

        if not scopes:
            resolved = list(
                self.settings.scopes
            )
        else:
            resolved = list(scopes)

        self._validate_scopes(
            resolved
        )

        return resolved

    def _validate_scopes(
        self,
        scopes: list[str],
    ) -> None:

        requested = set(scopes)

        if not requested:
            raise AuthorizeError(
                error="invalid_scope",
                error_description=(
                    "At least one scope is required."
                ),
            )

        if not requested.issubset(
            self._allowed_scopes
        ):
            raise AuthorizeError(
                error="invalid_scope",
                error_description=(
                    "Requested scope is not allowed."
                ),
            )

    def _validate_token_scopes(
        self,
        scopes: list[str],
    ) -> None:

        requested = set(scopes)

        if (
            not requested
            or not requested.issubset(
                self._allowed_scopes
            )
        ):
            raise TokenError(
                error="invalid_scope",
                error_description=(
                    "Authorization code contains "
                    "an invalid scope."
                ),
            )

    def _required_scope_set(
        self,
        scopes: list[str],
    ) -> bool:
        """
        Current PoC requires every configured scope.
        With only local_file.read this means the token
        must contain local_file.read.
        """

        return (
            self._resource_scopes
            .issubset(set(scopes))
        )

    def _validate_resource(
        self,
        resource: str | None,
    ) -> None:

        if resource != self._resource_url:
            raise AuthorizeError(
                error="invalid_target",
                error_description=(
                    "OAuth resource does not match "
                    "this MCP server."
                ),
            )

    def _validate_resource_for_token(
        self,
        resource: str | None,
    ) -> None:

        if resource != self._resource_url:
            raise TokenError(
                error="invalid_target",
                error_description=(
                    "OAuth resource does not match "
                    "this MCP server."
                ),
            )

    @staticmethod
    def _build_redirect(
        redirect_uri: str,
        *,
        code: str | None = None,
        error: str | None = None,
        state: str | None = None,
    ) -> str:

        parsed = urlparse(
            redirect_uri
        )

        query_items = []

        if parsed.query:

            from urllib.parse import (
                parse_qsl,
                urlunparse,
            )

            query_items.extend(
                parse_qsl(
                    parsed.query,
                    keep_blank_values=True,
                )
            )

        else:

            from urllib.parse import (
                urlunparse,
            )

        if code is not None:
            query_items.append(
                ("code", code)
            )

        if error is not None:
            query_items.append(
                ("error", error)
            )

        if state is not None:
            query_items.append(
                ("state", state)
            )

        return urlunparse(
            parsed._replace(
                query=urlencode(
                    query_items
                )
            )
        )
