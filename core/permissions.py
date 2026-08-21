from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

from .filesystem import normalize_path


PermissionOperation = Literal[
    "read",
    "write",
]


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """
    Result of one permission check.
    """

    allowed: bool
    operation: PermissionOperation
    requested_path: str
    resolved_path: str
    reason: str
    matched_root: str | None = None
    blocked_by: str | None = None


class PermissionManager:
    """
    Central filesystem permission manager.

    Security principles:

    1. Default deny.
    2. Deny rules override allow rules.
    3. Read and write permissions are independent.
    4. Permission checks use resolved paths.
    5. Write access through symlinks/junctions is rejected
       by default.
    """

    def __init__(
        self,
        *,
        read_roots: list[str] | tuple[str, ...] = (),
        write_roots: list[str] | tuple[str, ...] = (),
        denied_paths: list[str] | tuple[str, ...] = (),
        reject_symlink_writes: bool = True,
    ) -> None:

        self._read_roots = self._normalize_paths(
            read_roots
        )

        self._write_roots = self._normalize_paths(
            write_roots
        )

        self._denied_paths = self._normalize_paths(
            denied_paths
        )

        self._reject_symlink_writes = (
            reject_symlink_writes
        )

    # ========================================================
    # Public properties
    # ========================================================

    @property
    def read_roots(self) -> tuple[Path, ...]:
        return self._read_roots

    @property
    def write_roots(self) -> tuple[Path, ...]:
        return self._write_roots

    @property
    def denied_paths(self) -> tuple[Path, ...]:
        return self._denied_paths

    @property
    def reject_symlink_writes(self) -> bool:
        return self._reject_symlink_writes

    # ========================================================
    # Public permission checks
    # ========================================================

    def check_read(
        self,
        path: str,
    ) -> PermissionDecision:
        """
        Check whether a path may be read.
        """

        return self._check(
            operation="read",
            path=path,
        )

    def check_write(
        self,
        path: str,
    ) -> PermissionDecision:
        """
        Check whether a path may be written.
        """

        return self._check(
            operation="write",
            path=path,
        )

    def can_read(
        self,
        path: str,
    ) -> bool:
        """
        Convenience boolean read check.
        """

        return self.check_read(path).allowed

    def can_write(
        self,
        path: str,
    ) -> bool:
        """
        Convenience boolean write check.
        """

        return self.check_write(path).allowed

    def require_read(
        self,
        path: str,
    ) -> Path:
        """
        Require read permission.

        Returns the resolved path when allowed.
        Raises PermissionError when denied.
        """

        decision = self.check_read(path)

        if not decision.allowed:
            raise PermissionError(
                decision.reason
            )

        return Path(
            decision.resolved_path
        )

    def require_write(
        self,
        path: str,
    ) -> Path:
        """
        Require write permission.

        Returns the resolved path when allowed.
        Raises PermissionError when denied.
        """

        decision = self.check_write(path)

        if not decision.allowed:
            raise PermissionError(
                decision.reason
            )

        return Path(
            decision.resolved_path
        )

    # ========================================================
    # Core permission logic
    # ========================================================

    def _check(
        self,
        *,
        operation: PermissionOperation,
        path: str,
    ) -> PermissionDecision:

        if not isinstance(path, str):
            raise TypeError(
                "path must be a string."
            )

        if not path.strip():
            return PermissionDecision(
                allowed=False,
                operation=operation,
                requested_path=path,
                resolved_path="",
                reason="Path cannot be empty.",
            )

        try:
            resolved = normalize_path(path)

        except (
            OSError,
            RuntimeError,
            ValueError,
        ) as exc:

            return PermissionDecision(
                allowed=False,
                operation=operation,
                requested_path=path,
                resolved_path="",
                reason=(
                    "Unable to resolve path: "
                    f"{exc}"
                ),
            )

        # ----------------------------------------------------
        # Deny always wins
        # ----------------------------------------------------

        blocked_by = self._find_matching_root(
            resolved,
            self._denied_paths,
        )

        if blocked_by is not None:

            return PermissionDecision(
                allowed=False,
                operation=operation,
                requested_path=path,
                resolved_path=str(resolved),
                reason=(
                    "Path is blocked by a deny rule."
                ),
                blocked_by=str(blocked_by),
            )

        # ----------------------------------------------------
        # Write-specific symlink/junction protection
        # ----------------------------------------------------

        if (
            operation == "write"
            and self._reject_symlink_writes
        ):

            link = self._find_link_component(
                path
            )

            if link is not None:

                return PermissionDecision(
                    allowed=False,
                    operation=operation,
                    requested_path=path,
                    resolved_path=str(resolved),
                    reason=(
                        "Write access through a symbolic "
                        "link or junction is not allowed."
                    ),
                    blocked_by=str(link),
                )

        # ----------------------------------------------------
        # Choose operation-specific allow roots
        # ----------------------------------------------------

        if operation == "read":
            allowed_roots = self._read_roots

        elif operation == "write":
            allowed_roots = self._write_roots

        else:
            raise ValueError(
                f"Unsupported operation: {operation}"
            )

        # ----------------------------------------------------
        # Default deny
        # ----------------------------------------------------

        if not allowed_roots:

            return PermissionDecision(
                allowed=False,
                operation=operation,
                requested_path=path,
                resolved_path=str(resolved),
                reason=(
                    f"No {operation} roots are configured."
                ),
            )

        matched_root = self._find_matching_root(
            resolved,
            allowed_roots,
        )

        if matched_root is None:

            return PermissionDecision(
                allowed=False,
                operation=operation,
                requested_path=path,
                resolved_path=str(resolved),
                reason=(
                    f"Path is outside all allowed "
                    f"{operation} roots."
                ),
            )

        return PermissionDecision(
            allowed=True,
            operation=operation,
            requested_path=path,
            resolved_path=str(resolved),
            reason="Permission granted.",
            matched_root=str(matched_root),
        )

    # ========================================================
    # Path helpers
    # ========================================================

    @staticmethod
    def _normalize_paths(
        paths: list[str] | tuple[str, ...],
    ) -> tuple[Path, ...]:
        """
        Normalize and deduplicate configured paths.
        """

        result: list[Path] = []
        seen: set[str] = set()

        for value in paths:

            if not isinstance(value, str):
                raise TypeError(
                    "Configured paths must be strings."
                )

            if not value.strip():
                continue

            path = normalize_path(value)

            key = PermissionManager._path_key(
                path
            )

            if key in seen:
                continue

            seen.add(key)
            result.append(path)

        return tuple(result)

    @staticmethod
    def _path_key(
        path: Path,
    ) -> str:
        """
        Produce a platform-normalized path comparison key.

        On Windows, os.path.normcase also handles
        case-insensitive comparisons.
        """

        return os.path.normcase(
            os.path.normpath(
                str(path)
            )
        )

    @staticmethod
    def _is_within(
        path: Path,
        root: Path,
    ) -> bool:
        """
        Return True when path is root itself or is inside root.

        os.path.commonpath is used instead of string prefix
        matching, so:

            D:\\Model2

        does not incorrectly match:

            D:\\Model
        """

        path_key = PermissionManager._path_key(
            path
        )

        root_key = PermissionManager._path_key(
            root
        )

        try:
            common = os.path.commonpath(
                [
                    path_key,
                    root_key,
                ]
            )

        except ValueError:
            # Usually different Windows drives.
            return False

        return common == root_key

    @classmethod
    def _find_matching_root(
        cls,
        path: Path,
        roots: tuple[Path, ...],
    ) -> Path | None:
        """
        Return the most specific matching root.
        """

        matches = [
            root
            for root in roots
            if cls._is_within(
                path,
                root,
            )
        ]

        if not matches:
            return None

        return max(
            matches,
            key=lambda item: len(
                cls._path_key(item)
            ),
        )

    @staticmethod
    def _find_link_component(
        path: str,
    ) -> Path | None:
        """
        Detect an existing symlink or Windows junction
        anywhere in the original path.

        This check is intentionally performed on the
        unresolved path. Once resolve() has been called,
        the link itself may no longer be visible.
        """

        expanded = os.path.expanduser(
            path
        )

        absolute = Path(
            os.path.abspath(expanded)
        )

        components = (
            list(reversed(absolute.parents))
            + [absolute]
        )

        for component in components:

            try:

                if component.is_symlink():
                    return component

                is_junction = getattr(
                    component,
                    "is_junction",
                    None,
                )

                if (
                    is_junction is not None
                    and is_junction()
                ):
                    return component

            except OSError:
                # Permission evaluation still continues.
                # The resolved-path allow/deny rules remain
                # authoritative.
                continue

        return None
