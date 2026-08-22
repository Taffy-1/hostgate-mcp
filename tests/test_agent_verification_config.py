from pathlib import Path

import pytest

from agent_runtime.verification_config import (
    VerificationConfigError,
    load_verification_config,
)


def _write(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def test_verification_config_loads_named_profiles(tmp_path):
    config = load_verification_config(
        _write(
            tmp_path / "verification.toml",
            """
version = 1
[verification.profiles.unit]
executable = "python"
args = ["-m", "pytest", "-q"]
timeout = 30
max_output_chars = 12345

[verification.profiles.lint]
executable = "python"
args = ["-c", "print('lint')"]
""",
        )
    )
    assert config.version == 1
    assert tuple(profile.name for profile in config.profiles) == ("lint", "unit")
    unit = config.profile("unit")
    assert unit.executable == "python"
    assert unit.args == ("-m", "pytest", "-q")
    assert unit.timeout == 30
    assert unit.max_output_chars == 12345
    lint = config.profile("lint")
    assert lint.timeout == 120
    assert lint.max_output_chars == 100_000


def test_verification_config_missing_file_fails_closed(tmp_path):
    with pytest.raises(VerificationConfigError, match="does not exist"):
        load_verification_config(tmp_path / "missing.toml")


def test_verification_config_rejects_empty_profiles(tmp_path):
    path = _write(
        tmp_path / "verification.toml",
        "version = 1\n[verification.profiles]\n",
    )
    with pytest.raises(VerificationConfigError, match="At least one"):
        load_verification_config(path)


def test_verification_config_rejects_unknown_fields(tmp_path):
    path = _write(
        tmp_path / "verification.toml",
        """
version = 1
[verification.profiles.unit]
executable = "python"
args = []
shell = true
""",
    )
    with pytest.raises(VerificationConfigError, match="Unknown field"):
        load_verification_config(path)


def test_verification_config_rejects_bad_limits(tmp_path):
    path = _write(
        tmp_path / "verification.toml",
        """
version = 1
[verification.profiles.unit]
executable = "python"
args = []
timeout = 301
""",
    )
    with pytest.raises(VerificationConfigError, match="timeout"):
        load_verification_config(path)


def test_verification_config_rejects_non_string_args(tmp_path):
    path = _write(
        tmp_path / "verification.toml",
        """
version = 1
[verification.profiles.unit]
executable = "python"
args = [1]
""",
    )
    with pytest.raises(VerificationConfigError, match=r"args\[0\]"):
        load_verification_config(path)


def test_verification_config_profile_lookup_is_fail_closed(tmp_path):
    config = load_verification_config(
        _write(
            tmp_path / "verification.toml",
            """
version = 1
[verification.profiles.unit]
executable = "python"
args = []
""",
        )
    )
    with pytest.raises(VerificationConfigError, match="Unknown or disabled"):
        config.profile("other")
