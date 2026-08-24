from __future__ import annotations

from pathlib import Path
import os
from datetime import datetime


def _trace(stage: str) -> None:
    target = os.environ.get("LOCAL_MCP_SMOKE_TRACE")
    if not target:
        return
    try:
        with Path(target).open("a", encoding="utf-8") as file:
            file.write(f"{datetime.now().isoformat()} main_window:{stage}\n")
    except OSError:
        pass


from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from control_center import __version__
from control_center.backend import ControlCenterBackend
from control_center.icons import create_app_icon
from control_center.i18n import (
    LANGUAGE_NAMES,
    SUPPORTED_LANGUAGES,
    current_language,
    set_language,
    tr,
    translate_widget_tree,
)
from control_center.pages.agent_tasks_page import AgentTasksPage
from control_center.pages.audit_page import AuditPage
from control_center.pages.execution_page import ExecutionPage
from control_center.pages.diagnostics_page import DiagnosticsPage
from control_center.pages.permissions_page import PermissionsPage
from control_center.pages.policy_page import PolicyPage
from control_center.pages.service_page import ServicePage
from control_center.pages.image_autosave_page import ImageAutosavePage


class MainWindow(QMainWindow):
    def __init__(self, project_root: str | Path) -> None:
        _trace("enter")
        super().__init__()
        _trace("qmainwindow_ready")
        self.backend = ControlCenterBackend(project_root)
        _trace("backend_ready")
        self.app_icon = create_app_icon()
        self.setWindowIcon(self.app_icon)
        self.setWindowTitle("Local File MCP Control Center")
        self.resize(1120, 760)
        self.setMinimumSize(QSize(900, 620))

        self.navigation = QListWidget()
        self.navigation.setObjectName("navigation")
        self.navigation.setFixedWidth(210)
        self.navigation.setSpacing(4)

        self.stack = QStackedWidget()
        _trace("before_service")
        service_page = ServicePage(self.backend)
        _trace("after_service")
        agent_tasks_page = AgentTasksPage(self.backend)
        _trace("after_agent_tasks")
        permissions_page = PermissionsPage(self.backend)
        _trace("after_permissions")
        execution_page = ExecutionPage(self.backend)
        _trace("after_execution")
        policy_page = PolicyPage(self.backend)
        _trace("after_policy")
        diagnostics_page = DiagnosticsPage(self.backend)
        _trace("after_diagnostics")
        audit_page = AuditPage(self.backend)
        _trace("after_audit")
        image_autosave_page = ImageAutosavePage(self.backend)
        _trace("after_image_autosave")
        self.pages = [
            ("nav.service", service_page),
            ("nav.agent_tasks", agent_tasks_page),
            ("nav.permissions", permissions_page),
            ("nav.execution", execution_page),
            ("nav.policy", policy_page),
            ("nav.diagnostics", diagnostics_page),
            ("nav.audit", audit_page),
            ("nav.image_autosave", image_autosave_page),
        ]
        for nav_key, page in self.pages:
            item = QListWidgetItem(tr(nav_key))
            item.setSizeHint(QSize(180, 44))
            self.navigation.addItem(item)
            self.stack.addWidget(page)

        brand = QLabel("Local File MCP")
        brand.setObjectName("brandLabel")
        version = QLabel(f"Control Center {__version__}")
        version.setObjectName("versionLabel")
        self.language_label = QLabel("Language")
        self.language_label.setObjectName("versionLabel")
        self.language_combo = QComboBox()
        for code in SUPPORTED_LANGUAGES:
            self.language_combo.addItem(LANGUAGE_NAMES[code], code)
        selected = self.language_combo.findData(current_language())
        if selected >= 0:
            self.language_combo.setCurrentIndex(selected)

        sidebar = QVBoxLayout()
        sidebar.setContentsMargins(16, 20, 12, 16)
        sidebar.addWidget(brand)
        sidebar.addWidget(version)
        sidebar.addSpacing(18)
        sidebar.addWidget(self.navigation, 1)
        sidebar.addSpacing(12)
        sidebar.addWidget(self.language_label)
        sidebar.addWidget(self.language_combo)

        sidebar_widget = QWidget()
        sidebar_widget.setObjectName("sidebar")
        sidebar_widget.setLayout(sidebar)

        content = QWidget()
        content_layout = QHBoxLayout(content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        content_layout.addWidget(sidebar_widget)
        content_layout.addWidget(self.stack, 1)
        self.setCentralWidget(content)

        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            page.layout().setContentsMargins(28, 26, 28, 24)

        self.navigation.currentRowChanged.connect(self.stack.setCurrentIndex)
        self.navigation.setCurrentRow(0)
        self.language_combo.currentIndexChanged.connect(self._language_changed)

        self.tray_icon = QSystemTrayIcon(self.app_icon, self)
        self.tray_menu = QMenu(self)
        self.tray_show_action = QAction(self)
        self.tray_quit_action = QAction(self)
        self.tray_menu.addAction(self.tray_show_action)
        self.tray_menu.addSeparator()
        self.tray_menu.addAction(self.tray_quit_action)
        self.tray_icon.setContextMenu(self.tray_menu)
        self.tray_show_action.triggered.connect(self._show_from_tray)
        self.tray_quit_action.triggered.connect(self._quit_from_tray)
        self.tray_icon.activated.connect(self._tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray_icon.show()

        self.setStyleSheet(_STYLE)
        _trace("before_apply_language")
        self._apply_language()
        _trace("ready")

    def _language_changed(self, index: int) -> None:
        code = self.language_combo.itemData(index)
        if not isinstance(code, str):
            return
        set_language(code)
        self._apply_language()

    def _apply_language(self) -> None:
        translate_widget_tree(self)
        self.setWindowTitle(tr("app.title"))
        self.tray_icon.setToolTip(tr("app.title"))
        self.tray_show_action.setText(tr("tray.show"))
        self.tray_quit_action.setText(tr("tray.quit"))
        for index, (nav_key, page) in enumerate(self.pages):
            self.navigation.item(index).setText(tr(nav_key))
            retranslate = getattr(page, "retranslate", None)
            if callable(retranslate):
                retranslate()


    def _show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit_from_tray(self) -> None:
        from PySide6.QtWidgets import QApplication

        self.tray_icon.hide()
        QApplication.instance().quit()

    def _tray_activated(self, reason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._show_from_tray()


_STYLE = """
QMainWindow, QWidget {
    background: #f6f7f9;
    color: #20242a;
    font-size: 14px;
}
#sidebar {
    background: #171a1f;
}
#sidebar QLabel {
    background: transparent;
}
#brandLabel {
    color: #f5f7fa;
    font-size: 18px;
    font-weight: 700;
}
#versionLabel {
    color: #f5f7fa;
    background: transparent;
    font-size: 12px;
}
#sidebar QComboBox {
    color: #f5f7fa;
    background: #20252c;
    border: 1px solid #363d47;
    border-radius: 6px;
    min-height: 32px;
    padding: 0 10px;
}
#sidebar QComboBox:hover {
    border-color: #596473;
}
#sidebar QComboBox QAbstractItemView {
    color: #20242a;
    background: #ffffff;
    selection-background-color: #e9edf2;
}
#navigation {
    background: transparent;
    border: 0;
    color: #bdc5d1;
    outline: 0;
}
#navigation::item {
    border-radius: 7px;
    padding-left: 12px;
}
#navigation::item:selected {
    background: #2b313b;
    color: #ffffff;
}
#navigation::item:hover:!selected {
    background: #22272f;
}
#pageTitle {
    font-size: 26px;
    font-weight: 700;
    color: #16191d;
}
#pageSubtitle, #hintLabel {
    color: #6f7783;
}
#sectionTitle {
    font-size: 16px;
    font-weight: 700;
    color: #20242a;
}
#diagnosticOverall {
    font-size: 17px;
    font-weight: 700;
}
QGroupBox {
    border: 1px solid #d9dde3;
    border-radius: 8px;
    margin-top: 10px;
    padding: 12px;
    font-weight: 600;
    background: #ffffff;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 5px;
}
QLineEdit, QListWidget, QTableWidget {
    background: #ffffff;
    border: 1px solid #d9dde3;
    border-radius: 7px;
    alternate-background-color: #f8f9fb;
}
QPushButton {
    min-height: 34px;
    padding: 0 14px;
    border: 1px solid #cbd1d9;
    border-radius: 6px;
    background: #ffffff;
}
QPushButton:hover:!disabled {
    background: #f0f2f5;
}
QPushButton:disabled {
    color: #a4aab3;
    background: #f2f3f5;
}
#primaryButton {
    background: #20242a;
    color: #ffffff;
    border-color: #20242a;
}
QLabel[state="ok"] {
    color: #157347;
    font-weight: 700;
}
QLabel[state="off"] {
    color: #8a3b3b;
    font-weight: 700;
}
QHeaderView::section {
    background: #eef1f4;
    padding: 7px;
    border: 0;
    border-bottom: 1px solid #d9dde3;
    font-weight: 600;
}
"""
