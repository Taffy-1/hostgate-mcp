from __future__ import annotations


# ============================================================
# Schema version
# ============================================================


CURRENT_SCHEMA_VERSION = 3

SCHEMA_VERSION_KEY = (
    "schema_version"
)


# ============================================================
# OAuth metadata
# ============================================================


CREATE_OAUTH_METADATA_TABLE = """
CREATE TABLE IF NOT EXISTS oauth_metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""


# ============================================================
# OAuth clients
# ============================================================


CREATE_OAUTH_CLIENTS_TABLE = """
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id TEXT PRIMARY KEY,
    client_json TEXT NOT NULL,
    registered_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""


# ============================================================
# Refresh-token families
# ============================================================


CREATE_REFRESH_TOKEN_FAMILIES_TABLE = """
CREATE TABLE IF NOT EXISTS refresh_token_families (
    family_id TEXT PRIMARY KEY NOT NULL,

    client_id TEXT NOT NULL,

    resource TEXT NOT NULL,

    subject TEXT,

    created_at INTEGER NOT NULL,

    expires_at INTEGER NOT NULL,

    revoked_at INTEGER,

    revoke_reason TEXT,

    CHECK (
        length(
            trim(family_id)
        ) > 0
    ),

    CHECK (
        length(
            trim(client_id)
        ) > 0
    ),

    CHECK (
        length(
            trim(resource)
        ) > 0
    ),

    CHECK (
        created_at >= 0
    ),

    CHECK (
        expires_at > created_at
    ),

    CHECK (
        (
            revoked_at IS NULL
            AND
            revoke_reason IS NULL
        )
        OR
        (
            revoked_at IS NOT NULL
            AND
            revoke_reason IS NOT NULL
        )
    ),

    CHECK (
        revoked_at IS NULL
        OR
        revoked_at >= created_at
    ),

    CHECK (
        revoke_reason IS NULL
        OR
        length(
            trim(revoke_reason)
        ) > 0
    )
)
"""


# ============================================================
# Refresh tokens
# ============================================================


CREATE_REFRESH_TOKENS_TABLE = """
CREATE TABLE IF NOT EXISTS refresh_tokens (
    token_hash TEXT PRIMARY KEY NOT NULL,

    family_id TEXT NOT NULL,

    generation INTEGER NOT NULL,

    scopes_json TEXT NOT NULL,

    issued_at INTEGER NOT NULL,

    status TEXT NOT NULL
        DEFAULT 'active',

    consumed_at INTEGER,

    replaced_by_hash TEXT,

    FOREIGN KEY (
        family_id
    )
    REFERENCES refresh_token_families (
        family_id
    )
    ON DELETE CASCADE,

    UNIQUE (
        family_id,
        generation
    ),

    UNIQUE (
        replaced_by_hash
    ),

    CHECK (
        length(token_hash) = 64
        AND
        token_hash
            NOT GLOB '*[^0-9a-f]*'
    ),

    CHECK (
        generation >= 0
    ),

    CHECK (
        length(
            trim(scopes_json)
        ) > 0
    ),

    CHECK (
        issued_at >= 0
    ),

    CHECK (
        status IN (
            'active',
            'rotated'
        )
    ),

    CHECK (
        (
            status = 'active'
            AND
            consumed_at IS NULL
            AND
            replaced_by_hash IS NULL
        )
        OR
        (
            status = 'rotated'
            AND
            consumed_at IS NOT NULL
            AND
            replaced_by_hash IS NOT NULL
        )
    ),

    CHECK (
        consumed_at IS NULL
        OR
        consumed_at >= issued_at
    ),

    CHECK (
        replaced_by_hash IS NULL
        OR
        (
            length(
                replaced_by_hash
            ) = 64

            AND

            replaced_by_hash
                NOT GLOB '*[^0-9a-f]*'

            AND

            replaced_by_hash
                != token_hash
        )
    )
)
"""


# ============================================================
# Refresh-token indexes
# ============================================================


CREATE_REFRESH_TOKEN_FAMILIES_CLIENT_INDEX = """
CREATE INDEX IF NOT EXISTS
idx_refresh_token_families_client_id
ON refresh_token_families (
    client_id
)
"""


CREATE_REFRESH_TOKEN_FAMILIES_EXPIRATION_INDEX = """
CREATE INDEX IF NOT EXISTS
idx_refresh_token_families_expires_at
ON refresh_token_families (
    expires_at
)
"""


# ============================================================
# Access tokens
# ============================================================


CREATE_ACCESS_TOKENS_TABLE = """
CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash TEXT PRIMARY KEY NOT NULL,

    client_id TEXT NOT NULL,

    scopes_json TEXT NOT NULL,

    expires_at INTEGER NOT NULL,

    resource TEXT NOT NULL,

    subject TEXT,

    claims_json TEXT NOT NULL,

    created_at INTEGER NOT NULL,

    refresh_family_id TEXT,

    FOREIGN KEY (
        refresh_family_id
    )
    REFERENCES refresh_token_families (
        family_id
    )
    ON DELETE CASCADE,

    CHECK (
        length(token_hash) = 64
        AND
        token_hash
            NOT GLOB '*[^0-9a-f]*'
    ),

    CHECK (
        length(
            trim(client_id)
        ) > 0
    ),

    CHECK (
        length(
            trim(scopes_json)
        ) > 0
    ),

    CHECK (
        expires_at > created_at
    ),

    CHECK (
        length(
            trim(resource)
        ) > 0
    ),

    CHECK (
        length(
            trim(claims_json)
        ) > 0
    ),

    CHECK (
        created_at >= 0
    ),

    CHECK (
        refresh_family_id IS NULL
        OR
        length(
            trim(refresh_family_id)
        ) > 0
    )
)
"""


CREATE_ACCESS_TOKENS_CLIENT_INDEX = """
CREATE INDEX IF NOT EXISTS
idx_access_tokens_client_id
ON access_tokens (
    client_id
)
"""


CREATE_ACCESS_TOKENS_EXPIRATION_INDEX = """
CREATE INDEX IF NOT EXISTS
idx_access_tokens_expires_at
ON access_tokens (
    expires_at
)
"""


CREATE_ACCESS_TOKENS_REFRESH_FAMILY_INDEX = """
CREATE INDEX IF NOT EXISTS
idx_access_tokens_refresh_family_id
ON access_tokens (
    refresh_family_id
)
"""


# ============================================================
# Schema groups
# ============================================================


BASE_SCHEMA_STATEMENTS = (
    CREATE_OAUTH_METADATA_TABLE,
    CREATE_OAUTH_CLIENTS_TABLE,
)


REFRESH_TOKEN_SCHEMA_STATEMENTS = (
    CREATE_REFRESH_TOKEN_FAMILIES_TABLE,
    CREATE_REFRESH_TOKENS_TABLE,
    CREATE_REFRESH_TOKEN_FAMILIES_CLIENT_INDEX,
    CREATE_REFRESH_TOKEN_FAMILIES_EXPIRATION_INDEX,
)


ACCESS_TOKEN_SCHEMA_STATEMENTS = (
    CREATE_ACCESS_TOKENS_TABLE,
    CREATE_ACCESS_TOKENS_CLIENT_INDEX,
    CREATE_ACCESS_TOKENS_EXPIRATION_INDEX,
    CREATE_ACCESS_TOKENS_REFRESH_FAMILY_INDEX,
)


CURRENT_SCHEMA_STATEMENTS = (
    BASE_SCHEMA_STATEMENTS
    +
    REFRESH_TOKEN_SCHEMA_STATEMENTS
    +
    ACCESS_TOKEN_SCHEMA_STATEMENTS
)
