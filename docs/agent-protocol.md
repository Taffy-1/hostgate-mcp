# HostGate V1.5-E Agent Protocol

## 1. 目标

V1.5-E 不增加新的 OS capability。它把已经冻结的 Task State、Workspace、Change Engine 和 Verification Engine 组合成稳定的 Host-facing MCP 语义，让 MCP Host 可以围绕 canonical Task Context 驱动 PEVC Loop，而不直接拼接底层 Store/Provider/Engine API。

核心调用范式：

```text
agent_task_context
        ↓
read cursor.state_version
read next_actions
        ↓
choose one advertised action
        ↓
mutation uses operation_id + expected_state_version
        ↓
HostGate executes frozen A-D semantics
        ↓
response contains refreshed context
        ↓
repeat
```

Host 不应依赖聊天记忆推断当前阶段；结构化 context 是任务坐标。

## 2. Protocol Context

`agent_task_context` 和所有成功 mutation 都返回刷新后的 context：

```text
protocol_version
cursor
  task_id
  state_version

task
plan
steps
current_step
assumptions
clarifications
compact evidence
budget_remaining
workspace readiness/state
verification profiles/latest results
acceptance coverage
blockers
next_actions
```

`next_actions` 是高层 Protocol 对当前状态的动作声明。Agent mutation tool 会再次检查该动作是否仍被允许，因此 stale 对话或错误阶段不能直接绕过状态机。

## 3. MCP Tool Surface

V1.5-E 暴露 16 个高层 Agent Tool。

### Task / Plan

- `agent_task_create`
- `agent_task_list`
- `agent_task_context`
- `agent_plan_set`

`agent_task_list` 默认只返回非终态 Task，用于 Host 重连后恢复 task_id/cursor；可显式包含终态任务。

### Workspace / Change

- `agent_workspace_open`
- `agent_workspace_read`
- `agent_workspace_search`
- `agent_workspace_diff`
- `agent_workspace_cleanup`
- `agent_workspace_patch`

所有文件访问继续经过 V1.5-B `TaskCapability + WorkspaceSecurity`。Protocol 不暴露 worktree path mutation、raw Git argv、`.git` 文件访问或 source-checkout write。

### Verification / Review

- `agent_verification_run`
- `agent_acceptance_review`

`agent_verification_run` 只能选择 control-plane 中已经配置的 named profile；不能提供 executable、argv、cwd 或 env。

`agent_acceptance_review` 生成 `AGENT_REVIEW` evidence。它表示 MCP Host 对已声明 acceptance criterion 的显式语义判断，不是机器验证结果：

```text
VERIFICATION_RESULT
= real process fact

AGENT_REVIEW
= MCP Host review judgment
```

`AGENT_REVIEW` 只能覆盖当前 Step 或 Task contract 中已经存在的 criterion，不能新增 criterion，也不能伪装成 `VERIFICATION_RESULT`。可附 supporting evidence IDs：Step review 只能引用当前 active Step evidence；Task review 可引用当前 Task 自身的 Task-scoped evidence，以及已经 COMPLETED 的 Step evidence，跨 Task 或未完成 Step evidence 均拒绝。

### Lifecycle / Clarification

- `agent_step_action`
- `agent_clarification_request`
- `agent_clarification_resolve`
- `agent_assumption_record`

`agent_step_action` 只接受：

```text
start_next_step
begin_verification
begin_review
complete_current_step
request_retry
resume_retry
complete_task
cancel
```

独立低层 lifecycle API、`record_evidence` 与 Git backend operation 不属于 MCP Tool surface；`begin_verification` 只能作为受 `next_actions` 门禁的 `agent_step_action` 动作进入。

## 4. PEVC Protocol

典型 Coding task：

```text
agent_task_create
  ↓
agent_plan_set
  ↓
agent_workspace_open
  ↓
agent_step_action(start_next_step)
  ↓
read/search
  ↓
agent_workspace_patch
  ↓
agent_step_action(begin_verification)
  ↓
agent_verification_run
  ↓
PASS required profiles?
  ├─ no  → agent_step_action(request_retry)
  │          ↓
  │        resume_retry
  │          ↓
  │        EXECUTING
  │
  └─ yes → agent_step_action(begin_review)
             ↓
           agent_acceptance_review
             ↓
           complete_current_step
             ↓
           next Step / Task completion review
```

每次 mutation 后必须使用 response 中新的 `cursor.state_version`。网络重试必须复用同一个 `operation_id`。

## 5. Clarification Policy

Protocol 不自行决定“什么时候一定要问用户”；MCP Host 根据 Task clarification policy、需求和风险选择是否调用 `agent_clarification_request`。

请求后：

```text
Task → NEEDS_USER
current Step 保持原阶段
workspace mutation / verification 不再被 next_actions 广告
read/search/diff 可继续用于解释问题
```

用户回答后：
- `requires_replan=false` → 回到同一 Step。
- `requires_replan=true` → Task `PLANNING`，下一动作 `agent_plan_set`。

## 6. Verification Gate

Protocol 通过 `agent_step_action(begin_verification)` 显式进入 verification phase：

```text
EXECUTING → VERIFYING
```

`agent_verification_run` 只在当前 context 广告对应 named profile 时执行；只有 required profile 的最新结果全部 PASS，context 才广告：

```text
agent_step_action(begin_review)
```

历史 PASS 不覆盖后续 FAIL。

## 7. Acceptance Review

进入 `REVIEWING` 后，context 计算尚未覆盖的 Step criterion，并通过 `agent_acceptance_review` 显式记录 Host judgment。

全部 acceptance criterion 已覆盖且 required verification 仍为最新 PASS 后，才广告：

```text
agent_step_action(complete_current_step)
```

所有 Step 完成后，Task-level completion criteria 使用相同 review 语义；满足后才广告 `complete_task`。

## 8. Workspace Terminal Review

Task `COMPLETED` / `FAILED` / `CANCELLED` 后，managed workspace capability 降为 read-only。Protocol 可以继续广告：

```text
agent_workspace_read
agent_workspace_search
agent_workspace_diff
agent_workspace_cleanup   # 仅 cleanup_allowed=true
```

`agent_workspace_cleanup` 只调用既有受控 worktree cleanup；dirty worktree 不会隐式 `--force` 删除。V1.5-E 仍不加入 force discard、merge、cherry-pick、commit、push 或 automatic integration。

## 9. Readiness / Fail-Closed

Task state protocol 可以在没有 Workspace/Verification 配置时启动。

如果 `agent_runtime.toml` 缺失或无效：
- Task/Plan/Context/List 仍可用。
- workspace capability 标记 `configured=false`。
- READY Task context 返回 `workspace_unavailable` blocker。
- 不广告 `agent_workspace_open`。

如果 `verification.toml` 缺失或无效：
- 不提供 verification capability。
- 带 required verification 的新 Plan 会被 Protocol 拒绝。

这允许旧 MCP 服务保持可启动，同时 Agent capability fail-closed。

## 10. Recovery Order

默认 Protocol 启动恢复顺序：

```text
Verification journal
        ↓
Patch journal
        ↓
Workspace journal
        ↓
Task state recovery
```

任何 interrupted external operation 都不自动重放。

## 11. MCP Surface Boundary

V1.5-E 明确不暴露：

- generic `record_evidence`。
- standalone low-level lifecycle transition API（`begin_verification` 仅通过受门禁的 `agent_step_action` 暴露）。
- arbitrary Git operation / argv。
- generic shell / PTY。
- arbitrary verification args/env/cwd。
- source checkout write。
- force workspace discard。
- commit / merge / push / PR。
- embedded LLM / subagent runtime。

因此 Agent Protocol 是 A-D 能力的语义编排层，不是新的权限层。
