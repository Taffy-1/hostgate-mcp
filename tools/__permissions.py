from pathlib import Path

from core.permissions import PermissionManager


def authorize_read(
    permissions: PermissionManager,
    path: str,
) -> tuple[Path | None, dict | None]:
    """
    Check read permission for one path.

    Returns:
        (resolved_path, None)
        or
        (None, error_dict)
    """

    decision = permissions.check_read(path)

    if not decision.allowed:
        return None, {
            "ok": False,
            "error": (
                "Read permission denied: "
                f"{decision.reason}"
            ),
        }

    return (
        Path(decision.resolved_path),
        None,
    )


def require_read(
    permissions: PermissionManager,
    path: str,
) -> Path:
    """
    Require read permission and return resolved path.

    Intended for tools such as read_image whose successful
    result is not a normal dict.
    """

    return permissions.require_read(path)
