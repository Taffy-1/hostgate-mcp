from core.annotations import READ_ONLY
from core.permissions import PermissionManager
from core.filesystem import normalize_path, format_mtime, parse_excluded_dirs, is_probably_binary
from tools.__permissions import authorize_read
from pathlib import Path
import string
import os

def list_roots(
        permissions: PermissionManager,
) -> list[str]:
    """
    List available local filesystem roots/drives.

    On Windows this returns drives such as C:\\ and D:\\.
    """


    return [
        str(root)
        for root in permissions.read_roots
        if permissions.can_read(str(root))
    ]

    return ["/"]


def list_directory(
    permissions: PermissionManager,
    path: str,
    recursive: bool = False,
    max_depth: int = 2,
    max_entries: int = 500,
    exclude_dirs: str = "",
) -> dict:
    """
    List files and directories under a local directory.

    Args:
        path:
            Directory to inspect.

        recursive:
            If false, only list direct children.
            If true, recursively inspect subdirectories.

        max_depth:
            Maximum recursion depth when recursive is true.

        max_entries:
            Maximum number of entries returned.

        exclude_dirs:
            Optional comma-separated directory names to skip.
    """

    root, error = authorize_read(
        permissions,
        path,
    )

    if error:
        return error

    assert root is not None

    if not root.exists():
        return {
            "ok": False,
            "error": f"Path does not exist: {root}",
        }

    if not root.is_dir():
        return {
            "ok": False,
            "error": f"Not a directory: {root}",
        }

    max_depth = max(0, min(max_depth, 20))
    max_entries = max(1, min(max_entries, 5000))

    excluded = parse_excluded_dirs(exclude_dirs)

    entries = []

    if not recursive:

        try:
            children = sorted(
                root.iterdir(),
                key=lambda p: (
                    not p.is_dir(),
                    p.name.lower(),
                ),
            )

            for item in children[:max_entries]:

                if not permissions.can_read(
                    str(item)
                ):
                    continue

                try:
                    stat = item.stat()

                    entries.append(
                        {
                            "name": item.name,
                            "path": str(item),
                            "type": (
                                "directory"
                                if item.is_dir()
                                else "file"
                            ),
                            "size": (
                                stat.st_size
                                if item.is_file()
                                else None
                            ),
                            "modified": format_mtime(
                                stat.st_mtime
                            ),
                        }
                    )

                except OSError as exc:
                    entries.append(
                        {
                            "name": item.name,
                            "path": str(item),
                            "type": "unknown",
                            "error": str(exc),
                        }
                    )

        except OSError as exc:
            return {
                "ok": False,
                "error": str(exc),
            }

    else:

        root_depth = len(root.parts)

        for current, dirs, files in os.walk(
            root,
            followlinks=False,
        ):

            current_path = Path(current)

            depth = (
                len(current_path.parts)
                - root_depth
            )

            dirs[:] = [
                d
                for d in dirs
                if d not in excluded
            ]

            if depth >= max_depth:
                dirs[:] = []

            for dirname in dirs:

                p = current_path / dirname

                entries.append(
                    {
                        "name": dirname,
                        "path": str(p),
                        "type": "directory",
                    }
                )

                if len(entries) >= max_entries:
                    return {
                        "ok": True,
                        "root": str(root),
                        "entries": entries,
                        "truncated": True,
                    }

            for filename in files:

                file = current_path / filename
                if not permissions.can_read(
                    str(file)
                ):
                    continue

                p = current_path / filename

                try:
                    stat = p.stat()

                    entries.append(
                        {
                            "name": filename,
                            "path": str(p),
                            "type": "file",
                            "size": stat.st_size,
                            "modified": format_mtime(
                                stat.st_mtime
                            ),
                        }
                    )

                except OSError:
                    entries.append(
                        {
                            "name": filename,
                            "path": str(p),
                            "type": "file",
                        }
                    )

                if len(entries) >= max_entries:
                    return {
                        "ok": True,
                        "root": str(root),
                        "entries": entries,
                        "truncated": True,
                    }

    return {
        "ok": True,
        "root": str(root),
        "entries": entries,
        "count": len(entries),
        "truncated": False,
    }


def file_info(path: str) -> dict:
    """
    Get metadata for a local file or directory.
    """

    target = normalize_path(path)

    if not target.exists():
        return {
            "ok": False,
            "error": f"Path does not exist: {target}",
        }

    try:
        stat = target.stat()

        return {
            "ok": True,
            "path": str(target),
            "name": target.name,
            "type": (
                "directory"
                if target.is_dir()
                else "file"
            ),
            "size": (
                stat.st_size
                if target.is_file()
                else None
            ),
            "modified": format_mtime(stat.st_mtime),
            "created": format_mtime(stat.st_ctime),
            "suffix": (
                target.suffix
                if target.is_file()
                else None
            ),
            "is_symlink": target.is_symlink(),
        }

    except OSError as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


def register_navigation_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _list_roots() -> list[str]:
        return list_roots(
            permissions
        )

    _list_roots.__name__ = "list_roots"

    mcp.tool(
        annotations=READ_ONLY
    )(_list_roots)


    def _list_directory(
        path: str,
        recursive: bool = False,
        max_depth: int = 2,
        max_entries: int = 500,
        exclude_dirs: str = "",
    ) -> dict:

        return list_directory(
            permissions,
            path,
            recursive,
            max_depth,
            max_entries,
            exclude_dirs,
        )

    _list_directory.__name__ = (
        "list_directory"
    )

    mcp.tool(
        annotations=READ_ONLY
    )(_list_directory)


    def _file_info(
        path: str,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        assert resolved is not None

        return file_info(
            str(resolved)
        )

    _file_info.__name__ = "file_info"

    mcp.tool(
        annotations=READ_ONLY
    )(_file_info)
