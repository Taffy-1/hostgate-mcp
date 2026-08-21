from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from control_center.backend import ControlCenterBackend, format_timestamp
from control_center.config_dialog import ConfigPreviewDialog
from control_center.i18n import tr


class PolicyPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend

        title = QLabel("Policy")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Simulate effective filesystem policy before changing it, and review or "
            "restore protected configuration revisions."
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)

        simulation_group = QGroupBox("Test Path")
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText(r"Example: D:\Dataset")
        browse_button = QPushButton("Browse folder…")
        evaluate_button = QPushButton("Evaluate")
        evaluate_button.setObjectName("primaryButton")

        path_row = QHBoxLayout()
        path_row.addWidget(self.path_edit, 1)
        path_row.addWidget(browse_button)
        path_row.addWidget(evaluate_button)

        self.path_meta = QLabel("Enter a path to evaluate Read / Write / Exec CWD policy.")
        self.path_meta.setObjectName("hintLabel")
        self.path_meta.setWordWrap(True)

        self.result_table = QTableWidget(3, 4)
        self.result_table.setHorizontalHeaderLabels(
            ["Capability", "Decision", "Matched / blocked rule", "Reason"]
        )
        self.result_table.verticalHeader().setVisible(False)
        self.result_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.result_table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.result_table.horizontalHeader().setStretchLastSection(True)

        simulation_layout = QVBoxLayout(simulation_group)
        simulation_layout.addLayout(path_row)
        simulation_layout.addWidget(self.path_meta)
        simulation_layout.addWidget(self.result_table)

        revision_group = QGroupBox("Configuration Revisions")
        self.revision_table = QTableWidget(0, 4)
        self.revision_table.setHorizontalHeaderLabels(
            ["Created", "Kind", "SHA256", "Revision"]
        )
        self.revision_table.verticalHeader().setVisible(False)
        self.revision_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.revision_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.revision_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.revision_table.horizontalHeader().setStretchLastSection(True)

        self.refresh_button = QPushButton("Refresh history")
        self.restore_button = QPushButton("Review & Restore")
        self.restore_button.setEnabled(False)

        revision_actions = QHBoxLayout()
        revision_actions.addWidget(self.refresh_button)
        revision_actions.addStretch(1)
        revision_actions.addWidget(self.restore_button)

        revision_layout = QVBoxLayout(revision_group)
        revision_layout.addWidget(self.revision_table)
        revision_layout.addLayout(revision_actions)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(12)
        layout.addWidget(simulation_group)
        layout.addWidget(revision_group, 1)

        browse_button.clicked.connect(self._browse)
        evaluate_button.clicked.connect(self._evaluate)
        self.path_edit.returnPressed.connect(self._evaluate)
        self.refresh_button.clicked.connect(self.reload_revisions)
        self.restore_button.clicked.connect(self._restore_selected)
        self.revision_table.itemSelectionChanged.connect(self._selection_changed)

        self.reload_revisions()

    def retranslate(self) -> None:
        if self.path_edit.text().strip():
            self._evaluate()
        else:
            self.path_meta.setText(tr("policy.enter_path"))
        self.reload_revisions()

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, tr("policy.select_path"))
        if path:
            self.path_edit.setText(path)
            self._evaluate()

    def _evaluate(self) -> None:
        path = self.path_edit.text().strip()
        if not path:
            return
        try:
            result = self.backend.simulate_path(path)
        except Exception as exc:
            QMessageBox.critical(self, tr("policy.simulation_failed"), str(exc))
            return

        self.path_meta.setText(
            tr(
                "policy.resolved_meta",
                path=result.path,
                exists=tr("common.yes") if result.exists else tr("common.no"),
                directory=(
                    tr("common.yes") if result.is_directory else tr("common.no")
                ),
            )
        )
        rows = [
            (
                tr("policy.read"),
                result.read.allowed,
                result.read.matched_root or result.read.blocked_by or "—",
                result.read.reason,
            ),
            (
                tr("policy.write"),
                result.write.allowed,
                result.write.matched_root or result.write.blocked_by or "—",
                result.write.reason,
            ),
            (
                tr("policy.exec_cwd"),
                result.exec_cwd_allowed,
                tr("policy.exec_rule"),
                result.exec_cwd_reason,
            ),
        ]
        for row, (name, allowed, rule, reason) in enumerate(rows):
            self.result_table.setItem(row, 0, QTableWidgetItem(name))
            decision = QTableWidgetItem(tr("common.allowed") if allowed else tr("common.denied"))
            self.result_table.setItem(row, 1, decision)
            self.result_table.setItem(row, 2, QTableWidgetItem(rule))
            self.result_table.setItem(row, 3, QTableWidgetItem(reason))
        self.result_table.resizeColumnsToContents()

    def reload_revisions(self) -> None:
        revisions = self.backend.config_revisions(100)
        self.revision_table.setRowCount(len(revisions))
        for row, revision in enumerate(revisions):
            created = QTableWidgetItem(format_timestamp(revision.created_at))
            created.setData(Qt.ItemDataRole.UserRole, revision.revision_id)
            self.revision_table.setItem(row, 0, created)
            self.revision_table.setItem(row, 1, QTableWidgetItem(revision.kind))
            self.revision_table.setItem(row, 2, QTableWidgetItem(revision.sha256[:12]))
            self.revision_table.setItem(row, 3, QTableWidgetItem(revision.revision_id))
        self.revision_table.resizeColumnsToContents()
        self._selection_changed()

    def _selection_changed(self) -> None:
        self.restore_button.setEnabled(self.revision_table.currentRow() >= 0)

    def _restore_selected(self) -> None:
        row = self.revision_table.currentRow()
        if row < 0:
            return
        item = self.revision_table.item(row, 0)
        revision_id = item.data(Qt.ItemDataRole.UserRole)
        try:
            preview = self.backend.prepare_revision_restore(str(revision_id))
            dialog = ConfigPreviewDialog(
                preview,
                action_text=(
                    tr("policy.restore_restart")
                    if preview.restart_required
                    else tr("policy.restore_permissions")
                ),
                parent=self,
            )
            if not dialog.exec():
                return
            self.backend.apply_revision_preview(preview)
        except Exception as exc:
            QMessageBox.critical(self, tr("policy.restore_failed"), str(exc))
            return

        self.reload_revisions()
        QMessageBox.information(
            self,
            tr("policy.restored_title"),
            tr("policy.restored_message"),
        )
