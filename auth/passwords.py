from __future__ import annotations

import base64
import getpass
import hashlib
import secrets


ALGORITHM = "pbkdf2_sha256"
DEFAULT_ITERATIONS = 600_000
SALT_BYTES = 16
DKLEN = 32


class PasswordHashError(ValueError):
    pass


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(
        data
    ).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (
        (-len(value)) % 4
    )

    return base64.urlsafe_b64decode(
        value + padding
    )


def hash_owner_password(
    password: str,
    *,
    iterations: int = DEFAULT_ITERATIONS,
) -> str:

    if not isinstance(password, str):
        raise TypeError(
            "password must be a string."
        )

    if not password:
        raise ValueError(
            "password cannot be empty."
        )

    if iterations <= 0:
        raise ValueError(
            "iterations must be positive."
        )

    salt = secrets.token_bytes(
        SALT_BYTES
    )

    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
        dklen=DKLEN,
    )

    return (
        f"{ALGORITHM}"
        f"${iterations}"
        f"${_b64encode(salt)}"
        f"${_b64encode(digest)}"
    )


def _parse_hash(
    encoded: str,
) -> tuple[int, bytes, bytes]:

    if not isinstance(encoded, str):
        raise PasswordHashError(
            "Password hash must be a string."
        )

    parts = encoded.split("$")

    if len(parts) != 4:
        raise PasswordHashError(
            "Invalid password hash format."
        )

    algorithm, iterations_text, salt_text, digest_text = (
        parts
    )

    if algorithm != ALGORITHM:
        raise PasswordHashError(
            "Unsupported password hash algorithm."
        )

    try:
        iterations = int(
            iterations_text
        )

        salt = _b64decode(
            salt_text
        )

        digest = _b64decode(
            digest_text
        )

    except Exception as exc:
        raise PasswordHashError(
            "Invalid password hash encoding."
        ) from exc

    if iterations <= 0:
        raise PasswordHashError(
            "Invalid iteration count."
        )

    if not salt or not digest:
        raise PasswordHashError(
            "Invalid password hash."
        )

    return (
        iterations,
        salt,
        digest,
    )


def validate_owner_password_hash(
    encoded: str,
) -> None:

    _parse_hash(
        encoded
    )


def verify_owner_password(
    password: str,
    encoded: str,
) -> bool:

    try:
        (
            iterations,
            salt,
            expected,
        ) = _parse_hash(
            encoded
        )

    except PasswordHashError:
        return False

    actual = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
        dklen=len(expected),
    )

    return secrets.compare_digest(
        actual,
        expected,
    )


def main() -> None:

    password = getpass.getpass(
        "New MCP owner password: "
    )

    confirm = getpass.getpass(
        "Confirm password: "
    )

    if password != confirm:
        raise SystemExit(
            "Passwords do not match."
        )

    if not password:
        raise SystemExit(
            "Password cannot be empty."
        )

    print()
    print(
        hash_owner_password(
            password
        )
    )


if __name__ == "__main__":
    main()
