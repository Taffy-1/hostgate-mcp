from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from control_center.backend import ControlCenterBackend, format_timestamp
from control_center.i18n import tr


class AuditPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend

        title = QLabel("Audit")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Recent mutation and exec audit events from the protected local audit log."
        )
        subtitle.setObjectName("pageSubtitle")

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Time", "Phase", "Operation", "Path", "Error", "Event ID"]
        )
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)

        self.refresh_button = QPushButton("Refresh")
        self.count_label = QLabel("—")
        self.count_label.setObjectName("hintLabel")

        footer = QHBoxLayout()
        footer.addWidget(self.count_label)
        footer.addStretch(1)
        footer.addWidget(self.refresh_button)

        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addSpacing(12)
        layout.addWidget(self.table, 1)
        layout.addLayout(footer)

        self.refresh_button.clicked.connect(self.refresh)
        self.refresh()

    def retranslate(self) -> None:
        self.count_label.setText(tr("audit.showing", count=self.table.rowCount()))

    def refresh(self) -> None:
        events = self.backend.recent_audit(100)
        self.table.setRowCount(len(events))
        for row, event in enumerate(events):
            values = [
                format_timestamp(event.timestamp),
                event.phase,
                event.operation,
                event.path,
                event.error_type or "",
                event.event_id,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (0, 1):
                    item.setTextAlignment(Qt.AlignCenter)
                if column == 4 and event.error:
                    item.setToolTip(event.error)
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self.count_label.setText(tr("audit.showing", count=len(events)))
