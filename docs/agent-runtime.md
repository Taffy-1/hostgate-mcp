# V1.5 Agent Runtime

状态：**V1.5.0 Frozen**。A-E 已实现并完成 Host-driven Coding Agent E2E；GUI/自动 integration 不属于本次冻结范围。

本文定义 V1.5 Agent Runtime 的总体目标、职责边界、核心组件和开发阶段。V1.5 的目标不是增加更多 RWX Tool，而是在现有 capability/control-plane 之上建立一套有目标、有计划、有状态、可验证、可恢复的自主任务执行范式。

## 1. 目标

V1.5 采用 **PEVC Loop**：

```text
Requirement
    ↓
Plan
    ↓
Clarification / Assumption Gate
    ↓
Isolated Workspace
    ↓
Execute Current Step
    ↓
Verify
    ↓
Review
    ↓
Checkpoint
    ↓
Next Step / Retry / Replan / Needs User
    ↓
Final Verification
    ↓
Final Report / Integration Decision
```

Runtime 必须让 MCP Host 在任意时刻都能明确回答：
- 当前任务的 objective 是什么。
- 当前 plan revision 是什么。
- 当前正在执行哪个 Step。
- Step 的 acceptance criteria 是什么。
- 已做出哪些 assumption。
- 已产生哪些 workspace changes。
- 已执行哪些 verification，证据是什么。
- 下一步允许进行什么操作。
- 为什么任务进入 retry / replan / blocked / needs-user。

## 2. 非目标

V1.5 第一阶段明确不实现：
- generic PowerShell / cmd / Bash。
- interactive PTY。
- 内嵌 OpenAI/Anthropic 等 LLM provider。
- subagent / multi-agent orchestration。
- 自动 GitHub push / PR / release。
- workflow DSL 或拖拽式 workflow editor。
- 非 Git workspace 的完整实现。
- 以“Tool 数量”作为完成指标。

`WorkspaceProvider` 会预留扩展接口，但第一实现只支持 Git worktree。

## 3. 架构位置

```text
MCP Host / LLM
      ↓
Agent Runtime
  ├── Task Contract
  ├── Plan / Step State Machine
  ├── Clarification Policy
  ├── Assumption / Replan
  ├── Workspace Manager
  ├── Change Engine
  ├── Verification Engine
  ├── Checkpoint / Evidence
  └── Event Log
      ↓
HostGate Capability Layer
  ├── Permission / RWX
  ├── Direct Exec
  ├── Audit
  └── Control Plane
      ↓
Filesystem / Git / OS Process
```

Agent Runtime 不是新的安全绕行层。任何 OS 副作用都必须经过明确的 HostGate backend capability；Runtime 不允许直接获得 unrestricted shell。

## 4. Host-driven Runtime

V1.5 不在服务端自行调用 LLM。职责划分：

### MCP Host / LLM
- 理解用户需求。
- 生成结构化 Plan。
- 判断语义上的 uncertainty。
- 生成 patch 或选择下一动作。
- 在允许范围内提出 assumption / replan。

### Agent Runtime
- 保存 Task / Plan / Step 状态。
- 验证状态转换是否合法。
- 维护当前 Step 与预算。
- 创建和隔离 Workspace。
- 限制 Agent 只能在 task capability 内操作。
- 运行受控 verification profile。
- 验证 acceptance evidence 后才允许 Step complete。
- 保存 assumption / replan / verification / change evidence。
- 在 crash/restart 后恢复 Task 状态。

因此“AI 知道自己在做什么”不依赖模型长期记忆，而由 Runtime 每次提供明确 task context。

## 5. Task Contract

Task 创建时至少包含：

```text
task_id
objective
constraints[]
completion_criteria[]
clarification_policy
budget
source_workspace
status
created_at
```

Clarification Policy 第一版只有：
- `strict`：影响实现方向的重要歧义必须进入 `NEEDS_USER`。
- `autonomous`：允许选择最有依据、最小行为变更、可逆的合理解释，但必须记录 Assumption。

即使是 `autonomous`，以下情况仍必须停下：
- 需要扩大 persistent permission / executable trust。
- 需要离开 task workspace 产生写入副作用。
- 需求或 acceptance criteria 互相冲突。
- 需要不可逆外部操作。
- 需要 push / publish / remote delete 等第一版未授权行为。
- 缺少用户 credential/secret。

## 6. Plan

Plan 是结构化状态，不是 Markdown source of truth。

```text
Plan
├── revision
├── created_at
└── Step[]
    ├── id
    ├── title
    ├── intent
    ├── dependencies[]
    ├── acceptance_criteria[]
    ├── verification_requirements[]
    └── status
```

`PLAN.md` 可以由结构化 Plan 渲染给用户阅读，但不能被 AI 独立维护。

Plan 必须拆成可以独立闭环的 Step。一个 Step 只有在自身 acceptance criteria 已有 evidence 时才能完成并推进下一 Step。

## 7. PEVC Step Loop

每个 Step 的规范流程：

```text
READY
  ↓
EXECUTE
  ↓
VERIFY
  ↓
REVIEW
  ↓
CHECKPOINT
  ↓
PASS ?
  ├─ Yes → COMPLETED → unlock next Step
  └─ No
      ├─ RETRY
      ├─ REPLAN
      ├─ NEEDS_USER
      └─ FAILED / BLOCKED
```

Runtime 不接受“模型认为已完成”作为 evidence。完成条件必须引用可验证结果，例如：
- patch/change-set 已成功应用。
- 指定文件存在/不存在。
- targeted verification profile exit code = 0。
- full verification profile PASS。
- workspace diff 满足 scope 检查。

## 8. Assumption

Assumption 是一等对象：

```text
assumption_id
step_id
situation
decision
reason
risk
created_at
```

Autonomous mode 的语义不是“给概率并猜测”，而是：
1. 优先遵循现有代码、项目 instructions 和用户约束。
2. 选择最小行为变更。
3. 优先可逆方案。
4. 记录决定和理由。
5. 不允许 assumption 隐式扩大权限或任务范围。

最终报告必须列出所有 assumptions。

## 9. Replan

Plan 允许修改，但必须显式产生新 revision。

```text
REPLAN
├── previous_revision
├── new_revision
├── reason
├── changed_steps
└── timestamp
```

禁止静默修改已接受 Plan。已完成 Step 不允许被新 revision 无痕重写；如需撤销，其状态和原因必须保留在事件历史中。

`strict` 模式下，改变用户明确约束/目标的 replan 必须 `NEEDS_USER`；`autonomous` 模式只允许在原 objective/constraints 内做低风险 replan。

## 10. Workspace

第一版采用 `GitWorktreeProvider`。

```text
source repository
      ↓ validate Git state
managed worktree
      ↓
Task-scoped workspace
      ↓
Agent changes / verification / diff
```

原则：
- 主 checkout 默认不直接修改。
- Task 写操作只允许发生在 managed workspace。
- source repo 默认只读，用于发现 HEAD/branch/dirty state/instructions。
- Workspace creation/removal 是受审计的 Runtime 操作。
- Task 完成不自动 merge/push。
- 最终由用户决定 integrate / keep / discard。

具体安全边界见 `agent-workspace-security.md`。

## 11. Change Engine

Coding Profile 第一版优先提供：
- workspace read。
- workspace search。
- workspace apply-patch。
- workspace diff。

不以 whole-file overwrite 作为主要编辑方式。`apply_patch` 应继承现有 mutation 思路：
- current-state validation。
- context/match validation。
- atomic write。
- changed-files tracking。
- audit/evidence。

Git status/diff/worktree 等优先作为内部 backend API，不要求一个 Git command 对应一个 MCP Tool。

## 12. Verification Engine

Verification 不允许自由 shell string。项目使用命名 profile：

```text
profile name
trusted executable
fixed argument template
cwd policy
timeout
output limit
required_for[]
```

示例语义：

```text
verification_run(task_id, profile="targeted-tests")
verification_run(task_id, profile="full-tests")
```

Evidence 至少保存：
- profile。
- executable identity。
- argument digest / normalized invocation。
- cwd/workspace identity。
- start/end time。
- exit code。
- bounded stdout/stderr 或其 digest/reference。
- PASS/FAIL。

Verification Engine 复用现有 direct-process containment，不引入 shell。

## 13. Persistence

V1.5 采用 SQLite 作为 canonical Task state store，避免 `plan.json`、`state.json`、`events.jsonl` 之间产生一致性问题。

建议位置：

```text
data/agent_runtime/agent_runtime.db
```

该目录属于 control plane，必须自动 deny 普通 MCP filesystem Tool。

最小数据实体：
- tasks。
- plans / plan revisions。
- steps。
- assumptions。
- verification evidence。
- task events。
- workspace metadata。

一次状态转换与对应 event 必须在同一 SQLite transaction 中提交。

不保存模型隐藏 chain-of-thought。Event 只保存可审计事实、简短 summary、结构化 reason/evidence reference。

## 14. Task Context

Agent Runtime 的 Tool 返回应尽量携带最小 task cursor：

```text
task_id
state_version
status
plan_revision
current_step
budget_remaining
next_allowed_actions
```

并提供显式 `task_status/task_context` 获取完整结构化上下文。这样模型即使跨轮次也不需要靠记忆推断当前进度。

## 15. Budget / Termination

Task Contract 第一版支持：
- max_steps。
- max_retries_per_step。
- max_replans。
- max_tool_calls。
- max_execution_time。

达到预算后默认进入 `BLOCKED`；只有调用方显式终止或发生不可恢复错误时进入 `FAILED`，不能无限 retry。

终态：

```text
COMPLETED
FAILED
CANCELLED
```

`NEEDS_USER` 与 `BLOCKED` 都是可恢复等待态，但 `BLOCKED` 只能通过显式 recovery/replan 恢复，不能自动继续。

## 16. MCP Agent Protocol 初步范围

第一阶段 Agent Runtime 对外语义预计控制在较小集合：

```text
task_create
task_set_plan
task_status
task_record_assumption
task_replan
task_request_clarification
task_cancel

workspace_info
workspace_read
workspace_search
workspace_apply_patch
workspace_diff

verification_run
step_complete
```

最终 Tool 数量在实现前可调整；目标是任务语义完整，而不是复制 Git/shell CLI。

## 17. Control Center 后续页面

V1.5-F 才进入 GUI。预期新增 `Tasks` 页面，至少展示：
- active/completed/blocked tasks。
- objective。
- current step / plan revision。
- assumptions。
- workspace path/status。
- verification evidence。
- retry/replan/needs-user 原因。
- cancel / cleanup。

GUI 不承担 Task 状态逻辑，只调用 Agent Runtime backend。

## 18. 开发阶段

### V1.5-A — Task State Machine
实现 Task/Plan/Step/Assumption/Replan/Event/SQLite transaction，不创建真实 workspace。

当前实现进度：
- 第一批：Task/Step enum、SQLite schema/store、event sequence、`state_version` stale-write 防护、`operation_id` 幂等与并发事务基线已完成。
- 第二批：Plan revision、Step dependency/single-current-step、Assumption lifecycle、Evidence records/evidence gate、retry/replan/tool-call/time budget 语义已完成。
- 第三批：Clarification request/resolve、Task-level completion gate、Task context renderer、restart recovery/reconcile 已完成；Agent Runtime schema 升级到 v2，并验证 v1→v2 migration。

V1.5-A 当前可以作为独立状态内核冻结：它已经能表达“计划 → 当前 Step → 等待用户 → 恢复/重规划 → Evidence gate → Task 完成”的完整生命周期，并在重启后对中断的 EXECUTING/VERIFYING operation 采取保守 BLOCKED 策略，不猜测副作用已经成功。

注意：generic Evidence API 只供可信 HostGate subsystem 使用；未来 MCP Host 不得直接伪造 verification/acceptance evidence。真实 verification process/profile 仍在 V1.5-D 实现。V1.5-A 也不创建真实 workspace、不执行 Git worktree、不增加任何新的 OS capability。

当前验收：Agent Runtime 58 tests PASS；全项目 `546 passed, 6 skipped`。

### V1.5-B — Workspace Foundation
已实现 `WorkspaceProvider`、`GitWorktreeProvider`、受控 Git backend、task-scoped ephemeral capability、workspace recovery/cleanup。

当前实现：
- `agent_runtime.toml` fail-closed workspace root。
- source repository persistent read-policy validation 与 dirty-state capture。
- Runtime-generated detached Git worktree；source checkout 不被修改。
- ephemeral workspace read/write/exec capability，与普通 RWX PermissionManager 分离。
- 固定 Git operation、exact trusted `git.exe`、bounded process tree、Git hook/filter/external-command hardening。
- 两阶段 external-operation journal、idempotent prepare、single in-progress workspace operation。
- crash reconcile：无副作用时确定性失败；已创建但未激活的 worktree → ORPHANED/BLOCKED；已删除但 DB 未 finalize → 确定性 REMOVED。
- terminal/blocked Task 自动降为 READ_ONLY_REVIEW/revoked capability，显式 cleanup 才移除 worktree。
- workspace path、`.git`、symlink/junction escape 与 identity drift fail-closed。

验收：V1.5-B `45 passed, 2 skipped`；V1.5-A+B `103 passed, 2 skipped`；全项目 `591 passed, 8 skipped, 1 warning`。两个 B 阶段 skip 仅因当前 Windows 测试进程无 symbolic-link 创建权限，NTFS junction 动态逃逸测试已通过。

### V1.5-C — Coding Change Engine
已实现 `WorkspaceChangeEngine`，提供 workspace read/search/diff 与结构化 text patch（replace/create/delete）。

当前实现：
- 所有读写继续经过 V1.5-B `TaskCapability + WorkspaceSecurity`，不新增 filesystem bypass。
- patch 只允许在 `Task=RUNNING` 且 current Step=`EXECUTING` 时执行。
- replace/delete 对已有文件强制 `expected_sha256`；replace 还要求精确 `old_text`/`expected_count`。
- 多文件 patch 先全量 preflight，再进入 transaction staging/commit；validation failure 保证 zero partial change。
- commit/finalize 失败执行补偿 rollback；rollback 本身失败时保留 transaction artifacts 并 BLOCK Task。
- 成功 patch 记录 before/after SHA-256、字节数、完整 workspace diff digest 与 trusted `PATCH_APPLIED` evidence/event。
- `workspace_diff` 同时覆盖 tracked modify/delete 与 untracked create；binary/oversized untracked 文件以 bounded marker 表示。
- patch external operation 使用 `IN_PROGRESS` journal；restart 可确定性识别 all-before、all-after、partial 与 unknown state。
- runtime recovery 顺序固定为 patch journal → workspace journal → V1.5-A Task recovery。

验收：V1.5-C `17 passed`；V1.5-A+B+C 分片合计 `120 passed, 2 skipped`；全 `tests/test_*.py` 分片覆盖结果 `608 passed, 8 skipped, 1 warning`。长单次 pytest 调用因 MCP connector TaskGroup transport 异常未产生可用 exit code，因此最终全量验收采用无重叠分片覆盖全部 40 个测试文件。

### V1.5-D — Verification Engine
已实现 named verification profile、trusted execution adapter、真实 `VERIFICATION_RESULT` evidence、timeout/process-tree cleanup、idempotent external journal 与 crash recovery。

当前实现：
- `verification.toml` 独立 fail-closed control-plane policy；仓库只提供 `verification.example.toml`，缺省不会启用任何 profile。
- Agent/Host 运行时只能选择 profile 名；executable、argv、timeout、output limit 和 environment 都由服务端配置/代码固定，不接受 runtime args/env。
- profile executable 在 VerificationEngine 初始化时通过 V1.3 `execution.toml` exact trusted executable policy 解析；未授权 executable 直接拒绝启动 Engine。
- cwd 强制为 recorded managed workspace，执行复用 direct-process `shell=False`、stdin disabled、bounded stdout/stderr、timeout 与 Windows Job Object descendant cleanup。
- verification 第一次运行时原子推进 current Step `EXECUTING → VERIFYING` 并写 `IN_PROGRESS` operation journal；同一 Task 同时只允许一个 verification external operation。
- 正常 exit code 0 生成 PASS evidence；non-zero/timeout 生成真实 FAIL evidence；process infrastructure error 不伪造成 FAIL evidence，而是 fail-closed BLOCK Task。
- evidence 保存 profile、exact executable path、argv digest、workspace/cwd identity、start/end time、exit code、timeout、bounded output/digest 与 PASS/FAIL。
- transport retry 使用 operation idempotency；已完成 operation 的 same id + same request 直接 replay 原结果；同一服务进程内若原 verification 仍在运行，same id + same request 会 join live run、等待其持久化结果后以 replay 返回，不会启动第二个 process；same id + different request/profile/config fingerprint 仍冲突。
- Task/Step 在 process 执行期间发生 state drift 时，结果不被接纳为 evidence，并 BLOCK 等待 reconciliation。
- crash 后遗留 `verification_run IN_PROGRESS` 不自动 replay，统一标记 FAILED 并 `BLOCKED(verification_interrupted)`。
- `VERIFYING → REVIEWING` 现在要求所有 required profile 的最新结果为 PASS；同 profile 的后续 FAIL 会覆盖历史 PASS。

验收：V1.5-D `22 passed`；V1.5-A+B+C+D 分片合计 `142 passed, 2 skipped`；完整测试目录分片覆盖 `630 passed, 8 skipped, 1 warning`。唯一 warning 仍为既有 PyTorch/NumPy 环境项。

### V1.5-E — MCP Agent Protocol
向 MCP Host 暴露 task/workspace/verification 语义，完成 Host-driven PEVC Loop。

### V1.5-F — Task GUI
Control Center 增加 Tasks 页面。

### V1.5-G — Dogfood & Hardening
使用 Agent Runtime 开发 HostGate 自身的小型真实任务。

最终验收必须证明：
- 原 checkout 未修改。
- 每个 Step 可追踪。
- assumption/replan 可追踪。
- failed verification 阻止推进。
- crash/restart 后可恢复。
- Agent 无法自行扩权。
- Agent 无法绕过 workspace。
- Final Report 能从结构化 evidence 渲染。

## 19. V1.5-A Freeze Gate

V1.5-A 当前已满足冻结条件：
1. `agent-state-machine.md` 与本文状态语义一致，Task/Step transition graph 已由测试锁定。
2. SQLite schema v2 为 canonical state，并已实现/验证 v1→v2 migration。
3. Plan revision、single-current-step、Assumption、Evidence、Clarification、Budget、Task completion 与 crash recovery 都具有持久化语义。
4. `state_version` + `operation_id` 继续作为并发与 transport retry 的硬边界。
5. 中断的 EXECUTING/VERIFYING side effect 不会在 restart 后自动 replay；默认进入显式 reconcile/block 路径。
6. 不引入 generic shell、embedded LLM provider、Git worktree 或新的 OS capability。

因此下一阶段可以进入 V1.5-B Workspace Foundation；任何真实 filesystem/Git side effect 都必须经过 `agent-workspace-security.md` 定义的 ephemeral capability 与 WorkspaceProvider 边界。

## 20. V1.5-B Freeze Gate

V1.5-B 可以冻结并进入 V1.5-C，条件已经满足：
1. Agent Runtime 第一次拥有真实隔离 workspace，但不能直接写 source checkout。
2. workspace capability 是 Task-scoped ephemeral authorization，不修改也不扩大 persistent `permissions.toml`。
3. Provider 构造由 validated Agent Runtime config、ExecutionConfig、persistent PermissionManager 组成；调用方不能在每次 prepare 时临时替换权限源。
4. Git workflow 仍是固定 backend operation，不存在 model-facing arbitrary Git CLI。
5. workspace create/cleanup crash 后有可审计、保守、可恢复的 external journal。
6. ordinary RWX、generic shell、PTY、push/merge/integration 仍未加入 Agent Runtime。
7. 下一阶段 V1.5-C 只能在本阶段 capability/path boundary 之上实现 `workspace_read/search/apply_patch/diff`，不能另建绕过 Provider 的文件访问路径。

因此 V1.5-C 的核心验收将转向“修改只能发生在 managed workspace、patch 全量预验证后原子提交、真实 diff/evidence 可回溯”，而不是继续扩大 Git/OS 权限。

## 21. V1.5-C Freeze Gate

V1.5-C 当前满足 Coding Change Engine 冻结条件：
1. `workspace_read/search/diff/apply_patch` 全部建立在 V1.5-B WorkspaceProvider/TaskCapability 边界之上，没有新增 persistent filesystem 权限或旁路。
2. Agent mutation 仅允许 `Task=RUNNING` 且 current Step=`EXECUTING`；VERIFYING/REVIEWING 等阶段不能继续修改代码。
3. patch 为结构化 replace/create/delete，而不是 arbitrary shell、`git apply` 或任意 Git CLI；已有文件修改带 current-state SHA-256 校验。
4. 多文件 patch 在 commit 前完成全量 validation；validation failure 保证 zero partial change，commit/finalize failure 有补偿 rollback。
5. rollback 无法完整恢复时 fail-closed：保留 transaction artifacts、Task BLOCKED，等待显式 reconciliation。
6. 成功 mutation 生成 trusted `PATCH_APPLIED` evidence/event，并记录 per-file before/after digest、size 与完整 change-set diff digest。
7. `workspace_diff` 覆盖 tracked modify/delete 与 untracked create；`.git`、traversal、symlink/junction 与 source checkout 写入继续 fail-closed。
8. patch crash recovery 可区分 all-before、all-after、partial 与 unknown state；runtime recovery 顺序固定为 patch → workspace → Task。
9. 本阶段没有加入 Verification profile、generic shell、PTY、commit/merge/push 或 MCP Agent protocol。

当前验收：V1.5-C `17 passed`；V1.5-A+B+C `120 passed, 2 skipped`；完整测试目录分片覆盖 `608 passed, 8 skipped, 1 warning`。因此下一阶段可以进入 V1.5-D Verification Engine；V1.5-D 只能消费现有 Task/Workspace/Change evidence 和 trusted execution policy，不得把 verification 变成 arbitrary command surface。

## 22. V1.5-D Freeze Gate

V1.5-D 当前满足 Verification Engine 冻结条件：
1. Verification 只能通过配置中的 named profile 进入，model-facing runtime 不存在任意 command/argv/env surface。
2. executable trust 继续来自 V1.3 execution policy；top-level process 使用 exact executable path，cwd 固定 managed workspace。
3. Verification 仍明确是 trusted execution，不是 filesystem/network sandbox；测试代码继承 HostGate service account 的 OS 权限。
4. PASS/FAIL 只能由真实 process result 生成；generic evidence API 仍不向模型暴露。
5. non-zero 与 timeout 都产生 FAIL evidence；infrastructure failure/state drift/interrupted execution 不伪造验证结论，而是进入 BLOCK/reconcile。
6. output/time/process-tree 均有边界，timeout 动态测试已证明 descendant process 被清理。
7. verification external operation 具有 state_version、operation idempotency、single-IN_PROGRESS 与 restart recovery 语义；同进程 identical retry join live run，服务重启后的 orphan IN_PROGRESS 仍走保守 interrupted recovery，二者边界明确。
8. required verification 使用最新 profile result；历史 PASS 不能覆盖后续 FAIL，未全部 PASS 不能进入 REVIEWING。
9. 本阶段没有加入 generic shell、PTY、runtime args、automatic retry、commit/merge/push 或 MCP Agent protocol。

当前验收：V1.5-D `22 passed`；Agent Runtime A+B+C+D `142 passed, 2 skipped`；完整测试目录 `630 passed, 8 skipped, 1 warning`。下一阶段可以进入 V1.5-E MCP Agent Protocol，把已经冻结的 Task/Workspace/Change/Verification 语义暴露给 Host-driven PEVC loop，而不是再扩大 OS capability。

## 23. V1.5-E MCP Agent Protocol Freeze Gate

V1.5-E 当前满足 Host-facing Agent Protocol 冻结条件：
1. `AgentProtocol` 是 A-D 之上的唯一高层组合 facade；MCP adapter 不复制 Task/Workspace/Change/Verification 业务规则。
2. 每次 mutation 都使用 `expected_state_version + operation_id`，并返回 refreshed canonical context；Host 不依赖聊天记忆维护 task cursor。
3. context 明确返回 objective、active Plan、current Step、assumptions、evidence、clarifications、budget remaining、workspace/verification readiness、blockers 与 protocol-level `next_actions`。
4. Host-facing action 只能从 `next_actions` 中选择；Protocol 会再次校验 action 当前是否可执行，不能绕过状态机直接调用底层 transition。
5. MCP 暴露 16 个高层 Agent Tool：Task/List/Context/Plan、Workspace Open/Read/Search/Diff/Cleanup/Patch、Verification、Acceptance Review、Step Action、Clarification Request/Resolve、Assumption Record。
6. `record_evidence`、standalone low-level lifecycle API、arbitrary Git backend、runtime argv/env/cwd、generic shell/PTY 均未暴露；`begin_verification` 仅作为受 `next_actions` 门禁的 `agent_step_action` action。
7. `VERIFICATION_RESULT` 继续只能由真实 VerificationEngine process result 产生；E 新增 `AGENT_REVIEW` 仅表示 Host 对已声明 acceptance criterion 的显式语义判断，不能冒充机器验证，也不能发明未声明 criterion。
8. `agent_task_list` 允许 Host 重连后发现持久化非终态 Task，再通过 `agent_task_context` 恢复 loop；canonical Task state 仍在 protected SQLite 中。
9. clarification 与 retry 路径已通过高层协议验证：`NEEDS_USER` 冻结 mutation，resolve 后继续或进入 replan；verification FAIL 可显式 retry 回到 EXECUTING。
10. terminal/blocked workspace 降为 review-only read/search/diff；`cleanup_allowed=true` 时可调用受控 workspace cleanup。E 仍不引入 force discard、commit、merge、push 或 integration；dirty worktree 删除继续由 B 层安全规则拒绝。
11. workspace/verification control-plane 缺失时旧 MCP 服务仍可启动，但 Agent context 明确 `configured=false` 并移除不可用 action；required verification profile 在 Plan acceptance 时 fail-closed。
12. `data/agent_runtime/` 是运行态 canonical DB 目录，继续受 ordinary RWX automatic deny，并加入 `.gitignore` 防止误提交。

Host-driven PEVC 的正式协议循环为：

```text
agent_task_context / mutation response
        ↓
read cursor.state_version
read next_actions / blockers
        ↓
Host reasoning selects one allowed action
        ↓
Agent Protocol mutation(operation_id, expected_state_version)
        ↓
A-D trusted semantic layer executes
        ↓
refreshed context
        ↓
repeat until NEEDS_USER / BLOCKED / COMPLETED
```

冻结验收：真实 Host-driven production E2E 在 managed worktree 中完成 patch → `agent-targeted` verification → review → Task `COMPLETED`，verification 为 `28 passed` 且不再出现历史 `26 skipped` mass-skip；收口 targeted regression 为 `38 passed, 1 warning`。完整 `tests/` 无重叠分片覆盖结果为 `643 passed, 8 skipped, 1 warning`，所有分片均取得真实 pytest exit code=0；唯一 warning 仍为既有 PyTorch/NumPy 环境项。

因此 V1.5-E 的完成标准不是“新增 16 个 Tool”，而是 Host 已能只依赖高层 Protocol 完成真实 Git-worktree PEVC 任务，并在 success、clarification、verification failure/retry、reconnect、terminal cleanup 等路径下始终从 Runtime canonical state 恢复当前任务坐标。

## 24. V1.5.0 Final Freeze Gate

V1.5.0 现正式冻结：A-E 核心协议已实现；真实 coding-agent E2E、服务重启恢复、explicit reconciliation、named verification、acceptance gate 与 source-checkout isolation 均通过。Verification 子进程 PATH 只由 trusted executable 目录、当前 executable 目录与 System32 构成，不继承任意宿主 PATH。`ReloadablePermissionManager` 正式满足 `PermissionManager` 契约；`begin_verification` 与 safe workspace cleanup 已补齐 Host surface。GUI Tasks 页面、自动 commit/merge/push、force discard、generic shell/PTY、network sandbox 与 embedded LLM runtime 均明确留到后续版本。
