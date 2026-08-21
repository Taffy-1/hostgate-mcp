from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
from typing import Any


APP_DIR_NAME = "HostGateMCP"
SETTINGS_FILE_NAME = "control_center.json"


def settings_path() -> Path:
    override = os.environ.get("HOSTGATE_MCP_CONTROL_CENTER_SETTINGS")
    if override:
        return Path(override).expanduser().absolute()

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        root = Path(local_app_data)
    else:
        root = Path.home() / ".local" / "share"
    return root / APP_DIR_NAME / SETTINGS_FILE_NAME


def load_preferences() -> dict[str, Any]:
    path = settings_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return raw if isinstance(raw, dict) else {}


def save_preferences(values: dict[str, Any]) -> Path:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(values, ensure_ascii=False, indent=2) + "\n"

    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, path)
    except Exception:
        temp_path.unlink(missing_ok=True)
        raise
    return path


def update_preference(key: str, value: Any) -> Path:
    values = load_preferences()
    values[key] = value
    return save_preferences(values)
