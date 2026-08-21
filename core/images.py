from pathlib import Path
from typing import Any

from PIL import Image as PILImage
from PIL import UnidentifiedImageError

from core.filesystem import normalize_path


SUPPORTED_IMAGE_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
}


def validate_image_file(
    path: str,
) -> tuple[Path | None, dict | None]:
    """
    Validate a local image path.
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

    if file.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
        return None, {
            "ok": False,
            "error": (
                "Unsupported image format: "
                f"{file.suffix}"
            ),
        }

    return file, None


def json_safe_metadata(
    value: Any,
) -> Any:
    """
    Convert image metadata to JSON-safe values.
    """

    if value is None:
        return None

    if isinstance(
        value,
        (str, int, float, bool),
    ):
        return value

    if isinstance(value, bytes):
        return f"<{len(value)} bytes>"

    if isinstance(value, (list, tuple)):
        return [
            json_safe_metadata(item)
            for item in value
        ]

    if isinstance(value, dict):
        return {
            str(key): json_safe_metadata(val)
            for key, val in value.items()
        }

    return str(value)


def get_limited_exif(
    image: PILImage.Image,
    max_entries: int = 30,
) -> dict:
    """
    Return a bounded subset of EXIF metadata.
    """

    try:
        exif = image.getexif()
    except Exception:
        return {}

    if not exif:
        return {}

    result = {}

    for index, (key, value) in enumerate(
        exif.items()
    ):
        if index >= max_entries:
            break

        result[str(key)] = json_safe_metadata(
            value
        )

    return result
