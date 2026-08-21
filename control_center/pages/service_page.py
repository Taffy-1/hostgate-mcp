from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from control_center.backend import ControlCenterBackend, ControlCenterError
from control_center.i18n import tr


class ServicePage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend

        title = QLabel("Service")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Manage the Windows Scheduled Task and the active local MCP HTTP server."
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)

        self.health_value = QLabel("—")
        self.task_value = QLabel("—")
        self.pid_value = QLabel("—")
        self.started_value = QLabel("—")
        self.command_value = QLabel("—")
        self.command_value.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.command_value.setWordWrap(True)
        self.operation_value = QLabel(tr("service.no_action"))
        self.operation_value.setObjectName("hintLabel")
        self.operation_value.setWordWrap(True)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        form.addRow("Local endpoint", self.health_value)
        form.addRow("Scheduled Task", self.task_value)
        form.addRow("Server PID", self.pid_value)
        form.addRow("Started", self.started_value)
        form.addRow("Command", self.command_value)
        form.addRow("Last operation", self.operation_value)

        self.start_button = QPushButton("Start")
        self.stop_button = QPushButton("Stop")
        self.restart_button = QPushButton("Restart")
        self.refresh_button = QPushButton("Refresh")
        self.restart_button.setObjectName("primaryButton")

        actions = QHBoxLayout()
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.restart_button)
        actions.addStretch(1)
        actions.addWidget(self.refresh_button)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(18)
        layout.addLayout(form)
        layout.addSpacing(18)
        layout.addLayout(actions)
        layout.addStretch(1)

        self.refresh_button.clicked.connect(self.refresh)
        self.start_button.clicked.connect(lambda: self._run_action("start"))
        self.stop_button.clicked.connect(lambda: self._run_action("stop"))
        self.restart_button.clicked.connect(lambda: self._run_action("restart"))

        self._last_action: str | None = None
        self._last_outcome: str | None = None
        self._last_error: str | None = None
        self._last_status = None
        self.refresh()

    def retranslate(self) -> None:
        if self._last_status is not None:
            self.health_value.setText(
                tr("service.healthy")
                if self._last_status.local_healthy
                else tr("service.stopped")
            )
        self._render_operation_status()

    def refresh(self) -> None:
        try:
            status = self.backend.service_status()
        except Exception as exc:
            self._last_status = None
            self.health_value.setText(tr("common.error"))
            self.command_value.setText(str(exc))
            return

        self._last_status = status
        self.health_value.setText(tr("service.healthy") if status.local_healthy else tr("service.stopped"))
        self.health_value.setProperty("state", "ok" if status.local_healthy else "off")
        self.health_value.style().unpolish(self.health_value)
        self.health_value.style().polish(self.health_value)
        self.task_value.setText(status.task_state)
        self.pid_value.setText(str(status.server_pid) if status.server_pid else "—")
        self.started_value.setText(status.server_started or "—")
        self.command_value.setText(status.command_line or "—")


    def _render_operation_status(self) -> None:
        if self._last_action is None or self._last_outcome is None:
            self.operation_value.setText(tr("service.no_action"))
            return
        action_key = {
            "start": "service.start",
            "stop": "service.stop",
            "restart": "service.restart",
        }.get(self._last_action, "service.restart")
        action_text = tr(action_key)
        if self._last_outcome == "progress":
            self.operation_value.setText(tr("service.action_progress", action=action_text))
        elif self._last_outcome == "success":
            self.operation_value.setText(tr("service.action_succeeded", action=action_text))
        else:
            self.operation_value.setText(
                tr("service.action_failed", action=action_text, error=self._last_error or "")
            )

    def _run_action(self, action: str) -> None:
        buttons = [
            self.start_button,
            self.stop_button,
            self.restart_button,
            self.refresh_button,
        ]
        for button in buttons:
            button.setEnabled(False)
        self._last_action = action
        self._last_outcome = "progress"
        self._last_error = None
        self._render_operation_status()
        self.operation_value.setProperty("state", "")
        QApplication.processEvents()
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if action == "start":
                self.backend.start_service()
            elif action == "stop":
                self.backend.stop_service()
            else:
                self.backend.restart_service()
            self.refresh()
            self._last_outcome = "success"
            self._render_operation_status()
            self.operation_value.setProperty("state", "ok")
        except ControlCenterError as exc:
            self._last_outcome = "failure"
            self._last_error = str(exc)
            self._render_operation_status()
            self.operation_value.setProperty("state", "off")
            QMessageBox.critical(self, tr("service.action_failed_title"), str(exc))
        finally:
            self.operation_value.style().unpolish(self.operation_value)
            self.operation_value.style().polish(self.operation_value)
            QApplication.restoreOverrideCursor()
            for button in buttons:
                button.setEnabled(True)
