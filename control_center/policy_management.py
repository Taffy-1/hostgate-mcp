from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
from uuid import uuid4

from core.permission_config import load_permission_manager
from control_center.config_transactions import (
    ConfigKind,
    ConfigPreview,
    prepare_restore_text,
)


@dataclass(frozen=True, slots=True)
class DecisionSummary:
    allowed: bool
    reason: str
    matched_root: str | None
    blocked_by: str | None


@dataclass(frozen=True, slots=True)
class PolicySimulation:
    path: str
    exists: bool
    is_directory: bool
    read: DecisionSummary
    write: DecisionSummary
    exec_cwd_allowed: bool
    exec_cwd_reason: str


@dataclass(frozen=True, slots=True)
class ConfigRevision:
    revision_id: str
    kind: ConfigKind
    created_at: str
    source_path: str
    sha256: str
    content: str


class RevisionStore:
    """Local control-plane revision store."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().absolute()

    def capture(self, preview: ConfigPreview) -> ConfigRevision | None:
        if not preview.changed:
            return None

        self.root.mkdir(parents=True, exist_ok=True)
        created_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        revision_id = (
            datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            + "-"
            + uuid4().hex[:10]
        )
        revision = ConfigRevision(
            revision_id=revision_id,
            kind=preview.kind,
            created_at=created_at,
            source_path=str(preview.path),
            sha256=preview.original_sha256,
            content=preview.original_text,
        )
        payload = {
            "schema_version": 1,
            "revision_id": revision.revision_id,
            "kind": revision.kind,
            "created_at": revision.created_at,
            "source_path": revision.source_path,
            "sha256": revision.sha256,
            "content": revision.content,
        }
        self._atomic_write(
            self.root / f"{revision.revision_id}.{revision.kind}.json",
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        )
        return revision

    def list(self, limit: int = 100) -> tuple[ConfigRevision, ...]:
        if limit <= 0 or not self.root.exists():
            return ()
        revisions: list[ConfigRevision] = []
        for path in sorted(self.root.glob("*.json"), reverse=True):
            revision = self._read_revision(path)
            if revision is not None:
                revisions.append(revision)
            if len(revisions) >= limit:
                break
        return tuple(revisions)

    def cleanup(self, keep_latest: int = 100) -> tuple[str, ...]:
        if not isinstance(keep_latest, int) or isinstance(keep_latest, bool) or keep_latest < 0:
            raise ValueError("keep_latest must be a non-negative integer.")
        revisions = self.list(1000000)
        obsolete = revisions[keep_latest:]
        removed: list[str] = []
        for revision in obsolete:
            matches = tuple(self.root.glob(f"{revision.revision_id}.*.json"))
            if len(matches) != 1:
                continue
            matches[0].unlink()
            removed.append(revision.revision_id)
        return tuple(removed)

    def get(self, revision_id: str) -> ConfigRevision:
        allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
        if not revision_id or any(ch not in allowed for ch in revision_id):
            raise ValueError("Invalid revision id.")
        matches = tuple(self.root.glob(f"{revision_id}.*.json"))
        if len(matches) != 1:
            raise FileNotFoundError(f"Revision not found: {revision_id}")
        revision = self._read_revision(matches[0])
        if revision is None:
            raise ValueError(f"Invalid revision record: {revision_id}")
        return revision

    def prepare_restore(
        self,
        revision_id: str,
        *,
        permission_path: str | Path,
        execution_path: str | Path,
    ) -> ConfigPreview:
        revision = self.get(revision_id)
        path = Path(
            permission_path if revision.kind == "permissions" else execution_path
        )
        return prepare_restore_text(revision.kind, path, revision.content)

    @staticmethod
    def _read_revision(path: Path) -> ConfigRevision | None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict) or raw.get("schema_version") != 1:
            return None
        try:
            kind = raw["kind"]
            if kind not in ("permissions", "execution"):
                return None
            content = str(raw["content"])
            sha256 = str(raw["sha256"])
            if hashlib.sha256(content.encode("utf-8")).hexdigest() != sha256:
                return None
            return ConfigRevision(
                revision_id=str(raw["revision_id"]),
                kind=kind,
                created_at=str(raw["created_at"]),
                source_path=str(raw["source_path"]),
                sha256=sha256,
                content=content,
            )
        except KeyError:
            return None

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent, text=True
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as file:
                file.write(text)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temp_path, path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise


def simulate_policy(config_path: str | Path, path: str) -> PolicySimulation:
    manager = load_permission_manager(
        config_path,
        control_plane_root=Path(config_path).expanduser().absolute().parent.parent,
    )
    read = manager.check_read(path)
    write = manager.check_write(path)

    resolved = Path(read.resolved_path or path).expanduser().absolute()
    exists = resolved.exists()
    is_directory = exists and resolved.is_dir()

    exec_allowed = read.allowed and write.allowed and is_directory
    if not read.allowed:
        exec_reason = f"Read denied: {read.reason}"
    elif not write.allowed:
        exec_reason = f"Write denied: {write.reason}"
    elif not exists or not is_directory:
        exec_reason = "Exec cwd must be an existing directory."
    else:
        exec_reason = "Allowed: cwd is readable, writable, and an existing directory."

    return PolicySimulation(
        path=str(resolved),
        exists=exists,
        is_directory=is_directory,
        read=_summary(read),
        write=_summary(write),
        exec_cwd_allowed=exec_allowed,
        exec_cwd_reason=exec_reason,
    )


def _summary(decision) -> DecisionSummary:
    return DecisionSummary(
        allowed=bool(decision.allowed),
        reason=str(decision.reason),
        matched_root=decision.matched_root,
        blocked_by=decision.blocked_by,
    )
