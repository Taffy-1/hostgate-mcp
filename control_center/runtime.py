from __future__ import annotations

import os
from pathlib import Path
import sys
from typing import Iterable

from control_center.preferences import load_preferences, update_preference


REQUIRED_PROJECT_PATHS = (
    Path("config") / "permissions.toml",
    Path("config") / "execution.toml",
    Path("server_http.py"),
    Path("scripts") / "start_mcp.ps1",
)


def is_project_root(path: str | Path) -> bool:
    candidate = Path(path).expanduser().absolute()
    return all((candidate / relative).is_file() for relative in REQUIRED_PROJECT_PATHS)


def resolve_project_root(explicit: str | Path | None = None) -> Path | None:
    for candidate in _candidate_roots(explicit):
        if is_project_root(candidate):
            return candidate.resolve()
    return None


def remember_project_root(path: str | Path) -> Path:
    root = Path(path).expanduser().resolve()
    if not is_project_root(root):
        raise ValueError(f"Not a HostGate MCP project root: {root}")
    update_preference("project_root", str(root))
    return root


def _candidate_roots(explicit: str | Path | None) -> Iterable[Path]:
    seen: set[str] = set()

    def emit(value: str | Path | None):
        if value is None:
            return
        try:
            path = Path(value).expanduser().absolute()
        except (TypeError, ValueError, OSError):
            return
        key = str(path).casefold()
        if key in seen:
            return
        seen.add(key)
        yield path

    yield from emit(explicit)
    yield from emit(os.environ.get("HOSTGATE_MCP_PROJECT_ROOT"))
    yield from emit(load_preferences().get("project_root"))

    anchors: list[Path] = [Path.cwd()]
    if getattr(sys, "frozen", False):
        anchors.append(Path(sys.executable).resolve().parent)
    else:
        anchors.append(Path(__file__).resolve().parents[1])

    for anchor in anchors:
        for candidate in (anchor, *anchor.parents):
            yield from emit(candidate)
