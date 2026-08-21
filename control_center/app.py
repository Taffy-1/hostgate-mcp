from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
from datetime import datetime


def _trace(stage: str) -> None:
    target = os.environ.get("HOSTGATE_MCP_SMOKE_TRACE")
    if not target:
        return
    try:
        with Path(target).open("a", encoding="utf-8") as file:
            file.write(f"{datetime.now().isoformat()} {stage}\n")
    except OSError:
        pass


_trace("module_start")
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox
_trace("pyside_imported")

from control_center.icons import create_app_icon
from control_center.i18n import current_language, tr
from control_center.main_window import MainWindow
_trace("mainwindow_imported")
from control_center.runtime import (
    is_project_root,
    remember_project_root,
    resolve_project_root,
)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="HostGate MCP Control Center")
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--smoke-test", action="store_true")
    return parser.parse_args(argv)


def _choose_project_root() -> Path | None:
    while True:
        selected = QFileDialog.getExistingDirectory(
            None,
            tr("app.select_project_root"),
            str(Path.home()),
        )
        if not selected:
            return None
        if is_project_root(selected):
            return remember_project_root(selected)
        QMessageBox.warning(
            None,
            tr("app.invalid_project_root"),
            tr("app.invalid_project_root_message"),
        )


def main(argv: list[str] | None = None) -> int:
    _trace("main_enter")
    args = _parse_args(list(sys.argv[1:] if argv is None else argv))
    _trace("args_parsed")
    app = QApplication.instance() or QApplication([sys.argv[0]])
    _trace("qapplication_ready")
    app.setApplicationName("HostGate MCP Control Center")
    app.setOrganizationName("HostGate MCP")
    app.setWindowIcon(create_app_icon())

    project_root = resolve_project_root(args.project_root)
    _trace(f"root_resolved:{project_root}")
    if project_root is None:
        if args.smoke_test:
            return 2
        project_root = _choose_project_root()
        if project_root is None:
            return 2
    else:
        remember_project_root(project_root)

    _trace("before_mainwindow")
    window = MainWindow(project_root)
    _trace("after_mainwindow")
    if args.smoke_test:
        app.processEvents()
        _trace("after_process_events")
        language = current_language()
        _trace(f"smoke_language:{language}")
        expected_language = os.environ.get("HOSTGATE_MCP_EXPECT_LANGUAGE")
        valid = (
            window.stack.count() == 6
            and window.backend.project_root == project_root
            and (expected_language is None or language == expected_language)
        )
        window.tray_icon.hide()
        window.close()
        _trace(f"smoke_return:{0 if valid else 3}")
        return 0 if valid else 3

    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
