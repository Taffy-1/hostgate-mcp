from __future__ import annotations

from dataclasses import dataclass
import difflib
import hashlib
import json
import os
from pathlib import Path
import tempfile
import tomllib
from typing import Iterable, Literal

from core.execution_config import load_execution_config
from core.permission_config import load_permission_config


ConfigKind = Literal["permissions", "execution"]


class ConfigTransactionError(RuntimeError):
    """A control-plane configuration transaction is invalid or stale."""


@dataclass(frozen=True, slots=True)
class ConfigPreview:
    kind: ConfigKind
    path: Path
    original_text: str
    original_sha256: str
    candidate_text: str
    candidate_sha256: str
    diff: str
    restart_required: bool

    @property
    def changed(self) -> bool:
        return self.original_sha256 != self.candidate_sha256


@dataclass(frozen=True, slots=True)
class ConfigApplyResult:
    kind: ConfigKind
    path: Path
    changed: bool
    sha256_before: str
    sha256_after: str
    restart_required: bool


def prepare_permission_additions(
    config_path: str | Path,
    *,
    read_additions: Iterable[str] = (),
    write_additions: Iterable[str] = (),
    denied_additions: Iterable[str] = (),
) -> ConfigPreview:
    path = Path(config_path).expanduser().absolute()
    original_text, raw = _read_toml(path)
    load_permission_config(path, control_plane_root=path.parent.parent)

    permissions = raw.get("permissions")
    if not isinstance(permissions, dict):
        raise ConfigTransactionError("Missing [permissions] table.")

    read_roots = _merge_strings(
        _require_string_list(permissions, "read_roots"), read_additions
    )
    write_roots = _merge_strings(
        _require_string_list(permissions, "write_roots"), write_additions
    )
    denied_paths = _merge_strings(
        _require_string_list(permissions, "denied_paths"), denied_additions
    )
    reject_symlink_writes = permissions.get("reject_symlink_writes")
    if not isinstance(reject_symlink_writes, bool):
        raise ConfigTransactionError(
            "'reject_symlink_writes' must be a boolean."
        )

    candidate = _render_permission_toml(
        read_roots,
        write_roots,
        denied_paths,
        reject_symlink_writes,
    )
    _validate_candidate(path, candidate, kind="permissions")
    return _build_preview(
        "permissions",
        path,
        original_text,
        candidate,
        restart_required=False,
    )


def prepare_execution_additions(
    config_path: str | Path,
    *,
    executable_additions: Iterable[str] = (),
) -> ConfigPreview:
    path = Path(config_path).expanduser().absolute()
    original_text, raw = _read_toml(path)
    load_execution_config(path)

    execution = raw.get("execution")
    if not isinstance(execution, dict):
        raise ConfigTransactionError("Missing [execution] table.")

    additions = tuple(_clean_strings(executable_additions))
    for item in additions:
        candidate = Path(item).expanduser()
        if candidate.is_absolute() or "/" in item or "\\" in item:
            try:
                resolved = candidate.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise ConfigTransactionError(
                    f"Executable path cannot be resolved: {item}"
                ) from exc
            if not resolved.is_file():
                raise ConfigTransactionError(
                    f"Executable path is not a file: {resolved}"
                )

    allowed = _merge_strings(
        _require_string_list(execution, "allowed_executables"),
        additions,
    )
    candidate_text = _render_execution_toml(allowed)
    _validate_candidate(path, candidate_text, kind="execution")
    return _build_preview(
        "execution",
        path,
        original_text,
        candidate_text,
        restart_required=True,
    )


def ensure_preview_current(preview: ConfigPreview) -> None:
    current = preview.path.read_text(encoding="utf-8")
    current_sha = _sha256_text(current)
    if current_sha != preview.original_sha256:
        raise ConfigTransactionError(
            "Configuration changed after preview. Reload and review the new diff before applying."
        )


def commit_preview(preview: ConfigPreview) -> ConfigApplyResult:
    ensure_preview_current(preview)

    if not preview.changed:
        return ConfigApplyResult(
            kind=preview.kind,
            path=preview.path,
            changed=False,
            sha256_before=preview.original_sha256,
            sha256_after=preview.original_sha256,
            restart_required=preview.restart_required,
        )

    _validate_candidate(preview.path, preview.candidate_text, kind=preview.kind)
    _atomic_write_text(preview.path, preview.candidate_text)

    try:
        _validate_live_file(preview.path, preview.kind)
    except Exception:
        _atomic_write_text(preview.path, preview.original_text)
        raise

    return ConfigApplyResult(
        kind=preview.kind,
        path=preview.path,
        changed=True,
        sha256_before=preview.original_sha256,
        sha256_after=preview.candidate_sha256,
        restart_required=preview.restart_required,
    )


def rollback_preview(preview: ConfigPreview) -> None:
    current = preview.path.read_text(encoding="utf-8")
    current_sha = _sha256_text(current)
    if current_sha != preview.candidate_sha256:
        raise ConfigTransactionError(
            "Cannot rollback because the configuration changed after commit."
        )
    _atomic_write_text(preview.path, preview.original_text)
    _validate_live_file(preview.path, preview.kind)


def _build_preview(
    kind: ConfigKind,
    path: Path,
    original_text: str,
    candidate_text: str,
    *,
    restart_required: bool,
) -> ConfigPreview:
    diff = "".join(
        difflib.unified_diff(
            original_text.splitlines(keepends=True),
            candidate_text.splitlines(keepends=True),
            fromfile=str(path),
            tofile=f"{path} (candidate)",
        )
    )
    return ConfigPreview(
        kind=kind,
        path=path,
        original_text=original_text,
        original_sha256=_sha256_text(original_text),
        candidate_text=candidate_text,
        candidate_sha256=_sha256_text(candidate_text),
        diff=diff or "No changes.",
        restart_required=restart_required,
    )


def _read_toml(path: Path) -> tuple[str, dict]:
    try:
        text = path.read_text(encoding="utf-8")
        raw = tomllib.loads(text)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigTransactionError(
            f"Unable to read configuration {path}: {exc}"
        ) from exc
    if not isinstance(raw, dict):
        raise ConfigTransactionError("Configuration root must be a TOML table.")
    return text, raw


def _validate_candidate(path: Path, text: str, *, kind: ConfigKind) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.candidate-",
        suffix=".toml",
        dir=path.parent,
        text=True,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        _validate_live_file(temp_path, kind)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _validate_live_file(path: Path, kind: ConfigKind) -> None:
    if kind == "permissions":
        load_permission_config(path, control_plane_root=path.parent.parent)
    elif kind == "execution":
        load_execution_config(path)
    else:
        raise ConfigTransactionError(f"Unsupported config kind: {kind}")


def _atomic_write_text(path: Path, text: str) -> None:
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.commit-",
        suffix=".tmp",
        dir=path.parent,
        text=True,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, path)
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _render_permission_toml(
    read_roots: tuple[str, ...],
    write_roots: tuple[str, ...],
    denied_paths: tuple[str, ...],
    reject_symlink_writes: bool,
) -> str:
    lines = ["version = 1", "", "[permissions]", "", "read_roots = ["]
    lines.extend(f"    {_toml_string(value)}," for value in read_roots)
    lines.extend(["]", "", "write_roots = ["])
    lines.extend(f"    {_toml_string(value)}," for value in write_roots)
    lines.extend(["]", "", "denied_paths = ["])
    lines.extend(f"    {_toml_string(value)}," for value in denied_paths)
    lines.extend(
        [
            "]",
            "",
            f"reject_symlink_writes = {'true' if reject_symlink_writes else 'false'}",
            "",
        ]
    )
    return "\n".join(lines)


def _render_execution_toml(allowed: tuple[str, ...]) -> str:
    lines = ["version = 1", "", "[execution]", "allowed_executables = ["]
    lines.extend(f"    {_toml_string(value)}," for value in allowed)
    lines.extend(["]", ""])
    return "\n".join(lines)


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _require_string_list(table: dict, name: str) -> tuple[str, ...]:
    value = table.get(name)
    if not isinstance(value, list):
        raise ConfigTransactionError(f"'{name}' must be an array.")
    return tuple(_clean_strings(value))


def _clean_strings(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ConfigTransactionError("Configuration entries must be non-empty strings.")
        result.append(value.strip())
    return result


def _merge_strings(existing: Iterable[str], additions: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in (*tuple(existing), *tuple(_clean_strings(additions))):
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return tuple(result)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def prepare_permission_update(
    config_path: str | Path,
    *,
    read_roots: Iterable[str],
    write_roots: Iterable[str],
    denied_paths: Iterable[str],
    reject_symlink_writes: bool | None = None,
) -> ConfigPreview:
    path = Path(config_path).expanduser().absolute()
    original_text, raw = _read_toml(path)
    load_permission_config(path, control_plane_root=path.parent.parent)

    permissions = raw.get("permissions")
    if not isinstance(permissions, dict):
        raise ConfigTransactionError("Missing [permissions] table.")

    if reject_symlink_writes is None:
        reject_symlink_writes = permissions.get("reject_symlink_writes")
    if not isinstance(reject_symlink_writes, bool):
        raise ConfigTransactionError("'reject_symlink_writes' must be a boolean.")

    candidate = _render_permission_toml(
        _unique_strings(read_roots),
        _unique_strings(write_roots),
        _unique_strings(denied_paths),
        reject_symlink_writes,
    )
    _validate_candidate(path, candidate, kind="permissions")
    return _build_preview(
        "permissions", path, original_text, candidate, restart_required=False
    )


def prepare_execution_update(
    config_path: str | Path,
    *,
    allowed_executables: Iterable[str],
) -> ConfigPreview:
    path = Path(config_path).expanduser().absolute()
    original_text, _raw = _read_toml(path)
    load_execution_config(path)

    allowed = _unique_strings(allowed_executables)
    candidate_text = _render_execution_toml(allowed)
    _validate_candidate(path, candidate_text, kind="execution")
    return _build_preview(
        "execution", path, original_text, candidate_text, restart_required=True
    )


def prepare_restore_text(
    kind: ConfigKind,
    config_path: str | Path,
    candidate_text: str,
) -> ConfigPreview:
    path = Path(config_path).expanduser().absolute()
    original_text, _raw = _read_toml(path)
    _validate_candidate(path, candidate_text, kind=kind)
    return _build_preview(
        kind,
        path,
        original_text,
        candidate_text,
        restart_required=(kind == "execution"),
    )


def _unique_strings(values: Iterable[str]) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    for value in _clean_strings(values):
        key = value.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return tuple(result)
