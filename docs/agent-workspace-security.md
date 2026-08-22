# V1.5 Agent Workspace Security

状态：**V1.5-B Implemented / Freeze Gate**。

本文定义 Agent Runtime 的 Workspace、Git worktree、ephemeral capability、source repository、verification execution 和 cleanup 安全边界。目标是让 Agent 可以自主完成任务，但不能因为进入 Agent Mode 而绕过 HostGate 现有 RWX / execution policy。

## 1. 核心原则

- Agent Runtime 不是新的 unrestricted filesystem/process API。
- persistent policy 与 task-scoped ephemeral capability 分离。
- source repository 默认只读，managed workspace 才是 Agent 写入区。
- generic shell / PTY 不进入 V1.5 第一版。
- Git 通过受控 backend operation 使用，不直接把任意 Git CLI 暴露给 Agent。
- verification 通过命名 profile 执行，不允许自由 shell command。
- Task 完成不自动 merge/push/publish。
- Workspace 生命周期、权限授予、verification 和 cleanup 全部可审计。

## 2. WorkspaceProvider

接口预留：

```text
WorkspaceProvider
├── prepare(task)
├── inspect(task)
├── validate(task)
├── diff(task)
└── cleanup(task, policy)
```

V1.5 第一版只实现：

```text
GitWorktreeProvider
```

未来可扩展 `DirectoryWorkspaceProvider`，但不属于 V1.5 初始范围。

## 3. Source Repository

用户提供 source repository，例如：

```text
D:\Projects\Example
```

Runtime 创建 Task 前必须验证：
- source path 存在且为目录。
- source path 位于 persistent `read_roots`，且不命中 deny。
- 是有效 Git worktree/repository。
- 可解析 repo root、HEAD、branch/detached state。
- 记录 source dirty state。
- 记录 untracked/ignored 摘要时必须有数量/输出上限。

默认不要求 source repo 具有 MCP write 权限，因为 Agent 不应直接修改 source checkout。

如果未来需要 integrate 回 source repo，应设计独立用户确认流程，而不是沿用 Task ephemeral write capability。

## 4. Managed Workspace Root

Workspace 不能默认创建在 source repo 内部，也不应创建在 `data/agent_runtime/` 数据库 control-plane 目录中。

第一版引入 `config/agent_runtime.toml`，至少包含：

```toml
version = 1

[agent_runtime]
workspace_root = "D:\\HostGateWorkspaces"
```

要求：
- `workspace_root` 必须已存在且为目录。
- 必须是 Runtime 显式管理的专用目录。
- 不允许等于 source repository root。
- 不允许位于 source repository 内部。
- 不允许位于 `config/`、`data/auth/`、`data/control_center/`、`data/agent_runtime/` 等 control-plane path 内。
- 默认不要求加入 persistent MCP read/write roots。

`agent_runtime.toml` 属于 control plane，后续应加入 Control Center 管理和 revision/validation 流程；V1.5-B 初期可先使用 fail-closed loader。

## 5. Ephemeral Task Capability

现有 `permissions.toml` 是 persistent user policy。Agent Runtime 不应为了每个 Task 修改它。

第一版引入 task-scoped ephemeral capability：

```text
TaskCapability
├── task_id
├── source_read_root
├── workspace_read_root
├── workspace_write_root
├── workspace_exec_cwd_root
├── created_at
├── expires_at / task terminal state
└── status
```

规则：
- 只能由 Runtime 在 workspace 成功创建后签发。
- 只能用于 Agent Runtime 的 workspace API 和 verification backend。
- 普通 `read_file/write_file/exec_command` 不自动继承该 capability。
- capability 不能扩大 persistent executable allowlist。
- Task 进入 `FAILED/BLOCKED/CANCELLED/COMPLETED` 后，写/exec capability 默认 revoke；只读 review 是否保留由 policy 决定。
- capability 必须绑定 canonical workspace path，不能接受调用时替换 root。

这意味着：

```text
Normal MCP Tool
    ↓
Persistent PermissionManager

Agent Workspace Tool
    ↓
Task state + Ephemeral TaskCapability
    ↓
Canonical managed workspace
```

两套授权来源不能隐式互换。

## 6. Workspace Creation

GitWorktreeProvider 建议流程：

```text
validate source repo
    ↓
record source HEAD/branch/dirty
    ↓
allocate task workspace path
    ↓
validate path under workspace_root
    ↓
create Git worktree through controlled Git backend
    ↓
verify worktree metadata / HEAD
    ↓
record workspace identity
    ↓
issue ephemeral capability
    ↓
WORKSPACE_CREATED event
```

Workspace path 应由 Runtime 生成，不接受 Agent 自由指定最终目录，例如：

```text
<workspace_root>\T-20260821-0001-<short-id>
```

用户可以配置 `workspace_root`，但 Agent 不决定 task path。

## 7. Git Backend Security

Git 是高能力 executable。即使 V1.3 可直接 allow `git.exe`，Agent Runtime 也不应通过 `exec_command("git ...")` 组成 workflow。

第一版 Git backend 只提供代码构造的固定 operation，例如：

```text
repo_info
status_summary
diff
worktree_add
worktree_remove
head
branch
```

原则：
- 不接收任意 Git subcommand 字符串。
- 不允许 Agent 注入 `-c alias.*`、external diff/merge driver、hook 路径或任意 config override。
- Git executable 仍必须来自 trusted execution config / resolved trusted path。
- 参数使用 argv 形式，不经过 shell。
- cwd 固定为已验证 source/workspace root。
- output/time bounded。
- process tree 使用现有 containment。
- operation 全部 audit。

第一版不开放：
- `git push`。
- `git pull`。
- `git fetch`（除非后续有明确需求）。
- arbitrary `git config`。
- `git clean -fdx`。
- reset/rebase/cherry-pick/merge 等 integration operation。
- hooks 执行工作流。

## 8. Git Hooks

Git worktree 操作和部分 Git 命令可能触及 hook/config 行为，安全实现必须显式评估。

第一版原则：
- Runtime backend 不主动执行 commit，因此不触发 commit hooks。
- 不开放任意 hook-driven operation。
- 创建 worktree 前记录 repository local config 风险项；如发现会影响 worktree command 的异常 external command/config，可 fail-closed。
- 如 Git 本身的工作树创建行为存在不可避免 hook/config 执行路径，V1.5-B 实现前必须通过真实 Windows 动态测试确认。

不能仅以“没有 shell=True”推断 Git operation 没有外部程序副作用。

## 9. Source Dirty State

Source repo 可能已经 dirty。

Runtime 必须记录：

```text
source_head
source_branch
source_dirty
tracked_changes_count
untracked_count
```

第一版默认：
- worktree 从当前 committed HEAD/base ref 创建。
- source checkout 未提交修改不会自动复制进 managed worktree。
- 如果 source dirty，Task Context 必须向 Agent/用户明确暴露该事实。
- Runtime 不自动 stash、commit 或复制 dirty changes。

是否允许从指定 base ref 创建由 Task Contract 决定；base ref 必须由受控 Git backend解析到 commit object 后固定记录。

## 10. Workspace Identity

Workspace metadata 至少保存：

```text
workspace_id
task_id
provider
source_repo_root
workspace_root
workspace_path
base_commit
current_head
branch_name / detached
created_at
status
```

所有 path 在写入 DB 前 canonicalize。

每次 workspace API 调用必须重新确认：
- Task 仍 active。
- capability 未 revoke。
- requested path canonical 后仍位于 recorded workspace path。
- workspace metadata 与 Git 实际状态未发生不可接受漂移。

## 11. Workspace Read/Search

`workspace_read/workspace_search` 不直接复用 persistent root 判断，而使用 task capability。

必须保留现有读工具的边界：
- path containment。
- symlink/reparse-point 处理。
- file size limit。
- line/result/char limit。
- encoding error handling。

Workspace 内的 symlink 不能成为逃逸路径。所有 path containment 必须按真实/canonical path 语义验证，不能只做字符串 prefix。

## 12. Workspace Write / Apply Patch

第一版 Coding Profile 主要 mutation：

```text
workspace_apply_patch
```

规则：
- 只能写 recorded workspace。
- 不能写 source checkout。
- 不能写 `.git` metadata/control files，除非未来某个受控 Git backend 明确需要。
- symlink/reparse-point write 默认 reject。
- patch 必须进行 current-state/context validation。
- 多文件 patch 应先完成全量 validation，再进入 commit phase，避免部分应用。
- 每个 changed file 保存 before/after digest。
- patch result 形成 evidence 和 audit event。

若未来需要 whole-file create/delete，也应以 workspace-specific API 暴露，不直接复用 unrestricted persistent mutation Tool。

## 13. `.git` 保护

Agent Workspace Tool 默认禁止直接文件级访问：

```text
<workspace>\.git
```

以及实际 worktree gitdir 指向的 repository metadata。

Agent 不应通过普通 file edit 修改 Git index/config/HEAD/refs。

所有 Git metadata 变化必须通过受控 Git backend。

## 14. Verification Capability

Verification profile 已在 V1.5-D 实现。它是另一种 task-scoped execution capability，但 executable trust 仍来自 persistent execution policy。真实配置位于独立 control-plane `verification.toml`；仓库只提供 `verification.example.toml`，缺省不存在即 fail-closed。

```text
VerificationProfile
├── name
├── executable identity
├── argv template
├── cwd = workspace
├── timeout
├── output limit
└── required environment policy
```

Runtime 调用前实际验证：
- Task 为 `RUNNING`，current Step 为 `EXECUTING` 或 `VERIFYING`。
- profile 存在且启用；运行时请求只携带 profile 名。
- executable 在 Engine 初始化时通过 V1.3 execution policy 解析成 trusted exact path。
- cwd 强制为 recorded managed workspace，并要求 active exec capability。
- arguments、timeout、output limit 全部来自 profile config，不接受 model runtime override。
- 同一 Task 同时只允许一个 verification `IN_PROGRESS` external operation。

## 15. Verification 环境变量

第一版已采用最小继承环境，不允许 Agent 注入环境变量。Runtime 只继承 Windows/process 启动所需的少量系统路径变量，重建 PATH，并显式设置 `PYTHONNOUSERSITE=1`、`PYTHONDONTWRITEBYTECODE=1`。

需要重点防止：
- `PATH` 覆盖 trusted executable lookup。
- `PYTHONPATH` / package manager env 引导执行 workspace 外代码。
- Git external program 配置。
- credential/token 环境变量被无意写入 evidence/log。

具体实现可定义 allowlisted environment keys；任何 secret-bearing env 不写入 task event/report。

## 16. Verification 与任意代码执行

即使 profile 使用受信任 `python.exe -m pytest`，测试代码本身也可执行任意 Python。因此：
- Verification 不是 sandbox。
- 它继承 HostGate service account 的 OS 权限。
- workspace containment 只限制 Runtime 提供的 cwd，不限制 pytest 内代码访问整个 OS account 可访问范围。

因此建议生产/远程使用 Agent Runtime 时使用 least-privilege service account。

V1.5 不能在文档或 GUI 中把 verification 描述为“sandboxed tests”。

## 17. Process Containment

Verification/Git backend 继续复用 V1.3：
- direct process。
- shell=False。
- stdin disabled（第一版）。
- bounded stdout/stderr。
- timeout。
- Windows CREATE_SUSPENDED → Job Object → resume。
- descendant cleanup。
- audit。

Agent Runtime 不重新实现第二套 process runner。

## 18. Network / External Side Effects

V1.5 第一版不提供 network policy sandbox。

如果受信任 executable 或测试代码访问网络，HostGate 不能通过现有 Runtime 阻止。

因此第一版：
- 不声称 network isolation。
- 不自动执行 push/publish/package release。
- verification profile 应由用户明确配置。
- 后续如有真实需求，再评估 Windows Firewall/container/sandbox，而不是在 V1.5 假装已有隔离。

## 19. Workspace Diff

`workspace_diff` 通过受控 Git backend 读取 change set，至少支持：
- changed files。
- add/modify/delete status。
- bounded textual diff。
- binary-change marker。
- diff digest。

Runtime 在 Step REVIEWING 时可以检查：
- 是否修改了 acceptance scope 外文件。
- 是否修改受保护路径。
- 是否存在未预期 binary/generated artifact。

第一版不要求 AI 自动判断所有 diff 都“正确”，但必须把真实 diff/evidence 提供给 Host。

## 20. Integration Boundary

Task `COMPLETED` 只表示 managed workspace 内完成并验证，不等于代码已经进入 source branch。

```text
Task COMPLETED
    ↓
Final Report + Diff
    ↓
User integration decision
    ├── keep workspace
    ├── discard workspace
    └── future explicit integrate workflow
```

V1.5 第一版不自动：
- merge。
- cherry-pick。
- commit to source branch。
- push。

未来 integration 必须是独立安全设计，不作为 workspace cleanup 的副作用。

## 21. Cleanup

Workspace 状态建议：

```text
ACTIVE
READ_ONLY_REVIEW
CLEANUP_PENDING
REMOVED
ORPHANED
```

Task 终止时：
- revoke write/exec capability。
- 默认切为 `READ_ONLY_REVIEW`，给用户查看 diff/evidence。
- 用户显式 cleanup 后才调用 controlled `git worktree remove`。
- cleanup 前再次验证 workspace identity/path。
- 不允许递归删除一个未确认属于 workspace_root + task_id 的目录。

Crash 后发现 DB 与 Git worktree 不一致：标记 `ORPHANED`，不自动强删。

## 22. Control-plane Protection

新增：

```text
data/agent_runtime/
```

必须自动进入 ordinary PermissionManager deny control plane。

预计保存：
- Agent Runtime SQLite DB。
- task event/evidence metadata（如不全部入 DB）。
- diagnostic state。

Workspace 本身不放在此目录。

`config/agent_runtime.toml` 与现有 `permissions.toml/execution.toml` 一样属于 protected config control plane。

## 23. Audit

应记录：
- workspace create/remove attempt/success/failure。
- capability issue/revoke。
- Git backend operation。
- patch attempt/success/failure。
- verification attempt/result/timeout。
- blocked escape/path request。
- Task state transition 与 reason code。

Agent event log 与现有 mutation audit 可以逻辑关联，但不要把完整 patch/stdout/secret 放进公共 audit 行。

建议使用 `task_id`, `step_id`, `workspace_id` 作为 correlation fields。

## 24. V1.5-B 安全测试矩阵

### Workspace path
- workspace_root 外路径 reject。
- source repo 内嵌 workspace reject。
- control-plane workspace reject。
- traversal / symlink / junction escape reject。

### Source protection
- workspace write API 不能写 source checkout。
- source dirty state 不被修改/stash/commit。
- `.git` file edit reject。

### Capability
- wrong task_id reject。
- terminal task write reject。
- revoked capability reject。
- capability 不能调用普通 persistent RWX Tool 绕过边界。

### Git backend
- arbitrary subcommand unavailable。
- `-c alias` 类注入不可表达。
- exact git executable trust。
- timeout/descendant cleanup。
- worktree identity validation。

### Patch
- multi-file validation failure → zero partial change。
- stale/current-state mismatch reject。
- symlink target reject。
- before/after digest evidence。

### Verification
- unknown profile reject。
- untrusted executable reject。
- cwd forced to workspace。
- arbitrary env injection reject。
- FAIL evidence 阻止 Step complete。
- timeout cleanup。

### Recovery/Cleanup
- orphan workspace 不自动删除。
- wrong path cleanup reject。
- cancel revokes write/exec。
- completed workspace 默认 review-only。

## 25. V1.5-B Freeze Gate

V1.5-B 当前实现已满足 Workspace Foundation 冻结条件：
1. `workspace_root` 来自独立 fail-closed `agent_runtime.toml`，不是 Agent input。
2. source repository 必须位于 persistent read policy；source checkout 默认只读，dirty/untracked 状态只记录、不 stash/commit/copy。
3. `WorkspaceProvider`/`GitWorktreeProvider` 已实现，managed detached worktree 是第一版唯一 write zone。
4. task-scoped ephemeral capability 与 ordinary `PermissionManager` 完全分离；普通 RWX Tool 不继承 workspace capability。
5. `.git` file-level access、workspace traversal、symlink/junction escape 均 fail-closed。
6. Git backend 只提供固定 operation，不接受任意 subcommand/argv；Git executable 仍使用 V1.3 exact trusted executable policy 和 bounded process containment。
7. `worktree add` 前扫描 Git executable config surface，并固定禁用 hooks/external diff/fsmonitor；真实恶意 `post-checkout` hook 与 filter config 已动态验证。
8. workspace create/cleanup 使用两阶段 external-operation journal；crash 后只做确定性 reconcile，不自动猜测成功、不自动删除 orphan workspace。
9. terminal/blocked Task 自动降为 review-only/revoked capability；cleanup 必须显式执行并再次验证 workspace identity。
10. integration/merge/cherry-pick/push 仍不属于 V1.5 第一版。

当前动态验收：
- V1.5-B：`45 passed, 2 skipped`。
- V1.5-A + V1.5-B：`103 passed, 2 skipped`。
- 全项目：`591 passed, 8 skipped, 1 warning`。
- 2 个 V1.5-B skip 为当前 Windows 环境无 symbolic-link 创建权限；NTFS junction 逃逸测试已实际执行并通过。

注意：Git/verification 仍是 trusted execution，不是 OS sandbox。V1.5-B 只建立 workspace/capability/lifecycle 安全边界，没有提供 generic shell、PTY、network isolation 或 arbitrary Git workflow。

## 26. V1.5-C Change Engine Freeze Gate

V1.5-C 在 V1.5-B 安全边界之上新增代码变更能力，但没有扩大 OS capability surface：
1. `WorkspaceChangeEngine` 只接受 Provider 返回的 recorded workspace/capability，不接受调用方替换 workspace root。
2. workspace read/search/diff 保持 bounded output/file-size/result limits；search 不跟随 symlink/junction，`.git` metadata 继续禁止直接访问。
3. mutation 只支持结构化 text replace/create/delete；绝对路径、traversal、`.git`、symlink/junction write 全部拒绝。
4. replace/delete 对已有文件使用 SHA-256 stale-state 校验；多文件 patch 在任何写入前完成全量 validation。
5. patch transaction staging 位于 Runtime-managed workspace root 的私有 transaction area；transaction root/task directory 本身若为 symlink/junction 则 fail-closed。
6. commit/finalize 异常会补偿 rollback；rollback 无法证明完全恢复时保留 backup/staging，Task BLOCKED，不删除 recovery artifacts。
7. patch journal 保存 before/after digest、size、workspace/task/step identity 与 request digest，restart 只做确定性 reconcile。
8. unknown/third-party file drift 不会被自动覆盖；Runtime 转为 BLOCKED 等待显式处理。
9. trusted `PATCH_APPLIED` evidence 由 ChangeEngine 在真实 mutation 后写入，不能由 model-facing generic Evidence API 自报成功。
10. `workspace_diff` 将 untracked create 纳入 diff digest；binary/oversized untracked 内容不直接展开，只记录 bounded marker。

当前动态验收：V1.5-C `17 passed`；A+B+C `120 passed, 2 skipped`；完整测试目录分片覆盖 `608 passed, 8 skipped, 1 warning`。V1.5-C 仍不是 OS sandbox，也没有引入 arbitrary shell、network policy、Git integration 或 verification command surface。

## 27. V1.5-D Verification Security Freeze Gate

V1.5-D 当前验证边界：
1. `verification.toml` 是 protected control-plane policy；普通 RWX 不能修改它。
2. profile executable 必须在 `execution.toml` trusted allowlist 中可解析；exact path 在启动前固定。
3. model-facing run request 不包含 arbitrary argv、cwd 或 env。
4. process runner 继续使用 `shell=False`、stdin disabled、bounded output、timeout、Windows Job Object/descendant cleanup 与 audit。
5. timeout 动态测试使用真实 child process，确认超时后 descendant 未能在稍后写出 marker。
6. output evidence 保存 bounded excerpt 与 stdout/stderr SHA-256；mutation audit 只记录 invocation digest，不写完整 argv/output。
7. non-zero/timeout 才是 Verification FAIL；spawn/containment/state-drift/crash 是 infrastructure/reconciliation failure，不能制造伪 FAIL/PASS evidence。
8. interrupted verification 不自动 replay；Task 进入 `BLOCKED(verification_interrupted)`。
9. Verification 仍不是 OS/network sandbox；被执行测试代码拥有 HostGate service account 可用的 OS 能力。

动态验收：V1.5-D `22 passed`；A+B+C+D `142 passed, 2 skipped`；完整测试目录 `630 passed, 8 skipped, 1 warning`。

## 28. V1.5-E Agent Protocol Security Freeze Gate

V1.5-E 不新增底层 OS capability，只把 A-D 已冻结能力组合成高层协议。安全边界：
1. MCP Agent Tool 只调用 `AgentProtocol`；adapter 不直接访问 SQLite、Git backend、raw filesystem mutation 或 process runner。
2. protocol context 只广告当前状态和当前配置真正可执行的 action；每个 mutation 仍需 `expected_state_version + operation_id`，并在 facade 内再次做 action gate。
3. `agent_workspace_patch` 继续只能写 managed worktree；source checkout、`.git`、traversal、symlink/junction 等 B/C 边界不因 E 放宽。
4. `agent_verification_run` 只接受 profile 名；runtime argv/env/cwd、generic executable 与 generic evidence 写入仍不暴露。
5. `AGENT_REVIEW` 与 `VERIFICATION_RESULT` 分权：前者是 Host 对声明 criterion 的语义审查，后者只能来自真实 verifier process。Agent Review 不能改变 executable trust 或伪造 PASS。
6. `NEEDS_USER/BLOCKED/terminal` workspace 自动保持 review-only projection；Protocol 不广告 patch。
7. V1.5-E 不提供 `--force` worktree cleanup、discard、commit、merge、cherry-pick、push/publish。动态测试曾证明 dirty worktree cleanup 会被 Git 安全拒绝，因此没有为了协议闭环引入 destructive override。
8. 缺少 `agent_runtime.toml` 或 `verification.toml` 时旧 MCP 服务继续可启动，但 Agent capability 在 context 中 fail-closed 显示 unavailable；Plan 引用不可用 verification profile 会被拒绝。
9. `agent_task_list` 只暴露任务摘要/游标用于 reconnect；canonical DB 仍位于 protected `data/agent_runtime/`，该目录同时被 ordinary RWX deny 与 `.gitignore` 保护。
10. E 层不声明 sandbox、network isolation 或 service-account privilege reduction；所有真实 Git/verification side effect 仍继承既有 HostGate threat model。

动态验收：E `11 passed`；A-E `153 passed, 2 skipped`；完整测试目录 `641 passed, 8 skipped, 1 warning`。
