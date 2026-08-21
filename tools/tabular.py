from core.annotations import READ_ONLY
from core.filesystem import normalize_path
from core.tabular import (
    build_record,
    json_safe_value,
    make_unique_headers,
    parse_columns,
    resolve_columns,
)
from core.permissions import PermissionManager
from tools.__permissions import authorize_read
import csv
import json
from itertools import chain, islice
from pathlib import Path
from zipfile import BadZipFile

try:
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    OPENPYXL_AVAILABLE = True
except ModuleNotFoundError:
    load_workbook = None
    OPENPYXL_AVAILABLE = False

    class InvalidFileException(Exception):
        pass


EXCEL_SUFFIXES = {
    ".xlsx",
    ".xlsm",
    ".xltx",
    ".xltm",
}


# ============================================================
# Common validation
# ============================================================


def _validate_file(
    path: str,
) -> tuple[Path | None, dict | None]:

    file = normalize_path(path)

    if not file.exists():
        return None, {
            "ok": False,
            "error": f"File does not exist: {file}",
        }

    if not file.is_file():
        return None, {
            "ok": False,
            "error": f"Not a file: {file}",
        }

    return file, None


def _validate_excel_file(
    path: str,
) -> tuple[Path | None, dict | None]:

    file, error = _validate_file(path)

    if error:
        return None, error

    assert file is not None

    if file.suffix.lower() not in EXCEL_SUFFIXES:
        return None, {
            "ok": False,
            "error": (
                "Unsupported Excel format: "
                f"{file.suffix}"
            ),
        }

    return file, None


# ============================================================
# CSV
# ============================================================


def read_csv(
    path: str,
    start_row: int = 1,
    max_rows: int = 50,
    columns: str = "",
    delimiter: str = ",",
    encoding: str = "utf-8-sig",
    has_header: bool = True,
    max_chars: int = 100000,
) -> dict:
    """
    Read a bounded range from a CSV file.

    start_row is 1-based and refers to data rows,
    excluding the header when has_header is true.

    columns is a comma-separated list of column names.
    """

    file, error = _validate_file(path)

    if error:
        return error

    assert file is not None

    if len(delimiter) != 1:
        return {
            "ok": False,
            "error": (
                "delimiter must contain exactly "
                "one character."
            ),
        }

    start_row = max(1, start_row)
    max_rows = max(1, min(max_rows, 500))
    max_chars = max(
        1000,
        min(max_chars, 500000),
    )

    requested_columns = parse_columns(columns)

    try:

        with file.open(
            "r",
            encoding=encoding,
            newline="",
        ) as f:

            reader = csv.reader(
                f,
                delimiter=delimiter,
            )

            # ----------------------------------------
            # Header
            # ----------------------------------------

            if has_header:

                raw_header = next(reader, None)

                if raw_header is None:
                    return {
                        "ok": True,
                        "path": str(file),
                        "columns": [],
                        "selected_columns": [],
                        "records": [],
                        "start_row": start_row,
                        "returned_rows": 0,
                        "has_more": False,
                        "next_start_row": None,
                    }

                headers = make_unique_headers(
                    raw_header
                )

                data_iterator = reader

            else:

                first_row = next(reader, None)

                if first_row is None:
                    return {
                        "ok": True,
                        "path": str(file),
                        "columns": [],
                        "selected_columns": [],
                        "records": [],
                        "start_row": start_row,
                        "returned_rows": 0,
                        "has_more": False,
                        "next_start_row": None,
                    }

                headers = [
                    f"column_{index}"
                    for index in range(
                        1,
                        len(first_row) + 1,
                    )
                ]

                data_iterator = chain(
                    [first_row],
                    reader,
                )

            try:
                indexes, selected_headers = (
                    resolve_columns(
                        headers,
                        requested_columns,
                    )
                )

            except ValueError as exc:
                return {
                    "ok": False,
                    "error": str(exc),
                    "available_columns": headers,
                }

            # ----------------------------------------
            # Skip to requested data row
            # ----------------------------------------

            rows = islice(
                data_iterator,
                start_row - 1,
                None,
            )

            records = []

            chars_used = 0
            consumed_rows = 0
            has_more = False

            # Read one extra row to determine
            # whether continuation is available.
            for row in islice(
                rows,
                max_rows + 1,
            ):

                if consumed_rows >= max_rows:
                    has_more = True
                    break

                record = build_record(
                    headers,
                    indexes,
                    row,
                )

                record_size = len(
                    json.dumps(
                        record,
                        ensure_ascii=False,
                        default=str,
                    )
                )

                if (
                    records
                    and chars_used + record_size
                    > max_chars
                ):
                    has_more = True
                    break

                if (
                    not records
                    and record_size > max_chars
                ):
                    return {
                        "ok": False,
                        "error": (
                            "A single CSV row exceeds "
                            "max_chars."
                        ),
                        "row": (
                            start_row
                            + consumed_rows
                        ),
                    }

                records.append(record)

                chars_used += record_size
                consumed_rows += 1

            next_start_row = (
                start_row + consumed_rows
                if has_more
                else None
            )

            return {
                "ok": True,
                "path": str(file),
                "columns": headers,
                "selected_columns":
                    selected_headers,
                "records": records,
                "start_row": start_row,
                "returned_rows": len(records),
                "characters": chars_used,
                "has_more": has_more,
                "next_start_row":
                    next_start_row,
            }

    except LookupError:
        return {
            "ok": False,
            "error": (
                f"Unknown encoding: {encoding}"
            ),
        }

    except UnicodeDecodeError as exc:
        return {
            "ok": False,
            "error": (
                "Unable to decode CSV with "
                f"encoding '{encoding}': {exc}"
            ),
        }

    except csv.Error as exc:
        return {
            "ok": False,
            "error": f"CSV parsing error: {exc}",
        }

    except OSError as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


# ============================================================
# Excel inspection
# ============================================================


def inspect_excel(
    path: str,
) -> dict:
    """
    Inspect workbook structure without reading table data.

    Returns sheet names and reported worksheet dimensions.
    """

    if not OPENPYXL_AVAILABLE:
        return {
            "ok": False,
            "error": "Excel support is not installed. Install HostGate MCP with the 'excel' extra.",
        }

    file, error = _validate_excel_file(path)

    if error:
        return error

    assert file is not None

    workbook = None

    try:

        workbook = load_workbook(
            filename=file,
            read_only=True,
            data_only=True,
            keep_links=False,
        )

        sheets = []

        for worksheet in workbook.worksheets:

            sheets.append(
                {
                    "name": worksheet.title,
                    "reported_rows":
                        worksheet.max_row,
                    "reported_columns":
                        worksheet.max_column,
                    "state":
                        worksheet.sheet_state,
                }
            )

        properties = workbook.properties

        return {
            "ok": True,
            "path": str(file),
            "sheet_count": len(sheets),
            "sheets": sheets,
            "metadata": {
                "title": properties.title,
                "creator": properties.creator,
                "created": (
                    properties.created.isoformat()
                    if properties.created
                    else None
                ),
                "modified": (
                    properties.modified.isoformat()
                    if properties.modified
                    else None
                ),
            },
        }

    except (
        InvalidFileException,
        BadZipFile,
        OSError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to inspect Excel file: "
                f"{exc}"
            ),
        }

    finally:

        if workbook is not None:
            workbook.close()


# ============================================================
# Excel reading
# ============================================================


def read_excel(
    path: str,
    sheet: str = "",
    start_row: int = 1,
    max_rows: int = 50,
    columns: str = "",
    header_row: int = 1,
    data_only: bool = True,
    max_chars: int = 100000,
) -> dict:
    """
    Read a bounded range from one Excel worksheet.

    start_row is 1-based and refers to data rows
    after header_row.

    sheet defaults to the first worksheet.

    header_row:
        1 = first worksheet row contains headers
        0 = worksheet has no header row

    columns is a comma-separated list of column names.
    """

    if not OPENPYXL_AVAILABLE:
        return {
            "ok": False,
            "error": "Excel support is not installed. Install HostGate MCP with the 'excel' extra.",
        }

    file, error = _validate_excel_file(path)

    if error:
        return error

    assert file is not None

    start_row = max(1, start_row)
    max_rows = max(1, min(max_rows, 500))
    header_row = max(0, header_row)

    max_chars = max(
        1000,
        min(max_chars, 500000),
    )

    requested_columns = parse_columns(columns)

    workbook = None

    try:

        workbook = load_workbook(
            filename=file,
            read_only=True,
            data_only=data_only,
            keep_links=False,
        )

        # ----------------------------------------
        # Select worksheet
        # ----------------------------------------

        if sheet:

            if sheet not in workbook.sheetnames:
                return {
                    "ok": False,
                    "error": (
                        f"Sheet not found: {sheet}"
                    ),
                    "available_sheets":
                        workbook.sheetnames,
                }

            worksheet = workbook[sheet]

        else:

            if not workbook.worksheets:
                return {
                    "ok": False,
                    "error": (
                        "Workbook contains "
                        "no worksheets."
                    ),
                }

            worksheet = workbook.worksheets[0]

        # ----------------------------------------
        # Determine headers
        # ----------------------------------------

        if header_row > 0:

            header_values = next(
                worksheet.iter_rows(
                    min_row=header_row,
                    max_row=header_row,
                    values_only=True,
                ),
                None,
            )

            if header_values is None:
                return {
                    "ok": True,
                    "path": str(file),
                    "sheet": worksheet.title,
                    "columns": [],
                    "selected_columns": [],
                    "records": [],
                    "start_row": start_row,
                    "returned_rows": 0,
                    "has_more": False,
                    "next_start_row": None,
                }

            headers = make_unique_headers(
                header_values
            )

            physical_start_row = (
                header_row + start_row
            )

        else:

            column_count = (
                worksheet.max_column or 0
            )

            headers = [
                f"column_{index}"
                for index in range(
                    1,
                    column_count + 1,
                )
            ]

            physical_start_row = start_row

        if not headers:
            return {
                "ok": True,
                "path": str(file),
                "sheet": worksheet.title,
                "columns": [],
                "selected_columns": [],
                "records": [],
                "start_row": start_row,
                "returned_rows": 0,
                "has_more": False,
                "next_start_row": None,
            }

        try:

            indexes, selected_headers = (
                resolve_columns(
                    headers,
                    requested_columns,
                )
            )

        except ValueError as exc:
            return {
                "ok": False,
                "error": str(exc),
                "available_columns": headers,
            }

        # ----------------------------------------
        # Restrict worksheet column range
        # ----------------------------------------

        min_selected = min(indexes)
        max_selected = max(indexes)

        min_col = min_selected + 1
        max_col = max_selected + 1

        relative_indexes = [
            index - min_selected
            for index in indexes
        ]

        # ----------------------------------------
        # Read bounded data
        # ----------------------------------------

        rows = worksheet.iter_rows(
            min_row=physical_start_row,
            min_col=min_col,
            max_col=max_col,
            values_only=True,
        )

        records = []

        chars_used = 0
        consumed_rows = 0
        has_more = False

        for row in islice(
            rows,
            max_rows + 1,
        ):

            if consumed_rows >= max_rows:
                has_more = True
                break

            # Because iter_rows was restricted to
            # min_col/max_col, rebuild a temporary
            # row aligned with selected headers.

            record = {}

            for output_name, relative_index in zip(
                selected_headers,
                relative_indexes,
            ):

                value = (
                    row[relative_index]
                    if relative_index < len(row)
                    else None
                )

                from core.tabular import (
                    json_safe_value,
                )

                record[output_name] = (
                    json_safe_value(value)
                )

            record_size = len(
                json.dumps(
                    record,
                    ensure_ascii=False,
                    default=str,
                )
            )

            if (
                records
                and chars_used + record_size
                > max_chars
            ):
                has_more = True
                break

            if (
                not records
                and record_size > max_chars
            ):
                return {
                    "ok": False,
                    "error": (
                        "A single Excel row exceeds "
                        "max_chars."
                    ),
                    "row": (
                        start_row
                        + consumed_rows
                    ),
                }

            records.append(record)

            chars_used += record_size
            consumed_rows += 1

        next_start_row = (
            start_row + consumed_rows
            if has_more
            else None
        )

        return {
            "ok": True,
            "path": str(file),
            "sheet": worksheet.title,
            "columns": headers,
            "selected_columns":
                selected_headers,
            "records": records,
            "start_row": start_row,
            "returned_rows": len(records),
            "characters": chars_used,
            "has_more": has_more,
            "next_start_row":
                next_start_row,
            "data_only": data_only,
        }

    except (
        InvalidFileException,
        BadZipFile,
        OSError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to read Excel file: "
                f"{exc}"
            ),
        }

    finally:

        if workbook is not None:
            workbook.close()


# ============================================================
# MCP registration
# ============================================================


def register_tabular_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _read_csv(
        path: str,
        start_row: int = 1,
        max_rows: int = 50,
        columns: str = "",
        delimiter: str = ",",
        encoding: str = "utf-8-sig",
        has_header: bool = True,
        max_chars: int = 100000,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        assert resolved is not None

        return read_csv(
            str(resolved),
            start_row,
            max_rows,
            columns,
            delimiter,
            encoding,
            has_header,
            max_chars,
        )

    _read_csv.__name__ = "read_csv"


    def _inspect_excel(
        path: str,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        assert resolved is not None

        return inspect_excel(
            str(resolved)
        )

    _inspect_excel.__name__ = (
        "inspect_excel"
    )


    def _read_excel(
        path: str,
        sheet: str = "",
        start_row: int = 1,
        max_rows: int = 50,
        columns: str = "",
        header_row: int = 1,
        data_only: bool = True,
        max_chars: int = 100000,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        assert resolved is not None

        return read_excel(
            str(resolved),
            sheet,
            start_row,
            max_rows,
            columns,
            header_row,
            data_only,
            max_chars,
        )

    _read_excel.__name__ = "read_excel"


    mcp.tool(
        annotations=READ_ONLY
    )(_read_csv)

    if OPENPYXL_AVAILABLE:
        mcp.tool(
            annotations=READ_ONLY
        )(_inspect_excel)

        mcp.tool(
            annotations=READ_ONLY
        )(_read_excel)
