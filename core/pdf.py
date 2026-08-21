from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from core.filesystem import normalize_path


PDF_SUFFIX = ".pdf"


def validate_pdf_file(
    path: str,
) -> tuple[Path | None, dict | None]:
    """
    Validate that path points to an existing PDF file.
    """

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

    if file.suffix.lower() != PDF_SUFFIX:
        return None, {
            "ok": False,
            "error": (
                f"Not a PDF file: {file.suffix}"
            ),
        }

    return file, None


def pdf_metadata_to_dict(
    metadata: Any,
) -> dict:
    """
    Convert pypdf metadata into JSON-safe values.
    """

    if metadata is None:
        return {}

    result = {}

    fields = {
        "title": "title",
        "author": "author",
        "subject": "subject",
        "creator": "creator",
        "producer": "producer",
        "creation_date": "creation_date",
        "modification_date": "modification_date",
    }

    for output_name, attribute in fields.items():

        try:
            value = getattr(
                metadata,
                attribute,
                None,
            )

            if value is None:
                result[output_name] = None

            elif hasattr(value, "isoformat"):
                result[output_name] = (
                    value.isoformat()
                )

            else:
                result[output_name] = str(
                    value
                )

        except Exception:
            result[output_name] = None

    return result


def extract_page_text(
    page,
    extraction_mode: str = "plain",
    max_content_stream_mb: int = 20,
) -> tuple[str | None, str | None]:
    """
    Extract text from one PDF page with a content-stream
    safety limit.

    Returns:
        (text, error)
    """

    if extraction_mode not in {
        "plain",
        "layout",
    }:
        return None, (
            "extraction_mode must be "
            "'plain' or 'layout'."
        )

    max_content_stream_mb = max(
        1,
        min(max_content_stream_mb, 100),
    )

    max_bytes = (
        max_content_stream_mb
        * 1024
        * 1024
    )

    try:

        contents = page.get_contents()

        if contents is not None:

            raw = contents.get_data()

            content_size = len(raw)

            del raw

            if content_size > max_bytes:
                return None, (
                    "Page content stream exceeds "
                    f"{max_content_stream_mb} MB."
                )

        text = page.extract_text(
            extraction_mode=extraction_mode
        )

        if text is None:
            text = ""

        return text, None

    except (
        PdfReadError,
        OSError,
        ValueError,
        TypeError,
    ) as exc:

        return None, str(exc)
