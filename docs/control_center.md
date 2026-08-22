# Control Center

当前项目版本：**V1.5.0**。Control Center 能力基线来自 V1.4，并随 V1.5.0 一同冻结。

V1.4 将 V1.3 的 RWX capability layer 提升为 Windows 可视化 control plane；Skeleton / Transaction / Policy / Diagnostics / Localization / Distribution 六个阶段均已完成。

## 当前页面

V1.6 development 在 V1.5.0 Control Center 基线上新增 **Agent Tasks** 页面；既有 Service / Permissions / Execution / Policy / Diagnostics / Audit 页面保持原语义。

### Service
- 读取 `Local File MCP HTTP Server` Scheduled Task 状态。
- 显示本地 HTTP server PID、启动时间、命令行与健康状态。
- Start / Stop / Restart 为真实操作。
- Stop 只回收 8000 端口上、命令行匹配当前 `server_http.py` 的 Local File MCP listener。

### Agent Tasks
- 读取 `data/agent_runtime/agent_runtime.db` 中的 persistent Agent Task，并通过既有 `AgentProtocol` 投影 lifecycle、当前 Step、Workspace 状态与 canonical cleanup gate。
- “项目名称”是 Control Center 根据 immutable Task objective 和 Plan/Step 标题派生的**显示元数据**；不写回 Agent Runtime，不增加数据库列、schema migration 或 MCP Tool。
- Workspace cleanup 按钮只有在 canonical `next_actions` 已广告 `agent_workspace_cleanup` 时才启用，并要求用户再次确认。
- Cleanup 只委托既有 fail-closed `AgentProtocol.workspace_cleanup()` / `GitWorktreeProvider.cleanup()`；GUI 不执行 raw filesystem delete、raw Git remove 或 force discard。
- dirty、非终态或其他不安全 Workspace 会由既有 Protocol 拒绝并保留，GUI 显示失败原因后重新刷新 canonical state。

### Permissions
- 读取 `config/permissions.toml`。
- 展示 read roots / write roots / denied paths。
- Windows folder picker 添加规则，也可删除已持久化规则；所有修改先进入 candidate。
- `Review & Apply` 生成 candidate TOML，调用现有 permission loader 完整校验并展示 unified diff。
- 用户确认后执行 stale-preview SHA256 检查和同目录原子替换。
- Server 使用 `ReloadablePermissionManager`；配置文件变化后在下一次 permission check 原子切换策略，无需重启。
- 热加载遇到无效配置时立即切换 deny-all，直到新的有效配置恢复，保持 fail-closed。

### Execution
- 读取 `config/execution.toml`。
- Windows file picker 添加 executable，也可删除已持久化 executable；删除同样要求 diff 审核。
- `Review, Apply + Restart` 先校验 candidate、展示 diff，再原子提交。
- executable policy 仍保持 startup snapshot；提交成功后必须 Restart。
- Restart/health 失败会恢复原 TOML，并执行一次 Stop → Start，确保磁盘和内存策略同时回到旧版本。

### Policy
- `Test Path` 使用当前 `permissions.toml` 计算 effective Read / Write / Exec-CWD 结果。
- 显示 matched allow root、blocked deny rule 与具体 reason；Exec-CWD 复用 V1.3 的“read + write + existing directory”规则。
- 每次成功配置事务前都会把旧 permissions/execution TOML 保存为 revision。
- revision 位于 `data/control_center/revisions/`，内容带 SHA256，读取时校验完整性。
- `Review & Restore` 仍生成 candidate diff；permissions restore 热应用，execution restore 需要 controlled restart。
- `data/control_center/` 自动加入 PermissionConfig deny，普通 MCP 文件 Tool 无法访问 control-plane revision。

### Diagnostics
- 汇总 Service、permissions/execution validation、control-plane protection、audit readability 与 revision integrity。
- 关联最近 failure audit 事件，UI 内保留完整本地错误详情用于排障。
- `Export redacted report` 导出 JSON：仅包含状态、计数、配置 SHA256 指纹与错误类别；明确排除配置正文、配置路径列表、executable 路径、OAuth/secrets、环境变量、server command line、audit path 与 revision 内容。
- Revision cleanup 为显式操作：用户指定保留最近 N 个**有效** revision；损坏/不可解析 revision 不自动删除，保留给人工诊断。
- Cleanup 写入 control-plane audit；诊断 snapshot 本身纯读取，不改变系统。

### Audit
- 读取受保护的 mutation/exec audit JSONL。
- 显示最近 100 条事件。
- Permissions / Execution control-plane 提交也写入同一受保护 audit 链。

## Transaction protocol

```text
Browse / add / remove
        ↓
build candidate
        ↓
existing config loader validation
        ↓
unified diff review
        ↓
SHA256 stale-preview check
        ↓
audit attempt
        ↓
capture old config revision
        ↓
atomic replace
        ↓
Permissions: hot reload
Execution: restart + health check
        ↓
audit success
```

Execution restart 失败时：

```text
rollback original TOML
        ↓
Stop current listener
        ↓
Start with old policy
        ↓
audit failure
```

## 启动

```powershell
D:\MCP\scripts\start_control_center.ps1
```

或：

```powershell
cd D:\MCP
.venv\Scripts\python.exe -m control_center.app
```

## 代码结构

```text
control_center/
  app.py
  main_window.py
  backend.py
  agent_management.py
  config_dialog.py
  config_transactions.py
  pages/
    service_page.py
    agent_tasks_page.py
    permissions_page.py
    execution_page.py
    policy_page.py
    diagnostics_page.py
    audit_page.py
  policy_management.py
  diagnostics.py

core/
  reloadable_permissions.py
```

Qt 页面只负责交互。candidate rendering、validation、atomic commit、rollback 和 audit 位于 backend/core 层。

## 当前边界

- 已支持 persisted-rule addition/removal；规则拖拽重排暂不提供，避免把显示顺序误当安全语义。
- Permissions 支持运行时 hot reload。
- Execution、OAuth/secrets、Python source、MCP tool schema 继续要求 controlled restart。
- Python module in-process hot reload 不在规划内。
- revision 只覆盖 permissions/execution；secrets/OAuth 不进入 revision store。

## Validation

- Final full pytest：`488 passed, 6 skipped`。
- Qt offscreen MainWindow：6 pages PASS；双语切换保持 pending state，应用图标可正常渲染。
- production diagnostics snapshot：6/6 checks PASS；Scheduled Task Running，listener healthy。
- onedir / onefile RC EXE：均从 `D:\MCP_WRITE_TEST` 外部 cwd 启动，持久化 `zh-CN + D:\MCP` 解析成功，`smoke_return=0`。
- Windows FileVersion / ProductVersion：两种构建均为 `1.4.0rc1`；EXE associated icon 可正常提取。

## Localization & Distribution

- UI 文案已抽离为 i18n keys，支持 `zh-CN` / `en-US` 即时切换；切换不触发 backend refresh，也不会丢失 pending config state。
- 语言和最近项目根目录保存在 `%LOCALAPPDATA%\LocalFileMCP\control_center.json`；可用 `LOCAL_MCP_CONTROL_CENTER_SETTINGS` 覆盖测试位置。
- 路径、命令、TOML key、真实错误原因等技术标识保持原文。
- EXE 项目根目录按 `--project-root` → `LOCAL_MCP_PROJECT_ROOT` → 已保存偏好 → cwd / EXE 向上搜索解析；全部失败才打开目录选择器。
- 窗口、系统托盘和 Windows EXE 使用统一程序图标；托盘提供“显示控制中心 / 退出”。
- 侧栏品牌、版本与语言标签使用透明背景；当前源码显示 `Control Center 1.5.0`。
- PyInstaller `onedir` 为推荐日常构建；`onefile` 为便携构建，不包含 `secrets.toml`、OAuth DB 或用户配置。

构建 onedir：

```powershell
D:\MCP\scripts\build_control_center.ps1
```

构建 onefile：

```powershell
D:\MCP\scripts\build_control_center.ps1 -OneFile
```

RC 实测：onedir 约 118.34 MiB，外部 cwd smoke 约 6.4 s；onefile 约 46.92 MiB，外部 cwd smoke 约 10.8 s。两者均验证持久化 `zh-CN` 与 `D:\MCP` 项目根目录。
