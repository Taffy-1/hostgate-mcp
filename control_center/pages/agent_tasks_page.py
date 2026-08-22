from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from control_center.agent_management import AgentTaskSummary
from control_center.backend import ControlCenterBackend, format_timestamp
from control_center.i18n import tr


class AgentTasksPage(QWidget):
    def __init__(self, backend: ControlCenterBackend, parent=None) -> None:
        super().__init__(parent)
        self.backend = backend
        self._tasks: tuple[AgentTaskSummary, ...] = ()

        self.title = QLabel()
        self.title.setObjectName("pageTitle")
        self.subtitle = QLabel()
        self.subtitle.setObjectName("pageSubtitle")
        self.subtitle.setWordWrap(True)

        self.table = QTableWidget(0, 5)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setAlternatingRowColors(True)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSortingEnabled(False)

        self.detail_title = QLabel()
        self.detail_title.setObjectName("sectionTitle")
        self.detail_project = QLabel("—")
        self.detail_project.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_objective = QLabel("—")
        self.detail_objective.setWordWrap(True)
        self.detail_objective.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.detail_meta = QLabel("—")
        self.detail_meta.setObjectName("hintLabel")
        self.detail_meta.setWordWrap(True)
        self.detail_meta.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.status_label = QLabel("—")
        self.status_label.setObjectName("hintLabel")
        self.refresh_button = QPushButton()
        self.cleanup_button = QPushButton()
        self.cleanup_button.setObjectName("primaryButton")
        self.cleanup_button.setEnabled(False)

        footer = QHBoxLayout()
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        footer.addWidget(self.refresh_button)
        footer.addWidget(self.cleanup_button)

        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addWidget(self.subtitle)
        layout.addSpacing(12)
        layout.addWidget(self.table, 1)
        layout.addSpacing(10)
        layout.addWidget(self.detail_title)
        layout.addWidget(self.detail_project)
        layout.addWidget(self.detail_objective)
        layout.addWidget(self.detail_meta)
        layout.addSpacing(8)
        layout.addLayout(footer)

        self.table.itemSelectionChanged.connect(self._selection_changed)
        self.refresh_button.clicked.connect(lambda: self.refresh())
        self.cleanup_button.clicked.connect(self._cleanup_selected)
        self.retranslate()
        self.refresh()

    def retranslate(self) -> None:
        self.title.setText(tr("agent_tasks.title"))
        self.subtitle.setText(tr("agent_tasks.subtitle"))
        self.detail_title.setText(tr("agent_tasks.details"))
        self.refresh_button.setText(tr("common.refresh"))
        self.cleanup_button.setText(tr("agent_tasks.cleanup"))
        self.table.setHorizontalHeaderLabels(
            [
                tr("agent_tasks.project"),
                tr("agent_tasks.status"),
                tr("agent_tasks.current_step"),
                tr("agent_tasks.workspace"),
                tr("agent_tasks.updated"),
            ]
        )
        self._render_selection()
        if self._tasks:
            self.status_label.setText(tr("agent_tasks.showing", count=len(self._tasks)))

    def refresh(self, *, select_task_id: str | None = None) -> None:
        if select_task_id is None:
            selected = self._selected_task()
            select_task_id = selected.task_id if selected is not None else None
        try:
            tasks = self.backend.agent_tasks(limit=100)
        except Exception as exc:
            self._tasks = ()
            self.table.setRowCount(0)
            self.cleanup_button.setEnabled(False)
            self.status_label.setText(tr("agent_tasks.load_failed", error=str(exc)))
            self._render_selection()
            return

        self._tasks = tasks
        self.table.setRowCount(len(tasks))
        selected_row = -1
        for row, task in enumerate(tasks):
            current_step = task.current_step_title or "—"
            if task.current_step_status:
                current_step = f"{current_step} · {task.current_step_status}"
            values = [
                task.project_name,
                task.status,
                current_step,
                task.workspace_status,
                format_timestamp(task.updated_at),
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column in (1, 3, 4):
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 0:
                    item.setToolTip(task.objective)
                    item.setData(Qt.ItemDataRole.UserRole, task.task_id)
                self.table.setItem(row, column, item)
            if task.task_id == select_task_id:
                selected_row = row

        self.table.resizeColumnsToContents()
        self.status_label.setText(tr("agent_tasks.showing", count=len(tasks)))
        if selected_row >= 0:
            self.table.selectRow(selected_row)
        elif tasks:
            self.table.selectRow(0)
        self._render_selection()

    def _selected_task(self) -> AgentTaskSummary | None:
        row = self.table.currentRow()
        if row < 0 or row >= len(self._tasks):
            return None
        return self._tasks[row]

    def _selection_changed(self) -> None:
        self._render_selection()

    def _render_selection(self) -> None:
        task = self._selected_task()
        if task is None:
            self.detail_project.setText(tr("agent_tasks.no_selection"))
            self.detail_objective.setText("—")
            self.detail_meta.setText("—")
            self.cleanup_button.setEnabled(False)
            return

        self.detail_project.setText(task.project_name)
        self.detail_objective.setText(
            tr("agent_tasks.objective_value", objective=task.objective)
        )
        step = task.current_step_title or "—"
        if task.current_step_status:
            step = f"{step} · {task.current_step_status}"
        self.detail_meta.setText(
            tr(
                "agent_tasks.meta",
                task_id=task.task_id,
                version=task.state_version,
                step=step,
                workspace=task.workspace_status,
                summary=task.status_summary or "—",
            )
        )
        self.cleanup_button.setEnabled(task.cleanup_allowed)

    def _cleanup_selected(self) -> None:
        task = self._selected_task()
        if task is None or not task.cleanup_allowed:
            return
        answer = QMessageBox.question(
            self,
            tr("agent_tasks.cleanup_title"),
            tr("agent_tasks.cleanup_question", project=task.project_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.backend.cleanup_agent_workspace(task.task_id)
        except Exception as exc:
            QMessageBox.critical(
                self,
                tr("agent_tasks.cleanup_failed"),
                str(exc),
            )
            self.refresh(select_task_id=task.task_id)
            return
        self.refresh(select_task_id=task.task_id)
        QMessageBox.information(
            self,
            tr("agent_tasks.cleanup_complete"),
            tr("agent_tasks.cleanup_complete_message", project=task.project_name),
        )
