from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from .database import (
    OAuthDatabaseError,
    SQLiteOAuthDatabase,
)

from .migrations import (
    OAuthMigrationError,
    migrate_database,
)

from .models import (
    LocalRefreshToken,
    RefreshTokenRotationResult,
    StoredRefreshToken,
    StoredRefreshTokenFamily,
    hash_secret,
    unix_time,
)


# ============================================================
# Registry errors
# ============================================================


class OAuthRefreshTokenRegistryError(
    RuntimeError
):
    """
    Raised when persistent refresh-token storage cannot
    safely complete an operation.

    Persistent-state corruption and SQLite infrastructure
    failures are treated as fatal storage errors rather
    than as ordinary "token not found" results.
    """

    pass

# ============================================================
# Refresh-token revocation reasons
# ============================================================


REFRESH_TOKEN_REPLAY_REVOKE_REASON = (
    "refresh_token_replay"
)

REFRESH_TOKEN_MANUAL_REVOKE_REASON = (
    "manual_revocation"
)

REFRESH_TOKEN_ISSUANCE_FAILURE_REVOKE_REASON = (
    "token_issuance_failed"
)

# ============================================================
# SQLite refresh-token registry
# ============================================================


class SQLiteOAuthRefreshTokenRegistry:
    """
    Persistent refresh-token registry.

    Responsibilities:

        - persist refresh-token families
        - persist refresh-token generations by SHA-256 digest
        - reconstruct LocalRefreshToken objects
        - enforce family/token storage consistency

    Raw refresh-token values are never persisted.

    Database infrastructure and schema management are
    delegated to:

        SQLiteOAuthDatabase
        migrate_database()

    Refresh-token rotation and replay detection are added
    separately on top of this storage foundation.
    """

    def __init__(
        self,
        database_path:
            str
            | Path
            | SQLiteOAuthDatabase,
    ) -> None:

        if isinstance(
            database_path,
            SQLiteOAuthDatabase,
        ):

            database = database_path

        else:

            database = SQLiteOAuthDatabase(
                database_path
            )

        self._database = database

        self.database_path = (
            database.database_path
        )

        try:

            migrate_database(
                database
            )

        except (
            OAuthDatabaseError,
            OAuthMigrationError,
        ) as exc:

            raise OAuthRefreshTokenRegistryError(
                "Failed to initialize OAuth "
                "refresh-token registry."
            ) from exc

    # ========================================================
    # Database access
    # ========================================================

    @property
    def database(
        self,
    ) -> SQLiteOAuthDatabase:

        return self._database

    # ========================================================
    # Public async API
    # ========================================================

    async def create_family(
        self,
        token: LocalRefreshToken,
    ) -> StoredRefreshTokenFamily:
        """
        Atomically create a new refresh-token family and its
        initial generation.

        token must represent:

            generation = 0
            status = active

        The supplied raw token is hashed before persistent
        storage and is never written to SQLite.
        """

        if not isinstance(
            token,
            LocalRefreshToken,
        ):
            raise TypeError(
                "token must be a LocalRefreshToken."
            )

        return await asyncio.to_thread(
            self._create_family_sync,
            token,
        )

    async def load_refresh_token(
        self,
        raw_token: str,
        *,
        client_id: str | None = None,
    ) -> LocalRefreshToken | None:
        """
        Load a refresh token by its raw secret value.

        Rotated tokens remain loadable while their family is
        active. This is required later for replay detection.

        Tokens belonging to expired or revoked families are
        treated as unusable and return None.

        client_id may be supplied as an additional binding
        check by LocalOAuthProvider.
        """

        if not isinstance(
            raw_token,
            str,
        ):
            raise TypeError(
                "raw_token must be a string."
            )

        if not raw_token:
            return None

        if (
            client_id is not None
            and
            not isinstance(
                client_id,
                str,
            )
        ):
            raise TypeError(
                "client_id must be a string."
            )

        if (
            client_id is not None
            and
            not client_id
        ):
            return None

        return await asyncio.to_thread(
            self._load_refresh_token_sync,
            raw_token,
            client_id,
        )

    async def rotate_refresh_token(
        self,
        raw_token: str,
        replacement: LocalRefreshToken,
        *,
        client_id: str,
    ) -> RefreshTokenRotationResult | None:

        if not isinstance(
            raw_token,
            str,
        ):
            raise TypeError(
                "raw_token must be a string."
            )

        if not raw_token:
            return None

        if not isinstance(
            replacement,
            LocalRefreshToken,
        ):
            raise TypeError(
                "replacement must be a "
                "LocalRefreshToken."
            )

        if not isinstance(
            client_id,
            str,
        ):
            raise TypeError(
                "client_id must be a string."
            )

        if not client_id:
            return None

        return await asyncio.to_thread(
            self._rotate_refresh_token_sync,
            raw_token,
            replacement,
            client_id,
        )

    async def revoke_family(
        self,
        family_id: str,
        *,
        reason: str = (
            REFRESH_TOKEN_MANUAL_REVOKE_REASON
        ),
    ) -> bool:
        """
        Revoke one complete refresh-token family.

        Revocation is idempotent.

        Returns True only when this call changed an active
        family into a revoked family.
        """

        if not isinstance(
            family_id,
            str,
        ):
            raise TypeError(
                "family_id must be a string."
            )

        if not family_id:
            return False

        if not isinstance(
            reason,
            str,
        ):
            raise TypeError(
                "reason must be a string."
            )

        if not reason.strip():
            raise ValueError(
                "reason cannot be empty."
            )

        return await asyncio.to_thread(
            self._revoke_family_sync, # type: ignore
            family_id,
            reason,
        )

    # ========================================================
    # Serialization
    # ========================================================

    @staticmethod
    def _serialize_scopes(
        scopes: tuple[str, ...],
    ) -> str:
        """
        Serialize already validated refresh-token scopes.

        Compact JSON is used because scopes are persistent
        structured data rather than a presentation string.
        """

        return json.dumps(
            list(
                scopes
            ),
            ensure_ascii=True,
            separators=(
                ",",
                ":",
            ),
        )

    @staticmethod
    def _deserialize_scopes(
        payload: str,
    ) -> tuple[str, ...]:
        """
        Strictly deserialize persisted scope data.

        Invalid persistent data is treated as corruption and
        must never silently become an empty/default scope set.
        """

        if not isinstance(
            payload,
            str,
        ):
            raise ValueError(
                "Stored refresh-token scopes "
                "must be JSON text."
            )

        try:

            value = json.loads(
                payload
            )

        except json.JSONDecodeError as exc:

            raise ValueError(
                "Stored refresh-token scopes "
                "contain invalid JSON."
            ) from exc

        if not isinstance(
            value,
            list,
        ):
            raise ValueError(
                "Stored refresh-token scopes "
                "must be a JSON array."
            )

        scopes = tuple(
            value
        )

        if not scopes:
            raise ValueError(
                "Stored refresh-token scopes "
                "cannot be empty."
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
            for scope in scopes
        ):
            raise ValueError(
                "Stored refresh-token scopes "
                "must contain non-empty strings."
            )

        if (
            len(
                set(
                    scopes
                )
            )
            !=
            len(
                scopes
            )
        ):
            raise ValueError(
                "Stored refresh-token scopes "
                "cannot contain duplicates."
            )

        return scopes


    # ========================================================
    # Rotation validation
    # ========================================================

    @staticmethod
    def _validate_replacement(
        *,
        family: StoredRefreshTokenFamily,
        previous: StoredRefreshToken,
        replacement: LocalRefreshToken,
    ) -> StoredRefreshToken:
        """
        Validate the candidate RT-N+1 before persistence.

        This method prevents a rotation operation from
        changing family-level security bindings or
        increasing granted scopes.
        """

        if (
            replacement.status
            !=
            "active"
        ):
            raise ValueError(
                "Replacement refresh token "
                "must be active."
            )

        if (
            replacement.family_id
            !=
            family.family_id
        ):
            raise ValueError(
                "Replacement refresh token "
                "must remain in the same family."
            )

        if (
            replacement.client_id
            !=
            family.client_id
        ):
            raise ValueError(
                "Replacement refresh token "
                "client_id does not match family."
            )

        if (
            replacement.resource
            !=
            family.resource
        ):
            raise ValueError(
                "Replacement refresh token "
                "resource does not match family."
            )

        if (
            replacement.subject
            !=
            family.subject
        ):
            raise ValueError(
                "Replacement refresh token "
                "subject does not match family."
            )

        if (
            replacement.expires_at
            !=
            family.expires_at
        ):
            raise ValueError(
                "Replacement refresh token "
                "must preserve family expiration."
            )

        if (
            replacement.generation
            !=
            previous.generation
            + 1
        ):
            raise ValueError(
                "Replacement refresh-token generation "
                "must immediately follow the "
                "previous generation."
            )

        if (
            replacement.issued_at
            <
            previous.issued_at
        ):
            raise ValueError(
                "Replacement refresh token cannot "
                "be issued before the previous token."
            )

        if (
            replacement.issued_at
            >=
            family.expires_at
        ):
            raise ValueError(
                "Replacement refresh token cannot "
                "be issued at or after family "
                "expiration."
            )

        stored = (
            StoredRefreshToken
            .from_sdk(
                replacement
            )
        )

        # ----------------------------------------------------
        # Prevent accidental token reuse
        # ----------------------------------------------------

        if (
            stored.token_hash
            ==
            previous.token_hash
        ):
            raise ValueError(
                "Replacement refresh token must "
                "use a new secret."
            )

        # ----------------------------------------------------
        # Scope escalation protection
        # ----------------------------------------------------
        #
        # OAuth refresh requests may keep or narrow scopes,
        # but must never use refresh-token rotation to gain
        # scopes that were not granted to the previous
        # generation.

        previous_scopes = set(
            previous.scopes
        )

        replacement_scopes = set(
            stored.scopes
        )

        if not (
            replacement_scopes
            <=
            previous_scopes
        ):
            raise ValueError(
                "Replacement refresh token "
                "cannot increase granted scopes."
            )

        return stored


    # ========================================================
    # Row reconstruction
    # ========================================================

    @classmethod
    def _family_from_row(
        cls,
        row: sqlite3.Row,
    ) -> StoredRefreshTokenFamily:

        return StoredRefreshTokenFamily(
            family_id=str(
                row["family_id"]
            ),
            client_id=str(
                row["client_id"]
            ),
            resource=str(
                row["resource"]
            ),
            subject=(
                str(
                    row["subject"]
                )
                if row["subject"]
                is not None
                else None
            ),
            created_at=int(
                row["created_at"]
            ),
            expires_at=int(
                row["expires_at"]
            ),
            revoked_at=(
                int(
                    row["revoked_at"]
                )
                if row["revoked_at"]
                is not None
                else None
            ),
            revoke_reason=(
                str(
                    row["revoke_reason"]
                )
                if row["revoke_reason"]
                is not None
                else None
            ),
        )

    @classmethod
    def _token_from_row(
        cls,
        row: sqlite3.Row,
    ) -> StoredRefreshToken:

        scopes = (
            cls._deserialize_scopes(
                row["scopes_json"]
            )
        )

        return StoredRefreshToken(
            token_hash=str(
                row["token_hash"]
            ),
            family_id=str(
                row["family_id"]
            ),
            generation=int(
                row["generation"]
            ),
            scopes=scopes,
            issued_at=int(
                row["issued_at"]
            ),
            status=str(
                row["status"]
            ),  # type: ignore
            consumed_at=(
                int(
                    row["consumed_at"]
                )
                if row["consumed_at"]
                is not None
                else None
            ),
            replaced_by_hash=(
                str(
                    row["replaced_by_hash"]
                )
                if row["replaced_by_hash"]
                is not None
                else None
            ),
        )

    # ========================================================
    # Initial family creation
    # ========================================================

    def _create_family_sync(
        self,
        token: LocalRefreshToken,
    ) -> StoredRefreshTokenFamily:

        if (
            token.generation
            !=
            0
        ):
            raise ValueError(
                "Initial refresh token must "
                "have generation 0."
            )

        if (
            token.status
            !=
            "active"
        ):
            raise ValueError(
                "Initial refresh token must "
                "be active."
            )

        expires_at = (
            token.expires_at
        )

        # Refresh-token families always have an absolute
        # expiration in this authorization server.
        if expires_at is None:
            raise ValueError(
                "Refresh-token family requires "
                "an expiration time."
            )

        if (
            isinstance(
                expires_at,
                bool,
            )
            or
            not isinstance(
                expires_at,
                int,
            )
        ):
            raise ValueError(
                "Refresh-token expiration time "
                "must be an integer Unix timestamp."
            )

        family = StoredRefreshTokenFamily(
            family_id=(
                token.family_id
            ),
            client_id=(
                token.client_id
            ),
            resource=(
                token.resource
            ),
            subject=(
                token.subject
            ),
            created_at=(
                token.issued_at
            ),
            expires_at=(
                expires_at
            ),
        )

        stored_token = (
            StoredRefreshToken
            .from_sdk(
                token
            )
        )

        scopes_json = (
            self._serialize_scopes(
                stored_token.scopes
            )
        )

        try:

            # Family creation and generation-0 insertion
            # form one indivisible persistent operation.
            #
            # BEGIN IMMEDIATE also prevents another writer
            # from racing the same family creation.
            with self._database.transaction(
                mode="IMMEDIATE"
            ) as db:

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
                    VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)
                    """,
                    (
                        family.family_id,
                        family.client_id,
                        family.resource,
                        family.subject,
                        family.created_at,
                        family.expires_at,
                    ),
                )

                db.execute(
                    """
                    INSERT INTO refresh_tokens (
                        token_hash,
                        family_id,
                        generation,
                        scopes_json,
                        issued_at,
                        status,
                        consumed_at,
                        replaced_by_hash
                    )
                    VALUES (?, ?, ?, ?, ?, 'active', NULL, NULL)
                    """,
                    (
                        stored_token.token_hash,
                        stored_token.family_id,
                        stored_token.generation,
                        scopes_json,
                        stored_token.issued_at,
                    ),
                )

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthRefreshTokenRegistryError(
                "Failed to create refresh-token "
                "family."
            ) from exc

        return family

    # ========================================================
    # Refresh-token lookup
    # ========================================================

    def _load_refresh_token_sync(
        self,
        raw_token: str,
        client_id: str | None,
    ) -> LocalRefreshToken | None:

        token_hash = hash_secret(
            raw_token
        )

        try:

            with self._database.connection() as db:

                row = db.execute(
                    """
                    SELECT
                        t.token_hash,
                        t.family_id,
                        t.generation,
                        t.scopes_json,
                        t.issued_at,
                        t.status,
                        t.consumed_at,
                        t.replaced_by_hash,

                        f.client_id,
                        f.resource,
                        f.subject,
                        f.created_at,
                        f.expires_at,
                        f.revoked_at,
                        f.revoke_reason

                    FROM refresh_tokens AS t

                    INNER JOIN
                        refresh_token_families AS f
                    ON
                        f.family_id = t.family_id

                    WHERE
                        t.token_hash = ?
                    """,
                    (
                        token_hash,
                    ),
                ).fetchone()

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthRefreshTokenRegistryError(
                "Failed to load refresh token."
            ) from exc

        if row is None:
            return None

        try:

            family = (
                self._family_from_row(
                    row
                )
            )

            stored_token = (
                self._token_from_row(
                    row
                )
            )

            if (
                client_id is not None
                and
                family.client_id
                !=
                client_id
            ):
                return None

            # Expired/revoked families are unusable.
            #
            # Records remain persisted so cleanup,
            # revocation history and replay analysis can
            # operate independently of token lookup.
            if not family.active():
                return None

            return stored_token.to_sdk(
                raw_token,
                family=family,
            )

        except (
            TypeError,
            ValueError,
        ) as exc:

            # Persistent state that cannot be reconstructed
            # is corruption, not a missing token.
            raise OAuthRefreshTokenRegistryError(
                "Stored refresh-token state "
                "is invalid."
            ) from exc


    # ========================================================
    # Atomic refresh-token rotation
    # ========================================================

    def _rotate_refresh_token_sync(
        self,
        raw_token: str,
        replacement: LocalRefreshToken,
        client_id: str,
    ) -> RefreshTokenRotationResult | None:

        token_hash = hash_secret(
            raw_token
        )

        try:

            # BEGIN IMMEDIATE is the core concurrency
            # guarantee of refresh-token rotation.
            #
            # Only one writer can observe and transition
            # RT-N from active -> rotated.
            with self._database.transaction(
                mode="IMMEDIATE"
            ) as db:

                row = db.execute(
                    """
                    SELECT
                        t.token_hash,
                        t.family_id,
                        t.generation,
                        t.scopes_json,
                        t.issued_at,
                        t.status,
                        t.consumed_at,
                        t.replaced_by_hash,

                        f.client_id,
                        f.resource,
                        f.subject,
                        f.created_at,
                        f.expires_at,
                        f.revoked_at,
                        f.revoke_reason

                    FROM refresh_tokens AS t

                    INNER JOIN
                        refresh_token_families AS f
                    ON
                        f.family_id = t.family_id

                    WHERE
                        t.token_hash = ?
                    """,
                    (
                        token_hash,
                    ),
                ).fetchone()

                # --------------------------------------------
                # Unknown token
                # --------------------------------------------

                if row is None:
                    return None

                # --------------------------------------------
                # Reconstruct persistent state
                # --------------------------------------------

                try:

                    family = (
                        self._family_from_row(
                            row
                        )
                    )

                    previous = (
                        self._token_from_row(
                            row
                        )
                    )

                except (
                    TypeError,
                    ValueError,
                ) as exc:

                    raise (
                        OAuthRefreshTokenRegistryError(
                            "Stored refresh-token state "
                            "is invalid."
                        )
                    ) from exc

                # --------------------------------------------
                # Client binding
                # --------------------------------------------

                if (
                    family.client_id
                    !=
                    client_id
                ):
                    return None

                now = unix_time()

                # --------------------------------------------
                # Dead family
                # --------------------------------------------

                if family.expired(
                    now=now
                ):
                    return None

                if family.revoked():
                    return None

                # --------------------------------------------
                # Replay detection
                # --------------------------------------------
                #
                # A rotated token should never be accepted
                # for another normal exchange.
                #
                # Reuse means that either:
                #
                #   - the legitimate client reused RT-N
                #   - an attacker obtained RT-N
                #
                # We cannot distinguish these safely.
                #
                # RFC-style rotation therefore treats the
                # complete family as compromised.

                if previous.rotated():

                    revoked_at = max(
                        now,
                        family.created_at,
                    )

                    cursor = db.execute(
                        """
                        UPDATE refresh_token_families

                        SET
                            revoked_at = ?,
                            revoke_reason = ?

                        WHERE
                            family_id = ?
                            AND
                            revoked_at IS NULL
                        """,
                        (
                            revoked_at,
                            (
                                REFRESH_TOKEN_REPLAY_REVOKE_REASON
                            ), # type: ignore
                            family.family_id,
                        ),
                    )

                    if (
                        cursor.rowcount
                        !=
                        1
                    ):
                        raise (
                            OAuthRefreshTokenRegistryError(
                                "Refresh-token family "
                                "revocation state changed "
                                "unexpectedly."
                            )
                        )

                    revoked_family = (
                        StoredRefreshTokenFamily(
                            family_id=(
                                family.family_id
                            ),
                            client_id=(
                                family.client_id
                            ),
                            resource=(
                                family.resource
                            ),
                            subject=(
                                family.subject
                            ),
                            created_at=(
                                family.created_at
                            ),
                            expires_at=(
                                family.expires_at
                            ),
                            revoked_at=(
                                revoked_at
                            ),
                            revoke_reason=(
                                REFRESH_TOKEN_REPLAY_REVOKE_REASON
                            ), # type: ignore
                        )
                    )

                    return (
                        RefreshTokenRotationResult(
                            family=(
                                revoked_family
                            ),
                            previous=(
                                previous
                            ),
                            issued=None,
                            outcome=(
                                "replay_detected"
                            ),
                        )
                    )

                # --------------------------------------------
                # Normal rotation
                # --------------------------------------------

                if not previous.active():
                    raise (
                        OAuthRefreshTokenRegistryError(
                            "Stored refresh token has "
                            "an invalid rotation state."
                        )
                    )

                stored_replacement = (
                    self._validate_replacement(
                        family=family,
                        previous=previous,
                        replacement=(
                            replacement
                        ),
                    )
                )

                scopes_json = (
                    self._serialize_scopes(
                        stored_replacement.scopes
                    )
                )

                # Use one timestamp for the old token's
                # consumption event.
                #
                # max() protects the schema invariant even
                # if the system clock moves backwards.
                consumed_at = max(
                    now,
                    previous.issued_at,
                    replacement.issued_at,
                )

                # --------------------------------------------
                # Transition RT-N:
                #
                # active -> rotated
                # --------------------------------------------

                cursor = db.execute(
                    """
                    UPDATE refresh_tokens

                    SET
                        status = 'rotated',
                        consumed_at = ?,
                        replaced_by_hash = ?

                    WHERE
                        token_hash = ?
                        AND
                        family_id = ?
                        AND
                        status = 'active'
                        AND
                        consumed_at IS NULL
                        AND
                        replaced_by_hash IS NULL
                    """,
                    (
                        consumed_at,
                        stored_replacement.token_hash,
                        previous.token_hash,
                        family.family_id,
                    ),
                )

                if (
                    cursor.rowcount
                    !=
                    1
                ):
                    raise (
                        OAuthRefreshTokenRegistryError(
                            "Refresh token changed "
                            "unexpectedly during rotation."
                        )
                    )

                # --------------------------------------------
                # Insert RT-N+1
                # --------------------------------------------

                db.execute(
                    """
                    INSERT INTO refresh_tokens (
                        token_hash,
                        family_id,
                        generation,
                        scopes_json,
                        issued_at,
                        status,
                        consumed_at,
                        replaced_by_hash
                    )
                    VALUES (
                        ?,
                        ?,
                        ?,
                        ?,
                        ?,
                        'active',
                        NULL,
                        NULL
                    )
                    """,
                    (
                        (
                            stored_replacement
                            .token_hash
                        ),
                        (
                            stored_replacement
                            .family_id
                        ),
                        (
                            stored_replacement
                            .generation
                        ),
                        scopes_json,
                        (
                            stored_replacement
                            .issued_at
                        ),
                    ),
                )

                # --------------------------------------------
                # Construct committed state
                # --------------------------------------------

                rotated_previous = (
                    StoredRefreshToken(
                        token_hash=(
                            previous.token_hash
                        ),
                        family_id=(
                            previous.family_id
                        ),
                        generation=(
                            previous.generation
                        ),
                        scopes=(
                            previous.scopes
                        ),
                        issued_at=(
                            previous.issued_at
                        ),
                        status="rotated",
                        consumed_at=(
                            consumed_at
                        ),
                        replaced_by_hash=(
                            stored_replacement
                            .token_hash
                        ),
                    )
                )

                return (
                    RefreshTokenRotationResult(
                        family=family,
                        previous=(
                            rotated_previous
                        ),
                        issued=(
                            stored_replacement
                        ),
                        outcome="rotated",
                    )
                )

        except OAuthRefreshTokenRegistryError:
            raise

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthRefreshTokenRegistryError(
                "Failed to rotate refresh token."
            ) from exc

    # ========================================================
    # Family revocation
    # ========================================================

    def _revoke_family_sync(
        self,
        family_id: str,
        reason: str,
    ) -> bool:

        try:

            with self._database.transaction(
                mode="IMMEDIATE"
            ) as db:

                row = db.execute(
                    """
                    SELECT
                        created_at,
                        revoked_at

                    FROM refresh_token_families

                    WHERE family_id = ?
                    """,
                    (
                        family_id,
                    ),
                ).fetchone()

                if row is None:
                    return False

                # Idempotent.
                if (
                    row["revoked_at"]
                    is not None
                ):
                    return False

                revoked_at = max(
                    unix_time(),
                    int(
                        row["created_at"]
                    ),
                )

                cursor = db.execute(
                    """
                    UPDATE refresh_token_families

                    SET
                        revoked_at = ?,
                        revoke_reason = ?

                    WHERE
                        family_id = ?
                        AND
                        revoked_at IS NULL
                    """,
                    (
                        revoked_at,
                        reason,
                        family_id,
                    ),
                )

                if (
                    cursor.rowcount
                    !=
                    1
                ):
                    raise (
                        OAuthRefreshTokenRegistryError(
                            "Refresh-token family "
                            "changed unexpectedly "
                            "during revocation."
                        )
                    )

                return True

        except OAuthRefreshTokenRegistryError:
            raise

        except (
            sqlite3.Error,
            OAuthDatabaseError,
        ) as exc:

            raise OAuthRefreshTokenRegistryError(
                "Failed to revoke refresh-token "
                "family."
            ) from exc
