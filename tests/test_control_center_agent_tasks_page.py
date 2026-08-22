from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from control_center.agent_management import AgentTaskSummary
from control_center.pages.agent_tasks_page import AgentTasksPage


class _FakeBackend:
    def __init__(self) -> None:
        self.cleaned: list[str] = []
        self.tasks = (
            AgentTaskSummary(
                task_id="task-clean",
                project_name="Agent task management",
                objective="Add Agent task management GUI.",
                status="COMPLETED",
                state_version=12,
                status_summary="Task completion gate passed.",
                updated_at="2026-08-22T04:00:00+00:00",
                current_step_title=None,
                current_step_status=None,
                workspace_status="READ_ONLY_REVIEW",
                workspace_path=None,
                workspace_exists=True,
                cleanup_allowed=True,
            ),
            AgentTaskSummary(
                task_id="task-running",
                project_name="Running implementation",
                objective="Continue running implementation.",
                status="RUNNING",
                state_version=5,
                status_summary=None,
                updated_at="2026-08-22T04:01:00+00:00",
                current_step_title="Implement page",
                current_step_status="EXECUTING",
                workspace_status="ACTIVE",
                workspace_path=None,
                workspace_exists=True,
                cleanup_allowed=False,
            ),
        )

    def agent_tasks(self, *, limit: int = 100):
        return self.tasks[:limit]

    def cleanup_agent_workspace(self, task_id: str):
        self.cleaned.append(task_id)
        clean = self.tasks[0]
        updated = AgentTaskSummary(
            task_id=clean.task_id,
            project_name=clean.project_name,
            objective=clean.objective,
            status=clean.status,
            state_version=clean.state_version,
            status_summary=clean.status_summary,
            updated_at=clean.updated_at,
            current_step_title=clean.current_step_title,
            current_step_status=clean.current_step_status,
            workspace_status="REMOVED",
            workspace_path=None,
            workspace_exists=False,
            cleanup_allowed=False,
        )
        self.tasks = (updated, self.tasks[1])
        return updated


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_agent_tasks_page_projects_selection_and_cleanup_gate(monkeypatch):
    app = _app()
    backend = _FakeBackend()
    page = AgentTasksPage(backend)  # type: ignore[arg-type]
    app.processEvents()

    assert page.table.rowCount() == 2
    assert page.table.item(0, 0).text() == "Agent task management"
    page.table.selectRow(0)
    app.processEvents()
    assert page.cleanup_button.isEnabled() is True
    assert "task-clean" in page.detail_meta.text()

    page.table.selectRow(1)
    app.processEvents()
    assert page.cleanup_button.isEnabled() is False
    assert "Implement page" in page.detail_meta.text()

    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: QMessageBox.StandardButton.Yes,
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *args, **kwargs: None)
    page.table.selectRow(0)
    app.processEvents()
    page._cleanup_selected()
    app.processEvents()

    assert backend.cleaned == ["task-clean"]
    assert page.table.item(0, 3).text() == "REMOVED"
    assert page.cleanup_button.isEnabled() is False
