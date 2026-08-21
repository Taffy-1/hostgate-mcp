from datetime import date, datetime, time, timedelta
from decimal import Decimal
import csv
import math
from typing import Any


def make_unique_headers(
    values: list[Any] | tuple[Any, ...],
) -> list[str]:
    """
    Convert raw table headers into unique, non-empty strings.

    Examples:
        ["name", "name", None]
        ->
        ["name", "name__2", "column_3"]
    """

    headers: list[str] = []
    counts: dict[str, int] = {}

    for index, value in enumerate(values, start=1):

        if value is None:
            base = f"column_{index}"
        else:
            base = str(value).strip()

            if not base:
                base = f"column_{index}"

        count = counts.get(base, 0) + 1
        counts[base] = count

        if count == 1:
            header = base
        else:
            header = f"{base}__{count}"

        headers.append(header)

    return headers


def parse_columns(columns: str) -> list[str]:
    """
    Parse a comma-separated column specification.

    CSV quoting rules are supported.

    Examples:
        "name,auc,aupr"

        '"Last, First",score'
    """

    if not columns.strip():
        return []

    reader = csv.reader([columns])

    parsed = next(reader, [])

    return [
        item.strip()
        for item in parsed
        if item.strip()
    ]


def resolve_columns(
    headers: list[str],
    requested: list[str],
) -> tuple[list[int], list[str]]:
    """
    Resolve requested column names into column indexes.
    """

    if not requested:
        return list(range(len(headers))), headers.copy()

    index_map = {
        name: index
        for index, name in enumerate(headers)
    }

    missing = [
        name
        for name in requested
        if name not in index_map
    ]

    if missing:
        raise ValueError(
            "Columns not found: "
            + ", ".join(missing)
        )

    indexes = [
        index_map[name]
        for name in requested
    ]

    return indexes, requested.copy()


def json_safe_value(value: Any) -> Any:
    """
    Convert common spreadsheet values into JSON-safe values.
    """

    if value is None:
        return None

    if isinstance(value, (str, bool, int)):
        return value

    if isinstance(value, float):

        if math.isnan(value) or math.isinf(value):
            return None

        return value

    if isinstance(value, datetime):
        return value.isoformat()

    if isinstance(value, date):
        return value.isoformat()

    if isinstance(value, time):
        return value.isoformat()

    if isinstance(value, timedelta):
        return str(value)

    if isinstance(value, Decimal):
        return str(value)

    return str(value)


def build_record(
    headers: list[str],
    indexes: list[int],
    row: list[Any] | tuple[Any, ...],
) -> dict:
    """
    Build one JSON-safe table record.
    """

    record = {}

    for index in indexes:

        value = (
            row[index]
            if index < len(row)
            else None
        )

        record[headers[index]] = json_safe_value(
            value
        )

    return record
