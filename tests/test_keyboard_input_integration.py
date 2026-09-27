from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.audit import MutationAuditLogger
from core.focused_text import PywinautoFocusedValueBackend
from core.keyboard_input import Win32SendInputKeyboardBackend
from core.windowing import DesktopWindowService

pytestmark = pytest.mark.skipif(
    os.name != "nt",
    reason="Win32 SendInput integration requires Windows",
)


def _activate_qt_window(
    edit,
    app,
    qtest,
    tmp_path: Path,
) -> None:
    edit.show()
    edit.raise_()
    edit.setFocus()
    app.processEvents()
    qtest.qWait(100)

    service = DesktopWindowService(
        audit=MutationAuditLogger(
            tmp_path / "window-activation-audit.jsonl"
        )
    )
    result = service.activate_window(
        hwnd=int(edit.winId()),
        restore=False,
        timeout_ms=1500,
    )
    assert result["ok"] is True

    edit.setFocus()
    app.processEvents()
    qtest.qWait(100)
    assert edit.hasFocus()


def test_sendinput_reaches_owned_qt_line_edit(
    tmp_path: Path,
) -> None:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit

    app = QApplication.instance() or QApplication([])
    edit = QLineEdit()
    edit.setWindowTitle("MCP Vision keyboard integration target")
    edit.resize(640, 80)
    _activate_qt_window(
        edit,
        app,
        QTest,
        tmp_path,
    )

    try:
        backend = Win32SendInputKeyboardBackend()
        sent = backend.type_text(
            "MCP中文42",
            interval=0.005,
        )

        QTest.qWait(200)
        app.processEvents()

        assert sent == 14
        assert edit.text() == "MCP中文42"

        hotkey_sent = backend.hotkey(["ctrl", "a"])
        backend.type_text("replacement", interval=0.002)

        QTest.qWait(200)
        app.processEvents()

        assert hotkey_sent == 4
        assert edit.text() == "replacement"
    finally:
        edit.close()
        app.processEvents()


def test_focused_uia_value_reaches_owned_qt_line_edit(
    tmp_path: Path,
) -> None:
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit

    app = QApplication.instance() or QApplication([])
    edit = QLineEdit()
    edit.setWindowTitle("MCP Vision UIA integration target")
    edit.resize(640, 80)
    _activate_qt_window(
        edit,
        app,
        QTest,
        tmp_path,
    )

    try:
        backend = PywinautoFocusedValueBackend()

        first = backend.set_value(
            "UIA中文42",
            require_empty=True,
        )
        QTest.qWait(100)
        app.processEvents()

        assert first["applied"] is True
        assert first["verified"] is True
        assert first["backend"] == "uia_focused_value"
        assert first["previous_length"] == 0
        assert edit.text() == "UIA中文42"

        second = backend.set_value(
            "replacement",
            require_empty=False,
        )
        QTest.qWait(100)
        app.processEvents()

        assert second["applied"] is True
        assert second["verified"] is True
        assert second["previous_length"] == len("UIA中文42")
        assert edit.text() == "replacement"
    finally:
        edit.close()
        app.processEvents()
