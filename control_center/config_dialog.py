from __future__ import annotations

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from control_center.config_transactions import ConfigPreview
from control_center.i18n import tr


class ConfigPreviewDialog(QDialog):
    """Modal review step for one validated control-plane config candidate."""

    def __init__(
        self,
        preview: ConfigPreview,
        *,
        action_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(tr("dialog.review_config"))
        self.resize(840, 620)

        summary = QLabel(
            tr("dialog.validated_candidate", path=preview.path)
            + (
                tr("dialog.restart_after_commit")
                if preview.restart_required
                else tr("dialog.hot_reload_after_commit")
            )
        )
        summary.setWordWrap(True)

        self.diff_view = QPlainTextEdit()
        self.diff_view.setReadOnly(True)
        self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.diff_view.setPlainText(preview.diff)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.Ok
        )
        ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok_button.setText(action_text)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addWidget(summary)
        layout.addWidget(self.diff_view, 1)
        layout.addWidget(buttons)
