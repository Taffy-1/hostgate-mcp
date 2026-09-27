from __future__ import annotations

from typing import Any, Protocol


class FocusedTextError(RuntimeError):
    """Base error for focused-control text operations."""


class FocusedTextBackendUnavailable(FocusedTextError):
    """Raised when the focused text backend cannot be loaded."""


class FocusedTextOperationError(FocusedTextError):
    """Raised when a focused-control text mutation fails."""


class FocusedValueBackend(Protocol):
    name: str
    diagnostic: str | None

    def focused_control(self) -> dict[str, Any]: ...

    def set_value(
        self,
        value: str,
        *,
        require_empty: bool,
    ) -> dict[str, Any]: ...


class PywinautoFocusedValueBackend:
    """Lazy UIA ValuePattern adapter for the currently focused control."""

    name = "uia_focused_value"
    diagnostic = None

    def __init__(self) -> None:
        self._uia_defs = None

    def focused_control(self) -> dict[str, Any]:
        uia_defs = self._load_uia_defs()

        try:
            element = uia_defs.IUIA().get_focused_element()
        except Exception as exc:
            raise FocusedTextOperationError(
                f"Unable to read the focused UIA element: {exc}"
            ) from exc

        if not element:
            return {
                "available": False,
                "backend": self.name,
                "reason": "no_focused_element",
                "control": None,
            }

        return {
            "available": True,
            "backend": self.name,
            "control": self._element_metadata(element),
        }

    def set_value(
        self,
        value: str,
        *,
        require_empty: bool,
    ) -> dict[str, Any]:
        if not isinstance(value, str):
            raise TypeError("value must be a string.")

        uia_defs = self._load_uia_defs()

        try:
            element = uia_defs.IUIA().get_focused_element()
        except Exception as exc:
            raise FocusedTextOperationError(
                f"Unable to read the focused UIA element: {exc}"
            ) from exc

        if not element:
            return self._not_applied("no_focused_element")

        metadata = self._element_metadata(element)

        if metadata["is_password"]:
            return self._not_applied(
                "password_control",
                control=metadata,
            )
        if not metadata["enabled"]:
            return self._not_applied(
                "disabled_control",
                control=metadata,
            )

        try:
            iface_value = uia_defs.get_elem_interface(
                element,
                "Value",
            )
        except uia_defs.NoPatternInterfaceError:
            return self._not_applied(
                "no_value_pattern",
                control=metadata,
            )
        except Exception as exc:
            raise FocusedTextOperationError(
                f"Unable to acquire UIA ValuePattern: {exc}"
            ) from exc

        try:
            if bool(iface_value.CurrentIsReadOnly):
                return self._not_applied(
                    "read_only_control",
                    control=metadata,
                )
            current_value = str(iface_value.CurrentValue or "")
        except Exception as exc:
            raise FocusedTextOperationError(
                f"Unable to read UIA ValuePattern state: {exc}"
            ) from exc

        if require_empty and current_value:
            return self._not_applied(
                "nonempty_value",
                control=metadata,
                previous_length=len(current_value),
            )

        try:
            iface_value.SetValue(value)
            actual_value = str(iface_value.CurrentValue or "")
        except Exception as exc:
            raise FocusedTextOperationError(
                f"UIA ValuePattern.SetValue failed: {exc}"
            ) from exc

        if actual_value != value:
            raise FocusedTextOperationError(
                "UIA ValuePattern read-back verification failed."
            )

        return {
            "applied": True,
            "verified": True,
            "backend": self.name,
            "previous_length": len(current_value),
            "new_length": len(value),
            "control": metadata,
        }

    def _load_uia_defs(self):
        if self._uia_defs is not None:
            return self._uia_defs

        try:
            from pywinauto import uia_defines
        except ImportError as exc:
            raise FocusedTextBackendUnavailable(
                "Focused UIA text input requires dependency 'pywinauto'."
            ) from exc

        self._uia_defs = uia_defines
        return uia_defines

    @staticmethod
    def _not_applied(
        reason: str,
        *,
        control: dict[str, Any] | None = None,
        previous_length: int | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "applied": False,
            "verified": False,
            "backend": PywinautoFocusedValueBackend.name,
            "reason": reason,
        }
        if control is not None:
            result["control"] = control
        if previous_length is not None:
            result["previous_length"] = previous_length
        return result

    @staticmethod
    def _element_metadata(
        element: Any,
    ) -> dict[str, Any]:
        def read(name: str, default: Any) -> Any:
            try:
                return getattr(element, name)
            except Exception:
                return default

        return {
            "name": str(read("CurrentName", "") or ""),
            "automation_id": str(
                read("CurrentAutomationId", "") or ""
            ),
            "class_name": str(
                read("CurrentClassName", "") or ""
            ),
            "control_type_id": int(
                read("CurrentControlType", 0) or 0
            ),
            "process_id": int(
                read("CurrentProcessId", 0) or 0
            ),
            "enabled": bool(
                read("CurrentIsEnabled", False)
            ),
            "is_password": bool(
                read("CurrentIsPassword", False)
            ),
        }
