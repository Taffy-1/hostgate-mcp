import pytest

from auth.passwords import (
    PasswordHashError,
    hash_owner_password,
    validate_owner_password_hash,
    verify_owner_password,
)


def test_password_hash_round_trip():

    encoded = hash_owner_password(
        "correct horse battery staple"
    )

    assert verify_owner_password(
        "correct horse battery staple",
        encoded,
    )


def test_wrong_password_rejected():

    encoded = hash_owner_password(
        "correct-password"
    )

    assert not verify_owner_password(
        "wrong-password",
        encoded,
    )


def test_hash_does_not_contain_password():

    password = "secret-password"

    encoded = hash_owner_password(
        password
    )

    assert password not in encoded


def test_hash_uses_random_salt():

    first = hash_owner_password(
        "same-password"
    )

    second = hash_owner_password(
        "same-password"
    )

    assert first != second

    assert verify_owner_password(
        "same-password",
        first,
    )

    assert verify_owner_password(
        "same-password",
        second,
    )


def test_validate_hash():

    encoded = hash_owner_password(
        "password"
    )

    validate_owner_password_hash(
        encoded
    )


def test_invalid_hash_rejected():

    with pytest.raises(
        PasswordHashError
    ):
        validate_owner_password_hash(
            "invalid"
        )


def test_empty_password_rejected():

    with pytest.raises(ValueError):
        hash_owner_password("")
