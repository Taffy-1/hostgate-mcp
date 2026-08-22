# CHANGELOG

只记录进入可用基线的主要变化。

## V1.5.0 — 2026-08-22

### Agent Runtime
- 新增 persistent Task/Plan/Step state、state_version + operation_id 并发/幂等边界与 crash recovery。
- 新增 managed Git worktree、Task-scoped capability、结构化 read/search/patch/diff 与 source-checkout protection。
- 新增 named Verification Engine：固定 profile、trusted executable、managed-workspace cwd、bounded output/timeout/process-tree 与真实 PASS/FAIL evidence。
- 新增 Host-facing Agent Protocol，共 16 个 `agent_*` Tool，形成 Task → Plan → Workspace → Execute → Verify → Review → Complete 的 PEVC Loop。
- 增加显式 `begin_verification` lifecycle action 与 terminal `agent_workspace_cleanup`；dirty worktree 不使用 force discard。
- 修复 `ReloadablePermissionManager` 与 WorkspaceProvider 的类型契约；Verification minimal PATH 只包含 trusted executable 目录、当前 executable 目录与 System32，避免 Git-dependent tests 被 mass-skip。
- `agent_runtime.toml` / `verification.toml` 作为本机 control-plane 配置，不进入 Git；仓库提供 example 配置。

### Validation
- 真实 ChatGPT Host-driven E2E：managed worktree 内 comment-only patch → `agent-targeted` → `28 passed` → review → Task `COMPLETED`；source checkout 保持不变。
- 服务重启期间的 EXECUTING recovery 会 fail-closed 到 BLOCKED，并通过 explicit replan/reconciliation 恢复，已动态验证。
- 收口 targeted regression：`38 passed, 1 warning`。
- 完整 `tests/` 无重叠分片覆盖：`643 passed, 8 skipped, 1 warning`，所有分片 pytest exit code=0；单次长 pytest 仍可能触发 MCP connector TaskGroup transport 异常。
- 唯一 warning 为既有 PyTorch 环境缺 NumPy，不影响 V1.5 freeze。

## V1.4.0rc1 — release candidate

### Control Center
- 新增 PySide6 Windows 桌面 Control Center，扩展为 Service / Permissions / Execution / Policy / Diagnostics / Audit 六个页面。
- Service 页面读取 Scheduled Task、8000 listener、PID/启动时间/health，并提供真实 Start/Stop/Restart。
- Permissions / Execution 支持 persisted-rule addition/removal，并进入 candidate → validation → unified diff → stale-preview SHA256 → revision snapshot → atomic replace 事务链。
- 新增 `ConfigPreviewDialog` 与独立 `config_transactions.py`，Qt UI 不直接写 control-plane TOML。
- Permissions 改用 server-side `ReloadablePermissionManager`：有效配置变更原子热切换；无效 reload 进入 deny-all，恢复有效配置后自动恢复。
- Execution 保持 startup trust snapshot；Apply 后 Restart，restart/health 失败时回滚旧 TOML，并 Stop → Start 恢复旧内存策略。
- Control Center 配置提交写入受保护 mutation audit 链。
- 新增 Policy 页：Test Path 显示 Read/Write/Exec-CWD effective decision、matched root、blocked rule 与 reason。
- 新增 `RevisionStore`：提交前保存旧 permissions/execution 配置，SHA256 校验，支持 diff-reviewed restore。
- `data/control_center/` 作为 control-plane runtime state 自动 deny，并加入 `.gitignore`。
- persisted-rule removal 已开放；规则重排仍不作为独立功能。
- 新增 Diagnostics 页：聚合 service/config/protection/audit/revision integrity，并关联最近 failure audit。
- 新增严格脱敏 diagnostic JSON export；不包含 config contents、configured paths、executable paths、OAuth/secrets、environment variables、server command line、audit paths 或 revision contents。
- 新增 revision retention cleanup：显式保留最近 N 个有效 revision，损坏 revision 不自动删除；cleanup 进入 control-plane audit。
- Service 页新增 Last operation 状态，明确显示 Start/Stop/Restart 的进行中、成功或失败。
- 新增 `zh-CN` / `en-US` 即时切换与本地偏好持久化；切换语言不触发系统查询或丢失 pending state。
- Control Center runtime path 全部以已解析 `project_root` 为锚，修复 PyInstaller `_internal` 路径误解析问题；Permission loader 增加可选 `control_plane_root`，server 默认行为保持不变。
- 新增统一窗口/托盘/EXE 图标与系统托盘菜单；侧栏品牌、版本和语言标签改为透明深色一体化样式。
- 新增 PyInstaller onedir / onefile 构建定义与 Windows version resource；onedir 推荐日常使用，onefile 作为便携单 EXE。
- 已验证 EXE 从项目外工作目录启动，并仅依赖持久化 `zh-CN + D:\MCP` 偏好完成 smoke。
- 新增 `scripts/start_control_center.ps1` 与 `docs/control_center.md`。
- `pyproject.toml` 补齐实际 OAuth test/runtime 依赖并加入 PySide6，`uv sync` 可重复执行。
- validation：full pytest 488 passed, 6 skipped；onedir/onefile `1.4.0rc1` 实际 EXE 均通过外部 cwd + 持久化 zh-CN/project-root smoke；Windows version/icon resource 验证通过。

## V1.3.0 — 2026-08-21

### Exec
- 新增 `exec_command`：显式授权、受审计的本地 direct-process 执行。
- `cwd` 必须同时满足 read/write 权限，deny rule 优先。
- executable 在服务启动时解析为固定可信路径，避免 PATH/当前目录 shadowing。
- `shell=False`、stdin disabled、stdout/stderr bounded drain、timeout。
- Windows 使用 `CREATE_SUSPENDED → Job Object → ResumeThread`，在 user-mode code 运行前完成 containment，消除 create→assign 逃逸窗口；timeout 与正常返回均清理残留进程树。
- 非零程序退出码通过 `process_succeeded` / `return_code` 表达，不混同 transport failure。

### Execution policy
- 新增 `config/execution.toml` 与 `core/execution_config.py`。
- executable allowlist 从服务器代码硬编码提升为独立 fail-closed 配置。
- 服务启动时逐项解析 executable；任一条目不可用都会明确列出并拒绝启动，不再静默降级。
- V1.3 配置层拒绝 cmd/PowerShell/pwsh shell interpreter。
- 当前显式授权 Pandoc：`D:\Pandoc\Pandoc\pandoc.exe`。
- 已验证 `pandoc Markdown -> HTML` 真实文件转换。

### Runtime hardening
- 修复 Scheduled Task Stop/Start 后旧 `server_http.py` 进程可能变成 orphan 并被新 supervisor 继续复用的问题。
- 长期 supervisor 启动时会验证并回收已有的 Local File MCP listener，再启动新的 HTTP server；`-Once` 健康检查保持非破坏性。

### Validation
- V1.3 execution/config 相关测试：22 passed。
- full pytest：462 passed, 6 skipped。
- 动态验证覆盖 exact-path binding、deny cwd、shell metacharacter、stdin、output truncation、timeout、success descendant cleanup、audit、Pandoc。

## V1.2.0 — 2026-08-20

- 完成受控文件生命周期：create/append/copy/move/trash/delete/restore/history。
- mutation 统一经过 `PermissionManager` 与 `MutationAuditLogger`。
- 引入 SHA256 revision 校验、trash 恢复与统一结果模型。

## V1.0.0 — 2026-08-20

- 形成 16 个只读 Tool，覆盖目录、文本、CSV、Excel、PDF、图片和 PyTorch。
- 引入 `permissions.toml` allow/deny 模型与 fail-closed 配置加载。
- `config/`、`data/auth/` 自动保护。
- 生产 HTTP 接入 OAuth、SQLite persistence、refresh rotation/replay handling。
- 完成本地 STDIO、Streamable HTTP、Cloudflare Tunnel、Scheduled Task 与 supervisor 恢复链。

## v0.1.0 — 2026-08-18

初始只读文件系统基线：`list_roots`、`list_directory`、`file_info`、`read_file`、`search_files`、`search_text`。
