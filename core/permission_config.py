from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib
from typing import Any

from .constants import (
    AGENT_RUNTIME_DATA_DIR,
    AUTH_DATA_DIR,
    CONTROL_CENTER_DATA_DIR,
    DEFAULT_PERMISSION_CONFIG,
)
from .filesystem import normalize_path
from .permissions import PermissionManager

# ============================================================
# Exceptions
# ============================================================


class PermissionConfigError(RuntimeError):
    """
    Raised when the permission configuration is invalid.

    Permission configuration errors are intentionally fatal:
    the application must not silently fall back to unrestricted
    filesystem access.
    """


# ============================================================
# Parsed configuration
# ============================================================


@dataclass(
    frozen=True,
    slots=True,
)
class PermissionConfig:
    """
    Validated filesystem permission configuration.
    """

    version: int

    config_path: Path

    read_roots: tuple[Path, ...]
    write_roots: tuple[Path, ...]

    denied_paths: tuple[Path, ...]

    reject_symlink_writes: bool


# ============================================================
# Public API
# ============================================================


def load_permission_config(
    config_path: str | Path = DEFAULT_PERMISSION_CONFIG,
    *,
    control_plane_root: str | Path | None = None,
) -> PermissionConfig:
    """
    Load and validate permissions.toml.

    Security policy:

    - fail closed on invalid configuration
    - reject unknown configuration fields
    - read/write roots must already exist
    - read/write roots must be directories
    - denied paths may be non-existent
    - the configuration directory is automatically denied
    """

    config_file = normalize_path(
        str(config_path)
    )

    # --------------------------------------------------------
    # Validate configuration file
    # --------------------------------------------------------

    if not config_file.exists():
        raise PermissionConfigError(
            "Permission configuration file "
            f"does not exist: {config_file}"
        )

    if not config_file.is_file():
        raise PermissionConfigError(
            "Permission configuration path "
            f"is not a file: {config_file}"
        )

    # --------------------------------------------------------
    # Parse TOML
    # --------------------------------------------------------

    try:

        with config_file.open("rb") as f:
            raw = tomllib.load(f)

    except tomllib.TOMLDecodeError as exc:

        raise PermissionConfigError(
            "Invalid TOML in permission "
            f"configuration: {exc}"
        ) from exc

    except OSError as exc:

        raise PermissionConfigError(
            "Unable to read permission "
            f"configuration: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise PermissionConfigError(
            "Permission configuration root "
            "must be a TOML table."
        )

    # --------------------------------------------------------
    # Reject unknown top-level fields
    # --------------------------------------------------------

    allowed_top_level = {
        "version",
        "permissions",
    }

    unknown_top_level = (
        set(raw)
        - allowed_top_level
    )

    if unknown_top_level:

        raise PermissionConfigError(
            "Unknown top-level configuration "
            "field(s): "
            + ", ".join(
                sorted(unknown_top_level)
            )
        )

    # --------------------------------------------------------
    # Version
    # --------------------------------------------------------

    version = raw.get("version")

    if not isinstance(version, int):
        raise PermissionConfigError(
            "'version' must be an integer."
        )

    if version != 1:
        raise PermissionConfigError(
            "Unsupported permission "
            f"configuration version: {version}"
        )

    # --------------------------------------------------------
    # [permissions]
    # --------------------------------------------------------

    permissions = raw.get(
        "permissions"
    )

    if not isinstance(
        permissions,
        dict,
    ):
        raise PermissionConfigError(
            "Missing or invalid "
            "[permissions] table."
        )

    allowed_permission_fields = {
        "read_roots",
        "write_roots",
        "denied_paths",
        "reject_symlink_writes",
    }

    unknown_permission_fields = (
        set(permissions)
        - allowed_permission_fields
    )

    if unknown_permission_fields:

        raise PermissionConfigError(
            "Unknown [permissions] "
            "field(s): "
            + ", ".join(
                sorted(
                    unknown_permission_fields
                )
            )
        )

    # --------------------------------------------------------
    # Required fields
    # --------------------------------------------------------

    required_fields = {
        "read_roots",
        "write_roots",
        "denied_paths",
        "reject_symlink_writes",
    }

    missing_fields = (
        required_fields
        - set(permissions)
    )

    if missing_fields:

        raise PermissionConfigError(
            "Missing required "
            "[permissions] field(s): "
            + ", ".join(
                sorted(missing_fields)
            )
        )

    # --------------------------------------------------------
    # Parse arrays
    # --------------------------------------------------------

    read_root_values = (
        _require_string_list(
            permissions,
            "read_roots",
        )
    )

    write_root_values = (
        _require_string_list(
            permissions,
            "write_roots",
        )
    )

    denied_path_values = (
        _require_string_list(
            permissions,
            "denied_paths",
        )
    )

    reject_symlink_writes = (
        permissions[
            "reject_symlink_writes"
        ]
    )

    if not isinstance(
        reject_symlink_writes,
        bool,
    ):
        raise PermissionConfigError(
            "'reject_symlink_writes' "
            "must be a boolean."
        )

    # --------------------------------------------------------
    # Normalize allow roots
    # --------------------------------------------------------

    read_roots = _normalize_roots(
        read_root_values,
        field_name="read_roots",
    )

    write_roots = _normalize_roots(
        write_root_values,
        field_name="write_roots",
    )

    # --------------------------------------------------------
    # Normalize deny paths
    # --------------------------------------------------------

    denied_paths = _normalize_denied_paths(
        denied_path_values
    )

    # --------------------------------------------------------
    # Protect control plane automatically
    # --------------------------------------------------------
    #
    # The MCP must never gain access to its own permission
    # configuration through normal filesystem tools.
    #
    # Protecting the entire config directory also protects
    # future security-related configuration files placed
    # alongside permissions.toml.
    # --------------------------------------------------------

    protected_config_directory = (
        normalize_path(
            str(config_file.parent)
        )
    )

    if control_plane_root is None:
        protected_auth_source = AUTH_DATA_DIR
        protected_control_center_source = CONTROL_CENTER_DATA_DIR
        protected_agent_runtime_source = AGENT_RUNTIME_DATA_DIR
    else:
        protected_root = normalize_path(str(control_plane_root))
        protected_auth_source = protected_root / "data" / "auth"
        protected_control_center_source = protected_root / "data" / "control_center"
        protected_agent_runtime_source = protected_root / "data" / "agent_runtime"

    protected_auth_data_directory = normalize_path(
        str(protected_auth_source)
    )

    protected_control_center_data_directory = normalize_path(
        str(protected_control_center_source)
    )

    protected_agent_runtime_data_directory = normalize_path(
        str(protected_agent_runtime_source)
    )

    denied_paths = _deduplicate_paths(
        (
            *denied_paths,
            protected_config_directory,
            protected_auth_data_directory,
            protected_control_center_data_directory,
            protected_agent_runtime_data_directory,
        )
    )

    return PermissionConfig(
        version=version,
        config_path=config_file,
        read_roots=read_roots,
        write_roots=write_roots,
        denied_paths=denied_paths,
        reject_symlink_writes=(
            reject_symlink_writes
        ),
    )


def build_permission_manager(
    config: PermissionConfig,
) -> PermissionManager:
    """
    Build a PermissionManager from an already validated
    PermissionConfig.
    """

    return PermissionManager(
        read_roots=[
            str(path)
            for path in config.read_roots
        ],
        write_roots=[
            str(path)
            for path in config.write_roots
        ],
        denied_paths=[
            str(path)
            for path in config.denied_paths
        ],
        reject_symlink_writes=(
            config.reject_symlink_writes
        ),
    )


def load_permission_manager(
    config_path: str | Path = DEFAULT_PERMISSION_CONFIG,
    *,
    control_plane_root: str | Path | None = None,
) -> PermissionManager:
    """
    Convenience function:

        permissions.toml
            ↓
        PermissionConfig
            ↓
        PermissionManager
    """

    config = load_permission_config(
        config_path,
        control_plane_root=control_plane_root,
    )

    return build_permission_manager(
        config
    )


# ============================================================
# Validation helpers
# ============================================================


def _require_string_list(
    table: dict[str, Any],
    field_name: str,
) -> list[str]:
    """
    Require a TOML array containing only non-empty strings.
    """

    value = table.get(
        field_name
    )

    if not isinstance(value, list):
        raise PermissionConfigError(
            f"'{field_name}' must be an array."
        )

    result: list[str] = []

    for index, item in enumerate(
        value
    ):

        if not isinstance(item, str):
            raise PermissionConfigError(
                f"'{field_name}[{index}]' "
                "must be a string."
            )

        if not item.strip():
            raise PermissionConfigError(
                f"'{field_name}[{index}]' "
                "cannot be empty."
            )

        result.append(
            item.strip()
        )

    return result


def _normalize_roots(
    values: list[str],
    *,
    field_name: str,
) -> tuple[Path, ...]:
    """
    Normalize read/write roots.

    Permission roots must already exist and must be
    directories. This catches configuration mistakes early.
    """

    result: list[Path] = []

    for value in values:

        try:
            path = normalize_path(
                value
            )

        except (
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:

            raise PermissionConfigError(
                f"Unable to resolve "
                f"{field_name} path "
                f"'{value}': {exc}"
            ) from exc

        if not path.exists():
            raise PermissionConfigError(
                f"{field_name} path "
                f"does not exist: {path}"
            )

        if not path.is_dir():
            raise PermissionConfigError(
                f"{field_name} path "
                f"is not a directory: {path}"
            )

        result.append(path)

    return _deduplicate_paths(
        result
    )


def _normalize_denied_paths(
    values: list[str],
) -> tuple[Path, ...]:
    """
    Normalize denied paths.

    Denied paths do not need to exist.

    This allows sensitive paths to be denied in advance.
    """

    result: list[Path] = []

    for value in values:

        try:
            path = normalize_path(
                value
            )

        except (
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:

            raise PermissionConfigError(
                "Unable to resolve denied path "
                f"'{value}': {exc}"
            ) from exc

        result.append(path)

    return _deduplicate_paths(
        result
    )


def _deduplicate_paths(
    paths,
) -> tuple[Path, ...]:
    """
    Remove duplicate paths using platform-aware
    path comparison.
    """

    result: list[Path] = []
    seen: set[str] = set()

    for path in paths:

        key = os.path.normcase(
            os.path.normpath(
                str(path)
            )
        )

        if key in seen:
            continue

        seen.add(key)
        result.append(path)

    return tuple(result)