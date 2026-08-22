from __future__ import annotations

from pathlib import Path

from core.permissions import PermissionManager
from core.reloadable_permissions import ReloadablePermissionManager


def _write_permissions(path: Path, read_root: Path, write_root: Path) -> None:
    path.write_text(
        "\n".join(
            [
                "version = 1",
                "",
                "[permissions]",
                "read_roots = [",
                f"    {read_root.as_posix()!r},",
                "]",
                "write_roots = [",
                f"    {write_root.as_posix()!r},",
                "]",
                "denied_paths = []",
                "reject_symlink_writes = true",
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_hot_reload_swaps_permission_snapshot(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config = config_dir / "permissions.toml"
    _write_permissions(config, root_a, root_a)

    manager = ReloadablePermissionManager(config, poll_interval_seconds=0)
    assert isinstance(manager, PermissionManager)
    assert manager.can_read(str(root_a)) is True
    assert manager.can_read(str(root_b)) is False

    _write_permissions(config, root_b, root_b)
    assert manager.force_reload() is True
    assert manager.can_read(str(root_a)) is False
    assert manager.can_read(str(root_b)) is True
    assert manager.last_reload_error is None


def test_invalid_hot_reload_fails_closed_and_recovers(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config = config_dir / "permissions.toml"
    _write_permissions(config, root_a, root_a)

    manager = ReloadablePermissionManager(config, poll_interval_seconds=0)
    assert isinstance(manager, PermissionManager)
    assert manager.can_read(str(root_a)) is True

    config.write_text("version = 1\n[permissions]\nread_roots = [", encoding="utf-8")
    assert manager.force_reload() is False
    assert manager.can_read(str(root_a)) is False
    assert manager.can_write(str(root_a)) is False
    assert manager.last_reload_error is not None

    _write_permissions(config, root_b, root_b)
    assert manager.force_reload() is True
    assert manager.can_read(str(root_b)) is True
    assert manager.last_reload_error is None
