from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib

from core.constants import DEFAULT_VERIFICATION_CONFIG
from core.filesystem import normalize_path


MAX_VERIFICATION_TIMEOUT_SECONDS = 300
MAX_VERIFICATION_OUTPUT_CHARS = 1_000_000
_PROFILE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


class VerificationConfigError(RuntimeError):
    """Verification policy is missing or invalid and must fail closed."""


@dataclass(frozen=True, slots=True)
class VerificationProfile:
    name: str
    executable: str
    args: tuple[str, ...]
    timeout: int
    max_output_chars: int


@dataclass(frozen=True, slots=True)
class VerificationConfig:
    version: int
    config_path: Path
    profiles: tuple[VerificationProfile, ...]

    def profile(self, name: str) -> VerificationProfile:
        for profile in self.profiles:
            if profile.name == name:
                return profile
        raise VerificationConfigError(
            f"Unknown or disabled verification profile: {name}"
        )


def load_verification_config(
    config_path: str | Path = DEFAULT_VERIFICATION_CONFIG,
) -> VerificationConfig:
    config_file = normalize_path(str(config_path))
    if not config_file.exists():
        raise VerificationConfigError(
            f"Verification configuration does not exist: {config_file}"
        )
    if not config_file.is_file():
        raise VerificationConfigError(
            f"Verification configuration is not a file: {config_file}"
        )

    try:
        with config_file.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise VerificationConfigError(
            f"Invalid TOML in verification configuration: {exc}"
        ) from exc
    except OSError as exc:
        raise VerificationConfigError(
            f"Unable to read verification configuration: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise VerificationConfigError(
            "Verification configuration root must be a TOML table."
        )
    unknown_top = set(raw) - {"version", "verification"}
    if unknown_top:
        raise VerificationConfigError(
            "Unknown top-level verification field(s): "
            + ", ".join(sorted(unknown_top))
        )

    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise VerificationConfigError("'version' must be an integer.")
    if version != 1:
        raise VerificationConfigError(
            f"Unsupported verification configuration version: {version}"
        )

    verification = raw.get("verification")
    if not isinstance(verification, dict):
        raise VerificationConfigError(
            "Missing or invalid [verification] table."
        )
    unknown_verification = set(verification) - {"profiles"}
    if unknown_verification:
        raise VerificationConfigError(
            "Unknown [verification] field(s): "
            + ", ".join(sorted(unknown_verification))
        )

    raw_profiles = verification.get("profiles")
    if not isinstance(raw_profiles, dict):
        raise VerificationConfigError(
            "Missing or invalid [verification.profiles] table."
        )
    if not raw_profiles:
        raise VerificationConfigError(
            "At least one verification profile must be configured."
        )

    profiles: list[VerificationProfile] = []
    seen: set[str] = set()
    for raw_name, table in raw_profiles.items():
        if not isinstance(raw_name, str) or not _PROFILE_RE.fullmatch(raw_name):
            raise VerificationConfigError(
                f"Invalid verification profile name: {raw_name!r}"
            )
        key = raw_name.casefold()
        if key in seen:
            raise VerificationConfigError(
                f"Duplicate verification profile name: {raw_name}"
            )
        seen.add(key)
        if not isinstance(table, dict):
            raise VerificationConfigError(
                f"Verification profile must be a TOML table: {raw_name}"
            )
        unknown = set(table) - {
            "executable",
            "args",
            "timeout",
            "max_output_chars",
        }
        if unknown:
            raise VerificationConfigError(
                f"Unknown field(s) in verification profile {raw_name}: "
                + ", ".join(sorted(unknown))
            )

        executable = table.get("executable")
        if not isinstance(executable, str) or not executable.strip():
            raise VerificationConfigError(
                f"Profile {raw_name!r} executable must be a non-empty string."
            )
        if "\x00" in executable or "\r" in executable or "\n" in executable:
            raise VerificationConfigError(
                f"Profile {raw_name!r} executable contains invalid characters."
            )

        args_raw = table.get("args")
        if not isinstance(args_raw, list):
            raise VerificationConfigError(
                f"Profile {raw_name!r} args must be an array of strings."
            )
        args: list[str] = []
        for index, value in enumerate(args_raw):
            if not isinstance(value, str):
                raise VerificationConfigError(
                    f"Profile {raw_name!r} args[{index}] must be a string."
                )
            if "\x00" in value:
                raise VerificationConfigError(
                    f"Profile {raw_name!r} args[{index}] contains NUL."
                )
            args.append(value)

        timeout = table.get("timeout", 120)
        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or timeout <= 0
            or timeout > MAX_VERIFICATION_TIMEOUT_SECONDS
        ):
            raise VerificationConfigError(
                f"Profile {raw_name!r} timeout must be between 1 and "
                f"{MAX_VERIFICATION_TIMEOUT_SECONDS}."
            )

        max_output_chars = table.get("max_output_chars", 100_000)
        if (
            not isinstance(max_output_chars, int)
            or isinstance(max_output_chars, bool)
            or max_output_chars <= 0
            or max_output_chars > MAX_VERIFICATION_OUTPUT_CHARS
        ):
            raise VerificationConfigError(
                f"Profile {raw_name!r} max_output_chars must be between 1 and "
                f"{MAX_VERIFICATION_OUTPUT_CHARS}."
            )

        profiles.append(
            VerificationProfile(
                name=raw_name,
                executable=executable.strip(),
                args=tuple(args),
                timeout=timeout,
                max_output_chars=max_output_chars,
            )
        )

    profiles.sort(key=lambda item: item.name.casefold())
    return VerificationConfig(
        version=version,
        config_path=config_file,
        profiles=tuple(profiles),
    )
