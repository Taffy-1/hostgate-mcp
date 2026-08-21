from __future__ import annotations

import os
import tomllib
from pathlib import Path

from .constants import (
    DEFAULT_SECRET_CONFIG,
)


ENV_OWNER_PASSWORD_HASH = (
    "MCP_OWNER_PASSWORD_HASH"
)

SECRET_CONFIG_VERSION = 1


class SecretError(RuntimeError):
    """
    Raised when required application secrets
    cannot be loaded safely.
    """


def _load_owner_password_hash_from_file(
    path: str | Path,
) -> str:
    """
    Load the owner password hash from secrets.toml.

    This function validates only the secret configuration
    structure.

    The semantic password-hash validation remains in
    auth.passwords so core does not depend on auth.
    """

    config_file = (
        Path(path)
        .expanduser()
        .resolve()
    )

    if not config_file.exists():
        raise SecretError(
            "Secret config not found: "
            f"{config_file}"
        )

    if not config_file.is_file():
        raise SecretError(
            "Secret config path is not a file: "
            f"{config_file}"
        )

    try:

        with config_file.open(
            "rb"
        ) as file:

            data = tomllib.load(
                file
            )

    except tomllib.TOMLDecodeError as exc:

        raise SecretError(
            "Secret config contains invalid TOML."
        ) from exc

    except OSError as exc:

        raise SecretError(
            "Failed to read secret config."
        ) from exc

    # --------------------------------------------------------
    # Strict top-level schema
    # --------------------------------------------------------

    allowed_top_level = {
        "version",
        "secrets",
    }

    unknown_top_level = (
        set(data)
        - allowed_top_level
    )

    if unknown_top_level:
        raise SecretError(
            "Unknown secret config field(s): "
            + ", ".join(
                sorted(
                    unknown_top_level
                )
            )
        )

    version = data.get(
        "version"
    )

    if version != SECRET_CONFIG_VERSION:
        raise SecretError(
            "Unsupported secret config version."
        )

    secrets_section = data.get(
        "secrets"
    )

    if not isinstance(
        secrets_section,
        dict,
    ):
        raise SecretError(
            "Missing or invalid [secrets] section."
        )

    # --------------------------------------------------------
    # Strict secrets schema
    # --------------------------------------------------------

    allowed_secret_fields = {
        "owner_password_hash",
    }

    unknown_secret_fields = (
        set(secrets_section)
        - allowed_secret_fields
    )

    if unknown_secret_fields:
        raise SecretError(
            "Unknown secret field(s): "
            + ", ".join(
                sorted(
                    unknown_secret_fields
                )
            )
        )

    if (
        "owner_password_hash"
        not in secrets_section
    ):
        raise SecretError(
            "Missing secret field: "
            "owner_password_hash"
        )

    value = secrets_section[
        "owner_password_hash"
    ]

    if not isinstance(
        value,
        str,
    ):
        raise SecretError(
            "owner_password_hash "
            "must be a string."
        )

    value = value.strip()

    if not value:
        raise SecretError(
            "owner_password_hash "
            "cannot be empty."
        )

    return value


def get_owner_password_hash(
    path: str | Path = DEFAULT_SECRET_CONFIG,
) -> str:
    """
    Return the configured owner-password verifier.

    Resolution order:

        1. MCP_OWNER_PASSWORD_HASH environment variable
        2. config/secrets.toml
        3. fail closed

    If the environment variable exists but is empty,
    this function fails instead of silently falling back.
    """

    environment_value = os.getenv(
        ENV_OWNER_PASSWORD_HASH
    )

    if environment_value is not None:

        environment_value = (
            environment_value.strip()
        )

        if not environment_value:
            raise SecretError(
                f"{ENV_OWNER_PASSWORD_HASH} "
                "is set but empty."
            )

        return environment_value

    return (
        _load_owner_password_hash_from_file(
            path
        )
    )
