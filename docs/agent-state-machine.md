# V1.5 Agent State Machine

状态：**Architecture Draft / Implementation Gate**。

本文定义 Agent Runtime 的 Task / Plan / Step 状态、合法转换、预算、clarification、assumption、replan 和 crash recovery 语义。Runtime 的状态机是系统事实来源；模型不能通过自然语言声明跳过状态约束。

## 1. 设计原则

- 状态转换必须显式、可验证、可审计。
- 非法转换 fail-closed。
- Step 未满足 acceptance evidence 时不能进入 `COMPLETED`。
- Plan 修改必须产生 revision，不允许静默重写历史。
- Task 语义状态与 OS process 状态分离。
- SQLite transaction 同时提交状态变化和对应 event。
- 不保存模型 hidden chain-of-thought，只保存结构化决定、reason、evidence。

## 2. Task 状态

```text
DRAFT
  ↓
PLANNING
  ↓
READY
  ↓
RUNNING ──────────────┐
  │                   │
  ├→ NEEDS_USER ──────┤
  ├→ BLOCKED          │
  ├→ FAILED           │
  ├→ CANCELLED        │
  └→ COMPLETED        │
                      │
NEEDS_USER ─→ RUNNING ┘
```

### `DRAFT`
Task Contract 已创建，但尚未提交有效 Plan。

允许：
- set plan。
- cancel。
- inspect status。

### `PLANNING`
Runtime 正在接受/验证 Plan revision。

Plan 必须通过结构校验：
- Step ID 唯一。
- dependency 不循环。
- 至少一个 Step。
- acceptance criteria 非空。
- Step 数量不超过 budget.max_steps。

### `READY`
Plan 已接受，尚未创建/激活 workspace。

允许：
- workspace prepare。
- replan。
- cancel。

### `RUNNING`
存在当前 active Step，Agent 可以在 task capability 内执行允许动作。

### `NEEDS_USER`
任务等待用户 clarification/decision。该状态下禁止 mutation/verification 继续推进；只允许读取 Task context、记录用户回答、cancel。

### `BLOCKED`
Runtime 无法在当前 Task Contract 内继续，例如：
- retry/replan budget 耗尽。
- workspace 无法恢复。
- required verification profile 不可用。
- 用户约束与 acceptance criteria 无法同时满足。

`BLOCKED` 默认不自动恢复。未来可通过显式 resume/replan API 恢复，但必须记录原因。

### `FAILED`
发生不可恢复执行失败，或调用方显式将任务失败终止。

### `CANCELLED`
用户或 MCP Host 显式取消。取消后必须撤销 ephemeral capability；workspace 是否保留由 cleanup policy 决定。

### `COMPLETED`
所有 required Step 已完成，并且 Task-level final verification / completion criteria 已满足。

## 3. Task 合法转换

第一版允许：

```text
DRAFT      → PLANNING
DRAFT      → CANCELLED
PLANNING   → READY
PLANNING   → DRAFT        validation failure, no mutation
PLANNING   → CANCELLED
READY      → RUNNING
READY      → PLANNING     explicit replan
READY      → CANCELLED
RUNNING    → NEEDS_USER
RUNNING    → PLANNING     explicit replan
RUNNING    → BLOCKED
RUNNING    → FAILED
RUNNING    → CANCELLED
RUNNING    → COMPLETED
NEEDS_USER → RUNNING      clarification accepted
NEEDS_USER → PLANNING     answer requires replan
NEEDS_USER → CANCELLED
BLOCKED    → PLANNING     explicit recovery/replan only
BLOCKED    → CANCELLED
```

终态 `FAILED/CANCELLED/COMPLETED` 第一版不允许恢复为 active 状态。

## 4. Plan Revision

Plan 结构：

```text
plan_id
revision
task_id
created_at
reason
steps[]
```

初始 Plan revision = 1。

每次 replan：
1. 读取当前 plan revision。
2. 保存 `REPLAN_REQUESTED` event。
3. 验证新 plan。
4. 创建 `revision + 1`。
5. 保存 old→new step mapping / changed steps summary。
6. 激活新 revision。
7. 保存 `PLAN_REVISION_ACCEPTED` event。

这些动作应在 SQLite transaction 内完成。

规则：
- 已完成 Step 的历史记录不可物理删除。
- 新 revision 可将旧 Step 标记为 `SUPERSEDED`，但要保留原 Step/evidence。
- 新 Plan 不能把已发生的 side effect 表述为“未发生”。
- Replan 不得隐式扩大 Task objective/constraints。

## 5. Step 状态

```text
PENDING
   ↓ dependencies satisfied
READY
   ↓
EXECUTING
   ↓
VERIFYING
   ↓
REVIEWING
   ↓
COMPLETED
```

异常/辅助状态：

```text
EXECUTING / VERIFYING / REVIEWING
    ├→ RETRY_PENDING
    ├→ FAILED
    └→ SUPERSEDED  (only by accepted replan)
```

`NEEDS_USER` 与 `BLOCKED` 只属于 Task，不再复制为 Step 状态。Task 暂停时 current Step 保持原执行阶段；恢复后继续同一 Step，或通过显式 replan 将其标记为 `SUPERSEDED`。这样避免 Task/Step 双状态同步。

### `PENDING`
依赖未满足。

### `READY`
所有 dependency `COMPLETED`，可成为 current Step。

### `EXECUTING`
允许 workspace read/search/patch 和该 Step 显式允许的操作。

### `VERIFYING`
执行 Step required verification。第一版只能运行 control-plane 配置中的 named profile；模型不能提供任意 executable/argv/env。修改操作冻结，除非 verification 失败后显式进入 retry。

同一 profile 可能多次执行，gate 只认最新 `VERIFICATION_RESULT`。后续 FAIL 会覆盖历史 PASS。所有 `required_verification` 的最新结果都为 PASS 后，才允许进入 `REVIEWING`。

### `REVIEWING`
Runtime/Host 检查 acceptance evidence 与 workspace diff scope。进入该状态前 required verification 已由 transition gate 验证全部为最新 PASS；Step completion 仍会再次执行完整 evidence gate。

### `RETRY_PENDING`
当前 Step 未通过，但允许在 retry budget 内重新执行。

### `FAILED`
Task 进入不可恢复 `FAILED` 时，当前 active Step 在同一 transaction 中标记失败并记录原因。

### `COMPLETED`
所有 acceptance criteria 有有效 evidence，且没有阻断条件。

### `SUPERSEDED`
由新 Plan revision 替代；保留所有历史/evidence。

## 6. Step 合法转换

```text
PENDING       → READY
READY         → EXECUTING
EXECUTING     → VERIFYING
EXECUTING     → RETRY_PENDING
EXECUTING     → FAILED
VERIFYING     → REVIEWING   # only when every required profile latest result is PASS
VERIFYING     → RETRY_PENDING
VERIFYING     → FAILED
REVIEWING     → COMPLETED
REVIEWING     → RETRY_PENDING
REVIEWING     → FAILED
RETRY_PENDING → EXECUTING
RETRY_PENDING → FAILED
```

`PENDING/READY/EXECUTING/VERIFYING/REVIEWING/RETRY_PENDING` 可在 accepted replan 中进入 `SUPERSEDED`。Task 进入 `NEEDS_USER/BLOCKED` 时不改变 Step 状态。

非法例子：
- `READY → COMPLETED`。
- `EXECUTING → COMPLETED`。
- `VERIFYING → COMPLETED`。
- `FAILED → EXECUTING`。
- `COMPLETED → EXECUTING`。

## 7. Current Step

一个 Task 第一版最多允许一个 current Step。

这意味着 V1.5 不做 parallel agent / concurrent Step execution。原因：
- 降低 workspace race。
- 简化 evidence 归属。
- 简化 replan/retry。
- 便于 crash recovery。

Runtime 选择 next Step 的规则：
1. active plan revision 中未完成。
2. dependency 全部 completed。
3. 按 Plan 中稳定顺序选择第一个 ready Step。

模型不允许跳过 dependency 直接指定后续 Step。

## 8. Acceptance Criteria 与 Evidence

Acceptance criterion 必须是可被结构化 evidence 支持的声明。

第一版 evidence type 建议：

```text
WORKSPACE_CHANGE
FILE_STATE
PATCH_APPLIED
GIT_DIFF
VERIFICATION_RESULT
POLICY_CHECK
USER_DECISION
```

Evidence 基本字段：

```text
evidence_id
task_id
step_id
type
created_at
summary
payload/reference
sha256/digest (when applicable)
```

`step_complete` 必须执行：
1. current Step 必须处于 `REVIEWING`。
2. 所有 required verification 为 PASS。
3. 所有 acceptance criteria 已绑定 evidence。
4. 未存在 unresolved `NEEDS_USER`。
5. workspace/session 仍属于该 Task。
6. budget 未处于强制 block 状态。

任一失败则拒绝 transition。

## 9. Clarification

语义 uncertainty 由 MCP Host/LLM 识别，但 Runtime 强制记录处理路径。

### strict
Host 提交 `task_request_clarification`：

```text
RUNNING
  ↓
NEEDS_USER
```

记录：
- question。
- affected_step。
- reason。
- options（可选）。

用户回答后：
- 不改变 Plan → `RUNNING`。
- 需要 Plan 修改 → `PLANNING` + replan。

### autonomous
如果 uncertainty 不触及 hard-stop 条件，Host 提交 `task_record_assumption` 并继续。

Runtime 不验证“概率”，但验证 assumption 不能声明：
- 新 permission 已获得。
- 新 executable 已信任。
- remote irreversible action 已授权。

这些只能来自真实 control-plane/user decision evidence。

## 10. Assumption 生命周期

Assumption 状态：

```text
ACTIVE
CONFIRMED
REVOKED
SUPERSEDED
```

如果后续 evidence 证明 assumption 错误：
1. 标记 `REVOKED`。
2. 当前 Step 进入 retry/replan。
3. 记录受影响 change/evidence。

Assumption 不能静默覆盖。

## 11. Retry

每个 Step 维护：

```text
retry_count
max_retries
last_failure_reason
```

Retry 只能发生在同一 Step objective/acceptance 范围内。

如果需要改变 Step intent、dependency 或 acceptance criteria，则不是 retry，而是 replan。

达到 `max_retries_per_step`：
- 若可合理 replan 且 replan budget 未耗尽 → `PLANNING`。
- 否则 → `BLOCKED`。

## 12. Budget

Task budget：

```text
max_steps
max_retries_per_step
max_replans
max_tool_calls
max_execution_time_seconds
```

Runtime 每个 agent API 调用都更新 budget counters。

硬限制必须在执行副作用前检查。超过：
- mutation/exec 不再开始。
- Task 进入 `BLOCKED`。
- event 记录 budget key/current/limit。

Budget 不是 token billing；V1.5 Host-driven 架构不管理 LLM token。

## 13. Cancellation

Cancel protocol：
1. Task → `CANCELLED`。
2. 禁止新 workspace mutation/verification。
3. 终止属于 Task 的 active verification process tree。
4. revoke ephemeral capability。
5. workspace 按 policy 标记 `KEEP_FOR_REVIEW` 或进入 cleanup。
6. 保存 `TASK_CANCELLED` event。

取消不能自动删除用户 source repo 或 source branch。

## 14. Crash Recovery

Canonical state 存在 SQLite。

启动恢复流程：
1. 打开 DB，运行 schema/version validation。
2. 查询非终态 Task。
3. 验证 workspace metadata 与实际 worktree。
4. 对 `EXECUTING/VERIFYING/REVIEWING` 中断状态执行 recovery policy。

第一版 recovery 建议：

```text
EXECUTING  → BLOCKED(recovery_required)
VERIFYING  → BLOCKED(verification_interrupted)
REVIEWING  → REVIEWING  (evidence 可重新检查)
NEEDS_USER → NEEDS_USER
READY      → READY
```

不在重启后“猜测”某个 mutation/verification 是否完成。

如 operation 本身有 HostGate audit/evidence，可以未来加入确定性 reconcile；第一版优先保守。

## 15. Event Model

事件至少包括：

```text
TASK_CREATED
PLAN_VALIDATION_FAILED
PLAN_REVISION_ACCEPTED
WORKSPACE_CREATED
TASK_STARTED
STEP_READY
STEP_STARTED
ASSUMPTION_RECORDED
CLARIFICATION_REQUESTED
CLARIFICATION_RESOLVED
PATCH_APPLIED
VERIFICATION_STARTED
VERIFICATION_FINISHED
STEP_RETRY
STEP_COMPLETED
REPLAN_REQUESTED
PLAN_SUPERSEDED
TASK_BLOCKED
TASK_FAILED
TASK_CANCELLED
TASK_COMPLETED
WORKSPACE_CLEANED
```

字段：

```text
event_id
sequence
task_id
step_id?
timestamp
type
summary
reason_code?
evidence_id?
```

`sequence` 在 Task 内单调递增。

## 16. Persistence Transaction Boundary

SQLite 是 canonical state store。第一版建议至少包含：

```text
schema_meta
tasks
plan_revisions
steps
assumptions
evidence
events
operations
workspaces
```

`tasks` 保存单调递增 `state_version`。任何会改变 Task/Plan/Step/Assumption/Evidence 的 API 都必须携带调用方看到的 `expected_state_version`，并在 transaction 内检查，避免两个并发 Host 调用覆盖彼此。

SQLite mutation 使用 `BEGIN IMMEDIATE` 级别的串行写事务：

```text
BEGIN IMMEDIATE
      ↓
validate expected_state_version
      ↓
validate current state / budget / operation id
      ↓
insert/update state rows
      ↓
increment task.state_version
      ↓
insert event with next sequence
      ↓
COMMIT
```

如果 commit 失败，状态和 event 都不能部分生效。所有成功 mutation 返回新的 `state_version`。

DB schema migration 必须有版本号；未知未来 schema 版本 fail-closed，不允许旧 Runtime 写入。

### Idempotency

所有可能产生副作用的 Agent operation 必须携带稳定 `operation_id`（或等价 idempotency key），包括：
- workspace create/remove。
- patch/mutation。
- verification start。
- task transition/replan。

`operations` 至少保存：

```text
operation_id
task_id
step_id?
operation_type
request_digest
status
result_reference?
created_at
completed_at?
```

规则：
- 首次 `operation_id` 正常执行。
- 同 `operation_id` + 同 `request_digest` 重试时返回已记录结果或当前状态，不重复副作用。
- 同 `operation_id` + 不同 `request_digest` 直接拒绝。
- operation 进入执行中但进程异常退出时，恢复流程不得盲目重放；先进入 reconcile/block 路径。

这保证 MCP transport timeout/retry 不会自动导致同一个 patch、workspace create 或 verification 被执行两次。

## 17. Task Context API

`task_status/task_context` 返回至少：

```text
task_id
state_version
objective
task_status
clarification_policy
plan_revision
current_step
current_step_status
acceptance_criteria
active_assumptions
budget_remaining
workspace_status
latest_verification
next_allowed_actions
```

Agent-specific Tool 成功返回时可附带简化 cursor：

```text
current_step
step_status
next_allowed_actions
```

使 MCP Host 每一步都得到明确的任务坐标。

## 18. V1.5-A 测试矩阵

当前 V1.5-A 状态内核已覆盖：

### Transition
- 所有合法 Task transition。
- 所有非法跨级 transition。
- Step 不能跳过 verify/review complete。
- completed/failed/cancelled 不可恢复。

### Plan
- duplicate Step ID reject。
- dependency missing reject。
- dependency cycle reject。
- max_steps reject。
- revision monotonic。
- completed Step history preserved after replan。
- concurrent replan 只允许一个 writer 成功。

### Evidence / Completion
- required Step evidence missing → complete rejected。
- verification FAIL → Step complete rejected。
- Task-level completion criteria 缺失 evidence → Task complete rejected。
- Task-level VERIFICATION_RESULT 只有 `passed=true` 才能满足 completion criterion。
- generic Evidence API 保持 trusted-subsystem-only，不作为模型直连能力。

### Clarification / Assumption
- request clarification → Task `NEEDS_USER`，current Step 原状态保留。
- `NEEDS_USER` 期间 mutation/verification 不继续推进。
- resolve without replan → 恢复同一 Step。
- resolve with replan → `PLANNING`，随后显式 Plan revision。
- unresolved clarification 跨 Store/Engine restart 持久存在。
- autonomous assumption recorded without status pause。
- revoked assumption forces retry/replan path。

### Budget
- retry limit。
- replan limit。
- tool-call limit。
- time limit checked before side effect。

### Persistence / Recovery
- transaction rollback on failure。
- restart reload。
- schema v1 → v2 migration。
- unknown/future schema reject。
- interrupted `EXECUTING` → Task `BLOCKED(recovery_required)`。
- interrupted `VERIFYING` → Task `BLOCKED(verification_interrupted)`。
- `REVIEWING` 保持 reviewable，不重新执行副作用。
- `IN_PROGRESS` operation → `BLOCKED(operation_reconciliation_required)`，不盲目 replay。

当前 Agent Runtime 专项测试：`58 passed`。全项目：`546 passed, 6 skipped`。

## 19. V1.5-A Freeze Gate

V1.5-A 当前满足冻结条件：
- Task/Step enum 与合法 transition 已固化。
- SQLite schema v2 为 canonical state，并具有首条显式 migration。
- 单 Task 单 current Step。
- Step/Task completion 都由结构化 evidence gate 控制。
- replan 使用 revision，不覆盖历史。
- clarification/assumption/retry/budget 状态可持久化追踪。
- `state_version` + `operation_id` 防止 stale write 与 transport retry 重复副作用。
- crash recovery 默认保守，不自动假设中断操作成功。
- `task_context` 可重新构造 objective、Plan、current Step、assumptions、evidence、clarifications、budget remaining 与 next actions。

进入 V1.5-B 后才允许引入真实 Git worktree / ephemeral filesystem capability；V1.5-A 本身不增加新的 OS side effect surface。

## 18. V1.5-D Verification Runtime Note

Verification external operation 使用 `operations` journal，operation type 为 `verification_run`。第一次 profile 执行会在同一 transaction 中把 current Step `EXECUTING → VERIFYING` 并写入 `IN_PROGRESS` journal，然后才启动真实 process。

运行期硬规则：
- profile 名来自请求，但 executable/argv/timeout/output/environment 全部来自可信配置/Runtime。
- executable 在 Engine 初始化时解析到 V1.3 trusted exact path。
- cwd 固定 recorded managed workspace。
- non-zero 与 timeout 是可信 FAIL evidence；process infrastructure error 不是测试 FAIL，Task 进入 `BLOCKED(verification_execution_error)`。
- process 执行期间若 `state_version`/current Step 漂移，result 不写入 evidence，Task `BLOCKED(verification_state_changed)`。
- restart 发现 `verification_run IN_PROGRESS` 时不重放命令，operation 标记 FAILED，Task `BLOCKED(verification_interrupted)`。
- same operation id + same request/profile fingerprint replay 原 result；不同 request/profile 配置产生 idempotency conflict。

因此 V1.5-D 后 Step verification 的真实顺序为：

```text
EXECUTING
  ↓ named profile run
VERIFYING
  ↓ real process evidence
latest required profiles PASS?
  ├─ no  → remain VERIFYING / retry
  └─ yes → REVIEWING
```

## 20. V1.5-E Protocol State Projection

V1.5-E 不新增 Task/Step 状态，而是把既有状态机投影为 Host-facing `next_actions`。Host 只能选择当前 context 广告的动作，Protocol 在执行前再次校验。

关键投影：
- `DRAFT/PLANNING` → `agent_plan_set`。
- `READY` → workspace 配置可用时 `agent_workspace_open`。
- `RUNNING + no current Step` → `start_next_step`；全部 Step 完成后先满足 Task completion criteria，再 `complete_task`。
- `EXECUTING` → workspace read/search/diff/patch、`begin_verification`、clarification、assumption、retry。
- `VERIFYING` → verification re-run/read/search/diff；required profiles 最新结果全 PASS 后才广告 `begin_review`。
- `REVIEWING` → read/search/diff；缺少 acceptance criterion 时广告 `agent_acceptance_review`，全部满足后才广告 `complete_current_step`。
- `RETRY_PENDING` → `resume_retry` 或 explicit replan。
- `NEEDS_USER` → review-only workspace read/search/diff + `agent_clarification_resolve`；不广告 patch/verification。
- `BLOCKED` → review-only workspace read/search/diff + replan/cancel；不自动恢复副作用。
- terminal Task → managed workspace 降为 review-only read/search/diff；`cleanup_allowed=true` 时可调用受控 `agent_workspace_cleanup`，但不提供 force discard/integration。

`AGENT_REVIEW` 是 V1.5-E 新增的 evidence 类型，但不是新状态。它只能覆盖 active Step 或 Task 已声明的 acceptance criterion。`VERIFICATION_RESULT` 仍只能由 VerificationEngine 写入，因此模型语义审查和真实机器验证保持分离。

Host reconnect 时先调用 `agent_task_list` 发现持久化非终态 Task，再调用 `agent_task_context` 获取当前 `state_version`、current Step 与 `next_actions`；恢复逻辑不依赖历史聊天内容。
