from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any


@dataclass(slots=True)
class OperationResult:
    """Unified result envelope for file mutation tools."""

    ok: bool
    operation: str
    path: str
    message: str | None = None
    bytes_written: int = 0
    sha256_before: str | None = None
    sha256_after: str | None = None
    target: str | None = None
    audit_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            key: value
            for key, value in asdict(self).items()
            if value is not None
        }


@dataclass(slots=True)
class OperationFailure:
    """Unified failure envelope for file mutation tools."""

    ok: bool
    operation: str
    path: str
    error_code: str
    error: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
