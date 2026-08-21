from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from control_center.backend import ControlCenterBackend
from control_center.config_dialog import ConfigPreviewDialog
from control_center.i18n import tr


class ExecutionPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend
        self._persisted: set[str] = set()
        self._persisted_order: tuple[str, ...] = ()

        title = QLabel("Execution")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Review, add, or remove trusted CLI tools. Changes remain pending until "
            "validation, diff approval, atomic commit, and controlled restart succeed."
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)

        self.list = QListWidget()
        self.browse_button = QPushButton("Browse executable…")
        self.remove_button = QPushButton("Remove selected")
        self.remove_button.setEnabled(False)
        self.reload_button = QPushButton("Reload from TOML")
        self.apply_button = QPushButton("Review, Apply + Restart")
        self.apply_button.setEnabled(False)
        self.apply_button.setToolTip(
            "Validate, review diff, atomically save, restart, and rollback on failure."
        )
        self.pending_label = QLabel("No pending changes")
        self.pending_label.setObjectName("hintLabel")

        actions = QHBoxLayout()
        actions.addWidget(self.browse_button)
        actions.addWidget(self.remove_button)
        actions.addStretch(1)
        actions.addWidget(self.reload_button)
        actions.addWidget(self.apply_button)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(12)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.pending_label)
        layout.addLayout(actions)

        self.browse_button.clicked.connect(self._browse)
        self.remove_button.clicked.connect(self._remove_pending)
        self.reload_button.clicked.connect(self.reload)
        self.apply_button.clicked.connect(self._apply_changes)
        self.list.currentItemChanged.connect(self._selection_changed)
        self.reload()

    def retranslate(self) -> None:
        self._update_pending()

    def reload(self) -> None:
        snapshot = self.backend.load_execution()
        self._persisted = set(snapshot.allowed_executables)
        self._persisted_order = tuple(snapshot.allowed_executables)
        self.list.clear()
        self.list.addItems(snapshot.allowed_executables)
        self._update_pending()

    def _browse(self) -> None:
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            tr("execution.select_executable"),
            "",
            tr("execution.file_filter"),
        )
        if not path:
            return
        normalized = str(Path(path).resolve())
        existing = {self.list.item(i).text() for i in range(self.list.count())}
        if normalized not in existing:
            self.list.addItem(normalized)
        self._selection_changed()
        self._update_pending()

    def _remove_pending(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        self.list.takeItem(self.list.row(item))
        self._selection_changed()
        self._update_pending()

    def _selection_changed(self, *_args) -> None:
        item = self.list.currentItem()
        self.remove_button.setEnabled(item is not None)

    def _update_pending(self) -> None:
        current = tuple(self.list.item(i).text() for i in range(self.list.count()))
        persisted = tuple(self._persisted_order)
        changed = current != persisted
        self.pending_label.setText(
            tr("common.no_pending")
            if not changed
            else tr("execution.pending_changed")
        )
        self.apply_button.setEnabled(changed)

    def _apply_changes(self) -> None:
        current = tuple(self.list.item(i).text() for i in range(self.list.count()))
        try:
            preview = self.backend.preview_execution_policy(
                allowed_executables=current,
            )
            dialog = ConfigPreviewDialog(
                preview,
                action_text=tr("execution.apply_action"),
                parent=self,
            )
            if not dialog.exec():
                return
            result, status = self.backend.apply_execution_preview(preview)
        except Exception as exc:
            QMessageBox.critical(self, tr("execution.apply_failed"), str(exc))
            return

        self.reload()
        QMessageBox.information(
            self,
            tr("execution.applied_title"),
            (
                tr("execution.applied_restart", pid=status.server_pid)
                if result.changed
                else tr("common.no_config_change")
            ),
        )
