from __future__ import annotations

from PySide6.QtWidgets import (
    QFileDialog,
    QGroupBox,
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


class _PathGroup(QGroupBox):
    def __init__(self, title: str, parent=None) -> None:
        super().__init__(title, parent)
        self.list = QListWidget()
        self.add_button = QPushButton("Browse…")
        self.remove_button = QPushButton("Remove selected")
        self.remove_button.setEnabled(False)

        buttons = QHBoxLayout()
        buttons.addWidget(self.add_button)
        buttons.addWidget(self.remove_button)
        buttons.addStretch(1)

        layout = QVBoxLayout(self)
        layout.addWidget(self.list)
        layout.addLayout(buttons)

        self.add_button.clicked.connect(self._browse)
        self.remove_button.clicked.connect(self._remove_pending)
        self.list.currentItemChanged.connect(self._selection_changed)
        self._persisted: set[str] = set()
        self._persisted_order: tuple[str, ...] = ()
        self.on_pending_change = None

    def set_paths(self, paths: tuple[str, ...]) -> None:
        self.list.clear()
        self._persisted = set(paths)
        self._persisted_order = tuple(paths)
        self.list.addItems(paths)
        self._selection_changed()

    def current_paths(self) -> tuple[str, ...]:
        return tuple(
            self.list.item(index).text()
            for index in range(self.list.count())
        )

    def pending_paths(self) -> tuple[str, ...]:
        return tuple(
            value for value in self.current_paths() if value not in self._persisted
        )

    def has_changes(self) -> bool:
        return self.current_paths() != tuple(self._persisted_order)

    def _browse(self) -> None:
        path = QFileDialog.getExistingDirectory(self, tr("permissions.select_group", group=self.title()))
        if not path:
            return
        existing = {self.list.item(i).text() for i in range(self.list.count())}
        if path not in existing:
            self.list.addItem(path)
        self._selection_changed()
        if self.on_pending_change:
            self.on_pending_change()

    def _remove_pending(self) -> None:
        item = self.list.currentItem()
        if item is None:
            return
        self.list.takeItem(self.list.row(item))
        self._selection_changed()
        if self.on_pending_change:
            self.on_pending_change()

    def _selection_changed(self, *_args) -> None:
        item = self.list.currentItem()
        self.remove_button.setEnabled(item is not None)


class PermissionsPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend

        title = QLabel("Permissions")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Browse, add, or remove read/write/deny rules. Nothing changes until "
            "the candidate passes validation and you approve the diff."
        )
        subtitle.setObjectName("pageSubtitle")
        subtitle.setWordWrap(True)

        self.read_group = _PathGroup("Read roots")
        self.write_group = _PathGroup("Write roots")
        self.deny_group = _PathGroup("Denied paths")
        for group in (self.read_group, self.write_group, self.deny_group):
            group.on_pending_change = self._update_pending

        self.pending_label = QLabel("No pending changes")
        self.pending_label.setObjectName("hintLabel")
        self.reload_button = QPushButton("Reload from TOML")
        self.apply_button = QPushButton("Review & Apply")
        self.apply_button.setEnabled(False)
        self.apply_button.setToolTip(
            "Validate, review diff, atomically save, then hot-reload permissions."
        )

        footer = QHBoxLayout()
        footer.addWidget(self.pending_label)
        footer.addStretch(1)
        footer.addWidget(self.reload_button)
        footer.addWidget(self.apply_button)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(12)
        layout.addWidget(self.read_group, 1)
        layout.addWidget(self.write_group, 1)
        layout.addWidget(self.deny_group, 1)
        layout.addLayout(footer)

        self.reload_button.clicked.connect(self.reload)
        self.apply_button.clicked.connect(self._apply_changes)
        self.reload()

    def retranslate(self) -> None:
        self._update_pending()

    def reload(self) -> None:
        snapshot = self.backend.load_permissions()
        self.read_group.set_paths(snapshot.read_roots)
        self.write_group.set_paths(snapshot.write_roots)
        self.deny_group.set_paths(snapshot.denied_paths)
        self._update_pending()

    def _update_pending(self) -> None:
        changed_groups = sum(
            int(group.has_changes())
            for group in (self.read_group, self.write_group, self.deny_group)
        )
        self.pending_label.setText(
            tr("common.no_pending")
            if changed_groups == 0
            else tr("permissions.pending_groups", count=changed_groups)
        )
        self.apply_button.setEnabled(changed_groups > 0)

    def _apply_changes(self) -> None:
        try:
            preview = self.backend.preview_permission_policy(
                read_roots=self.read_group.current_paths(),
                write_roots=self.write_group.current_paths(),
                denied_paths=self.deny_group.current_paths(),
            )
            dialog = ConfigPreviewDialog(
                preview,
                action_text=tr("permissions.apply_action"),
                parent=self,
            )
            if not dialog.exec():
                return
            result = self.backend.apply_permission_preview(preview)
        except Exception as exc:
            QMessageBox.critical(self, tr("permissions.apply_failed"), str(exc))
            return

        self.reload()
        QMessageBox.information(
            self,
            tr("permissions.applied_title"),
            (
                tr("permissions.applied_hot")
                if result.changed
                else tr("common.no_config_change")
            ),
        )
