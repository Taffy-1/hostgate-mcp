from core.annotations import READ_ONLY
from core.permissions import PermissionManager
from tools.__permissions import authorize_read
from core.filesystem import (
    normalize_path,
    is_probably_binary,
)


def read_file(
    path: str,
    start_line: int = 1,
    end_line: int = 0,
    max_chars: int = 100000,
    encoding: str = "utf-8",
) -> dict:

    file = normalize_path(path)

    if not file.exists():
        return {
            "ok": False,
            "error": f"File does not exist: {file}",
        }

    if not file.is_file():
        return {
            "ok": False,
            "error": f"Not a file: {file}",
        }

    if is_probably_binary(file):
        return {
            "ok": False,
            "error": "File appears to be binary.",
        }

    start_line = max(1, start_line)

    if end_line > 0 and end_line < start_line:
        return {
            "ok": False,
            "error": (
                "end_line must be greater than "
                "or equal to start_line."
            ),
        }

    max_chars = max(
        1000,
        min(max_chars, 500000),
    )

    output = []
    char_count = 0
    last_line = start_line - 1
    truncated = False

    try:

        with file.open(
            "r",
            encoding=encoding,
            errors="replace",
        ) as f:

            for line_number, line in enumerate(
                f,
                start=1,
            ):

                if line_number < start_line:
                    continue

                if (
                    end_line > 0
                    and line_number > end_line
                ):
                    break

                if (
                    char_count + len(line)
                    > max_chars
                ):
                    remaining = (
                        max_chars - char_count
                    )

                    if remaining > 0:
                        output.append(
                            line[:remaining]
                        )

                    truncated = True
                    last_line = line_number
                    break

                output.append(line)

                char_count += len(line)
                last_line = line_number

    except LookupError:
        return {
            "ok": False,
            "error": (
                f"Unknown encoding: {encoding}"
            ),
        }

    except OSError as exc:
        return {
            "ok": False,
            "error": str(exc),
        }

    return {
        "ok": True,
        "path": str(file),
        "start_line": start_line,
        "end_line": last_line,
        "content": "".join(output),
        "characters": char_count,
        "truncated": truncated,
        "next_start_line": (
            last_line + 1
            if truncated
            else None
        ),
    }


def register_text_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _read_file(
        path: str,
        start_line: int = 1,
        end_line: int = 0,
        max_chars: int = 100000,
        encoding: str = "utf-8",
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        assert resolved is not None

        return read_file(
            str(resolved),
            start_line,
            end_line,
            max_chars,
            encoding,
        )

    _read_file.__name__ = "read_file"
    _read_file.__doc__ = read_file.__doc__

    mcp.tool(
        annotations=READ_ONLY
    )(_read_file)
