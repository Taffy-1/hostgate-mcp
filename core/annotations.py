from mcp.types import ToolAnnotations


READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    open_world_hint=False,
)


CREATE_LOCAL_FILE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)


MODIFY_LOCAL_FILE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)


EXEC_LOCAL_PROCESS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)


DESKTOP_INPUT = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=True,
    idempotent_hint=False,
    open_world_hint=False,
)
