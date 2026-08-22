# V1.3 架构

本文只描述当前运行基线。

## 1. 分层

```text
server.py / server_http.py
        ↓
      tools/
        ↓
       core/
        ↓
filesystem / OS process
```

主要核心组件：

```text
PermissionManager          文件 read/write/deny 决策
MutationAuditLogger        mutation 与 exec 审计
FileOperationService       文件生命周期操作
ExecService                V1.3 直接进程执行
process_runner.py          输出限制、timeout、process-tree containment
permission_config.py       permissions.toml fail-closed 加载
execution_config.py        execution.toml fail-closed 加载
```

## 2. 文件权限

`config/permissions.toml` 控制：

```text
read_roots
write_roots
denied_paths
reject_symlink_writes
```

普通文件 Tool 必须经过 `PermissionManager`。`config/` 与 `data/auth/` 自动进入 deny control plane。

Mutation 在此基础上增加 SHA256 revision、原子写入、trash/restore 与 audit。

## 3. V1.3 Execution

`config/execution.toml` 保存显式 executable allowlist。服务启动时：

```text
execution.toml
    ↓ validate
ExecutionConfig
    ↓ resolve once
exact executable paths
    ↓
ExecService
```

一次调用：

```text
exec_command
    ↓ validate command/cwd/limits
cwd read + write permission check
    ↓
trusted executable lookup
    ↓
shell=False + stdin=DEVNULL
    ↓
Windows: CREATE_SUSPENDED → assign Job Object → ResumeThread
POSIX: dedicated process group
    ↓
stdout/stderr bounded drain
    ↓
result + audit
```

Windows 使用 Job Object + `KILL_ON_JOB_CLOSE` 管理 descendant lifetime。进程以 `CREATE_SUSPENDED` 创建，在任何 user-mode code 运行前先加入 Job Object，再通过 Win32 Toolhelp/OpenThread/ResumeThread 恢复主线程，从而消除 create→assign 的逃逸窗口。timeout 时终止完整 Job，正常返回时关闭 Job 也会清理残留 descendants；任一 containment/resume 步骤失败都终止子进程并 fail-closed。

V1.3 入口策略明确禁止 shell interpreter 配置（cmd/PowerShell/pwsh），但允许显式授权普通 CLI，例如 Python、Git、Pandoc。服务启动时逐项解析 allowlist；任何配置 executable 无法解析都会明确列出并拒绝启动，不再静默跳过。

## 4. Exec 安全边界

Exec 不是 filesystem sandbox。

它保证：
- `cwd` 必须位于 read/write allow 范围且不命中 deny。
- 顶层 executable 必须来自启动时建立的可信路径集合。
- 不经过 shell。
- stdin 关闭。
- 输出保留量和运行时间有上限。
- descendant 生命周期被 containment。
- 调用全程审计。

它不保证：
- 被授权程序只能访问 allowed roots。
- descendant executable 继续套用顶层 executable allowlist。
- Python/Git/Pandoc 等程序内部能力被进一步沙箱化。

因此授权一个 executable 等价于允许该程序以 MCP 服务账户权限运行，只是入口、生命周期和审计受到 V1.3 控制。

## 5. OAuth / HTTP / Windows Runtime

生产 HTTP：

```text
127.0.0.1:8000/mcp
        ↓ Cloudflare Tunnel
https://mcp.liferoad.cloud/mcp
```

OAuth 使用 SQLite 持久化 client/access/refresh token，refresh token 支持 rotation/replay 处理。

Windows 启动链：

```text
User Logon
  ↓
Scheduled Task
  ↓
scripts/start_mcp.ps1
  ↓
server_http.py + supervisor
```

Cloudflared Service 为主连接，supervisor 提供 MCP/Cloudflare 健康检查与恢复。

## 6. V1.3 验收

已验证：
- executable exact-path 绑定与 PATH shadowing 防护。
- 非零退出码与 transport success 分离。
- cwd allow/deny/write 校验。
- shell metacharacter 不被解释。
- stdin disabled。
- stdout/stderr per-stream truncation。
- timeout process-tree cleanup。
- successful return descendant cleanup。
- exec audit attempt/success/failure。
- Pandoc `Markdown -> HTML` 实际调用。
- full pytest：`460 passed, 6 skipped`。

已知边界：Windows `Popen` 后再 AssignProcessToJobObject 仍存在极小的创建→归入 Job 时间窗口；当前动态测试未观察到 descendant escape，后续 hardening 可考虑 creation-time Job assignment。
