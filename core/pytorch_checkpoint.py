from collections.abc import Mapping
from pathlib import Path
from typing import Any

import torch

from core.filesystem import normalize_path


SUPPORTED_CHECKPOINT_SUFFIXES = {
    ".pt",
    ".pth",
    ".ckpt",
    ".tar",
}


def validate_checkpoint_file(
    path: str,
) -> tuple[Path | None, dict | None]:
    """
    Validate a possible PyTorch checkpoint path.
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

    if file.suffix.lower() not in SUPPORTED_CHECKPOINT_SUFFIXES:
        return None, {
            "ok": False,
            "error": (
                "Unsupported checkpoint suffix: "
                f"{file.suffix}"
            ),
        }

    return file, None


def encode_pointer_token(
    token: str,
) -> str:
    """
    Encode one JSON Pointer token.

    ~ -> ~0
    / -> ~1
    """

    return (
        token
        .replace("~", "~0")
        .replace("/", "~1")
    )


def decode_pointer_token(
    token: str,
) -> str:
    """
    Decode one JSON Pointer token.
    """

    return (
        token
        .replace("~1", "/")
        .replace("~0", "~")
    )


def join_pointer(
    parent: str,
    token: str,
) -> str:
    """
    Build a JSON-Pointer-like path.
    """

    encoded = encode_pointer_token(
        str(token)
    )

    return f"{parent}/{encoded}"


def resolve_pointer(
    root: Any,
    pointer: str,
) -> Any:
    """
    Resolve a tensor path returned by
    inspect_pytorch_checkpoint.

    Supports:
        dictionaries with string keys
        lists
        tuples
    """

    if pointer == "":
        return root

    if not pointer.startswith("/"):
        raise ValueError(
            "tensor_path must start with '/'."
        )

    current = root

    parts = pointer.split("/")[1:]

    for raw_part in parts:

        part = decode_pointer_token(
            raw_part
        )

        if isinstance(current, Mapping):

            if part not in current:
                raise KeyError(
                    f"Key not found: {part}"
                )

            current = current[part]

        elif isinstance(
            current,
            (list, tuple),
        ):

            try:
                index = int(part)

            except ValueError:
                raise KeyError(
                    f"Expected list index: {part}"
                )

            if (
                index < 0
                or index >= len(current)
            ):
                raise IndexError(
                    f"Index out of range: {index}"
                )

            current = current[index]

        else:

            raise KeyError(
                "Cannot continue through "
                f"object of type "
                f"{type(current).__name__}"
            )

    return current


def tensor_metadata(
    tensor: torch.Tensor,
    path: str,
) -> dict:
    """
    Return lightweight tensor metadata.
    """

    try:
        estimated_bytes = (
            tensor.numel()
            * tensor.element_size()
        )
    except Exception:
        estimated_bytes = None

    return {
        "path": path,
        "shape": list(tensor.shape),
        "dtype": str(tensor.dtype),
        "layout": str(tensor.layout),
        "numel": tensor.numel(),
        "estimated_bytes":
            estimated_bytes,
        "stride": list(tensor.stride()),
        "storage_offset":
            tensor.storage_offset(),
        "requires_grad":
            bool(tensor.requires_grad),
    }


def json_safe_scalar(
    value: Any,
) -> Any:
    """
    Convert primitive checkpoint metadata
    into JSON-safe values.
    """

    if value is None:
        return None

    if isinstance(
        value,
        (str, int, float, bool),
    ):
        return value

    if isinstance(value, complex):
        return {
            "real": value.real,
            "imag": value.imag,
        }

    return str(value)


def bounded_scalar(
    value: Any,
    max_chars: int = 200,
) -> Any:
    """
    Prevent huge strings from being returned
    as checkpoint metadata.
    """

    result = json_safe_scalar(value)

    if isinstance(result, str):
        if len(result) > max_chars:
            return (
                result[:max_chars]
                + "..."
            )

    return result
