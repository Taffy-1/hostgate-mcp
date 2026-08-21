from io import BytesIO
import warnings
from core.permissions import PermissionManager
from tools.__permissions import (authorize_read, require_read)
from PIL import Image as PILImage
from PIL import ImageOps
from PIL import UnidentifiedImageError

from mcp.server.mcpserver import Image

from core.annotations import READ_ONLY
from core.images import (
    get_limited_exif,
    validate_image_file,
)


# ============================================================
# Image metadata
# ============================================================


def image_info(
    path: str,
    include_exif: bool = False,
    max_exif_entries: int = 30,
) -> dict:
    """
    Inspect an image without returning its pixel content.

    Returns format, dimensions, mode, animation information,
    and optionally a bounded subset of EXIF metadata.
    """

    file, error = validate_image_file(path)

    if error:
        return error

    assert file is not None

    max_exif_entries = max(
        0,
        min(max_exif_entries, 100),
    )

    try:

        # Treat Pillow's decompression warning as a real
        # tool error instead of silently continuing.
        with warnings.catch_warnings():

            warnings.simplefilter(
                "error",
                PILImage.DecompressionBombWarning,
            )

            with PILImage.open(file) as image:

                width, height = image.size

                frame_count = getattr(
                    image,
                    "n_frames",
                    1,
                )

                animated = bool(
                    getattr(
                        image,
                        "is_animated",
                        False,
                    )
                )

                exif = {}

                if include_exif:
                    exif = get_limited_exif(
                        image,
                        max_entries=(
                            max_exif_entries
                        ),
                    )

                return {
                    "ok": True,
                    "path": str(file),
                    "size_bytes":
                        file.stat().st_size,
                    "format": image.format,
                    "width": width,
                    "height": height,
                    "pixels": width * height,
                    "mode": image.mode,
                    "bands": list(
                        image.getbands()
                    ),
                    "animated": animated,
                    "frame_count":
                        frame_count,
                    "exif": exif,
                }

    except PILImage.DecompressionBombWarning:
        return {
            "ok": False,
            "error": (
                "Image exceeds safe pixel limits."
            ),
        }

    except PILImage.DecompressionBombError:
        return {
            "ok": False,
            "error": (
                "Image exceeds safe pixel limits."
            ),
        }

    except UnidentifiedImageError:
        return {
            "ok": False,
            "error": (
                "File could not be identified "
                "as a valid image."
            ),
        }

    except OSError as exc:
        return {
            "ok": False,
            "error": str(exc),
        }


# ============================================================
# Image reading
# ============================================================


def read_image(
    path: str,
    frame: int = 1,
    max_width: int = 1600,
    max_height: int = 1600,
    crop_x: int = -1,
    crop_y: int = -1,
    crop_width: int = 0,
    crop_height: int = 0,
    output_format: str = "png",
) -> Image:
    """
    Return an image to the MCP client.

    Images are bounded to max_width/max_height before being
    returned.

    Animated images support selecting one frame.

    Optional crop parameters allow reading only a region.

    frame is 1-based.

    Set crop_x and crop_y >= 0 together with positive
    crop_width and crop_height to select a region.
    """

    file, error = validate_image_file(path)

    if error:
        raise ValueError(
            error["error"]
        )

    assert file is not None

    frame = max(1, frame)

    max_width = max(
        64,
        min(max_width, 4096),
    )

    max_height = max(
        64,
        min(max_height, 4096),
    )

    output_format = (
        output_format
        .strip()
        .lower()
    )

    if output_format not in {
        "png",
        "jpeg",
        "webp",
    }:
        raise ValueError(
            "output_format must be "
            "'png', 'jpeg', or 'webp'."
        )

    try:

        with warnings.catch_warnings():

            warnings.simplefilter(
                "error",
                PILImage.DecompressionBombWarning,
            )

            with PILImage.open(file) as source:

                frame_count = getattr(
                    source,
                    "n_frames",
                    1,
                )

                if frame > frame_count:
                    raise ValueError(
                        f"Frame {frame} exceeds "
                        f"frame count ({frame_count})."
                    )

                # Pillow uses 0-based frame indexing.
                if frame_count > 1:
                    source.seek(frame - 1)

                # Correct JPEG/phone-photo orientation.
                image = ImageOps.exif_transpose(
                    source
                )

                # Force actual pixel decoding here.
                image.load()

                # ------------------------------------
                # Optional crop
                # ------------------------------------

                crop_requested = (
                    crop_x >= 0
                    or crop_y >= 0
                    or crop_width > 0
                    or crop_height > 0
                )

                if crop_requested:

                    if (
                        crop_x < 0
                        or crop_y < 0
                        or crop_width <= 0
                        or crop_height <= 0
                    ):
                        raise ValueError(
                            "crop_x, crop_y, "
                            "crop_width and crop_height "
                            "must all define a valid crop."
                        )

                    right = (
                        crop_x + crop_width
                    )

                    bottom = (
                        crop_y + crop_height
                    )

                    if (
                        crop_x >= image.width
                        or crop_y >= image.height
                    ):
                        raise ValueError(
                            "Crop origin lies outside "
                            "the image."
                        )

                    right = min(
                        right,
                        image.width,
                    )

                    bottom = min(
                        bottom,
                        image.height,
                    )

                    image = image.crop(
                        (
                            crop_x,
                            crop_y,
                            right,
                            bottom,
                        )
                    )

                # ------------------------------------
                # Bound output resolution
                # ------------------------------------

                image.thumbnail(
                    (
                        max_width,
                        max_height,
                    ),
                    resample=(
                        PILImage.Resampling.LANCZOS
                    ),
                )

                # ------------------------------------
                # Normalize mode
                # ------------------------------------

                if output_format == "jpeg":

                    if image.mode not in {
                        "RGB",
                        "L",
                    }:
                        image = image.convert(
                            "RGB"
                        )

                elif output_format in {
                    "png",
                    "webp",
                }:

                    if image.mode not in {
                        "RGB",
                        "RGBA",
                        "L",
                        "LA",
                    }:
                        image = image.convert(
                            "RGBA"
                        )

                # ------------------------------------
                # Encode bounded result
                # ------------------------------------

                buffer = BytesIO()

                save_format = (
                    "JPEG"
                    if output_format == "jpeg"
                    else output_format.upper()
                )

                save_kwargs = {}

                if save_format == "JPEG":
                    save_kwargs["quality"] = 85

                elif save_format == "WEBP":
                    save_kwargs["quality"] = 85

                image.save(
                    buffer,
                    format=save_format,
                    **save_kwargs,
                )

                data = buffer.getvalue()

                return Image(
                    data=data,
                    format=output_format,
                )

    except PILImage.DecompressionBombWarning:
        raise ValueError(
            "Image exceeds safe pixel limits."
        )

    except PILImage.DecompressionBombError:
        raise ValueError(
            "Image exceeds safe pixel limits."
        )

    except UnidentifiedImageError:
        raise ValueError(
            "File could not be identified "
            "as a valid image."
        )


# ============================================================
# MCP registration
# ============================================================



def register_image_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _image_info(
        path: str,
        include_exif: bool = False,
        max_exif_entries: int = 30,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return image_info(
            str(resolved),
            include_exif,
            max_exif_entries,
        )

    _image_info.__name__ = "image_info"


    def _read_image(
        path: str,
        frame: int = 1,
        max_width: int = 1600,
        max_height: int = 1600,
        crop_x: int = -1,
        crop_y: int = -1,
        crop_width: int = 0,
        crop_height: int = 0,
        output_format: str = "png",
    ) -> Image:

        resolved = require_read(
            permissions,
            path,
        )

        return read_image(
            str(resolved),
            frame,
            max_width,
            max_height,
            crop_x,
            crop_y,
            crop_width,
            crop_height,
            output_format,
        )

    _read_image.__name__ = "read_image"


    mcp.tool(
        annotations=READ_ONLY
    )(_image_info)

    mcp.tool(
        annotations=READ_ONLY,
        structured_output=False,
    )(_read_image)
