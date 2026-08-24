from __future__ import annotations

import locale
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractButton,
    QGroupBox,
    QLabel,
    QLineEdit,
    QMainWindow,
    QSpinBox,
    QTableWidget,
    QWidget,
)

from control_center.preferences import load_preferences, update_preference


LANG_EN = "en-US"
LANG_ZH = "zh-CN"
SUPPORTED_LANGUAGES = (LANG_ZH, LANG_EN)
LANGUAGE_NAMES = {
    LANG_ZH: "简体中文",
    LANG_EN: "English",
}


_EN: dict[str, str] = {
    "app.title": "Local File MCP Control Center",
    "tray.show": "Show Control Center",
    "tray.quit": "Quit",
    "common.language": "Language",
    "common.refresh": "Refresh",
    "common.browse": "Browse…",
    "common.remove_selected": "Remove selected",
    "common.no_pending": "No pending changes",
    "common.allowed": "ALLOWED",
    "common.denied": "DENIED",
    "common.yes": "yes",
    "common.no": "no",
    "common.pass": "PASS",
    "common.fail": "FAIL",
    "common.error": "Error",
    "common.cancel": "Cancel",
    "nav.service": "Service",
    "nav.permissions": "Permissions",
    "nav.execution": "Execution",
    "nav.policy": "Policy",
    "nav.diagnostics": "Diagnostics",
    "nav.audit": "Audit",
    "service.subtitle": "Manage the Windows Scheduled Task and the active local MCP HTTP server.",
    "service.local_endpoint": "Local endpoint",
    "service.scheduled_task": "Scheduled Task",
    "service.server_pid": "Server PID",
    "service.started": "Started",
    "service.command": "Command",
    "service.last_operation": "Last operation",
    "service.start": "Start",
    "service.stop": "Stop",
    "service.restart": "Restart",
    "service.healthy": "Healthy",
    "service.stopped": "Stopped",
    "service.no_action": "No service action in this session",
    "permissions.subtitle": "Browse, add, or remove read/write/deny rules. Nothing changes until the candidate passes validation and you approve the diff.",
    "permissions.read_roots": "Read roots",
    "permissions.write_roots": "Write roots",
    "permissions.denied_paths": "Denied paths",
    "permissions.reload": "Reload from TOML",
    "permissions.review_apply": "Review & Apply",
    "permissions.tooltip": "Validate, review diff, atomically save, then hot-reload permissions.",
    "execution.subtitle": "Review, add, or remove trusted CLI tools. Changes remain pending until validation, diff approval, atomic commit, and controlled restart succeed.",
    "execution.browse": "Browse executable…",
    "execution.reload": "Reload from TOML",
    "execution.review_restart": "Review, Apply + Restart",
    "execution.tooltip": "Validate, review diff, atomically save, restart, and rollback on failure.",
    "policy.subtitle": "Simulate effective filesystem policy before changing it, and review or restore protected configuration revisions.",
    "policy.test_path": "Test Path",
    "policy.placeholder": "Example: D:\\Dataset",
    "policy.browse": "Browse folder…",
    "policy.evaluate": "Evaluate",
    "policy.enter_path": "Enter a path to evaluate Read / Write / Exec CWD policy.",
    "policy.capability": "Capability",
    "policy.decision": "Decision",
    "policy.rule": "Matched / blocked rule",
    "policy.reason": "Reason",
    "policy.revisions": "Configuration Revisions",
    "policy.created": "Created",
    "policy.kind": "Kind",
    "policy.sha": "SHA256",
    "policy.revision": "Revision",
    "policy.refresh_history": "Refresh history",
    "policy.review_restore": "Review & Restore",
    "policy.read": "Read",
    "policy.write": "Write",
    "policy.exec_cwd": "Exec CWD",
    "policy.exec_rule": "Read + Write + existing directory",
    "diagnostics.subtitle": "Correlate service health, configuration validation, protected runtime data, revision integrity and recent audit failures without changing the system.",
    "diagnostics.status": "Status",
    "diagnostics.check": "Check",
    "diagnostics.detail": "Detail",
    "diagnostics.recent_failures": "Recent failures",
    "diagnostics.time": "Time",
    "diagnostics.operation": "Operation",
    "diagnostics.error_type": "Error type",
    "diagnostics.event_id": "Event ID",
    "diagnostics.refresh": "Refresh diagnostics",
    "diagnostics.export": "Export redacted report…",
    "diagnostics.keep_latest": "Keep latest",
    "diagnostics.cleanup": "Cleanup old revisions",
    "diagnostics.revision_suffix": " revisions",
    "diagnostics.all_passed": "All diagnostic checks passed",
    "diagnostics.needs_attention": "One or more diagnostic checks need attention",
    "diagnostics.failed": "Diagnostics failed",
    "audit.subtitle": "Recent mutation and exec audit events from the protected local audit log.",
    "audit.time": "Time",
    "audit.phase": "Phase",
    "audit.operation": "Operation",
    "audit.path": "Path",
    "audit.error": "Error",
    "audit.event_id": "Event ID",
    "dialog.review_config": "Review configuration change",
    "dialog.restart_after_commit": "The MCP service will restart after commit.",
    "dialog.hot_reload_after_commit": "The permission policy will hot-reload without a service restart.",
    "diag.check.service_health": "MCP service health",
    "diag.check.permissions_config": "Permissions configuration",
    "diag.check.execution_config": "Execution configuration",
    "diag.check.control_center_protection": "Control Center protection",
    "diag.check.audit_readable": "Audit log readability",
    "diag.check.revision_integrity": "Revision integrity",
}

_ZH: dict[str, str] = {
    "app.title": "Local File MCP 控制中心",
    "tray.show": "显示控制中心",
    "tray.quit": "退出",
    "common.language": "语言",
    "common.refresh": "刷新",
    "common.browse": "浏览…",
    "common.remove_selected": "删除所选",
    "common.no_pending": "没有待处理更改",
    "common.allowed": "允许",
    "common.denied": "拒绝",
    "common.yes": "是",
    "common.no": "否",
    "common.pass": "通过",
    "common.fail": "失败",
    "common.error": "错误",
    "common.cancel": "取消",
    "nav.service": "服务",
    "nav.permissions": "权限",
    "nav.execution": "执行策略",
    "nav.policy": "策略",
    "nav.diagnostics": "诊断",
    "nav.audit": "审计",
    "service.subtitle": "管理 Windows Scheduled Task 和当前本地 MCP HTTP 服务。",
    "service.local_endpoint": "本地端点",
    "service.scheduled_task": "Scheduled Task",
    "service.server_pid": "服务 PID",
    "service.started": "启动时间",
    "service.command": "命令行",
    "service.last_operation": "最近操作",
    "service.start": "启动",
    "service.stop": "停止",
    "service.restart": "重启",
    "service.healthy": "健康",
    "service.stopped": "已停止",
    "service.no_action": "本次会话尚未执行服务操作",
    "permissions.subtitle": "浏览、添加或删除读取/写入/拒绝规则。只有候选配置通过校验并经你确认 diff 后才会生效。",
    "permissions.read_roots": "可读目录",
    "permissions.write_roots": "可写目录",
    "permissions.denied_paths": "拒绝路径",
    "permissions.reload": "从 TOML 重新载入",
    "permissions.review_apply": "审核并应用",
    "permissions.tooltip": "校验候选配置、审核 diff、原子保存，然后热更新权限。",
    "execution.subtitle": "审核、添加或删除受信任 CLI。只有完成校验、diff 确认、原子提交和受控重启后更改才会生效。",
    "execution.browse": "浏览可执行文件…",
    "execution.reload": "从 TOML 重新载入",
    "execution.review_restart": "审核、应用并重启",
    "execution.tooltip": "校验候选配置、审核 diff、原子保存、重启，并在失败时回滚。",
    "policy.subtitle": "在修改前模拟实际文件系统权限，并查看或恢复受保护的配置历史版本。",
    "policy.test_path": "测试路径",
    "policy.placeholder": "例如：D:\\Dataset",
    "policy.browse": "浏览文件夹…",
    "policy.evaluate": "评估",
    "policy.enter_path": "输入路径以评估 Read / Write / Exec CWD 权限。",
    "policy.capability": "能力",
    "policy.decision": "判定",
    "policy.rule": "匹配 / 阻止规则",
    "policy.reason": "原因",
    "policy.revisions": "配置历史版本",
    "policy.created": "创建时间",
    "policy.kind": "类型",
    "policy.sha": "SHA256",
    "policy.revision": "版本 ID",
    "policy.refresh_history": "刷新历史",
    "policy.review_restore": "审核并恢复",
    "policy.read": "读取",
    "policy.write": "写入",
    "policy.exec_cwd": "执行工作目录",
    "policy.exec_rule": "读取 + 写入 + 已存在目录",
    "diagnostics.subtitle": "在不改变系统的前提下，关联服务健康、配置校验、受保护运行时数据、历史版本完整性和最近审计失败。",
    "diagnostics.status": "状态",
    "diagnostics.check": "检查项",
    "diagnostics.detail": "详情",
    "diagnostics.recent_failures": "最近失败",
    "diagnostics.time": "时间",
    "diagnostics.operation": "操作",
    "diagnostics.error_type": "错误类型",
    "diagnostics.event_id": "事件 ID",
    "diagnostics.refresh": "刷新诊断",
    "diagnostics.export": "导出脱敏报告…",
    "diagnostics.keep_latest": "保留最近",
    "diagnostics.cleanup": "清理旧历史版本",
    "diagnostics.revision_suffix": " 个历史版本",
    "diagnostics.all_passed": "所有诊断检查均通过",
    "diagnostics.needs_attention": "一个或多个诊断检查需要处理",
    "diagnostics.failed": "诊断失败",
    "audit.subtitle": "查看受保护本地审计日志中的最近 mutation 与 exec 事件。",
    "audit.time": "时间",
    "audit.phase": "阶段",
    "audit.operation": "操作",
    "audit.path": "路径",
    "audit.error": "错误",
    "audit.event_id": "事件 ID",
    "dialog.review_config": "审核配置更改",
    "dialog.restart_after_commit": "提交后 MCP 服务将重启。",
    "dialog.hot_reload_after_commit": "权限策略将在不重启服务的情况下热更新。",
    "diag.check.service_health": "MCP 服务健康",
    "diag.check.permissions_config": "权限配置",
    "diag.check.execution_config": "执行配置",
    "diag.check.control_center_protection": "Control Center 保护",
    "diag.check.audit_readable": "审计日志可读性",
    "diag.check.revision_integrity": "历史版本完整性",
}

_EN.update({
    "service.action_progress": "{action} in progress…",
    "service.action_succeeded": "{action} succeeded",
    "service.action_failed": "{action} failed: {error}",
    "service.action_failed_title": "Service action failed",
    "permissions.pending_groups": "{count} policy group(s) changed — review required",
    "permissions.select_group": "Select {group}",
    "permissions.apply_action": "Apply permissions",
    "permissions.apply_failed": "Permission update failed",
    "permissions.applied_title": "Permissions applied",
    "permissions.applied_hot": "permissions.toml was committed atomically. The running MCP will hot-reload the policy on the next permission check.",
    "common.no_config_change": "No configuration change was required.",
    "execution.pending_changed": "Executable policy changed — review required",
    "execution.select_executable": "Select executable",
    "execution.file_filter": "Executables (*.exe);;All files (*)",
    "execution.apply_action": "Apply + Restart",
    "execution.apply_failed": "Execution policy update failed",
    "execution.applied_title": "Execution policy applied",
    "execution.applied_restart": "execution.toml was committed and MCP restarted successfully. PID: {pid}.",
    "policy.select_path": "Select path to evaluate",
    "policy.simulation_failed": "Policy simulation failed",
    "policy.resolved_meta": "Resolved: {path}  |  Exists: {exists}  |  Directory: {directory}",
    "policy.restore_restart": "Restore + Restart",
    "policy.restore_permissions": "Restore permissions",
    "policy.restore_failed": "Revision restore failed",
    "policy.restored_title": "Revision restored",
    "policy.restored_message": "The selected configuration revision was restored successfully.",
    "diagnostics.summary": "PID {pid} · Read {read} · Write {write} · Exec {exec} · Revisions {revisions} · Audit failures {failures}/{sampled} sampled",
    "diagnostics.export_title": "Export redacted diagnostic report",
    "diagnostics.json_filter": "JSON files (*.json);;All files (*)",
    "diagnostics.export_failed": "Export failed",
    "diagnostics.exported_title": "Diagnostic report exported",
    "diagnostics.exported_message": "Redacted report written to:\n{path}",
    "diagnostics.cleanup_title": "Cleanup revisions",
    "diagnostics.cleanup_question": "Keep the newest {keep} valid revision(s) and delete older valid revisions?\n\nInvalid revision files are not deleted automatically.",
    "diagnostics.cleanup_failed": "Revision cleanup failed",
    "diagnostics.cleanup_complete": "Revision cleanup complete",
    "diagnostics.cleanup_removed": "Removed {count} old revision(s).",
    "audit.showing": "Showing {count} recent event(s)",
    "dialog.validated_candidate": "Validated candidate for {path}. ",
    "app.select_project_root": "Select Local File MCP project folder",
    "app.invalid_project_root": "Invalid MCP project folder",
    "app.invalid_project_root_message": "The selected folder does not contain the required Local File MCP project files.",
})

_ZH.update({
    "service.action_progress": "{action}进行中…",
    "service.action_succeeded": "{action}成功",
    "service.action_failed": "{action}失败：{error}",
    "service.action_failed_title": "服务操作失败",
    "permissions.pending_groups": "{count} 个策略分组已更改 — 需要审核",
    "permissions.select_group": "选择{group}",
    "permissions.apply_action": "应用权限",
    "permissions.apply_failed": "权限更新失败",
    "permissions.applied_title": "权限已应用",
    "permissions.applied_hot": "permissions.toml 已原子提交；运行中的 MCP 会在下一次权限检查时热更新策略。",
    "common.no_config_change": "无需修改配置。",
    "execution.pending_changed": "执行策略已更改 — 需要审核",
    "execution.select_executable": "选择可执行文件",
    "execution.file_filter": "可执行文件 (*.exe);;所有文件 (*)",
    "execution.apply_action": "应用并重启",
    "execution.apply_failed": "执行策略更新失败",
    "execution.applied_title": "执行策略已应用",
    "execution.applied_restart": "execution.toml 已提交且 MCP 重启成功。PID：{pid}。",
    "policy.select_path": "选择要评估的路径",
    "policy.simulation_failed": "策略模拟失败",
    "policy.resolved_meta": "解析路径：{path}  |  存在：{exists}  |  目录：{directory}",
    "policy.restore_restart": "恢复并重启",
    "policy.restore_permissions": "恢复权限配置",
    "policy.restore_failed": "历史版本恢复失败",
    "policy.restored_title": "历史版本已恢复",
    "policy.restored_message": "所选配置历史版本已成功恢复。",
    "diagnostics.summary": "PID {pid} · 读取 {read} · 写入 {write} · 执行 {exec} · 历史版本 {revisions} · 抽样审计失败 {failures}/{sampled}",
    "diagnostics.export_title": "导出脱敏诊断报告",
    "diagnostics.json_filter": "JSON 文件 (*.json);;所有文件 (*)",
    "diagnostics.export_failed": "导出失败",
    "diagnostics.exported_title": "诊断报告已导出",
    "diagnostics.exported_message": "脱敏报告已写入：\n{path}",
    "diagnostics.cleanup_title": "清理历史版本",
    "diagnostics.cleanup_question": "保留最新 {keep} 个有效历史版本并删除更早的有效版本？\n\n损坏的历史版本文件不会被自动删除。",
    "diagnostics.cleanup_failed": "历史版本清理失败",
    "diagnostics.cleanup_complete": "历史版本清理完成",
    "diagnostics.cleanup_removed": "已删除 {count} 个旧历史版本。",
    "audit.showing": "显示最近 {count} 条事件",
    "dialog.validated_candidate": "已校验候选配置：{path}。",
    "app.select_project_root": "选择 Local File MCP 项目文件夹",
    "app.invalid_project_root": "MCP 项目文件夹无效",
    "app.invalid_project_root_message": "所选文件夹不包含所需的 Local File MCP 项目文件。",
})

_EN.update({
    "nav.agent_tasks": "Agent Tasks",
    "agent_tasks.title": "Agent Tasks",
    "agent_tasks.subtitle": "Review persistent Coding Agent tasks and their managed workspaces. Cleanup uses the existing fail-closed Agent Protocol and never force-discards a dirty workspace.",
    "agent_tasks.project": "Project",
    "agent_tasks.status": "Lifecycle",
    "agent_tasks.current_step": "Current step",
    "agent_tasks.workspace": "Workspace",
    "agent_tasks.updated": "Updated",
    "agent_tasks.details": "Selected task",
    "agent_tasks.cleanup": "Cleanup workspace",
    "agent_tasks.no_selection": "Select a task to review its details.",
    "agent_tasks.showing": "Showing {count} Agent task(s)",
    "agent_tasks.load_failed": "Unable to load Agent tasks: {error}",
    "agent_tasks.objective_value": "Objective: {objective}",
    "agent_tasks.meta": "Task {task_id} · state v{version} · Step {step} · Workspace {workspace} · {summary}",
    "agent_tasks.cleanup_title": "Cleanup managed workspace",
    "agent_tasks.cleanup_question": "Remove the clean managed workspace for ‘{project}’?\n\nHostGate will refuse cleanup if the workspace is dirty or the task state is not eligible. No force discard is used.",
    "agent_tasks.cleanup_failed": "Workspace cleanup refused or failed",
    "agent_tasks.cleanup_complete": "Workspace cleanup complete",
    "agent_tasks.cleanup_complete_message": "The managed workspace for ‘{project}’ was removed through Agent Protocol cleanup.",
    "nav.image_autosave": "Image Autosave",
    "image_autosave.title": "Image Autosave",
    "image_autosave.subtitle": "Secure ChatGPT generated-image capture, extension pairing, bridge health, limits, and recent transfer events.",
    "image_autosave.bridge": "Bridge",
    "image_autosave.extension": "Extension",
    "image_autosave.endpoint": "Endpoint",
    "image_autosave.pid": "Bridge PID",
    "image_autosave.last_seen": "Extension last seen",
    "image_autosave.extension_version": "Extension version",
    "image_autosave.counts": "Events",
    "image_autosave.last_saved": "Latest saved image",
    "image_autosave.enabled": "Enable autosave",
    "image_autosave.output_dir": "Output directory",
    "image_autosave.max_file": "Maximum file size",
    "image_autosave.max_pixels": "Maximum decoded pixels",
    "image_autosave.rate_limit": "Rate limit",
    "image_autosave.per_minute": " / min",
    "image_autosave.pairing_token": "Pairing token",
    "image_autosave.reveal_token": "Reveal token",
    "image_autosave.copy_token": "Copy token",
    "image_autosave.rotate_token": "Rotate token",
    "image_autosave.apply_restart": "Apply + Restart",
    "image_autosave.running": "Running",
    "image_autosave.stopped": "Stopped",
    "image_autosave.connected": "Connected",
    "image_autosave.not_connected": "Not connected",
    "image_autosave.counts_value": "Saved {saved} · Duplicates {duplicate} · Rejected {rejected} · Errors {error}",
    "image_autosave.time": "Time",
    "image_autosave.event": "Event",
    "image_autosave.file_id": "File ID",
    "image_autosave.dimensions": "Dimensions",
    "image_autosave.size": "Bytes",
    "image_autosave.detail": "Detail / Path",
    "image_autosave.action_failed": "Image autosave action failed",
    "image_autosave.select_output": "Select autosave output directory",
    "image_autosave.rotate_warning": "Rotating the token immediately invalidates the token stored in the Chrome extension. Continue?",
    "image_autosave.token_rotated": "Pairing token rotated",
    "image_autosave.repair_extension": "Copy the new token into the extension popup and save it before the next image generation.",
})

_ZH.update({
    "nav.agent_tasks": "Agent 任务",
    "agent_tasks.title": "Agent 任务",
    "agent_tasks.subtitle": "查看持久化 Coding Agent 任务及其受管 Workspace。清理操作只调用现有 fail-closed Agent Protocol，不会强制丢弃 dirty workspace。",
    "agent_tasks.project": "项目名称",
    "agent_tasks.status": "生命周期",
    "agent_tasks.current_step": "当前 Step",
    "agent_tasks.workspace": "Workspace",
    "agent_tasks.updated": "更新时间",
    "agent_tasks.details": "所选任务",
    "agent_tasks.cleanup": "清理 Workspace",
    "agent_tasks.no_selection": "选择一个任务以查看详细信息。",
    "agent_tasks.showing": "显示 {count} 个 Agent 任务",
    "agent_tasks.load_failed": "无法载入 Agent 任务：{error}",
    "agent_tasks.objective_value": "目标：{objective}",
    "agent_tasks.meta": "Task {task_id} · 状态版本 v{version} · Step {step} · Workspace {workspace} · {summary}",
    "agent_tasks.cleanup_title": "清理受管 Workspace",
    "agent_tasks.cleanup_question": "清理“{project}”的受管 Workspace？\n\n如果 Workspace 为 dirty 或任务状态不允许，HostGate 会拒绝操作；不会使用 force discard。",
    "agent_tasks.cleanup_failed": "Workspace 清理被拒绝或失败",
    "agent_tasks.cleanup_complete": "Workspace 清理完成",
    "agent_tasks.cleanup_complete_message": "“{project}”的受管 Workspace 已通过 Agent Protocol 正式清理。",
    "nav.image_autosave": "图片自动保存",
    "image_autosave.title": "图片自动保存",
    "image_autosave.subtitle": "管理 ChatGPT 生图捕获、扩展配对、Bridge 健康状态、安全限制与最近传输事件。",
    "image_autosave.bridge": "本地 Bridge",
    "image_autosave.extension": "Chrome 扩展",
    "image_autosave.endpoint": "监听端点",
    "image_autosave.pid": "Bridge PID",
    "image_autosave.last_seen": "扩展最近心跳",
    "image_autosave.extension_version": "扩展版本",
    "image_autosave.counts": "事件统计",
    "image_autosave.last_saved": "最近保存图片",
    "image_autosave.enabled": "启用自动保存",
    "image_autosave.output_dir": "保存目录",
    "image_autosave.max_file": "最大文件大小",
    "image_autosave.max_pixels": "最大解码像素",
    "image_autosave.rate_limit": "速率限制",
    "image_autosave.per_minute": " / 分钟",
    "image_autosave.pairing_token": "配对 Token",
    "image_autosave.reveal_token": "显示 Token",
    "image_autosave.copy_token": "复制 Token",
    "image_autosave.rotate_token": "轮换 Token",
    "image_autosave.apply_restart": "应用并重启",
    "image_autosave.running": "运行中",
    "image_autosave.stopped": "已停止",
    "image_autosave.connected": "已连接",
    "image_autosave.not_connected": "未连接",
    "image_autosave.counts_value": "已保存 {saved} · 重复 {duplicate} · 拒绝 {rejected} · 错误 {error}",
    "image_autosave.time": "时间",
    "image_autosave.event": "事件",
    "image_autosave.file_id": "文件 ID",
    "image_autosave.dimensions": "尺寸",
    "image_autosave.size": "字节",
    "image_autosave.detail": "详情 / 路径",
    "image_autosave.action_failed": "图片自动保存操作失败",
    "image_autosave.select_output": "选择自动保存目录",
    "image_autosave.rotate_warning": "轮换 Token 会立即使 Chrome 扩展当前保存的 Token 失效。是否继续？",
    "image_autosave.token_rotated": "配对 Token 已轮换",
    "image_autosave.repair_extension": "请把新的 Token 复制到扩展 Popup 并保存，然后再进行下一次生图。",
})

_EN.update({
    "nav.agent_tasks": "Agent Tasks",
    "agent_tasks.title": "Agent Tasks",
    "agent_tasks.subtitle": "Review persistent Coding Agent tasks and their managed workspaces. Cleanup uses the existing fail-closed Agent Protocol and never force-discards a dirty workspace.",
    "agent_tasks.project": "Project",
    "agent_tasks.status": "Lifecycle",
    "agent_tasks.current_step": "Current step",
    "agent_tasks.workspace": "Workspace",
    "agent_tasks.updated": "Updated",
    "agent_tasks.details": "Selected task",
    "agent_tasks.cleanup": "Cleanup workspace",
    "agent_tasks.no_selection": "Select a task to review its details.",
    "agent_tasks.showing": "Showing {count} Agent task(s)",
    "agent_tasks.load_failed": "Unable to load Agent tasks: {error}",
    "agent_tasks.objective_value": "Objective: {objective}",
    "agent_tasks.meta": "Task {task_id} · state v{version} · Step {step} · Workspace {workspace} · {summary}",
    "agent_tasks.cleanup_title": "Cleanup managed workspace",
    "agent_tasks.cleanup_question": "Remove the clean managed workspace for ‘{project}’?\n\nHostGate will refuse cleanup if the workspace is dirty or the task state is not eligible. No force discard is used.",
    "agent_tasks.cleanup_failed": "Workspace cleanup refused or failed",
    "agent_tasks.cleanup_complete": "Workspace cleanup complete",
    "agent_tasks.cleanup_complete_message": "The managed workspace for ‘{project}’ was removed through Agent Protocol cleanup.",
})

_ZH.update({
    "nav.agent_tasks": "Agent 任务",
    "agent_tasks.title": "Agent 任务",
    "agent_tasks.subtitle": "查看持久化 Coding Agent 任务及其受管 Workspace。清理操作只调用现有 fail-closed Agent Protocol，不会强制丢弃 dirty workspace。",
    "agent_tasks.project": "项目名称",
    "agent_tasks.status": "生命周期",
    "agent_tasks.current_step": "当前 Step",
    "agent_tasks.workspace": "Workspace",
    "agent_tasks.updated": "更新时间",
    "agent_tasks.details": "所选任务",
    "agent_tasks.cleanup": "清理 Workspace",
    "agent_tasks.no_selection": "选择一个任务以查看详细信息。",
    "agent_tasks.showing": "显示 {count} 个 Agent 任务",
    "agent_tasks.load_failed": "无法载入 Agent 任务：{error}",
    "agent_tasks.objective_value": "目标：{objective}",
    "agent_tasks.meta": "Task {task_id} · 状态版本 v{version} · Step {step} · Workspace {workspace} · {summary}",
    "agent_tasks.cleanup_title": "清理受管 Workspace",
    "agent_tasks.cleanup_question": "清理“{project}”的受管 Workspace？\n\n如果 Workspace 为 dirty 或任务状态不允许，HostGate 会拒绝操作；不会使用 force discard。",
    "agent_tasks.cleanup_failed": "Workspace 清理被拒绝或失败",
    "agent_tasks.cleanup_complete": "Workspace 清理完成",
    "agent_tasks.cleanup_complete_message": "“{project}”的受管 Workspace 已通过 Agent Protocol 正式清理。",
})

_CATALOG = {LANG_EN: _EN, LANG_ZH: _ZH}
_SOURCE_TO_KEY = {value: key for key, value in _EN.items()}


def _detect_default_language() -> str:
    configured = load_preferences().get("language")
    if configured in SUPPORTED_LANGUAGES:
        return str(configured)
    system_locale = (locale.getlocale()[0] or "").lower()
    return LANG_ZH if system_locale.startswith("zh") else LANG_EN


_current_language = _detect_default_language()


def current_language() -> str:
    return _current_language


def set_language(language: str, *, persist: bool = True) -> None:
    global _current_language
    if language not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported language: {language}")
    _current_language = language
    if persist:
        update_preference("language", language)


def tr(key: str, **values: Any) -> str:
    template = _CATALOG.get(_current_language, _EN).get(key, _EN.get(key, key))
    return template.format(**values) if values else template


def tr_source(source: str) -> str:
    key = _SOURCE_TO_KEY.get(source)
    return tr(key) if key else source


def translate_widget_tree(root: QWidget) -> None:
    widgets = [root, *root.findChildren(QWidget)]
    for widget in widgets:
        _translate_widget(widget)


def _translate_widget(widget: QWidget) -> None:
    if isinstance(widget, QMainWindow):
        source = _source_property(widget, "windowTitle", widget.windowTitle())
        if source:
            widget.setWindowTitle(tr_source(source))

    if isinstance(widget, QLabel):
        source = _source_property(widget, "text", widget.text())
        if source:
            widget.setText(tr_source(source))

    if isinstance(widget, QAbstractButton):
        source = _source_property(widget, "text", widget.text())
        if source:
            widget.setText(tr_source(source))

    if isinstance(widget, QGroupBox):
        source = _source_property(widget, "title", widget.title())
        if source:
            widget.setTitle(tr_source(source))

    if isinstance(widget, QLineEdit):
        source = _source_property(widget, "placeholder", widget.placeholderText())
        if source:
            widget.setPlaceholderText(tr_source(source))

    if isinstance(widget, QSpinBox):
        source = _source_property(widget, "suffix", widget.suffix())
        if source:
            widget.setSuffix(tr_source(source))

    tooltip = widget.toolTip()
    if tooltip:
        source = _source_property(widget, "tooltip", tooltip)
        widget.setToolTip(tr_source(source))

    if isinstance(widget, QTableWidget):
        for column in range(widget.columnCount()):
            item = widget.horizontalHeaderItem(column)
            if item is None:
                continue
            role = int(Qt.ItemDataRole.UserRole) + 120
            source = item.data(role)
            if not isinstance(source, str):
                source = item.text()
                item.setData(role, source)
            item.setText(tr_source(source))


def _source_property(widget: QWidget, suffix: str, current: str) -> str:
    name = f"_i18n_source_{suffix}"
    source = widget.property(name)
    if not isinstance(source, str):
        source = current
        widget.setProperty(name, source)
    return source
