from pathlib import Path

import pytest

from core.execution_config import (
    ExecutionConfigError,
    load_execution_config,
)


def write_execution_config(
    config_file: Path,
    *,
    executables: list[str],
    version: int = 1,
    extra_top_level: str = "",
    extra_execution: str = "",
) -> None:
    executable_values = ",\n".join(
        f"    {item!r}"
        for item in executables
    )

    content = f"""
version = {version}

{extra_top_level}

[execution]
allowed_executables = [
{executable_values}
]

{extra_execution}
"""

    config_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )
    config_file.write_text(
        content,
        encoding="utf-8",
    )


def test_valid_execution_config_loads(tmp_path):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=[
            "python",
            "pandoc",
        ],
    )

    config = load_execution_config(config_file)

    assert config.version == 1
    assert config.config_path == config_file.resolve()
    assert config.allowed_executables == (
        "python",
        "pandoc",
    )


def test_executable_entries_are_deduplicated_case_insensitively(tmp_path):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=[
            "python",
            "PYTHON",
            "pandoc",
        ],
    )

    config = load_execution_config(config_file)

    assert config.allowed_executables == (
        "python",
        "pandoc",
    )


@pytest.mark.parametrize(
    "shell_name",
    [
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
    ],
)
def test_shell_interpreters_are_rejected(tmp_path, shell_name):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=[
            "python",
            shell_name,
        ],
    )

    with pytest.raises(
        ExecutionConfigError,
        match="Shell interpreters are not allowed",
    ):
        load_execution_config(config_file)


def test_empty_executable_allowlist_is_rejected(tmp_path):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=[],
    )

    with pytest.raises(
        ExecutionConfigError,
        match="at least one executable",
    ):
        load_execution_config(config_file)


def test_unknown_top_level_field_is_rejected(tmp_path):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=["python"],
        extra_top_level="unexpected = true",
    )

    with pytest.raises(
        ExecutionConfigError,
        match="Unknown top-level",
    ):
        load_execution_config(config_file)


def test_unknown_execution_field_is_rejected(tmp_path):
    config_file = tmp_path / "execution.toml"
    write_execution_config(
        config_file,
        executables=["python"],
        extra_execution="allow_shell = true",
    )

    with pytest.raises(
        ExecutionConfigError,
        match=r"Unknown \[execution\] field",
    ):
        load_execution_config(config_file)
