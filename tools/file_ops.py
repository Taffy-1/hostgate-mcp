from __future__ import annotations

from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict

from core.permissions import PermissionManager
from core.file_operations import FileOperationService
from core.operation_result import OperationFailure


_MAX_BRIDGE_BYTES = 100 * 1024 * 1024
_DEFAULT_BRIDGE_BYTES = 25 * 1024 * 1024


class ChatGPTFileReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    download_url: str
    file_id: str
    mime_type: str | None = None
    file_name: str | None = None


def _download_https_payload(
    download_url: str,
    max_bytes: int = _DEFAULT_BRIDGE_BYTES,
) -> tuple[bytes, str | None]:
    if not isinstance(download_url, str) or not download_url.startswith("https://"):
        raise ValueError("download_url must be an https URL")
    if not isinstance(max_bytes, int) or max_bytes <= 0 or max_bytes > _MAX_BRIDGE_BYTES:
        raise ValueError("max_bytes must be between 1 and 104857600")

    payload = bytearray()
    mime_type: str | None = None
    with httpx.stream(
        "GET",
        download_url,
        follow_redirects=True,
        timeout=30.0,
    ) as response:
        response.raise_for_status()
        if response.url.scheme != "https":
            raise ValueError("download_url redirected to a non-https URL")
        mime_type = response.headers.get("content-type")
        for chunk in response.iter_bytes():
            payload.extend(chunk)
            if len(payload) > max_bytes:
                raise ValueError("Downloaded file exceeds max_bytes")
    return bytes(payload), mime_type


def _save_download_url(
    service: FileOperationService,
    download_url: str,
    target: str,
    *,
    artifact_id: str | None = None,
    max_bytes: int = _DEFAULT_BRIDGE_BYTES,
) -> dict[str, Any]:
    payload, mime_type = _download_https_payload(download_url, max_bytes)
    result = service.save_external_file(target, payload)
    if result.get("ok"):
        result["source_file_id"] = artifact_id
        result["source_mime_type"] = mime_type
        result["source_via"] = "widget_download_url"
    return result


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

    @mcp.tool(meta={"openai/fileParams": ["source_file"]})
    def save_chatgpt_file_ref(
        source_file: ChatGPTFileReference,
        target: str,
        max_bytes: int = _DEFAULT_BRIDGE_BYTES,
    ) -> dict[str, Any]:
        """Save a ChatGPT-hosted file into an allowed local write root."""
        try:
            result = _save_download_url(
                service,
                source_file.download_url,
                target,
                artifact_id=source_file.file_id,
                max_bytes=max_bytes,
            )
            if result.get("ok"):
                result["source_file_name"] = source_file.file_name
                result["source_mime_type"] = source_file.mime_type or result.get("source_mime_type")
                result["source_via"] = "file_param"
            return result
        except Exception as exc:
            return OperationFailure(
                ok=False,
                operation="save_chatgpt_file_ref",
                path=target,
                error_code="FILE_BRIDGE_FAILED",
                error=str(exc),
            ).to_dict()

    @mcp.tool(meta={"ui": {"visibility": ["app"]}})
    def save_chatgpt_download_url(
        download_url: str,
        target: str,
        artifact_id: str | None = None,
        max_bytes: int = _DEFAULT_BRIDGE_BYTES,
    ) -> dict[str, Any]:
        """Save a ChatGPT widget-resolved temporary download URL locally."""
        try:
            return _save_download_url(
                service,
                download_url,
                target,
                artifact_id=artifact_id,
                max_bytes=max_bytes,
            )
        except Exception as exc:
            return OperationFailure(
                ok=False,
                operation="save_chatgpt_download_url",
                path=target,
                error_code="FILE_BRIDGE_FAILED",
                error=str(exc),
            ).to_dict()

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
