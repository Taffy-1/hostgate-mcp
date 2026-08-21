from __future__ import annotations

import json
from pathlib import Path
import sys

from control_center.backend import ControlCenterBackend, ServiceStatus
from control_center.policy_management import RevisionStore, simulate_policy
from core.constants import CONTROL_CENTER_DATA_DIR
from core.permission_config import load_permission_config


def _write_permissions(
    path: Path,
    read_roots: tuple[Path, ...],
    write_roots: tuple[Path, ...],
    denied_paths: tuple[Path, ...] = (),
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["version = 1", "", "[permissions]", "read_roots = ["]
    lines.extend(f"    {root.as_posix()!r}," for root in read_roots)
    lines.extend(["]", "write_roots = ["])
    lines.extend(f"    {root.as_posix()!r}," for root in write_roots)
    lines.extend(["]", "denied_paths = ["])
    lines.extend(f"    {root.as_posix()!r}," for root in denied_paths)
    lines.extend(["]", "reject_symlink_writes = true", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def _write_execution(path: Path, values: tuple[str, ...]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["version = 1", "", "[execution]", "allowed_executables = ["]
    lines.extend(f"    {value!r}," for value in values)
    lines.extend(["]", ""])
    path.write_text("\n".join(lines), encoding="utf-8")


def _backend(tmp_path: Path) -> ControlCenterBackend:
    permission_config = tmp_path / "config" / "permissions.toml"
    execution_config = tmp_path / "config" / "execution.toml"
    audit_path = tmp_path / "audit" / "mutations.jsonl"
    revision_dir = tmp_path / "runtime" / "revisions"
    return ControlCenterBackend(
        tmp_path,
        permission_config_path=permission_config,
        execution_config_path=execution_config,
        audit_path=audit_path,
        revision_dir=revision_dir,
    )


def test_policy_simulation_reports_effective_rules(tmp_path):
    allowed = tmp_path / "allowed"
    blocked = allowed / "blocked"
    allowed.mkdir()
    blocked.mkdir()
    config = tmp_path / "config" / "permissions.toml"
    _write_permissions(config, (allowed,), (allowed,), (blocked,))

    allowed_result = simulate_policy(config, str(allowed))
    assert allowed_result.read.allowed is True
    assert allowed_result.write.allowed is True
    assert allowed_result.exec_cwd_allowed is True
    assert allowed_result.read.matched_root == str(allowed.resolve())

    blocked_result = simulate_policy(config, str(blocked))
    assert blocked_result.read.allowed is False
    assert blocked_result.write.allowed is False
    assert blocked_result.exec_cwd_allowed is False
    assert blocked_result.read.blocked_by == str(blocked.resolve())


def test_permission_policy_can_remove_persisted_rule(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    backend = _backend(tmp_path)
    _write_permissions(
        backend.permission_config_path,
        (root_a, root_b),
        (root_a,),
    )
    _write_execution(backend.execution_config_path, (str(Path(sys.executable).resolve()),))

    preview = backend.preview_permission_policy(
        read_roots=(str(root_a),),
        write_roots=(str(root_a),),
        denied_paths=(),
    )
    assert preview.changed is True
    assert root_b.name in preview.diff

    backend.apply_permission_preview(preview)
    raw = backend.permission_config_path.read_text(encoding="utf-8")
    assert root_b.as_posix() not in raw
    assert len(backend.config_revisions()) == 1


def test_execution_policy_removal_restarts_and_keeps_revision(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    backend = _backend(tmp_path)
    _write_permissions(backend.permission_config_path, (root,), (root,))
    python_path = str(Path(sys.executable).resolve())
    _write_execution(backend.execution_config_path, (python_path, "git"))

    preview = backend.preview_execution_policy(allowed_executables=(python_path,))
    assert preview.restart_required is True

    monkeypatch.setattr(
        backend,
        "restart_service",
        lambda **_kwargs: ServiceStatus("Running", 123, "now", True, "server_http.py"),
    )
    result, status = backend.apply_execution_preview(preview)
    assert result.changed is True
    assert status.server_pid == 123
    assert "git" not in backend.execution_config_path.read_text(encoding="utf-8")
    assert len(backend.config_revisions()) == 1


def test_revision_restore_round_trip(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    backend = _backend(tmp_path)
    _write_permissions(backend.permission_config_path, (root_a,), (root_a,))
    _write_execution(backend.execution_config_path, (str(Path(sys.executable).resolve()),))
    original = backend.permission_config_path.read_text(encoding="utf-8")

    preview = backend.preview_permission_policy(
        read_roots=(str(root_a), str(root_b)),
        write_roots=(str(root_a),),
        denied_paths=(),
    )
    backend.apply_permission_preview(preview)
    revision = backend.config_revisions()[0]
    assert revision.content == original

    restore_preview = backend.prepare_revision_restore(revision.revision_id)
    assert restore_preview.changed is True
    backend.apply_revision_preview(restore_preview)
    assert backend.permission_config_path.read_text(encoding="utf-8") == original
    assert len(backend.config_revisions()) == 2


def test_tampered_revision_is_ignored(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    backend = _backend(tmp_path)
    _write_permissions(backend.permission_config_path, (root,), (root,))
    _write_execution(backend.execution_config_path, (str(Path(sys.executable).resolve()),))

    preview = backend.preview_permission_policy(
        read_roots=(str(root),),
        write_roots=(str(root),),
        denied_paths=(str(root / "deny"),),
    )
    backend.apply_permission_preview(preview)
    revision_file = next(backend.revision_store.root.glob("*.json"))
    payload = json.loads(revision_file.read_text(encoding="utf-8"))
    payload["content"] += "# tampered\n"
    revision_file.write_text(json.dumps(payload), encoding="utf-8")

    assert backend.config_revisions() == ()


def test_control_center_runtime_data_is_automatically_denied(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    config = tmp_path / "config" / "permissions.toml"
    _write_permissions(config, (root,), (root,))

    parsed = load_permission_config(config)
    assert CONTROL_CENTER_DATA_DIR.resolve() in parsed.denied_paths
