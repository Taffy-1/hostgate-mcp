from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib
from typing import Any

from .constants import DEFAULT_EXECUTION_CONFIG
from .filesystem import normalize_path


class ExecutionConfigError(RuntimeError):
    """Raised when execution.toml is missing or invalid."""


@dataclass(frozen=True, slots=True)
class ExecutionConfig:
    """Validated local-process execution policy."""

    version: int
    config_path: Path
    allowed_executables: tuple[str, ...]


_BLOCKED_SHELL_BASENAMES = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
    }
)


def load_execution_config(
    config_path: str | Path = DEFAULT_EXECUTION_CONFIG,
) -> ExecutionConfig:
    """Load and validate execution.toml.

    Security policy:
    - fail closed when the execution policy is missing or malformed;
    - reject unknown fields;
    - require an explicit executable allowlist;
    - reject shell interpreters that would defeat direct-process execution.

    Entries may be executable aliases (for example ``pandoc``) or exact
    executable paths. ExecService resolves them to trusted paths once, when
    the MCP service starts.
    """

    config_file = normalize_path(str(config_path))

    if not config_file.exists():
        raise ExecutionConfigError(
            f"Execution configuration file does not exist: {config_file}"
        )

    if not config_file.is_file():
        raise ExecutionConfigError(
            f"Execution configuration path is not a file: {config_file}"
        )

    try:
        with config_file.open("rb") as file:
            raw = tomllib.load(file)
    except tomllib.TOMLDecodeError as exc:
        raise ExecutionConfigError(
            f"Invalid TOML in execution configuration: {exc}"
        ) from exc
    except OSError as exc:
        raise ExecutionConfigError(
            f"Unable to read execution configuration: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise ExecutionConfigError(
            "Execution configuration root must be a TOML table."
        )

    allowed_top_level = {"version", "execution"}
    unknown_top_level = set(raw) - allowed_top_level
    if unknown_top_level:
        raise ExecutionConfigError(
            "Unknown top-level execution configuration field(s): "
            + ", ".join(sorted(unknown_top_level))
        )

    version = raw.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise ExecutionConfigError("'version' must be an integer.")
    if version != 1:
        raise ExecutionConfigError(
            f"Unsupported execution configuration version: {version}"
        )

    execution = raw.get("execution")
    if not isinstance(execution, dict):
        raise ExecutionConfigError(
            "Missing or invalid [execution] table."
        )

    allowed_execution_fields = {"allowed_executables"}
    unknown_execution_fields = set(execution) - allowed_execution_fields
    if unknown_execution_fields:
        raise ExecutionConfigError(
            "Unknown [execution] field(s): "
            + ", ".join(sorted(unknown_execution_fields))
        )

    values = _require_string_list(
        execution,
        "allowed_executables",
    )

    allowed_executables = _deduplicate_executables(values)
    if not allowed_executables:
        raise ExecutionConfigError(
            "'allowed_executables' must contain at least one executable."
        )

    for item in allowed_executables:
        basename = Path(item).name.lower()
        if basename in _BLOCKED_SHELL_BASENAMES:
            raise ExecutionConfigError(
                "Shell interpreters are not allowed by V1.3 direct-process "
                f"policy: {item}"
            )

    return ExecutionConfig(
        version=version,
        config_path=config_file,
        allowed_executables=allowed_executables,
    )


def _require_string_list(
    table: dict[str, Any],
    field_name: str,
) -> list[str]:
    value = table.get(field_name)
    if not isinstance(value, list):
        raise ExecutionConfigError(
            f"'{field_name}' must be an array."
        )

    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ExecutionConfigError(
                f"'{field_name}[{index}]' must be a string."
            )
        item = item.strip()
        if not item:
            raise ExecutionConfigError(
                f"'{field_name}[{index}]' cannot be empty."
            )
        result.append(item)

    return result


def _deduplicate_executables(values: list[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()

    for item in values:
        key = item.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(item)

    return tuple(result)
