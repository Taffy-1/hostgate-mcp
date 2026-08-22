from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import tomllib

from core.constants import (
    AGENT_RUNTIME_DATA_DIR,
    AUTH_DATA_DIR,
    CONTROL_CENTER_DATA_DIR,
    DEFAULT_AGENT_RUNTIME_CONFIG,
)
from core.filesystem import normalize_path
from core.permissions import PermissionManager


class AgentRuntimeConfigError(RuntimeError):
    """Agent Runtime configuration is invalid and must fail closed."""


@dataclass(frozen=True, slots=True)
class AgentRuntimeConfig:
    version: int
    config_path: Path
    workspace_root: Path


def load_agent_runtime_config(
    config_path: str | Path = DEFAULT_AGENT_RUNTIME_CONFIG,
    *,
    control_plane_root: str | Path | None = None,
) -> AgentRuntimeConfig:
    config_file = normalize_path(str(config_path))
    if not config_file.exists():
        raise AgentRuntimeConfigError(
            f"Agent Runtime configuration does not exist: {config_file}"
        )
    if not config_file.is_file():
        raise AgentRuntimeConfigError(
            f"Agent Runtime configuration is not a file: {config_file}"
        )

    try:
        with config_file.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise AgentRuntimeConfigError(
            f"Invalid TOML in Agent Runtime configuration: {exc}"
        ) from exc
    except OSError as exc:
        raise AgentRuntimeConfigError(
            f"Unable to read Agent Runtime configuration: {exc}"
        ) from exc

    if not isinstance(raw, dict):
        raise AgentRuntimeConfigError(
            "Agent Runtime configuration root must be a TOML table."
        )
    unknown_top = set(raw) - {"version", "agent_runtime"}
    if unknown_top:
        raise AgentRuntimeConfigError(
            "Unknown top-level Agent Runtime field(s): "
            + ", ".join(sorted(unknown_top))
        )

    version = raw.get("version")
    if not isinstance(version, int):
        raise AgentRuntimeConfigError("'version' must be an integer.")
    if version != 1:
        raise AgentRuntimeConfigError(
            f"Unsupported Agent Runtime configuration version: {version}"
        )

    table = raw.get("agent_runtime")
    if not isinstance(table, dict):
        raise AgentRuntimeConfigError(
            "Missing or invalid [agent_runtime] table."
        )
    unknown = set(table) - {"workspace_root"}
    if unknown:
        raise AgentRuntimeConfigError(
            "Unknown [agent_runtime] field(s): "
            + ", ".join(sorted(unknown))
        )
    if "workspace_root" not in table:
        raise AgentRuntimeConfigError(
            "Missing required [agent_runtime] field: workspace_root"
        )

    raw_root = table["workspace_root"]
    if not isinstance(raw_root, str) or not raw_root.strip():
        raise AgentRuntimeConfigError(
            "'workspace_root' must be a non-empty string."
        )
    expanded = os.path.expanduser(raw_root.strip())
    if not os.path.isabs(expanded):
        raise AgentRuntimeConfigError("'workspace_root' must be absolute.")

    workspace_root = normalize_path(expanded)
    if not workspace_root.exists():
        raise AgentRuntimeConfigError(
            f"workspace_root does not exist: {workspace_root}"
        )
    if not workspace_root.is_dir():
        raise AgentRuntimeConfigError(
            f"workspace_root is not a directory: {workspace_root}"
        )
    link = PermissionManager._find_link_component(str(workspace_root))
    if link is not None:
        raise AgentRuntimeConfigError(
            "workspace_root cannot traverse a symbolic link or junction: "
            f"{link}"
        )

    if control_plane_root is None:
        protected = (
            normalize_path(str(config_file.parent)),
            normalize_path(str(AUTH_DATA_DIR)),
            normalize_path(str(CONTROL_CENTER_DATA_DIR)),
            normalize_path(str(AGENT_RUNTIME_DATA_DIR)),
        )
    else:
        root = normalize_path(str(control_plane_root))
        protected = (
            normalize_path(str(config_file.parent)),
            root / "data" / "auth",
            root / "data" / "control_center",
            root / "data" / "agent_runtime",
        )

    for protected_path in protected:
        if (
            PermissionManager._is_within(workspace_root, protected_path)
            or PermissionManager._is_within(protected_path, workspace_root)
        ):
            raise AgentRuntimeConfigError(
                "workspace_root overlaps a protected control-plane path: "
                f"{protected_path}"
            )

    return AgentRuntimeConfig(
        version=version,
        config_path=config_file,
        workspace_root=workspace_root,
    )
