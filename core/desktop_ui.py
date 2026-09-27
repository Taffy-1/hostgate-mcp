from __future__ import annotations

import hashlib
import json
import threading
from typing import Any, Callable, Protocol

from core.audit import MutationAuditLogger, create_default_mutation_audit_logger


class DesktopUIError(RuntimeError):
    """Base error for Windows UI Automation operations."""


class DesktopUIBackendUnavailable(DesktopUIError):
    """Raised when the optional UIA backend cannot be loaded."""


class DesktopUIUnsupportedPattern(DesktopUIError):
    """Raised when a control does not expose the requested UIA pattern."""


class _UIABackend(Protocol):
    def root(self, hwnd: int) -> Any: ...
    def children(self, node: Any) -> list[Any]: ...
    def properties(self, node: Any) -> dict[str, Any]: ...
    def invoke(self, node: Any) -> None: ...
    def set_value(self, node: Any, value: str) -> None: ...


class _PywinautoUIABackend:
    """Optional pywinauto UIA adapter loaded only on the first UIA call."""

    def __init__(self) -> None:
        try:
            from pywinauto import Desktop
        except ImportError as exc:
            raise DesktopUIBackendUnavailable(
                "Windows UIA backend requires dependency 'pywinauto'."
            ) from exc
        self._desktop = Desktop(backend="uia")

    def root(self, hwnd: int) -> Any:
        try:
            return self._desktop.window(handle=hwnd).wrapper_object()
        except Exception as exc:
            raise ValueError(f"Unable to attach UIA to hwnd={hwnd}: {exc}") from exc

    @staticmethod
    def children(node: Any) -> list[Any]:
        try:
            return list(node.children())
        except Exception as exc:
            raise DesktopUIError(f"Unable to enumerate UIA children: {exc}") from exc

    @staticmethod
    def properties(node: Any) -> dict[str, Any]:
        info = getattr(node, "element_info", None)

        def read(name: str, default: Any = None) -> Any:
            try:
                return getattr(info, name)
            except Exception:
                return default

        rect = None
        try:
            value = node.rectangle()
            rect = {
                "left": int(value.left),
                "top": int(value.top),
                "right": int(value.right),
                "bottom": int(value.bottom),
                "width": max(0, int(value.right) - int(value.left)),
                "height": max(0, int(value.bottom) - int(value.top)),
            }
        except Exception:
            pass

        return {
            "name": str(read("name", "") or ""),
            "control_type": str(read("control_type", "") or ""),
            "automation_id": str(read("automation_id", "") or ""),
            "class_name": str(read("class_name", "") or ""),
            "enabled": bool(read("enabled", False)),
            "visible": bool(read("visible", False)),
            "rectangle": rect,
        }

    @staticmethod
    def invoke(node: Any) -> None:
        method = getattr(node, "invoke", None)
        if not callable(method):
            raise DesktopUIUnsupportedPattern(
                "Target control does not expose the UIA Invoke pattern."
            )
        try:
            method()
        except Exception as exc:
            raise DesktopUIError(f"UIA Invoke failed: {exc}") from exc

    @staticmethod
    def set_value(node: Any, value: str) -> None:
        iface_value = getattr(node, "iface_value", None)
        if iface_value is None:
            raise DesktopUIUnsupportedPattern(
                "Target control does not expose the UIA Value pattern."
            )
        try:
            iface_value.SetValue(value)
        except Exception as exc:
            raise DesktopUIError(f"UIA Value.SetValue failed: {exc}") from exc


class DesktopUIService:
    """Bounded Windows UIA observation and pattern-based mutation service."""

    def __init__(
        self,
        audit: MutationAuditLogger | None = None,
        *,
        backend: _UIABackend | None = None,
        backend_factory: Callable[[], _UIABackend] | None = None,
    ) -> None:
        self.audit = audit or create_default_mutation_audit_logger()
        self._backend = backend
        self._backend_factory = backend_factory or _PywinautoUIABackend
        self._lock = threading.RLock()

    def tree(self, *, hwnd: int, max_depth: int = 4, max_nodes: int = 300) -> dict[str, Any]:
        hwnd = self._require_hwnd(hwnd)
        max_depth = self._bounded_int("max_depth", max_depth, 0, 10)
        max_nodes = self._bounded_int("max_nodes", max_nodes, 1, 1000)
        backend = self._get_backend()
        root = backend.root(hwnd)
        count = 0
        truncated = False

        def visit(node: Any, depth: int, path: str) -> dict[str, Any]:
            nonlocal count, truncated
            count += 1
            record = dict(backend.properties(node))
            record["path"] = path
            record["depth"] = depth
            record["children"] = []
            if depth >= max_depth or count >= max_nodes:
                if depth < max_depth:
                    try:
                        if backend.children(node):
                            truncated = True
                    except Exception:
                        pass
                return record
            children = backend.children(node)
            for index, child in enumerate(children):
                if count >= max_nodes:
                    truncated = True
                    break
                record["children"].append(visit(child, depth + 1, f"{path}.{index}"))
            return record

        return {
            "ok": True,
            "hwnd": hwnd,
            "tree": visit(root, 0, "0"),
            "node_count": count,
            "max_depth": max_depth,
            "max_nodes": max_nodes,
            "truncated": truncated,
        }

    def find_controls(
        self,
        *,
        hwnd: int,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
        max_results: int = 50,
    ) -> dict[str, Any]:
        hwnd = self._require_hwnd(hwnd)
        match = self._require_match(match)
        max_depth = self._bounded_int("max_depth", max_depth, 0, 20)
        max_results = self._bounded_int("max_results", max_results, 1, 200)
        if not any([name, control_type, automation_id]):
            raise ValueError("At least one selector is required: name, control_type, or automation_id.")

        backend = self._get_backend()
        root = backend.root(hwnd)
        results: list[dict[str, Any]] = []
        visited = 0
        stack: list[tuple[Any, int, str]] = [(root, 0, "0")]
        while stack:
            node, depth, path = stack.pop()
            visited += 1
            props = dict(backend.properties(node))
            if self._matches(props, name=name, control_type=control_type, automation_id=automation_id, match=match):
                props["path"] = path
                props["depth"] = depth
                results.append(props)
                if len(results) >= max_results:
                    break
            if depth < max_depth:
                children = backend.children(node)
                for index in range(len(children) - 1, -1, -1):
                    stack.append((children[index], depth + 1, f"{path}.{index}"))

        return {
            "ok": True,
            "hwnd": hwnd,
            "controls": results,
            "count": len(results),
            "visited_nodes": visited,
            "truncated": len(results) >= max_results,
            "selector": {
                "name": name,
                "control_type": control_type,
                "automation_id": automation_id,
                "match": match,
            },
        }

    def invoke_control(
        self,
        *,
        hwnd: int,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
    ) -> dict[str, Any]:
        return self._mutate(
            operation="desktop_invoke_control",
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
            value=None,
        )

    def set_value(
        self,
        *,
        hwnd: int,
        value: str,
        name: str = "",
        control_type: str = "",
        automation_id: str = "",
        match: str = "contains",
        max_depth: int = 8,
    ) -> dict[str, Any]:
        if not isinstance(value, str):
            raise TypeError("value must be a string.")
        if len(value) > 10000:
            raise ValueError("value exceeds 10000 characters.")
        return self._mutate(
            operation="desktop_set_value",
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
            value=value,
        )

    def _mutate(
        self,
        *,
        operation: str,
        hwnd: int,
        name: str,
        control_type: str,
        automation_id: str,
        match: str,
        max_depth: int,
        value: str | None,
    ) -> dict[str, Any]:
        hwnd = self._require_hwnd(hwnd)
        request_hash = self._request_hash(
            operation=operation,
            hwnd=hwnd,
            name=name,
            control_type=control_type,
            automation_id=automation_id,
            match=match,
            max_depth=max_depth,
            value=value,
        )
        event_id = self.audit.new_event_id()
        audit_path = f"desktop://uia/{hwnd}"
        self.audit.record_attempt(
            event_id=event_id,
            operation=operation,
            path=audit_path,
            sha256_before=request_hash,
        )
        try:
            backend = self._get_backend()
            node, target = self._resolve_one(
                backend,
                hwnd=hwnd,
                name=name,
                control_type=control_type,
                automation_id=automation_id,
                match=match,
                max_depth=max_depth,
            )
            with self._lock:
                if operation == "desktop_invoke_control":
                    backend.invoke(node)
                else:
                    assert value is not None
                    backend.set_value(node, value)
            self.audit.record_success(
                event_id=event_id,
                operation=operation,
                path=audit_path,
                bytes_written=0,
                sha256_before=request_hash,
                sha256_after=request_hash,
            )
            return {
                "ok": True,
                "hwnd": hwnd,
                "target": target,
                "action": "invoke" if operation == "desktop_invoke_control" else "set_value",
                "audit_id": event_id,
            }
        except Exception as exc:
            try:
                self.audit.record_failure(
                    event_id=event_id,
                    operation=operation,
                    path=audit_path,
                    error=exc,
                    sha256_before=request_hash,
                )
            except Exception:
                pass
            return {
                "ok": False,
                "hwnd": hwnd,
                "error_code": type(exc).__name__,
                "error": str(exc),
                "audit_id": event_id,
            }

    def _resolve_one(
        self,
        backend: _UIABackend,
        *,
        hwnd: int,
        name: str,
        control_type: str,
        automation_id: str,
        match: str,
        max_depth: int,
    ) -> tuple[Any, dict[str, Any]]:
        match = self._require_match(match)
        max_depth = self._bounded_int("max_depth", max_depth, 0, 20)
        if not any([name, control_type, automation_id]):
            raise ValueError("At least one selector is required: name, control_type, or automation_id.")

        root = backend.root(hwnd)
        matches: list[tuple[Any, dict[str, Any]]] = []
        stack: list[tuple[Any, int, str]] = [(root, 0, "0")]
        while stack:
            node, depth, path = stack.pop()
            props = dict(backend.properties(node))
            if self._matches(props, name=name, control_type=control_type, automation_id=automation_id, match=match):
                props["path"] = path
                props["depth"] = depth
                matches.append((node, props))
                if len(matches) > 1:
                    break
            if depth < max_depth:
                children = backend.children(node)
                for index in range(len(children) - 1, -1, -1):
                    stack.append((children[index], depth + 1, f"{path}.{index}"))

        if not matches:
            raise ValueError("No UIA control matched the selector.")
        if len(matches) > 1:
            raise ValueError("UIA selector is ambiguous; refine name/control_type/automation_id.")
        return matches[0]

    def _get_backend(self) -> _UIABackend:
        if self._backend is None:
            with self._lock:
                if self._backend is None:
                    self._backend = self._backend_factory()
        return self._backend

    @staticmethod
    def _matches(
        props: dict[str, Any],
        *,
        name: str,
        control_type: str,
        automation_id: str,
        match: str,
    ) -> bool:
        actual_name = str(props.get("name") or "")
        actual_type = str(props.get("control_type") or "")
        actual_id = str(props.get("automation_id") or "")
        if name:
            if match == "exact":
                if actual_name.casefold() != name.casefold():
                    return False
            elif name.casefold() not in actual_name.casefold():
                return False
        if control_type and actual_type.casefold() != control_type.casefold():
            return False
        if automation_id and actual_id.casefold() != automation_id.casefold():
            return False
        return True

    @staticmethod
    def _require_match(match: str) -> str:
        match = str(match).strip().lower()
        if match not in {"exact", "contains"}:
            raise ValueError("match must be 'exact' or 'contains'.")
        return match

    @staticmethod
    def _require_hwnd(hwnd: int) -> int:
        if not isinstance(hwnd, int) or isinstance(hwnd, bool):
            raise TypeError("hwnd must be an integer.")
        if hwnd <= 0:
            raise ValueError("hwnd must be a positive integer.")
        return hwnd

    @staticmethod
    def _bounded_int(name: str, value: int, minimum: int, maximum: int) -> int:
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{name} must be an integer.")
        if not minimum <= value <= maximum:
            raise ValueError(f"{name} must be between {minimum} and {maximum}.")
        return value

    @staticmethod
    def _request_hash(**values: Any) -> str:
        payload = json.dumps(
            values,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()
