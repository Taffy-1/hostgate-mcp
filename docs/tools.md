# Tool 接口文档

当前冻结版本：**V1.5.0 Agent Runtime**。MCPServer 共 **45 个 Tool**：29 个既有 RWX/Exec Tool + 16 个高层 Agent Protocol Tool。

## 1. Read Tool（16）

- 导航/文本：`list_roots`、`list_directory`、`file_info`、`read_file`、`search_files`、`search_text`
- 表格：`read_csv`、`inspect_excel`、`read_excel`
- PDF：`inspect_pdf`、`search_pdf_text`、`read_pdf_page`
- 图片：`image_info`、`read_image`
- PyTorch：`inspect_pytorch_checkpoint`、`inspect_tensor`

读取遵循 `PermissionManager`，大文件通过 line/row/page/result limit 控制返回规模。

## 2. Mutation Tool（12）

- revision：`inspect_file_revision`
- 文本修改：`preview_replace_text`、`replace_text`、`create_text_file`、`append_text_file`
- 文件生命周期：`create_directory`、`copy_file`、`move_file`、`trash_file`、`delete_file`、`restore_file_revision`
- 审计查询：`mutation_history`

关键规则：
- 修改现有文件优先先取 SHA256 revision，再 preview，再 commit。
- create/copy/move 默认不覆盖已有目标。
- delete 需要 `expected_sha256`。
- mutation 全部经过 read/write/deny 权限校验并记录 audit。

## 3. V1.3 Exec Tool（1）

### `exec_command`

参数：

```text
command: string
cwd: string
timeout: int = 30            # 1..300 秒
max_output_chars: int = 100000   # stdout/stderr 各自上限，最大 1,000,000
```

返回关键字段：

```text
ok
process_succeeded
command
executable
executable_path
cwd
return_code
stdout
stderr
duration_ms
output_truncated
audit_id
```

语义：
- `ok=true` 表示授权调用完成并成功收集结果。
- `process_succeeded` 才表示子程序退出码是否为 0。
- 非零退出码不是 MCP transport failure。

执行边界：
- executable allowlist 来自 `config/execution.toml`。
- 服务启动时将别名/配置路径逐项解析成固定可信 executable path；任一条目无法解析即明确报错并拒绝启动。
- `cwd` 必须同时可读、可写，deny path 优先。
- `shell=False`，不解释 `&`、`|`、`;` 等 shell 运算符。
- stdin 为 DEVNULL。
- Windows 以 `CREATE_SUSPENDED` 创建进程，先加入 Job Object，再恢复主线程，消除 create→assign 逃逸窗口。
- timeout 和正常返回都会清理 descendant process tree。
- stdout/stderr 持续 drain，但只各自保留最多 `max_output_chars`。
- 每次 attempt、success、failure 都有 audit。

V1.3 不把 exec 描述成 filesystem sandbox。授权程序及其 descendants 使用 MCP 服务账户的 OS 权限，运行期间可以访问该账户本身可访问的资源。

### Pandoc 示例

`config/execution.toml` 当前包含：

```text
D:\Pandoc\Pandoc\pandoc.exe
```

因此服务重启后可以直接：

```text
exec_command(
  command="pandoc input.md -o output.html",
  cwd="D:\MCP_WRITE_TEST"
)
```

不需要为 Pandoc 单独实现 MCP Tool。其它 CLI（例如 ffmpeg、LaTeX、7-Zip）也可以采用同一模式，但必须先显式加入 execution allowlist 并重启服务。

## 4. V1.5-E Agent Protocol Tool（16）

V1.5-E 不把 A-D 的内部 API 逐个暴露，而是通过 `AgentProtocol` 注册 16 个高层 Tool。所有 mutation 继续使用 `operation_id` 幂等与 `expected_state_version` stale-state gate，并在成功后返回刷新后的 Task Context。

### Task / Plan（4）
- `agent_task_create`
- `agent_task_list`
- `agent_task_context`
- `agent_plan_set`

`agent_task_list` 默认返回非终态持久 Task，供 Host 重连后恢复；`agent_task_context` 是当前 task cursor/plan/current step/blockers/next_actions 的 canonical 投影。

### Workspace / Change（6）
- `agent_workspace_open`
- `agent_workspace_read`
- `agent_workspace_search`
- `agent_workspace_diff`
- `agent_workspace_cleanup`
- `agent_workspace_patch`

Workspace Tool 只作用于 V1.5-B managed worktree，并继续继承 TaskCapability、source-checkout protection、`.git`/traversal/symlink/junction fail-closed 与 V1.5-C transactional patch 规则。`agent_workspace_cleanup` 只在 terminal/blocked 且 `cleanup_allowed=true` 时开放，不会对 dirty worktree 使用 force discard。

### Verification / Review（2）
- `agent_verification_run`
- `agent_acceptance_review`

`agent_verification_run` 只能选择 `verification.toml` 中已配置的 named profile，不能提供 arbitrary executable/argv/cwd/env。`VERIFICATION_RESULT` 只由真实进程结果生成。

`agent_acceptance_review` 记录 `AGENT_REVIEW` evidence，只能覆盖 Plan/Task 已声明的 acceptance criterion；它是 Host 语义审查，不是机器验证 PASS。

### Lifecycle / Clarification（4）
- `agent_step_action`
- `agent_clarification_request`
- `agent_clarification_resolve`
- `agent_assumption_record`

`agent_step_action` 允许：`start_next_step`、`begin_verification`、`begin_review`、`complete_current_step`、`request_retry`、`resume_retry`、`complete_task`、`cancel`。

### Protocol 边界

V1.5-E 不注册以下内部能力：
- generic `record_evidence`；
- standalone low-level lifecycle transition API；`begin_verification` 只作为受 `next_actions` 门禁的 `agent_step_action` action 暴露；
- arbitrary Git backend/argv；
- generic shell / PTY；
- arbitrary verification args/env/cwd；
- source checkout write；
- force workspace discard/cleanup；
- commit/merge/push/PR。

当 Agent Runtime workspace 或 verification control-plane 未配置时，旧 29 个 Tool 和 MCP 服务仍可正常启动；Agent context 会显式返回 capability unavailable，并移除对应 `next_actions`。

V1.5-E 冻结 surface：MCPServer `45` tools，其中 `16` 个名称以 `agent_` 开头。


## Development Extension: Desktop Runtime

开发树额外注册 13 个桌面 Tool。只读工具包括 `desktop_monitors`、`desktop_cursor_position`、`desktop_status`、`desktop_screenshot`、`desktop_windows`、`desktop_foreground_window`、`desktop_ui_tree`、`desktop_find_controls`；非只读工具包括 `desktop_control`、`desktop_activate_window`、`desktop_set_window_bounds`、`desktop_invoke_control`、`desktop_set_value`。

`desktop_ui_tree` 使用 `max_depth` / `max_nodes` 硬边界返回指定 HWND 的 UIA 控件树；`desktop_find_controls` 可按 `name`、`control_type`、`automation_id` 检索并限制结果数。UIA mutation 必须唯一命中目标，歧义时 fail closed，并只使用 UIA Invoke/Value pattern，不在工具内部静默退化成像素点击。所有桌面 mutation 写入统一 mutation audit；Value 文本不作为 audit 明文保存。UIA adapter 在首次调用时 lazy-load `pywinauto`，但 `pywinauto` 已进入基础依赖并由 `uv.lock` 固定。`desktop_control` 额外支持 focused `set_value`：它明确整值替换并读后验证；`type` 只在 focused UIA Value 为空时使用 ValuePattern，否则保留键盘派发语义。截图/鼠标 fallback 仍由 Agent 层显式选择。这些开发扩展不改变稳定版 V1.5.0 的历史冻结说明；详见 `docs/desktop-runtime.md`。
