from core.annotations import READ_ONLY
from core.permissions import PermissionManager
from core.filesystem import normalize_path, parse_excluded_dirs, is_probably_binary
from tools.__permissions import authorize_read
import os
from pathlib import Path
import fnmatch


def search_files(
    permissions: PermissionManager,
    path: str,
    pattern: str = "*",
    recursive: bool = True,
    max_results: int = 200,
    exclude_dirs: str = "",
) -> dict:
    """
    Search files by filename pattern.

    Examples:
        *.py
        train*.py
        *.csv
        model*
    """

    root, error = authorize_read(
        permissions,
        path,
    )

    if error:
        return error

    assert root is not None

    root = normalize_path(path)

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

    max_results = max(
        1,
        min(max_results, 5000),
    )

    excluded = parse_excluded_dirs(exclude_dirs)

    results = []

    if recursive:

        for current, dirs, files in os.walk(
            root,
            followlinks=False,
        ):

            dirs[:] = [
                d
                for d in dirs
                if d not in excluded
            ]

            current_path = Path(current)

            for filename in files:

                file = current_path / filename

                if not permissions.can_read(
                    str(file)
                ):
                    continue

                if fnmatch.fnmatch(
                    filename,
                    pattern,
                ):

                    full_path = (
                        current_path / filename
                    )

                    results.append(
                        str(full_path)
                    )

                    if (
                        len(results)
                        >= max_results
                    ):
                        return {
                            "ok": True,
                            "root": str(root),
                            "pattern": pattern,
                            "results": results,
                            "count": len(results),
                            "truncated": True,
                        }

    else:

        for item in root.iterdir():

            if not permissions.can_read(
                str(item)
            ):
                continue

            if (
                item.is_file()
                and fnmatch.fnmatch(
                    item.name,
                    pattern,
                )
            ):
                results.append(str(item))

                if len(results) >= max_results:
                    break

    return {
        "ok": True,
        "root": str(root),
        "pattern": pattern,
        "results": results,
        "count": len(results),
        "truncated": (
            len(results) >= max_results
        ),
    }



def search_text(
    permissions: PermissionManager,
    path: str,
    query: str,
    file_pattern: str = "*",
    case_sensitive: bool = False,
    max_results: int = 100,
    max_file_size_mb: int = 5,
    exclude_dirs: str = "",
) -> dict:
    """
    Search text inside files.

    Args:
        path:
            Directory to search.

        query:
            Text to find.

        file_pattern:
            Filename filter such as *.py or *.txt.

        case_sensitive:
            Whether matching is case-sensitive.

        max_results:
            Maximum number of matching lines returned.

        max_file_size_mb:
            Skip files larger than this size.

        exclude_dirs:
            Optional comma-separated directory names to skip.
    """

    root = normalize_path(path)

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

    if not query:
        return {
            "ok": False,
            "error": "query cannot be empty.",
        }

    max_results = max(
        1,
        min(max_results, 2000),
    )

    max_file_size = (
        max(1, max_file_size_mb)
        * 1024
        * 1024
    )

    excluded = parse_excluded_dirs(exclude_dirs)

    needle = (
        query
        if case_sensitive
        else query.lower()
    )

    results = []

    scanned_files = 0
    skipped_files = 0

    for current, dirs, files in os.walk(
        root,
        followlinks=False,
    ):

        dirs[:] = [
            d
            for d in dirs
            if d not in excluded
        ]

        current_path = Path(current)

        for filename in files:

            file = current_path / filename

            if not permissions.can_read(
                str(file)
            ):
                continue

            if not fnmatch.fnmatch(
                filename,
                file_pattern,
            ):
                continue

            file = current_path / filename

            if not permissions.can_read(
                str(file)
            ):
                continue

            try:

                if file.stat().st_size > max_file_size:
                    skipped_files += 1
                    continue

                if is_probably_binary(file):
                    skipped_files += 1
                    continue

                scanned_files += 1

                with file.open(
                    "r",
                    encoding="utf-8",
                    errors="replace",
                ) as f:

                    for line_number, line in enumerate(
                        f,
                        start=1,
                    ):

                        haystack = (
                            line
                            if case_sensitive
                            else line.lower()
                        )

                        if needle in haystack:

                            results.append(
                                {
                                    "path": str(file),
                                    "line": line_number,
                                    "text": line.rstrip()[
                                        :1000
                                    ],
                                }
                            )

                            if (
                                len(results)
                                >= max_results
                            ):
                                return {
                                    "ok": True,
                                    "query": query,
                                    "results": results,
                                    "count": len(results),
                                    "scanned_files":
                                        scanned_files,
                                    "skipped_files":
                                        skipped_files,
                                    "truncated": True,
                                }

            except (
                OSError,
                UnicodeError,
            ):
                skipped_files += 1
                continue

    return {
        "ok": True,
        "query": query,
        "results": results,
        "count": len(results),
        "scanned_files": scanned_files,
        "skipped_files": skipped_files,
        "truncated": False,
    }


def register_search_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _search_files(
        path: str,
        pattern: str = "*",
        recursive: bool = True,
        max_results: int = 200,
        exclude_dirs: str = "",
    ) -> dict:

        return search_files(
            permissions,
            path,
            pattern,
            recursive,
            max_results,
            exclude_dirs,
        )

    _search_files.__name__ = (
        "search_files"
    )

    mcp.tool(
        annotations=READ_ONLY
    )(_search_files)


    def _search_text(
        path: str,
        query: str,
        file_pattern: str = "*",
        case_sensitive: bool = False,
        max_results: int = 100,
        max_file_size_mb: int = 5,
        exclude_dirs: str = "",
    ) -> dict:

        return search_text(
            permissions,
            path,
            query,
            file_pattern,
            case_sensitive,
            max_results,
            max_file_size_mb,
            exclude_dirs,
        )

    _search_text.__name__ = (
        "search_text"
    )

    mcp.tool(
        annotations=READ_ONLY
    )(_search_text)
