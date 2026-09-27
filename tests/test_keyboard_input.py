from __future__ import annotations

from pathlib import Path

from core.audit import MutationAuditLogger
from core.desktop import DesktopService
from core.keyboard_input import (
    normalize_key_name,
    utf16_code_units,
    virtual_key_for_name,
)


class FakeKeyboardBackend:
    name = "fake_keyboard"
    diagnostic = None

    def __init__(self) -> None:
        self.calls = []

    def type_text(self, text: str, *, interval: float) -> int:
        self.calls.append(("type", text, interval))
        return len(utf16_code_units(text)) * 2

    def press_key(self, key: str) -> int:
        self.calls.append(("key", key))
        return 2

    def hotkey(self, keys: list[str]) -> int:
        self.calls.append(("hotkey", list(keys)))
        return len(keys) * 2


class FakeFocusedValueBackend:
    name = "fake_focused_value"
    diagnostic = None

    def __init__(
        self,
        value: str = "existing",
        *,
        unavailable_reason: str | None = None,
    ) -> None:
        self.value = value
        self.unavailable_reason = unavailable_reason
        self.calls = []

    def focused_control(self) -> dict:
        return {
            "available": True,
            "backend": self.name,
            "control": {
                "name": "Fake Edit",
                "automation_id": "fake-edit",
                "class_name": "Edit",
                "control_type_id": 50004,
                "process_id": 1234,
                "enabled": True,
                "is_password": False,
            },
        }

    def set_value(
        self,
        value: str,
        *,
        require_empty: bool,
    ) -> dict:
        self.calls.append((value, require_empty))
        if self.unavailable_reason is not None:
            return {
                "applied": False,
                "verified": False,
                "backend": self.name,
                "reason": self.unavailable_reason,
            }
        if require_empty and self.value:
            return {
                "applied": False,
                "verified": False,
                "backend": self.name,
                "reason": "nonempty_value",
                "previous_length": len(self.value),
            }

        previous = self.value
        self.value = value
        return {
            "applied": True,
            "verified": True,
            "backend": self.name,
            "previous_length": len(previous),
            "new_length": len(value),
            "control": {
                "automation_id": "fake-edit",
                "class_name": "Edit",
            },
        }


def _service(
    tmp_path: Path,
    backend: FakeKeyboardBackend,
    focused: FakeFocusedValueBackend | None = None,
    *,
    foreground_hwnd: int = 0,
) -> DesktopService:
    return DesktopService(
        audit=MutationAuditLogger(
            tmp_path / "desktop-keyboard-audit.jsonl"
        ),
        keyboard_backend=backend,
        focused_value_backend=(
            focused or FakeFocusedValueBackend()
        ),
        foreground_hwnd_getter=lambda: foreground_hwnd,
    )


def test_key_name_normalization_and_virtual_keys() -> None:
    assert normalize_key_name(" CONTROL ") == "ctrl"
    assert normalize_key_name("Return") == "enter"
    assert virtual_key_for_name("ctrl") == 0x11
    assert virtual_key_for_name("A") == 0x41
    assert virtual_key_for_name("9") == 0x39
    assert virtual_key_for_name("f12") == 0x7B


def test_utf16_code_units_preserve_surrogate_pairs() -> None:
    assert utf16_code_units("A") == [0x0041]
    assert utf16_code_units("中文") == [0x4E2D, 0x6587]
    assert utf16_code_units("😀") == [0xD83D, 0xDE00]


def test_desktop_service_dispatches_type_without_claiming_verification(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(tmp_path, backend)

    result = service.control(
        action="type",
        text="中文 input",
        interval_ms=25,
    )

    assert result["ok"] is True
    assert result["dispatch_status"] == "dispatched"
    assert result["verified"] is False
    assert result["keyboard_backend"] == "fake_keyboard"
    assert result["events_submitted"] == 16
    assert backend.calls == [
        ("type", "中文 input", 0.025),
    ]
    assert result["text_backend"] == "fake_keyboard"
    assert result["focused_value_reason"] == "nonempty_value"


def test_desktop_service_uses_uia_for_empty_focused_value(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    focused = FakeFocusedValueBackend(value="")
    service = _service(tmp_path, backend, focused)

    result = service.control(
        action="type",
        text="中文 input",
        interval_ms=25,
    )

    assert result["ok"] is True
    assert result["dispatch_status"] == "applied"
    assert result["verified"] is True
    assert result["text_backend"] == "fake_focused_value"
    assert result["events_submitted"] == 0
    assert result["previous_length"] == 0
    assert result["new_length"] == 8
    assert backend.calls == []
    assert focused.value == "中文 input"
    assert focused.calls == [("中文 input", True)]


def test_desktop_service_set_value_explicitly_replaces_focused_value(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    focused = FakeFocusedValueBackend(value="old text")
    service = _service(tmp_path, backend, focused)

    result = service.control(
        action="set_value",
        text="new text",
    )

    assert result["ok"] is True
    assert result["dispatch_status"] == "applied"
    assert result["verified"] is True
    assert result["text_backend"] == "fake_focused_value"
    assert result["events_submitted"] == 0
    assert result["previous_length"] == 8
    assert result["new_length"] == 8
    assert focused.value == "new text"
    assert focused.calls == [("new text", False)]
    assert backend.calls == []


def test_desktop_service_set_value_fails_without_value_pattern(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    focused = FakeFocusedValueBackend(
        unavailable_reason="no_value_pattern",
    )
    service = _service(tmp_path, backend, focused)

    result = service.control(
        action="set_value",
        text="new text",
    )

    assert result["ok"] is False
    assert result["error_code"] == "ValueError"
    assert "no_value_pattern" in result["error"]
    assert backend.calls == []


def test_desktop_service_dispatches_key_and_hotkey(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(tmp_path, backend)

    key_result = service.control(
        action="key",
        keys="enter",
    )
    hotkey_result = service.control(
        action="hotkey",
        keys="ctrl+shift+p",
    )

    assert key_result["events_submitted"] == 2
    assert hotkey_result["events_submitted"] == 6
    assert hotkey_result["verified"] is False
    assert backend.calls == [
        ("key", "enter"),
        ("hotkey", ["ctrl", "shift", "p"]),
    ]


def test_key_action_rejects_hotkey_syntax_with_actionable_error(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(tmp_path, backend)

    result = service.control(
        action="key",
        keys="ctrl+t",
    )

    assert result["ok"] is False
    assert result["error_code"] == "ValueError"
    assert "action='hotkey'" in result["error"]
    assert "ctrl+t" in result["error"]
    assert backend.calls == []


def test_foreground_precondition_blocks_dispatch_on_mismatch(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(
        tmp_path,
        backend,
        foreground_hwnd=222,
    )

    result = service.control(
        action="key",
        keys="enter",
        expected_foreground_hwnd=111,
    )

    assert result["ok"] is False
    assert result["error_code"] == "DesktopSafetyError"
    assert "expected hwnd 111" in result["error"]
    assert "actual 222" in result["error"]
    assert backend.calls == []


def test_focused_control_precondition_blocks_dispatch_on_mismatch(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(tmp_path, backend)

    result = service.control(
        action="key",
        keys="enter",
        expected_focused_class_name="OmniboxViewViews",
    )

    assert result["ok"] is False
    assert result["error_code"] == "DesktopSafetyError"
    assert "class_name mismatch" in result["error"]
    assert backend.calls == []


def test_guarded_input_reports_verified_preconditions(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(
        tmp_path,
        backend,
        foreground_hwnd=123,
    )

    result = service.control(
        action="hotkey",
        keys="ctrl+t",
        expected_foreground_hwnd=123,
        expected_focused_automation_id="fake-edit",
        expected_focused_class_name="Edit",
    )

    assert result["ok"] is True
    assert result["preconditions"]["foreground_hwnd"] == 123
    control = result["preconditions"]["focused_control"]
    assert control["automation_id"] == "fake-edit"
    assert control["class_name"] == "Edit"
    assert backend.calls == [
        ("hotkey", ["ctrl", "t"]),
    ]


def test_status_reports_keyboard_backend(
    tmp_path: Path,
) -> None:
    backend = FakeKeyboardBackend()
    service = _service(tmp_path, backend)

    status = service.status()

    assert status["keyboard_backend"] == "fake_keyboard"
    assert status["keyboard_backend_diagnostic"] is None
    assert status["focused_value_backend"] == "fake_focused_value"
    assert status["focused_value_backend_diagnostic"] is None
