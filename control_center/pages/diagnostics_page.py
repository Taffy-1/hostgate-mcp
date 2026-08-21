from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from control_center.backend import ControlCenterBackend, format_timestamp
from control_center.i18n import tr


class DiagnosticsPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend

        title = QLabel("Diagnostics")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Correlate service health, configuration validation, protected runtime data, "
            "revision integrity and recent audit failures without changing the system."
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)

        self.overall_label = QLabel("—")
        self.overall_label.setObjectName("diagnosticOverall")
        self.summary_label = QLabel("—")
        self.summary_label.setObjectName("hintLabel")

        self.check_table = QTableWidget(0, 3)
        self.check_table.setHorizontalHeaderLabels(["Status", "Check", "Detail"])
        self.check_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.check_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.check_table.setAlternatingRowColors(True)
        self.check_table.verticalHeader().setVisible(False)
        self.check_table.horizontalHeader().setStretchLastSection(True)

        failure_title = QLabel("Recent failures")
        failure_title.setObjectName("sectionTitle")
        self.failure_table = QTableWidget(0, 4)
        self.failure_table.setHorizontalHeaderLabels(
            ["Time", "Operation", "Error type", "Event ID"]
        )
        self.failure_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.failure_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.failure_table.setAlternatingRowColors(True)
        self.failure_table.verticalHeader().setVisible(False)
        self.failure_table.horizontalHeader().setStretchLastSection(True)

        self.refresh_button = QPushButton("Refresh diagnostics")
        self.export_button = QPushButton("Export redacted report…")
        self.export_button.setObjectName("primaryButton")

        self.keep_spin = QSpinBox()
        self.keep_spin.setRange(0, 10000)
        self.keep_spin.setValue(100)
        self.keep_spin.setSuffix(" revisions")
        self.cleanup_button = QPushButton("Cleanup old revisions")

        actions = QHBoxLayout()
        actions.addWidget(self.refresh_button)
        actions.addWidget(self.export_button)
        actions.addStretch(1)
        actions.addWidget(QLabel("Keep latest"))
        actions.addWidget(self.keep_spin)
        actions.addWidget(self.cleanup_button)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(10)
        layout.addWidget(self.overall_label)
        layout.addWidget(self.summary_label)
        layout.addWidget(self.check_table, 2)
        layout.addSpacing(8)
        layout.addWidget(failure_title)
        layout.addWidget(self.failure_table, 1)
        layout.addLayout(actions)

        self.refresh_button.clicked.connect(self.refresh)
        self.export_button.clicked.connect(self._export_report)
        self.cleanup_button.clicked.connect(self._cleanup_revisions)
        self._last_snapshot = None
        self._last_failures = ()
        self.refresh()

    def retranslate(self) -> None:
        if self._last_snapshot is not None:
            self._render_snapshot(self._last_snapshot)
        self._render_failures(self._last_failures)

    def refresh(self) -> None:
        try:
            snapshot = self.backend.diagnostics_snapshot()
        except Exception as exc:
            self._last_snapshot = None
            self.overall_label.setText(tr("diagnostics.failed"))
            self.overall_label.setProperty("state", "off")
            self.summary_label.setText(str(exc))
            self._repolish(self.overall_label)
            return

        self._last_snapshot = snapshot
        self._render_snapshot(snapshot)

        try:
            failures = tuple(
                event for event in self.backend.recent_audit(100)
                if event.phase == "failure"
            )[:10]
        except Exception:
            failures = ()
        self._last_failures = failures
        self._render_failures(failures)

    def _render_snapshot(self, snapshot) -> None:
        self.overall_label.setText(
            tr("diagnostics.all_passed")
            if snapshot.healthy
            else tr("diagnostics.needs_attention")
        )
        self.overall_label.setProperty("state", "ok" if snapshot.healthy else "off")
        self._repolish(self.overall_label)
        self.summary_label.setText(
            tr(
                "diagnostics.summary",
                pid=snapshot.service_pid or "—",
                read=snapshot.permission_read_roots,
                write=snapshot.permission_write_roots,
                exec=snapshot.execution_entries,
                revisions=snapshot.revision_stats.valid_revisions,
                failures=snapshot.audit_failures_sampled,
                sampled=snapshot.audit_events_sampled,
            )
        )
        self.check_table.setRowCount(len(snapshot.checks))
        for row, check in enumerate(snapshot.checks):
            values = [
                tr("common.pass") if check.ok else tr("common.fail"),
                tr(f"diag.check.{check.key}"),
                check.detail,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setTextAlignment(Qt.AlignCenter)
                self.check_table.setItem(row, column, item)
        self.check_table.resizeColumnsToContents()

    def _render_failures(self, failures) -> None:
        self.failure_table.setRowCount(len(failures))
        for row, event in enumerate(failures):
            values = [
                format_timestamp(event.timestamp),
                event.operation,
                event.error_type or "failure",
                event.event_id,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if event.error:
                    item.setToolTip(event.error)
                self.failure_table.setItem(row, column, item)
        self.failure_table.resizeColumnsToContents()

    def _export_report(self) -> None:
        default_name = str(Path.home() / "local-mcp-diagnostics.json")
        path, _ = QFileDialog.getSaveFileName(
            self,
            tr("diagnostics.export_title"),
            default_name,
            tr("diagnostics.json_filter"),
        )
        if not path:
            return
        try:
            target = self.backend.export_diagnostic_report(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("diagnostics.export_failed"), str(exc))
            return
        QMessageBox.information(
            self,
            tr("diagnostics.exported_title"),
            tr("diagnostics.exported_message", path=target),
        )

    def _cleanup_revisions(self) -> None:
        keep = self.keep_spin.value()
        answer = QMessageBox.question(
            self,
            tr("diagnostics.cleanup_title"),
            tr("diagnostics.cleanup_question", keep=keep),
        )
        if answer != QMessageBox.Yes:
            return
        try:
            removed = self.backend.cleanup_revisions(keep)
        except Exception as exc:
            QMessageBox.critical(self, tr("diagnostics.cleanup_failed"), str(exc))
            return
        self.refresh()
        QMessageBox.information(
            self,
            tr("diagnostics.cleanup_complete"),
            tr("diagnostics.cleanup_removed", count=len(removed)),
        )

    @staticmethod
    def _repolish(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
