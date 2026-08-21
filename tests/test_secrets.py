from __future__ import annotations

import pytest

from core.secrets import (
    ENV_OWNER_PASSWORD_HASH,
    SecretError,
    get_owner_password_hash,
)


def write_secret_config(
    path,
    *,
    owner_password_hash=(
        "pbkdf2_sha256$600000$"
        "salt$digest"
    ),
):

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    path.write_text(
        (
            "version = 1\n"
            "\n"
            "[secrets]\n"
            "\n"
            "owner_password_hash = "
            f'"{owner_password_hash}"\n'
        ),
        encoding="utf-8",
    )


def test_environment_variable_has_priority(
    tmp_path,
    monkeypatch,
):

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    write_secret_config(
        config_file,
        owner_password_hash=(
            "from-file"
        ),
    )

    monkeypatch.setenv(
        ENV_OWNER_PASSWORD_HASH,
        "from-environment",
    )

    assert (
        get_owner_password_hash(
            config_file
        )
        ==
        "from-environment"
    )


def test_file_is_used_when_environment_missing(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    write_secret_config(
        config_file,
        owner_password_hash=(
            "from-file"
        ),
    )

    assert (
        get_owner_password_hash(
            config_file
        )
        ==
        "from-file"
    )


def test_missing_environment_and_file_fails(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            tmp_path
            / "missing.toml"
        )


def test_empty_environment_variable_fails_closed(
    tmp_path,
    monkeypatch,
):

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    write_secret_config(
        config_file
    )

    monkeypatch.setenv(
        ENV_OWNER_PASSWORD_HASH,
        "",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_invalid_toml_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        "this = [not valid",
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_unsupported_version_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        (
            "version = 999\n"
            "\n"
            "[secrets]\n"
            'owner_password_hash = "value"\n'
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_missing_secrets_section_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        "version = 1\n",
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_missing_owner_password_hash_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        (
            "version = 1\n"
            "\n"
            "[secrets]\n"
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_non_string_secret_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        (
            "version = 1\n"
            "\n"
            "[secrets]\n"
            "owner_password_hash = 123\n"
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_unknown_top_level_field_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        (
            "version = 1\n"
            'unexpected = "value"\n'
            "\n"
            "[secrets]\n"
            'owner_password_hash = "value"\n'
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )


def test_unknown_secret_field_rejected(
    tmp_path,
    monkeypatch,
):

    monkeypatch.delenv(
        ENV_OWNER_PASSWORD_HASH,
        raising=False,
    )

    config_file = (
        tmp_path
        / "secrets.toml"
    )

    config_file.write_text(
        (
            "version = 1\n"
            "\n"
            "[secrets]\n"
            'owner_password_hash = "value"\n'
            'unexpected = "value"\n'
        ),
        encoding="utf-8",
    )

    with pytest.raises(
        SecretError
    ):

        get_owner_password_hash(
            config_file
        )
