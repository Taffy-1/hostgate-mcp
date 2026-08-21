from __future__ import annotations

from typing import Any

from core.annotations import EXEC_LOCAL_PROCESS
from core.executor import (
    DEFAULT_EXEC_TIMEOUT_SECONDS,
    DEFAULT_MAX_OUTPUT_CHARS,
    ExecService,
)
from core.execution_config import load_execution_config
from core.permissions import PermissionManager


def register_exec_tools(
    mcp,
    permissions: PermissionManager,
) -> None:
    execution_config = load_execution_config()
    service = ExecService(
        permissions=permissions,
        allowed_executables=execution_config.allowed_executables,
    )

    @mcp.tool(
        annotations=EXEC_LOCAL_PROCESS,
    )
    def exec_command(
        command: str,
        cwd: str,
        timeout: int = DEFAULT_EXEC_TIMEOUT_SECONDS,
        max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS,
    ) -> dict[str, Any]:
        """Execute one explicitly authorized, audited local process.

        This is not a filesystem sandbox. The working directory must be
        allowed for both read and write access. Executables are loaded from
        config/execution.toml at service startup and resolved to exact trusted
        V1.3 paths. stdin is disabled, retained stdout/stderr is bounded per
        stream, process-tree lifetime is bounded, and every attempt is audited.
        Authorized programs run with the OS privileges of the MCP server
        account and may access resources available to that account.
        """

        return service.exec_command(
            command,
            cwd=cwd,
            timeout=timeout,
            max_output_chars=max_output_chars,
        )
