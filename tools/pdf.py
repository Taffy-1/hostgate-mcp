from core.annotations import READ_ONLY
from core.pdf import (
    extract_page_text,
    pdf_metadata_to_dict,
    validate_pdf_file,
)
from core.permissions import PermissionManager
from tools.__permissions import authorize_read
from pypdf import PdfReader
from pypdf.errors import PdfReadError


# ============================================================
# PDF inspection
# ============================================================


def inspect_pdf(
    path: str,
) -> dict:
    """
    Inspect PDF structure and metadata without extracting
    document text.
    """

    file, error = validate_pdf_file(path)

    if error:
        return error

    assert file is not None

    try:

        with file.open("rb") as f:

            reader = PdfReader(
                f,
                strict=False,
            )

            encrypted = reader.is_encrypted

            # Encrypted PDFs are intentionally not
            # decrypted in the current version.
            if encrypted:

                return {
                    "ok": True,
                    "path": str(file),
                    "size": file.stat().st_size,
                    "encrypted": True,
                    "page_count": None,
                    "metadata": {},
                    "text_accessible": False,
                }

            metadata = pdf_metadata_to_dict(
                reader.metadata
            )

            return {
                "ok": True,
                "path": str(file),
                "size": file.stat().st_size,
                "encrypted": False,
                "page_count": len(reader.pages),
                "metadata": metadata,
                "text_accessible": True,
            }

    except (
        PdfReadError,
        OSError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to inspect PDF: {exc}"
            ),
        }


# ============================================================
# PDF search
# ============================================================


def search_pdf_text(
    path: str,
    query: str,
    start_page: int = 1,
    end_page: int = 0,
    case_sensitive: bool = False,
    max_pages: int = 100,
    max_results: int = 20,
    max_snippets_per_page: int = 3,
    max_content_stream_mb: int = 20,
) -> dict:
    """
    Search text inside a bounded range of PDF pages.

    Page numbering is 1-based.

    Results are grouped by matching page rather than by every
    individual occurrence.
    """

    file, error = validate_pdf_file(path)

    if error:
        return error

    assert file is not None

    if not query:
        return {
            "ok": False,
            "error": "query cannot be empty.",
        }

    start_page = max(1, start_page)

    max_pages = max(
        1,
        min(max_pages, 500),
    )

    max_results = max(
        1,
        min(max_results, 100),
    )

    max_snippets_per_page = max(
        1,
        min(max_snippets_per_page, 10),
    )

    try:

        with file.open("rb") as f:

            reader = PdfReader(
                f,
                strict=False,
            )

            if reader.is_encrypted:

                return {
                    "ok": False,
                    "error": (
                        "Encrypted PDF is not supported "
                        "for text search."
                    ),
                }

            page_count = len(reader.pages)

            if start_page > page_count:

                return {
                    "ok": False,
                    "error": (
                        f"start_page exceeds PDF page "
                        f"count ({page_count})."
                    ),
                }

            if end_page <= 0:
                requested_end = page_count
            else:
                requested_end = min(
                    end_page,
                    page_count,
                )

            if requested_end < start_page:

                return {
                    "ok": False,
                    "error": (
                        "end_page must be greater than "
                        "or equal to start_page."
                    ),
                }

            actual_end = min(
                requested_end,
                start_page + max_pages - 1,
            )

            needle = (
                query
                if case_sensitive
                else query.lower()
            )

            results = []

            scanned_pages = 0
            skipped_pages = 0

            stopped_early = False

            for page_number in range(
                start_page,
                actual_end + 1,
            ):

                page = reader.pages[
                    page_number - 1
                ]

                text, extraction_error = (
                    extract_page_text(
                        page,
                        extraction_mode="plain",
                        max_content_stream_mb=(
                            max_content_stream_mb
                        ),
                    )
                )

                if extraction_error is not None:

                    skipped_pages += 1
                    continue

                scanned_pages += 1

                if not text:
                    continue

                snippets = []
                match_count = 0

                for line in text.splitlines():

                    haystack = (
                        line
                        if case_sensitive
                        else line.lower()
                    )

                    occurrences = haystack.count(
                        needle
                    )

                    if occurrences <= 0:
                        continue

                    match_count += occurrences

                    if (
                        len(snippets)
                        < max_snippets_per_page
                    ):

                        cleaned = line.strip()

                        if len(cleaned) > 500:
                            cleaned = (
                                cleaned[:500] + "..."
                            )

                        snippets.append(cleaned)

                if match_count > 0:

                    results.append(
                        {
                            "page": page_number,
                            "match_count": match_count,
                            "snippets": snippets,
                        }
                    )

                    if len(results) >= max_results:
                        stopped_early = True
                        break

            last_scanned_page = (
                page_number
                if (
                    scanned_pages
                    + skipped_pages
                ) > 0
                else start_page - 1
            )

            has_more = (
                stopped_early
                or last_scanned_page < requested_end
            )

            next_start_page = (
                last_scanned_page + 1
                if has_more
                else None
            )

            return {
                "ok": True,
                "path": str(file),
                "query": query,
                "start_page": start_page,
                "end_page": last_scanned_page,
                "page_count": page_count,
                "results": results,
                "matching_pages": len(results),
                "scanned_pages": scanned_pages,
                "skipped_pages": skipped_pages,
                "has_more": has_more,
                "next_start_page":
                    next_start_page,
            }

    except (
        PdfReadError,
        OSError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to search PDF: {exc}"
            ),
        }


# ============================================================
# PDF page reading
# ============================================================


def read_pdf_page(
    path: str,
    page: int,
    start_char: int = 0,
    max_chars: int = 50000,
    extraction_mode: str = "plain",
    max_content_stream_mb: int = 20,
) -> dict:
    """
    Read text from one PDF page.

    Page numbering is 1-based.

    start_char allows continuation inside a very large page.
    """

    file, error = validate_pdf_file(path)

    if error:
        return error

    assert file is not None

    page = max(1, page)

    start_char = max(
        0,
        start_char,
    )

    max_chars = max(
        1000,
        min(max_chars, 200000),
    )

    try:

        with file.open("rb") as f:

            reader = PdfReader(
                f,
                strict=False,
            )

            if reader.is_encrypted:

                return {
                    "ok": False,
                    "error": (
                        "Encrypted PDF is not supported "
                        "for text extraction."
                    ),
                }

            page_count = len(reader.pages)

            if page > page_count:

                return {
                    "ok": False,
                    "error": (
                        f"Page {page} exceeds PDF "
                        f"page count ({page_count})."
                    ),
                }

            page_object = reader.pages[
                page - 1
            ]

            text, extraction_error = (
                extract_page_text(
                    page_object,
                    extraction_mode=(
                        extraction_mode
                    ),
                    max_content_stream_mb=(
                        max_content_stream_mb
                    ),
                )
            )

            if extraction_error is not None:

                return {
                    "ok": False,
                    "error": (
                        "Unable to extract PDF page "
                        f"{page}: "
                        f"{extraction_error}"
                    ),
                }

            assert text is not None

            total_chars = len(text)

            if start_char > total_chars:

                return {
                    "ok": False,
                    "error": (
                        f"start_char exceeds page text "
                        f"length ({total_chars})."
                    ),
                }

            end_char = min(
                start_char + max_chars,
                total_chars,
            )

            content = text[
                start_char:end_char
            ]

            has_more = (
                end_char < total_chars
            )

            next_start_char = (
                end_char
                if has_more
                else None
            )

            # Useful signal for scanned/image-only PDFs.
            text_available = bool(
                text.strip()
            )

            return {
                "ok": True,
                "path": str(file),
                "page": page,
                "page_count": page_count,
                "start_char": start_char,
                "end_char": end_char,
                "content": content,
                "characters": len(content),
                "total_page_characters":
                    total_chars,
                "text_available":
                    text_available,
                "has_more": has_more,
                "next_start_char":
                    next_start_char,
                "extraction_mode":
                    extraction_mode,
            }

    except (
        PdfReadError,
        OSError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to read PDF: {exc}"
            ),
        }


# ============================================================
# MCP registration
# ============================================================


def register_pdf_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _inspect_pdf(
        path: str,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return inspect_pdf(
            str(resolved)
        )

    _inspect_pdf.__name__ = "inspect_pdf"


    def _search_pdf_text(
        path: str,
        query: str,
        start_page: int = 1,
        end_page: int = 0,
        case_sensitive: bool = False,
        max_pages: int = 100,
        max_results: int = 20,
        max_snippets_per_page: int = 3,
        max_content_stream_mb: int = 20,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return search_pdf_text(
            str(resolved),
            query,
            start_page,
            end_page,
            case_sensitive,
            max_pages,
            max_results,
            max_snippets_per_page,
            max_content_stream_mb,
        )

    _search_pdf_text.__name__ = (
        "search_pdf_text"
    )


    def _read_pdf_page(
        path: str,
        page: int,
        start_char: int = 0,
        max_chars: int = 50000,
        extraction_mode: str = "plain",
        max_content_stream_mb: int = 20,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return read_pdf_page(
            str(resolved),
            page,
            start_char,
            max_chars,
            extraction_mode,
            max_content_stream_mb,
        )

    _read_pdf_page.__name__ = (
        "read_pdf_page"
    )


    mcp.tool(
        annotations=READ_ONLY
    )(_inspect_pdf)

    mcp.tool(
        annotations=READ_ONLY
    )(_search_pdf_text)

    mcp.tool(
        annotations=READ_ONLY
    )(_read_pdf_page)
