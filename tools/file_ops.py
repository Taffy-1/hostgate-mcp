from __future__ import annotations

from typing import Any

from core.permissions import PermissionManager
from core.file_operations import FileOperationService
from core.operation_result import OperationFailure


def register_file_operation_tools(
    mcp,
    permissions: PermissionManager,
):
    service = FileOperationService(
        permissions=permissions,
    )

    def handle(
        operation: str,
        path: str,
        fn,
        *args,
        **kwargs,
    ):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            return OperationFailure(
                ok=False,
                operation=operation,
                path=path,
                error_code="FILE_OPERATION_FAILED",
                error=str(exc),
            ).to_dict()

    @mcp.tool()
    def create_directory(path: str) -> dict[str, Any]:
        return handle("create_directory", path, service.create_directory, path)

    @mcp.tool()
    def append_text_file(path: str, content: str) -> dict[str, Any]:
        return handle("append_text_file", path, service.append_text_file, path, content)

    @mcp.tool()
    def delete_file(path: str, expected_sha256: str) -> dict[str, Any]:
        return handle("delete_file", path, service.delete_file, path, expected_sha256)

    @mcp.tool()
    def copy_file(source: str, target: str) -> dict[str, Any]:
        return handle("copy_file", source, service.copy_file, source, target)

    @mcp.tool()
    def move_file(source: str, target: str) -> dict[str, Any]:
        return handle("move_file", source, service.move_file, source, target)

    @mcp.tool()
    def trash_file(path: str) -> dict[str, Any]:
        return handle("trash_file", path, service.trash_file, path)

    @mcp.tool()
    def mutation_history(limit: int = 50) -> list[dict[str, Any]]:
        return service.mutation_history(limit)

    @mcp.tool()
    def restore_file_revision(trash_path: str, target: str) -> dict[str, Any]:
        return handle("restore_file_revision", trash_path, service.restore_file_revision, trash_path, target)
