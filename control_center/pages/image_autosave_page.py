from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from control_center.i18n import tr
from control_center.image_autosave_backend import ImageAutosaveControl
from image_autosave.config import BridgeSettings


class ImageAutosavePage(QWidget):
    def __init__(self, backend, parent=None) -> None:
        super().__init__(parent)
        self.control = ImageAutosaveControl(backend.project_root)

        self.title = QLabel(tr("image_autosave.title"))
        self.title.setObjectName("pageTitle")
        self.subtitle = QLabel(tr("image_autosave.subtitle"))
        self.subtitle.setObjectName("pageSubtitle")
        self.subtitle.setWordWrap(True)

        self.bridge_status = QLabel("—")
        self.extension_status = QLabel("—")
        self.endpoint_value = QLabel("—")
        self.pid_value = QLabel("—")
        self.last_seen_value = QLabel("—")
        self.version_value = QLabel("—")
        self.counts_value = QLabel("—")
        self.last_saved_value = QLabel("—")
        self.last_saved_value.setWordWrap(True)
        self.last_saved_value.setTextInteractionFlags(Qt.TextSelectableByMouse)

        status_form = QFormLayout()
        status_form.setLabelAlignment(Qt.AlignRight)
        status_form.addRow(tr("image_autosave.bridge"), self.bridge_status)
        status_form.addRow(tr("image_autosave.extension"), self.extension_status)
        status_form.addRow(tr("image_autosave.endpoint"), self.endpoint_value)
        status_form.addRow(tr("image_autosave.pid"), self.pid_value)
        status_form.addRow(tr("image_autosave.last_seen"), self.last_seen_value)
        status_form.addRow(tr("image_autosave.extension_version"), self.version_value)
        status_form.addRow(tr("image_autosave.counts"), self.counts_value)
        status_form.addRow(tr("image_autosave.last_saved"), self.last_saved_value)

        self.enabled = QCheckBox(tr("image_autosave.enabled"))
        self.output_dir = QLineEdit()
        self.browse_button = QPushButton(tr("common.browse"))
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_dir, 1)
        output_row.addWidget(self.browse_button)

        self.max_mb = QSpinBox()
        self.max_mb.setRange(1, 100)
        self.max_mb.setSuffix(" MiB")
        self.max_mp = QSpinBox()
        self.max_mp.setRange(1, 100)
        self.max_mp.setSuffix(" MP")
        self.rate_limit = QSpinBox()
        self.rate_limit.setRange(1, 600)
        self.rate_limit.setSuffix(tr("image_autosave.per_minute"))

        self.token = QLineEdit()
        self.token.setReadOnly(True)
        self.token.setEchoMode(QLineEdit.Password)
        self.reveal_token = QCheckBox(tr("image_autosave.reveal_token"))
        self.copy_token = QPushButton(tr("image_autosave.copy_token"))
        self.rotate_token = QPushButton(tr("image_autosave.rotate_token"))
        token_row = QHBoxLayout()
        token_row.addWidget(self.token, 1)
        token_row.addWidget(self.copy_token)
        token_row.addWidget(self.rotate_token)

        config_form = QFormLayout()
        config_form.setLabelAlignment(Qt.AlignRight)
        config_form.addRow("", self.enabled)
        config_form.addRow(tr("image_autosave.output_dir"), output_row)
        config_form.addRow(tr("image_autosave.max_file"), self.max_mb)
        config_form.addRow(tr("image_autosave.max_pixels"), self.max_mp)
        config_form.addRow(tr("image_autosave.rate_limit"), self.rate_limit)
        config_form.addRow(tr("image_autosave.pairing_token"), token_row)
        config_form.addRow("", self.reveal_token)

        self.start_button = QPushButton(tr("service.start"))
        self.stop_button = QPushButton(tr("service.stop"))
        self.restart_button = QPushButton(tr("service.restart"))
        self.apply_button = QPushButton(tr("image_autosave.apply_restart"))
        self.refresh_button = QPushButton(tr("common.refresh"))
        self.apply_button.setObjectName("primaryButton")
        actions = QHBoxLayout()
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        actions.addWidget(self.restart_button)
        actions.addWidget(self.apply_button)
        actions.addStretch(1)
        actions.addWidget(self.refresh_button)

        self.events = QTableWidget(0, 6)
        self.events.setHorizontalHeaderLabels(
            [
                tr("image_autosave.time"),
                tr("image_autosave.event"),
                tr("image_autosave.file_id"),
                tr("image_autosave.dimensions"),
                tr("image_autosave.size"),
                tr("image_autosave.detail"),
            ]
        )
        self.events.setEditTriggers(QTableWidget.NoEditTriggers)
        self.events.setSelectionBehavior(QTableWidget.SelectRows)
        self.events.horizontalHeader().setStretchLastSection(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        layout.addSpacing(14)
        layout.addLayout(status_form)
        layout.addSpacing(14)
        layout.addLayout(config_form)
        layout.addSpacing(12)
        layout.addLayout(actions)
        layout.addSpacing(12)
        layout.addWidget(self.events, 1)

        self.browse_button.clicked.connect(self._browse)
        self.copy_token.clicked.connect(self._copy_token)
        self.rotate_token.clicked.connect(self._rotate_token)
        self.reveal_token.toggled.connect(self._toggle_token)
        self.refresh_button.clicked.connect(self.refresh)
        self.start_button.clicked.connect(lambda: self._run("start"))
        self.stop_button.clicked.connect(lambda: self._run("stop"))
        self.restart_button.clicked.connect(lambda: self._run("restart"))
        self.apply_button.clicked.connect(lambda: self._run("apply"))

        self.timer = QTimer(self)
        self.timer.setInterval(5000)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.refresh()

    def retranslate(self) -> None:
        self.title.setText(tr("image_autosave.title"))
        self.subtitle.setText(tr("image_autosave.subtitle"))

    def refresh(self) -> None:
        try:
            status = self.control.status()
            settings = status.settings
            self.bridge_status.setText(
                tr("image_autosave.running") if status.healthy else tr("image_autosave.stopped")
            )
            self.bridge_status.setProperty("state", "ok" if status.healthy else "off")
            self.extension_status.setText(
                tr("image_autosave.connected")
                if status.extension_connected
                else tr("image_autosave.not_connected")
            )
            self.extension_status.setProperty(
                "state", "ok" if status.extension_connected else "off"
            )
            for label in (self.bridge_status, self.extension_status):
                label.style().unpolish(label)
                label.style().polish(label)
            self.endpoint_value.setText(status.endpoint)
            self.pid_value.setText(str(status.pid) if status.pid else "—")
            self.last_seen_value.setText(status.extension_last_seen or "—")
            self.version_value.setText(status.extension_version or "—")
            counts = status.counts
            self.counts_value.setText(
                tr(
                    "image_autosave.counts_value",
                    saved=counts["saved"],
                    duplicate=counts["duplicate"],
                    rejected=counts["rejected"],
                    error=counts["error"],
                )
            )
            latest = status.latest_saved
            self.last_saved_value.setText(
                f"{latest.path} · {latest.width}×{latest.height} · {latest.size_bytes} bytes"
                if latest
                else "—"
            )
            if not self.output_dir.hasFocus():
                self.output_dir.setText(settings.output_dir)
            self.enabled.setChecked(settings.enabled)
            self.max_mb.setValue(max(1, settings.max_bytes // (1024 * 1024)))
            self.max_mp.setValue(max(1, settings.max_pixels // 1_000_000))
            self.rate_limit.setValue(settings.rate_limit_per_minute)
            self.token.setText(self.control.pairing_token())
            self._refresh_events()
        except Exception as exc:
            self.bridge_status.setText(tr("common.error"))
            self.last_saved_value.setText(str(exc))

    def _refresh_events(self) -> None:
        rows = self.control.recent_events(50)
        self.events.setRowCount(len(rows))
        for row_index, event in enumerate(rows):
            dimensions = (
                f"{event.width}×{event.height}"
                if event.width and event.height
                else "—"
            )
            values = [
                event.timestamp,
                event.kind,
                event.file_id or "—",
                dimensions,
                str(event.size_bytes) if event.size_bytes is not None else "—",
                event.detail or event.path or "—",
            ]
            for col, value in enumerate(values):
                self.events.setItem(row_index, col, QTableWidgetItem(value))
        self.events.resizeColumnsToContents()

    def _settings_from_form(self) -> BridgeSettings:
        current = self.control.settings()
        return BridgeSettings(
            enabled=self.enabled.isChecked(),
            host=current.host,
            port=current.port,
            output_dir=self.output_dir.text().strip(),
            max_bytes=self.max_mb.value() * 1024 * 1024,
            max_pixels=self.max_mp.value() * 1_000_000,
            rate_limit_per_minute=self.rate_limit.value(),
            allowed_origins=current.allowed_origins,
        ).validate()

    def _run(self, action: str) -> None:
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if action == "start":
                self.control.start()
            elif action == "stop":
                self.control.stop()
            elif action == "restart":
                self.control.restart()
            else:
                self.control.apply_settings_and_restart(self._settings_from_form())
            self.refresh()
        except Exception as exc:
            QMessageBox.critical(self, tr("image_autosave.action_failed"), str(exc))
        finally:
            QApplication.restoreOverrideCursor()

    def _browse(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            tr("image_autosave.select_output"),
            self.output_dir.text() or str(Path.home()),
        )
        if selected:
            self.output_dir.setText(selected)

    def _toggle_token(self, checked: bool) -> None:
        self.token.setEchoMode(QLineEdit.Normal if checked else QLineEdit.Password)

    def _copy_token(self) -> None:
        QApplication.clipboard().setText(self.control.pairing_token())

    def _rotate_token(self) -> None:
        answer = QMessageBox.question(
            self,
            tr("image_autosave.rotate_token"),
            tr("image_autosave.rotate_warning"),
        )
        if answer != QMessageBox.Yes:
            return
        self.token.setText(self.control.rotate_pairing_token())
        QMessageBox.information(
            self,
            tr("image_autosave.token_rotated"),
            tr("image_autosave.repair_extension"),
        )
