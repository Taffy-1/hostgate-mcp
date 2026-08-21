from __future__ import annotations

import json
from pathlib import Path

from control_center.i18n import (
    LANG_EN,
    LANG_ZH,
    current_language,
    set_language,
    tr,
    tr_source,
)
from control_center.preferences import settings_path
from control_center.runtime import (
    is_project_root,
    remember_project_root,
    resolve_project_root,
)


def _make_project_root(root: Path) -> Path:
    (root / "config").mkdir(parents=True)
    (root / "scripts").mkdir()
    (root / "config" / "permissions.toml").write_text("version = 1\n", encoding="utf-8")
    (root / "config" / "execution.toml").write_text("version = 1\n", encoding="utf-8")
    (root / "server_http.py").write_text("# server\n", encoding="utf-8")
    (root / "scripts" / "start_mcp.ps1").write_text("# supervisor\n", encoding="utf-8")
    return root


def test_translation_switches_between_english_and_chinese():
    original = current_language()
    try:
        set_language(LANG_EN, persist=False)
        assert tr("nav.permissions") == "Permissions"
        assert tr_source("Review & Apply") == "Review & Apply"

        set_language(LANG_ZH, persist=False)
        assert tr("nav.permissions") == "权限"
        assert tr_source("Review & Apply") == "审核并应用"
    finally:
        set_language(original, persist=False)


def test_language_preference_is_persisted(monkeypatch, tmp_path):
    preference_file = tmp_path / "settings.json"
    monkeypatch.setenv("HOSTGATE_MCP_CONTROL_CENTER_SETTINGS", str(preference_file))
    original = current_language()
    try:
        set_language(LANG_ZH, persist=True)
        payload = json.loads(preference_file.read_text(encoding="utf-8"))
        assert payload["language"] == LANG_ZH
        assert settings_path() == preference_file.absolute()
    finally:
        set_language(original, persist=False)


def test_runtime_resolves_saved_project_root(monkeypatch, tmp_path):
    preference_file = tmp_path / "settings.json"
    monkeypatch.setenv("HOSTGATE_MCP_CONTROL_CENTER_SETTINGS", str(preference_file))
    root = _make_project_root(tmp_path / "project")

    assert is_project_root(root) is True
    remembered = remember_project_root(root)
    assert remembered == root.resolve()
    assert resolve_project_root() == root.resolve()


def test_runtime_rejects_incomplete_project_root(tmp_path):
    root = tmp_path / "incomplete"
    root.mkdir()
    assert is_project_root(root) is False


def test_permissions_page_retranslates_without_losing_pending_state(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from control_center.backend import PermissionSnapshot
    from control_center.i18n import translate_widget_tree
    from control_center.pages.permissions_page import PermissionsPage

    class StubBackend:
        def load_permissions(self):
            return PermissionSnapshot(
                read_roots=(r"D:\\Read",),
                write_roots=(r"D:\\Write",),
                denied_paths=(),
                reject_symlink_writes=True,
            )

    app = QApplication.instance() or QApplication([])
    original = current_language()
    try:
        set_language(LANG_EN, persist=False)
        page = PermissionsPage(StubBackend())
        page.read_group.list.addItem(r"D:\\Pending")
        page._update_pending()
        count_before = page.read_group.list.count()

        set_language(LANG_ZH, persist=False)
        translate_widget_tree(page)
        page.retranslate()
        assert page.apply_button.text() == "审核并应用"
        assert "策略分组" in page.pending_label.text()
        assert page.read_group.list.count() == count_before

        set_language(LANG_EN, persist=False)
        translate_widget_tree(page)
        page.retranslate()
        assert page.apply_button.text() == "Review & Apply"
        assert page.read_group.list.count() == count_before
        page.close()
    finally:
        set_language(original, persist=False)
        app.processEvents()


def test_application_icon_is_renderable(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from control_center.icons import create_app_icon

    app = QApplication.instance() or QApplication([])
    icon = create_app_icon()
    assert icon.isNull() is False
    assert icon.pixmap(32, 32).isNull() is False
    app.processEvents()
