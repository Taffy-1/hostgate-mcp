import os
from pathlib import Path

import pytest

from core.permissions import PermissionManager


# ============================================================
# Basic permission behaviour
# ============================================================


def test_read_inside_allowed_root(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[str(root)]
    )

    target = root / "project" / "model.py"

    decision = manager.check_read(
        str(target)
    )

    assert decision.allowed is True
    assert decision.operation == "read"
    assert decision.matched_root == str(
        root.resolve()
    )
    assert decision.blocked_by is None


def test_read_outside_allowed_root(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    manager = PermissionManager(
        read_roots=[str(allowed)]
    )

    decision = manager.check_read(
        str(outside / "secret.txt")
    )

    assert decision.allowed is False
    assert "outside" in decision.reason.lower()


def test_write_inside_allowed_root(tmp_path):
    root = tmp_path / "allowed"
    root.mkdir()

    manager = PermissionManager(
        write_roots=[str(root)]
    )

    decision = manager.check_write(
        str(root / "new_file.py")
    )

    assert decision.allowed is True
    assert decision.operation == "write"


def test_write_outside_allowed_root(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    manager = PermissionManager(
        write_roots=[str(allowed)]
    )

    decision = manager.check_write(
        str(outside / "file.py")
    )

    assert decision.allowed is False


# ============================================================
# Default deny
# ============================================================


def test_default_read_deny(tmp_path):
    manager = PermissionManager()

    decision = manager.check_read(
        str(tmp_path / "file.txt")
    )

    assert decision.allowed is False
    assert (
        "no read roots"
        in decision.reason.lower()
    )


def test_default_write_deny(tmp_path):
    manager = PermissionManager()

    decision = manager.check_write(
        str(tmp_path / "file.txt")
    )

    assert decision.allowed is False
    assert (
        "no write roots"
        in decision.reason.lower()
    )


# ============================================================
# Read / write separation
# ============================================================


def test_read_does_not_imply_write(tmp_path):
    root = tmp_path / "project"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[str(root)],
        write_roots=[],
    )

    target = root / "model.py"

    assert manager.can_read(
        str(target)
    ) is True

    assert manager.can_write(
        str(target)
    ) is False


def test_write_does_not_imply_read(tmp_path):
    root = tmp_path / "project"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[],
        write_roots=[str(root)],
    )

    target = root / "model.py"

    assert manager.can_write(
        str(target)
    ) is True

    assert manager.can_read(
        str(target)
    ) is False


# ============================================================
# Deny overrides allow
# ============================================================


def test_deny_overrides_read_allow(tmp_path):
    root = tmp_path / "project"
    private = root / "private"

    private.mkdir(parents=True)

    manager = PermissionManager(
        read_roots=[str(root)],
        denied_paths=[str(private)],
    )

    decision = manager.check_read(
        str(private / "secret.txt")
    )

    assert decision.allowed is False
    assert decision.blocked_by == str(
        private.resolve()
    )


def test_deny_overrides_write_allow(tmp_path):
    root = tmp_path / "project"
    private = root / "private"

    private.mkdir(parents=True)

    manager = PermissionManager(
        write_roots=[str(root)],
        denied_paths=[str(private)],
    )

    decision = manager.check_write(
        str(private / "secret.txt")
    )

    assert decision.allowed is False
    assert decision.blocked_by == str(
        private.resolve()
    )


def test_deny_blocks_path_itself(tmp_path):
    root = tmp_path / "project"
    private = root / "private"

    private.mkdir(parents=True)

    manager = PermissionManager(
        read_roots=[str(root)],
        denied_paths=[str(private)],
    )

    assert manager.can_read(
        str(private)
    ) is False


# ============================================================
# Path traversal
# ============================================================


def test_dotdot_escape_is_rejected(tmp_path):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    manager = PermissionManager(
        read_roots=[str(allowed)]
    )

    malicious = (
        allowed
        / "subdir"
        / ".."
        / ".."
        / "outside"
        / "secret.txt"
    )

    decision = manager.check_read(
        str(malicious)
    )

    assert decision.allowed is False

    assert Path(
        decision.resolved_path
    ) == (
        outside
        / "secret.txt"
    ).resolve()


# ============================================================
# Prefix confusion
# ============================================================


def test_similar_path_prefix_is_not_allowed(
    tmp_path
):
    """
    'Model2' must not be treated as a child
    of 'Model'.
    """

    model = tmp_path / "Model"
    model2 = tmp_path / "Model2"

    model.mkdir()
    model2.mkdir()

    manager = PermissionManager(
        read_roots=[str(model)]
    )

    assert manager.can_read(
        str(model / "a.py")
    ) is True

    assert manager.can_read(
        str(model2 / "a.py")
    ) is False


# ============================================================
# Nested roots
# ============================================================


def test_most_specific_root_is_reported(
    tmp_path
):
    root = tmp_path / "Model"
    project = root / "Project"

    project.mkdir(parents=True)

    manager = PermissionManager(
        read_roots=[
            str(root),
            str(project),
        ]
    )

    decision = manager.check_read(
        str(project / "model.py")
    )

    assert decision.allowed is True

    assert decision.matched_root == str(
        project.resolve()
    )


# ============================================================
# Duplicate configuration
# ============================================================


def test_duplicate_roots_are_removed(
    tmp_path
):
    root = tmp_path / "project"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[
            str(root),
            str(root),
        ]
    )

    assert len(
        manager.read_roots
    ) == 1


# ============================================================
# Empty path
# ============================================================


def test_empty_path_is_rejected():
    manager = PermissionManager(
        read_roots=["."]
    )

    decision = manager.check_read("")

    assert decision.allowed is False
    assert (
        "cannot be empty"
        in decision.reason.lower()
    )


# ============================================================
# Invalid path argument
# ============================================================


def test_non_string_path_raises_type_error():
    manager = PermissionManager()

    with pytest.raises(TypeError):
        manager.check_read(123)


# ============================================================
# require_* API
# ============================================================


def test_require_read_returns_resolved_path(
    tmp_path
):
    root = tmp_path / "project"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[str(root)]
    )

    target = root / "file.txt"

    result = manager.require_read(
        str(target)
    )

    assert result == target.resolve()


def test_require_read_raises_when_denied(
    tmp_path
):
    root = tmp_path / "project"
    outside = tmp_path / "outside"

    root.mkdir()
    outside.mkdir()

    manager = PermissionManager(
        read_roots=[str(root)]
    )

    with pytest.raises(PermissionError):

        manager.require_read(
            str(outside / "file.txt")
        )


def test_require_write_raises_when_denied(
    tmp_path
):
    root = tmp_path / "project"
    root.mkdir()

    manager = PermissionManager(
        write_roots=[]
    )

    with pytest.raises(PermissionError):

        manager.require_write(
            str(root / "file.txt")
        )


# ============================================================
# Symlink protection
# ============================================================


def test_read_through_safe_symlink_is_allowed(
    tmp_path
):
    """
    READ may use a symlink as long as its final resolved
    target remains inside an allowed read root.
    """

    root = tmp_path / "root"
    target = root / "target"
    link = root / "link"

    target.mkdir(parents=True)

    try:

        link.symlink_to(
            target,
            target_is_directory=True,
        )

    except (
        OSError,
        NotImplementedError,
    ):

        pytest.skip(
            "Symlink creation is unavailable "
            "on this system."
        )

    manager = PermissionManager(
        read_roots=[str(root)]
    )

    decision = manager.check_read(
        str(link / "file.txt")
    )

    assert decision.allowed is True


def test_write_through_symlink_is_rejected(
    tmp_path
):
    root = tmp_path / "root"
    target = root / "target"
    link = root / "link"

    target.mkdir(parents=True)

    try:

        link.symlink_to(
            target,
            target_is_directory=True,
        )

    except (
        OSError,
        NotImplementedError,
    ):

        pytest.skip(
            "Symlink creation is unavailable "
            "on this system."
        )

    manager = PermissionManager(
        write_roots=[str(root)],
        reject_symlink_writes=True,
    )

    decision = manager.check_write(
        str(link / "new.txt")
    )

    assert decision.allowed is False

    assert (
        "symbolic link"
        in decision.reason.lower()
        or
        "junction"
        in decision.reason.lower()
    )


def test_symlink_write_can_be_enabled(
    tmp_path
):
    """
    The option exists, although production configuration
    should normally keep reject_symlink_writes=True.
    """

    root = tmp_path / "root"
    target = root / "target"
    link = root / "link"

    target.mkdir(parents=True)

    try:

        link.symlink_to(
            target,
            target_is_directory=True,
        )

    except (
        OSError,
        NotImplementedError,
    ):

        pytest.skip(
            "Symlink creation is unavailable "
            "on this system."
        )

    manager = PermissionManager(
        write_roots=[str(root)],
        reject_symlink_writes=False,
    )

    decision = manager.check_write(
        str(link / "new.txt")
    )

    assert decision.allowed is True


# ============================================================
# Symlink escape
# ============================================================


def test_read_symlink_cannot_escape_root(
    tmp_path
):
    allowed = tmp_path / "allowed"
    outside = tmp_path / "outside"

    allowed.mkdir()
    outside.mkdir()

    link = allowed / "escape"

    try:

        link.symlink_to(
            outside,
            target_is_directory=True,
        )

    except (
        OSError,
        NotImplementedError,
    ):

        pytest.skip(
            "Symlink creation is unavailable "
            "on this system."
        )

    manager = PermissionManager(
        read_roots=[str(allowed)]
    )

    decision = manager.check_read(
        str(link / "secret.txt")
    )

    assert decision.allowed is False


# ============================================================
# Windows-specific behaviour
# ============================================================


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows-only path behaviour.",
)
def test_windows_path_matching_is_case_insensitive(
    tmp_path
):
    root = tmp_path / "Project"
    root.mkdir()

    manager = PermissionManager(
        read_roots=[str(root)]
    )

    target = str(
        root / "model.py"
    )

    swapped_case = target.swapcase()

    assert manager.can_read(
        swapped_case
    ) is True


@pytest.mark.skipif(
    os.name != "nt",
    reason="Windows-only drive behaviour.",
)
def test_different_windows_drive_is_rejected():
    manager = PermissionManager(
        read_roots=[
            r"C:\MCP_TEST_ALLOWED"
        ]
    )

    decision = manager.check_read(
        r"D:\MCP_TEST_ALLOWED\file.txt"
    )

    assert decision.allowed is False
