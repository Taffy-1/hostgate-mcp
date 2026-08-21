from pathlib import Path

import pytest

from core.constants import PROJECT_ROOT
from core.permission_config import (
    PermissionConfigError,
    build_permission_manager,
    load_permission_config,
    load_permission_manager,
)
from core.permissions import PermissionManager


# ============================================================
# Helpers
# ============================================================


def toml_path(
    path: Path,
) -> str:
    """
    Use forward slashes so generated TOML works
    consistently on Windows and POSIX.
    """

    return path.resolve().as_posix()


def write_config(
    config_file: Path,
    *,
    read_roots: list[Path],
    write_roots: list[Path],
    denied_paths: list[Path] | None = None,
    version: int = 1,
    reject_symlink_writes: bool = True,
    extra_top_level: str = "",
    extra_permissions: str = "",
) -> None:

    if denied_paths is None:
        denied_paths = []

    read_values = ",\n".join(
        f"    '{toml_path(path)}'"
        for path in read_roots
    )

    write_values = ",\n".join(
        f"    '{toml_path(path)}'"
        for path in write_roots
    )

    denied_values = ",\n".join(
        f"    '{toml_path(path)}'"
        for path in denied_paths
    )

    bool_value = (
        "true"
        if reject_symlink_writes
        else "false"
    )

    content = f"""
version = {version}

{extra_top_level}

[permissions]

read_roots = [
{read_values}
]

write_roots = [
{write_values}
]

denied_paths = [
{denied_values}
]

reject_symlink_writes = {bool_value}

{extra_permissions}
"""

    config_file.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    config_file.write_text(
        content,
        encoding="utf-8",
    )


# ============================================================
# Valid configuration
# ============================================================


def test_valid_config_loads(tmp_path):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
    )

    config = load_permission_config(
        config_file
    )

    assert config.version == 1

    assert config.read_roots == (
        project.resolve(),
    )

    assert config.write_roots == ()

    assert (
        config.reject_symlink_writes
        is True
    )


def test_load_permission_manager(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
    )

    manager = load_permission_manager(
        config_file
    )

    assert manager.can_read(
        str(project / "model.py")
    ) is True

    assert manager.can_write(
        str(project / "model.py")
    ) is False


# ============================================================
# Control plane protection
# ============================================================


def test_config_directory_is_automatically_denied(
    tmp_path
):
    root = tmp_path

    config_file = (
        root
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[root],
        write_roots=[root],
    )

    manager = load_permission_manager(
        config_file
    )

    config_dir = (
        config_file.parent.resolve()
    )

    assert config_dir in (
        manager.denied_paths
    )

    assert manager.can_read(
        str(config_file)
    ) is False

    assert manager.can_write(
        str(config_file)
    ) is False


def test_user_cannot_remove_control_plane_deny(
    tmp_path
):
    root = tmp_path

    config_file = (
        root
        / "config"
        / "permissions.toml"
    )

    # User deliberately provides no denied_paths.
    write_config(
        config_file,
        read_roots=[root],
        write_roots=[root],
        denied_paths=[],
    )

    manager = load_permission_manager(
        config_file
    )

    assert manager.can_read(
        str(config_file)
    ) is False

    assert manager.can_write(
        str(config_file)
    ) is False


# ============================================================
# Explicit denied paths
# ============================================================


def test_explicit_denied_path_is_loaded(
    tmp_path
):
    project = tmp_path / "project"
    private = project / "private"

    private.mkdir(parents=True)

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
        denied_paths=[private],
    )

    manager = load_permission_manager(
        config_file
    )

    assert manager.can_read(
        str(
            private
            / "secret.txt"
        )
    ) is False


def test_denied_path_does_not_need_to_exist(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    future_secret = (
        project
        / "future-secret"
    )

    assert (
        future_secret.exists()
        is False
    )

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
        denied_paths=[
            future_secret
        ],
    )

    config = load_permission_config(
        config_file
    )

    assert future_secret.resolve() in (
        config.denied_paths
    )


# ============================================================
# Missing configuration
# ============================================================


def test_missing_config_file_fails(
    tmp_path
):
    config_file = (
        tmp_path
        / "does-not-exist.toml"
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


def test_config_path_must_be_file(
    tmp_path
):
    directory = (
        tmp_path
        / "permissions.toml"
    )

    directory.mkdir()

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            directory
        )


# ============================================================
# Invalid TOML
# ============================================================


def test_invalid_toml_fails(
    tmp_path
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    config_file.write_text(
        """
version = 1

[permissions

read_roots = []
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Version validation
# ============================================================


def test_unsupported_version_fails(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
        version=999,
    )

    with pytest.raises(
        PermissionConfigError,
        match="Unsupported",
    ):
        load_permission_config(
            config_file
        )


def test_missing_version_fails(
    tmp_path
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    config_file.write_text(
        """
[permissions]

read_roots = []
write_roots = []
denied_paths = []

reject_symlink_writes = true
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Unknown fields
# ============================================================


def test_unknown_top_level_field_fails(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
        extra_top_level=(
            "unexpected = true"
        ),
    )

    with pytest.raises(
        PermissionConfigError,
        match="Unknown top-level",
    ):
        load_permission_config(
            config_file
        )


def test_unknown_permission_field_fails(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
        extra_permissions=(
            "write_root = []"
        ),
    )

    with pytest.raises(
        PermissionConfigError,
        match="Unknown"
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Missing required fields
# ============================================================


@pytest.mark.parametrize(
    "missing_field",
    [
        "read_roots",
        "write_roots",
        "denied_paths",
        "reject_symlink_writes",
    ],
)
def test_missing_required_field_fails(
    tmp_path,
    missing_field,
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    fields = {
        "read_roots":
            "read_roots = []",
        "write_roots":
            "write_roots = []",
        "denied_paths":
            "denied_paths = []",
        "reject_symlink_writes":
            "reject_symlink_writes = true",
    }

    body = "\n".join(
        value
        for key, value
        in fields.items()
        if key != missing_field
    )

    config_file.write_text(
        f"""
version = 1

[permissions]

{body}
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError,
        match="Missing required",
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Field type validation
# ============================================================


def test_read_roots_must_be_array(
    tmp_path
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    config_file.write_text(
        """
version = 1

[permissions]

read_roots = "abc"
write_roots = []
denied_paths = []

reject_symlink_writes = true
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


def test_root_array_items_must_be_strings(
    tmp_path
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    config_file.write_text(
        """
version = 1

[permissions]

read_roots = [123]
write_roots = []
denied_paths = []

reject_symlink_writes = true
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


def test_reject_symlink_writes_must_be_bool(
    tmp_path
):
    config_file = (
        tmp_path
        / "permissions.toml"
    )

    config_file.write_text(
        """
version = 1

[permissions]

read_roots = []
write_roots = []
denied_paths = []

reject_symlink_writes = "yes"
""",
        encoding="utf-8",
    )

    with pytest.raises(
        PermissionConfigError
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Root validation
# ============================================================


def test_read_root_must_exist(
    tmp_path
):
    missing = (
        tmp_path
        / "missing"
    )

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[missing],
        write_roots=[],
    )

    with pytest.raises(
        PermissionConfigError,
        match="does not exist",
    ):
        load_permission_config(
            config_file
        )


def test_write_root_must_exist(
    tmp_path
):
    missing = (
        tmp_path
        / "missing"
    )

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[],
        write_roots=[missing],
    )

    with pytest.raises(
        PermissionConfigError,
        match="does not exist",
    ):
        load_permission_config(
            config_file
        )


def test_read_root_must_be_directory(
    tmp_path
):
    file = (
        tmp_path
        / "not-directory.txt"
    )

    file.write_text(
        "hello",
        encoding="utf-8",
    )

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[file],
        write_roots=[],
    )

    with pytest.raises(
        PermissionConfigError,
        match="not a directory",
    ):
        load_permission_config(
            config_file
        )


# ============================================================
# Duplicate paths
# ============================================================


def test_duplicate_config_roots_removed(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[
            project,
            project,
        ],
        write_roots=[],
    )

    config = load_permission_config(
        config_file
    )

    assert len(
        config.read_roots
    ) == 1


# ============================================================
# Manager construction
# ============================================================


def test_build_permission_manager(
    tmp_path
):
    project = tmp_path / "project"
    project.mkdir()

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[project],
        write_roots=[],
    )

    config = load_permission_config(
        config_file
    )

    manager = build_permission_manager(
        config
    )

    assert manager.can_read(
        str(project / "a.py")
    )

    assert not manager.can_write(
        str(project / "a.py")
    )

def test_oauth_data_directory_is_control_plane_denied(
    tmp_path,
):
    root = PROJECT_ROOT

    config_file = (
        tmp_path
        / "config"
        / "permissions.toml"
    )

    write_config(
        config_file,
        read_roots=[root],
        write_roots=[root],
        denied_paths=[],
    )

    manager = load_permission_manager(
        config_file
    )

    auth_dir = (
        PROJECT_ROOT
        / "data"
        / "auth"
    ).resolve()

    oauth_db = (
        auth_dir
        / "oauth.db"
    )

    assert auth_dir in (
        manager.denied_paths
    )

    assert (
        manager.can_read(
            str(auth_dir)
        )
        is False
    )

    assert (
        manager.can_write(
            str(auth_dir)
        )
        is False
    )

    assert (
        manager.can_read(
            str(oauth_db)
        )
        is False
    )

    assert (
        manager.can_write(
            str(oauth_db)
        )
        is False
    )
