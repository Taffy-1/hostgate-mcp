from collections.abc import Mapping
from typing import Any
from core.permissions import PermissionManager
from tools.__permissions import authorize_read
import torch

from torch._subclasses.fake_tensor import (
    FakeTensorMode,
)

from core.annotations import READ_ONLY
from core.pytorch_checkpoint import (
    bounded_scalar,
    join_pointer,
    resolve_pointer,
    tensor_metadata,
    validate_checkpoint_file,
)


# ============================================================
# Internal helpers
# ============================================================


def _scan_checkpoint_safety(
    path,
) -> tuple[list[str] | None, str | None]:
    """
    Statically inspect globals referenced by
    the checkpoint before loading.
    """

    try:

        unsafe_globals = (
            torch.serialization
            .get_unsafe_globals_in_checkpoint(
                path
            )
        )

        return unsafe_globals, None

    except Exception as exc:

        return None, str(exc)


def _load_fake_checkpoint(
    path,
):
    """
    Load checkpoint metadata without materializing
    tensor storage.
    """

    with FakeTensorMode():

        checkpoint = torch.load(
            path,
            map_location="cpu",
            weights_only=True,
        )

    return checkpoint


def _load_mmap_checkpoint(
    path,
):
    """
    Load checkpoint with lazy storage access.

    Tensor data is only paged in when actually accessed.
    """

    return torch.load(
        path,
        map_location="cpu",
        weights_only=True,
        mmap=True,
    )


# ============================================================
# Checkpoint inspection
# ============================================================


def inspect_pytorch_checkpoint(
    path: str,
    max_tensors: int = 200,
    max_scalars: int = 100,
    max_depth: int = 8,
    max_nodes: int = 10000,
) -> dict:
    """
    Inspect a PyTorch checkpoint without loading
    tensor storage into memory.

    Returns checkpoint structure, scalar metadata,
    and tensor metadata.

    No tensor values are returned.
    """

    file, error = validate_checkpoint_file(
        path
    )

    if error:
        return error

    assert file is not None

    max_tensors = max(
        1,
        min(max_tensors, 5000),
    )

    max_scalars = max(
        0,
        min(max_scalars, 1000),
    )

    max_depth = max(
        1,
        min(max_depth, 32),
    )

    max_nodes = max(
        100,
        min(max_nodes, 100000),
    )

    # ----------------------------------------
    # Safety pre-scan
    # ----------------------------------------

    unsafe_globals, scan_error = (
        _scan_checkpoint_safety(file)
    )

    if scan_error is not None:

        return {
            "ok": False,
            "error": (
                "Checkpoint safety scan "
                f"failed: {scan_error}"
            ),
        }

    if unsafe_globals:

        return {
            "ok": False,
            "error": (
                "Checkpoint contains globals "
                "not allowed by weights_only."
            ),
            "unsafe_globals":
                unsafe_globals[:100],
            "load_attempted": False,
        }

    # ----------------------------------------
    # Metadata-only load
    # ----------------------------------------

    try:

        checkpoint = (
            _load_fake_checkpoint(file)
        )

    except Exception as exc:

        return {
            "ok": False,
            "error": (
                "Unable to load checkpoint "
                "with weights_only=True: "
                f"{exc}"
            ),
        }

    tensors = []
    scalars = []

    tensor_count = 0
    scalar_count = 0
    node_count = 0

    traversal_truncated = False

    # ----------------------------------------
    # Recursive traversal
    # ----------------------------------------

    def walk(
        obj: Any,
        pointer: str,
        depth: int,
    ) -> None:

        nonlocal tensor_count
        nonlocal scalar_count
        nonlocal node_count
        nonlocal traversal_truncated

        if node_count >= max_nodes:
            traversal_truncated = True
            return

        node_count += 1

        if isinstance(obj, torch.Tensor):

            tensor_count += 1

            if len(tensors) < max_tensors:

                tensors.append(
                    tensor_metadata(
                        obj,
                        pointer,
                    )
                )

            else:
                traversal_truncated = True

            return

        if depth >= max_depth:

            traversal_truncated = True
            return

        if isinstance(obj, Mapping):

            for key, value in obj.items():

                # String dictionary keys are the
                # normal PyTorch checkpoint case.
                if not isinstance(key, str):
                    traversal_truncated = True
                    continue

                child_pointer = join_pointer(
                    pointer,
                    key,
                )

                walk(
                    value,
                    child_pointer,
                    depth + 1,
                )

                if node_count >= max_nodes:
                    break

            return

        if isinstance(
            obj,
            (list, tuple),
        ):

            for index, value in enumerate(
                obj
            ):

                child_pointer = join_pointer(
                    pointer,
                    str(index),
                )

                walk(
                    value,
                    child_pointer,
                    depth + 1,
                )

                if node_count >= max_nodes:
                    break

            return

        # ------------------------------------
        # Primitive metadata
        # ------------------------------------

        if isinstance(
            obj,
            (
                str,
                int,
                float,
                bool,
                complex,
                type(None),
            ),
        ):

            scalar_count += 1

            if len(scalars) < max_scalars:

                scalars.append(
                    {
                        "path": pointer,
                        "value":
                            bounded_scalar(obj),
                        "type":
                            type(obj).__name__,
                    }
                )

            else:
                traversal_truncated = True

    walk(
        checkpoint,
        "",
        0,
    )

    # ----------------------------------------
    # Top-level information
    # ----------------------------------------

    if isinstance(checkpoint, Mapping):

        top_level_keys = [
            str(key)
            for key in list(
                checkpoint.keys()
            )[:100]
        ]

    else:
        top_level_keys = []

    return {
        "ok": True,
        "path": str(file),
        "size_bytes":
            file.stat().st_size,
        "torch_version":
            torch.__version__,
        "root_type":
            type(checkpoint).__name__,
        "top_level_keys":
            top_level_keys,
        "tensor_count":
            tensor_count,
        "returned_tensors":
            len(tensors),
        "tensors":
            tensors,
        "scalar_count":
            scalar_count,
        "returned_scalars":
            len(scalars),
        "scalars":
            scalars,
        "nodes_visited":
            node_count,
        "truncated":
            traversal_truncated,
        "unsafe_globals": [],
        "storage_loaded": False,
    }


# ============================================================
# Individual tensor inspection
# ============================================================


def inspect_tensor(
    path: str,
    tensor_path: str,
    max_values: int = 16,
    include_sample_stats: bool = True,
) -> dict:
    """
    Inspect one tensor from a PyTorch checkpoint.

    tensor_path must be copied from the path returned by
    inspect_pytorch_checkpoint.

    Only a bounded sample of tensor values is accessed.

    Statistics are calculated on the sample, not necessarily
    the complete tensor.
    """

    file, error = validate_checkpoint_file(
        path
    )

    if error:
        return error

    assert file is not None

    max_values = max(
        0,
        min(max_values, 256),
    )

    if not tensor_path:

        return {
            "ok": False,
            "error": (
                "tensor_path cannot be empty."
            ),
        }

    # ----------------------------------------
    # Safety scan
    # ----------------------------------------

    unsafe_globals, scan_error = (
        _scan_checkpoint_safety(file)
    )

    if scan_error is not None:

        return {
            "ok": False,
            "error": (
                "Checkpoint safety scan "
                f"failed: {scan_error}"
            ),
        }

    if unsafe_globals:

        return {
            "ok": False,
            "error": (
                "Checkpoint contains globals "
                "not allowed by weights_only."
            ),
            "unsafe_globals":
                unsafe_globals[:100],
            "load_attempted": False,
        }

    # ----------------------------------------
    # mmap load
    # ----------------------------------------

    try:

        checkpoint = (
            _load_mmap_checkpoint(file)
        )

    except Exception as exc:

        return {
            "ok": False,
            "error": (
                "Unable to memory-map checkpoint: "
                f"{exc}"
            ),
        }

    # ----------------------------------------
    # Locate selected tensor
    # ----------------------------------------

    try:

        tensor = resolve_pointer(
            checkpoint,
            tensor_path,
        )

    except (
        KeyError,
        IndexError,
        ValueError,
    ) as exc:

        return {
            "ok": False,
            "error": (
                f"Unable to resolve tensor_path: "
                f"{exc}"
            ),
        }

    if not isinstance(
        tensor,
        torch.Tensor,
    ):

        return {
            "ok": False,
            "error": (
                "Selected checkpoint object "
                "is not a tensor."
            ),
            "object_type":
                type(tensor).__name__,
        }

    metadata = tensor_metadata(
        tensor,
        tensor_path,
    )

    result = {
        "ok": True,
        "path": str(file),
        "tensor": metadata,
        "sample_values": [],
        "sample_count": 0,
        "sample_stats": None,
    }

    if (
        max_values == 0
        or tensor.numel() == 0
    ):
        return result

    # ----------------------------------------
    # Only dense strided tensors are sampled
    # in the initial version.
    # ----------------------------------------

    if tensor.layout != torch.strided:

        result["sample_error"] = (
            "Sampling currently supports "
            "only strided tensors."
        )

        return result

    try:

        with torch.no_grad():

            flat = tensor.detach().reshape(-1)

            sample_count = min(
                max_values,
                flat.numel(),
            )

            if sample_count == 1:

                indexes = torch.tensor(
                    [0],
                    dtype=torch.long,
                )

            else:

                indexes = torch.linspace(
                    0,
                    flat.numel() - 1,
                    steps=sample_count,
                    dtype=torch.float64,
                ).round().to(
                    torch.long
                )

            sampled = flat[indexes]

            values = sampled.cpu().tolist()

            def safe_value(value):

                if isinstance(
                    value,
                    complex,
                ):
                    return {
                        "real": value.real,
                        "imag": value.imag,
                    }

                return value

            result["sample_values"] = [
                safe_value(value)
                for value in values
            ]

            result["sample_count"] = (
                sample_count
            )

            # --------------------------------
            # Sample statistics
            # --------------------------------

            if include_sample_stats:

                if sampled.is_complex():

                    numeric = (
                        sampled
                        .abs()
                        .to(torch.float64)
                    )

                    stats_kind = (
                        "magnitude"
                    )

                else:

                    numeric = sampled.to(
                        torch.float64
                    )

                    stats_kind = (
                        "value"
                    )

                if numeric.numel() > 0:

                    result["sample_stats"] = {
                        "scope": "sample",
                        "kind": stats_kind,
                        "count":
                            numeric.numel(),
                        "min":
                            numeric.min().item(),
                        "max":
                            numeric.max().item(),
                        "mean":
                            numeric.mean().item(),
                        "std": (
                            numeric.std(
                                unbiased=False
                            ).item()
                            if numeric.numel() > 1
                            else 0.0
                        ),
                    }

    except Exception as exc:

        result["sample_error"] = str(exc)

    return result


# ============================================================
# MCP registration
# ============================================================


def register_pytorch_tools(
    mcp,
    permissions: PermissionManager,
) -> None:

    def _inspect_checkpoint(
        path: str,
        max_tensors: int = 200,
        max_scalars: int = 100,
        max_depth: int = 8,
        max_nodes: int = 10000,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return inspect_pytorch_checkpoint(
            str(resolved),
            max_tensors,
            max_scalars,
            max_depth,
            max_nodes,
        )

    _inspect_checkpoint.__name__ = (
        "inspect_pytorch_checkpoint"
    )


    def _inspect_tensor(
        path: str,
        tensor_path: str,
        max_values: int = 16,
        include_sample_stats: bool = True,
    ) -> dict:

        resolved, error = authorize_read(
            permissions,
            path,
        )

        if error:
            return error

        return inspect_tensor(
            str(resolved),
            tensor_path,
            max_values,
            include_sample_stats,
        )

    _inspect_tensor.__name__ = (
        "inspect_tensor"
    )


    mcp.tool(
        annotations=READ_ONLY
    )(_inspect_checkpoint)

    mcp.tool(
        annotations=READ_ONLY
    )(_inspect_tensor)
