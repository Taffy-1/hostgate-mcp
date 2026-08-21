from pathlib import Path
from datetime import datetime
from core.constants import DEFAULT_EXCLUDED_DIRS

def normalize_path(path: str) -> Path:
    return Path(path).expanduser().resolve()

def parse_excluded_dirs(exclude_dirs: str) -> set[str]:
    """
    Convert comma-separated excluded directory names to a set.
    """
    result = set(DEFAULT_EXCLUDED_DIRS)

    if exclude_dirs.strip():
        result.update(
            item.strip()
            for item in exclude_dirs.split(",")
            if item.strip()
        )

    return result

def is_probably_binary(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            chunk = f.read(4096)

        return b"\x00" in chunk

    except OSError:
        return True


def format_mtime(timestamp: float) -> str:
    return (
        datetime.fromtimestamp(timestamp)
        .astimezone()
        .isoformat(timespec="seconds")
    )
