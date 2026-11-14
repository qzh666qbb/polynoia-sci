# U3 Wait、Checkpoint、Lease 与 Effect — 实施基线

> 阶段：U3（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §12 / §13 / §14 / §22.2-22.3 / §32.3-32.4 > [OpenRath](./OpenRath升级方案.md) §9.7-9.9 / §13.3-13.5 / §23.3-23.4 > [GateMem](./Gatemen升级方案.md)  
> 前置：[U2 最小 Runtime Ledger](./U2-最小Runtime-Ledger-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| U3-a 六表 + 事件契约 + flags | `storage/models.py`：`RuntimeLeaseRow`（run_id 唯一 + epoch + fencing_token 唯一）、`RuntimeWaitStateRow`（source 唯一 + version + expected_lease_epoch）、`RuntimeCheckpointRow`（manifest_json + manifest_hash + 两阶段时间戳）、`RuntimeEffectRow`（(target,operation,idempotency_key) 唯一 + attempt + retry_policy + risk_level）、`SandboxBindingRow`、`WorkspaceSnapshotRow`（tracked_patch 内联 + untracked_manifest JSON）。`runtime/events.py` 增 lease/wait/checkpoint/effect/run_recover* /workspace.snapshot_created 等 EventSpec | `tests/runtime/test_events.py`（registry 校验） |
| U3-b RuntimeLease + fencing（§13.3, INV-08） | `runtime/leases.py`：`acquire` 单调递增 epoch + 铸造唯一 token，镜像 Run.lease_epoch/owner_worker_id；`renew` 仅当前 owner；`release`；`list_expired` 供恢复扫描。纯函数 `check_fencing` 在**同一事务**内校验 token；`coordinator._commit_envelope/start_attempt/finish_attempt` 增 `fencing_token` 参数，旧 worker 写入原子失败 | `tests/runtime/test_leases.py`（**10 案**） |
| U3-c durable WaitState 接管 ask_user（§12, INV-13/14） | `runtime/wait_states.py`：`create` 按 source 幂等 + 置 Run/Branch waiting；`resolve` 版本/lease_epoch 冲突校验、过期 durable 终态、same_attempt 复位 running；终态永不重答。`recorder.observe_ask_registered/answered` 双写；`api/routes.py` 三处 ask 端点旁路接入（register / live answer / orphan answer） | `tests/runtime/test_wait_states.py`（**14 案**）+ `tests/api/test_ask_wait_double_write.py`（**7 案**） |
| U3-d Effect Ledger 包装 tool（§14, INV-09, §22.2） | `runtime/effects.py`：`prepare` 幂等去重；`dispatch`（unknown 拒绝、failed 按 retry_policy 门禁、attempt 递增、可选 fencing）；`complete/fail/mark_unknown/reconcile`（仅合法边）；`list_unknown/list_in_flight`。`mcp/effect_bypass.py::execute_with_ledger` 在 MCP 窄腰包装工具执行：prepare→dispatch→外部调用（不持 DB 事务）→receipt 独立提交；超时→unknown；异常→fail 并重抛；human_wait 跳过；双层异常隔离 + kill switch | `tests/runtime/test_effects.py`（**16 案**）+ `tests/mcp/test_effect_bypass.py`（**9 案**） |
| U3-e Checkpoint 两阶段提交（§13.1-13.2, INV-07） | `runtime/checkpoints.py`：`prepare` 冻结多通道 cursor + 校验引用存在 + canonical manifest_hash → preparing；`commit` 重校验 fencing、**任一 unknown Effect 拒绝提交**（§13.5）、重校验 manifest hash、CAS Run.last_checkpoint_id + version；`invalidate` 保留审计 + 原因；`get_latest_committed` 仅返回 committed | `tests/runtime/test_checkpoints.py`（**15 案**） |
| U3-e dirty workspace snapshot（§13.4-13.5, §25.3） | `runtime/snapshots.py`：`capture` 冻结 tracked diff（--binary）+ 内容寻址 untracked manifest（path/mode/size/hash/blob_ref）+ ignore_rule_version + Git base/head → canonical manifest_hash；blob 存于 worktree **之外**（files_dir/workspace_snapshots）；`verify`/`restore` 先校验 base SHA + integrity，绝不向未知 worktree  apply patch；restore 重校验 blob hash | `tests/runtime/test_snapshots.py`（**14 案**，真实临时 git 仓库） |
| U3-f recovery scanner + unknown reconciliation（§13.4-13.5, §23.4） | `runtime/recovery.py`：`scan_once` 遍历过期 lease → `recover_run` 标记 recovering → 选最新 committed checkpoint → 校验 manifest hash → 重评 deletion epoch → 校验 workspace → **仅凭证据对账 unknown Effect（绝不自动重试）** → 获取更高 lease epoch（fence 旧 worker）→ emit run_recovered（仍阻塞于 durable WaitState 的 Run 复位为 waiting，非 running）；任一不可恢复条件 → run_unrecoverable + 明确原因。外部检查为可注入 hook（保守默认）；`main.py` 启动扫描（flag-gated + 异常隔离） | `tests/runtime/test_recovery.py`（**20 案**） |
| U3-g 只读 Inspector 扩展（§20.3, §21） | `runtime/inspector.py` 增 wait/checkpoint/effect/lease 投影 + `get_recovery_point`（仅 committed）；`api/runtime_routes.py` 增 5 个只读端点。**lease 摘要绝不暴露 fencing_token**（读 API 泄露提交能力会破坏 INV-08） | `tests/api/test_runtime_routes_u3.py`（**6 案**） |
| U3-g 故障注入 + 并发（§32.3-32.4） | `tests/runtime/test_fault_injection.py`：覆盖 kill 点 3（prepare 后 dispatch 前）、4（送达后 receipt 前）、5（checkpoint prepare/commit 间）、6（wait 回答前后）+ 两 worker 争抢 lease / 重复 resume / 并发 commit 幂等 / checkpoint vs unknown | `tests/runtime/test_fault_injection.py`（**13 案**） |
| Kill switches（§31.3） | `settings.runtime_u3_enabled`（总闸）+ `runtime_wait_durable_enabled` / `runtime_effect_ledger_enabled` / `runtime_recovery_enabled`（各自独立）+ `runtime_lease_ttl_seconds=120`。任一停用都不触碰 legacy 路径 | `test_ask_wait_double_write.py::test_kill_switch_*`、`test_effect_bypass.py::test_kill_switch_*`、`test_recovery.py::test_scan_skips_when_disabled` |

---

## 2. 退出条件核对（系统总体设计 §30 U3）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 关键故障点 kill 后可恢复 | ✅ | 每个 Ledger 操作原子提交，kill 留下确定 durable 状态：prepare 后未 dispatch → prepared 安全可重发（不阻塞恢复）；送达后未 receipt → dispatched 被扫描标记 unknown 并凭证据对账；checkpoint prepare/commit 间 → preparing 不作恢复点；恢复扫描选 committed checkpoint + 校验 hash/base + 更高 epoch fence。`test_fault_injection.py`（13 案）、`test_recovery.py`（20 案） |
| waiting input 跨重启 | ✅ | WaitState 持久化于 DB（非内存 registry）；`create` 置 Run/Branch waiting，`resolve` 复位；全新 manager 实例仍解析 pending wait；恢复扫描对仍阻塞于 pending wait 的 Run 复位为 waiting 而非 running、不 resolving 该 wait。`test_wait_states.py::test_waiting_input_survives_restart`、`test_ask_wait_double_write.py::test_pending_wait_survives_restart`、`test_recovery.py::test_recovery_preserves_pending_wait` |
| 旧 worker 无法提交 | ✅ | `acquire` 单调 epoch + 唯一 token；`check_fencing` 在 head CAS / Effect dispatch / Checkpoint commit **同一事务**内校验，旧 token 原子失败、旧 head 不被覆盖。`test_leases.py`、`test_effects.py::test_dispatch_honors_fencing`、`test_checkpoints.py::test_commit_stale_fencing_rejected`、`test_recovery.py::test_recovery_fences_out_dead_worker`、`test_fault_injection.py::test_two_workers_race_for_lease` |
| unknown Effect 不盲目重试 | ✅ | `dispatch` 对 unknown 抛 `EffectConflictError`；仅 `reconcile` 合法边可清除；恢复扫描只凭证据 hook 对账，默认无 provider → 保持 unknown 并 fail-closed，**绝不 re-dispatch**。`test_effects.py::test_unknown_blocks_auto_retry`、`test_recovery.py::test_unknown_effect_blocks_recovery`、`test_fault_injection.py::test_crash_window_never_auto_retries` |
| dirty worktree hash 可验证 | ✅ | snapshot canonical manifest_hash（tracked_patch_hash + untracked manifest + base/head + ignore_rule_version）；`verify`/`restore` 重算 hash 比对 + base SHA 校验 + blob hash 重校验；篡改/base 前进/ blob 损坏均拒绝。`test_snapshots.py`（14 案，含确定性、篡改、base 不符、restore 往返、损坏 blob） |

---

## 3. 关键设计决策与边界

### 3.1 旁路观测，不改业务行为（延续 U2 哲学）

U3 全部接入点都是**旁路**：Ledger 观测 legacy 事实，不门禁、不改写旧路径。

- **ask 双写**（`api/routes.py` 三处）：`with suppress(Exception)` 包裹 `recorder.observe_ask_*`，Ledger 失败绝不影响 ask 注册/回答。`test_ledger_failure_never_breaks_ask` 注入 `WAITS.create` 抛异常仍正常回答。
- **Effect 包装**（`mcp/server.py` 窄腰）：`execute_with_ledger` 的 setup 在 try/except 内（失败则工具未记账照常执行）；receipt 经 `_safe` 吞异常；`execute()` 独立 try 记录 fail 后**重抛原异常**。`test_ledger_failure_never_breaks_tool` 证明 Ledger 故障不破坏工具。
- **恢复扫描**（`main.py` 启动）：flag-gated + `try/except` 兜底，绝不阻塞启动或触碰 legacy 执行。

### 3.2 Effect 归属：无 ambient turn_id 的窄腰解析

MCP 子进程知道 `(conv_id, worker agent id)` 但无 turn_id。`coordinator.get_active_branch_for_agent(conv_id, ctx.turn_agent_id)` 取该 worker 最近仍 open 的 lane（branch.agent_id == worker ULID）；无 live lane 则跳过记账（旁路不门禁）。每子进程 `_SESSION_ID` nonce 构成 per-turn 幂等身份：同会话内相同重试去重为一条 Effect，新 turn/attempt → 新 key。

### 3.3 §22.2 崩溃窗口：DB 事务只 prepare + outbox

外部调用**不持有 DB 事务**，receipt 独立提交。请求可能已送达但响应丢失 → `mark_unknown`（lost-contact），而非 fail。恢复时 dispatched Effect 先被标记 unknown（§22.2 崩溃窗口），再凭证据对账。`test_crash_after_dispatch_before_receipt_becomes_unknown`、`test_dispatched_effect_marked_unknown_on_recovery`。

### 3.4 Checkpoint ↔ Effect 耦合（§13.5）

`commit` 在 Run 存在**任一 unknown Effect** 时拒绝（`CheckpointConflictError`），把两本 Ledger 绑在一起：不可对账的副作用使 checkpoint 不安全。对账清除后方可提交。`test_unknown_effect_blocks_commit`、`test_checkpoint_commit_blocked_by_unknown_effect`。

### 3.5 snapshot blob 存于 worktree 之外

内容寻址 blob 落在 `settings.files_dir/workspace_snapshots`（worktree 的兄弟目录），DB 只存元数据（path/mode/size/hash/blob_ref）。blob 永不成为 untracked 噪声本身；大文件以 object-storage ref 表达。`test_blobs_live_outside_worktree`。

### 3.6 恢复扫描是「决策 + 状态 + fencing」引擎（旁路边界）

U3 恢复扫描确立**可恢复状态 + fencing** 并对账 Effect，但**不自行重驱 legacy Harness**。外部检查（deletion epoch / workspace verify / Effect 对账 / resume）为可注入 hook，默认保守：

- `deletion_epoch`：U1 删除权威仍是静态 epoch，无 live tombstone store，故冻结 epoch 视为未变；后续阶段注入真实 current epoch，前进则 fail-closed。
- `reconcile_effect`：对账需 provider 证据（§14.5），旁路阶段无 provider → unknown 保持 unknown 并**阻塞恢复**（fail-closed, INV-09），绝不臆造终态强行续跑。
- `verify_workspace`：有 snapshot 引用时经 SandboxBinding.worktree_path 调 `snapshots.verify_snapshot`（base/integrity）；无 binding/artifact → fail-closed。
- `resume`：默认 no-op，真实 Harness resume 由执行引擎在后续集成阶段驱动。

恢复成功时按 §13.2 状态机 `recovering → running | waiting` 复位：若 Run 仍阻塞于 pending durable WaitState，则复位为 **waiting**（等待输入而非死亡 worker 拥有 blocking），绝不伪标 running，也不 resolving 该 wait。`test_recovery_preserves_pending_wait`。

### 3.7 延后项（明确不在 U3）

| 项 | 延后到 | 理由 |
|---|---|---|
| 周期性 live 恢复扫描 + 真实 Harness resume | 后续集成 | U3 仅启动扫描确立恢复点；§28「<=30s 发现过期 lease」的常驻扫描 + 执行引擎重驱属集成阶段，避免旁路阶段伪造 running/恢复循环 |
| deletion epoch live 权威 + 安全重投影 | U-deletion / U5+ | U1 epoch 静态；§13.5「删除内容无法安全重投影」待删除权威落地后由 hook 注入 |
| Policy 完整重评（principal/resource/grants 重建） | U5+ | `governance.policy.evaluate` 是纯函数但需完整上下文；U3 恢复以 deletion epoch hook 代表策略重评门禁，完整重评待 ReleaseGate 阶段 |
| Git push / 远端 ref 对账、mediator answer、Release/Intervention 故障点 | U4-U8 | §32.3 kill 点 7/8/9/10 与 §32.2 多数集成项属后续阶段 |
| 表级 FK / retention / cascade | §18 / §28.3 | runtime_* 表不加强制 FK（conv_id 字符串为键，旧事实表仍权威），延续 U2 |
| SandboxBinding 生命周期写入（allocate/freeze/release） | 后续 | 表已建，恢复扫描读取 binding 校验 workspace；完整 sandbox 生命周期管理待执行引擎集成 |

### 3.8 权威边界

旧 `polynoia_turns` / `conversation_events` / `process_runs` / 内存 ask registry 仍是业务权威；U3 Ledger 是**只读旁路投影 + 可恢复事务状态**。内存 ask registry 降级为同进程唤醒优化（§12.4），durable WaitState 才是 blocking/幂等/重启恢复/resume 的权威。Inspector 只读，绝不反向改写旧表；lease 摘要隐藏 fencing_token。

---

## 4. 测试与回归

- 新增 U3 单测/集成（**124 案**）：
  - `tests/runtime/test_leases.py`（10）
  - `tests/runtime/test_wait_states.py`（14）+ `tests/api/test_ask_wait_double_write.py`（7）
  - `tests/runtime/test_effects.py`（16）+ `tests/mcp/test_effect_bypass.py`（9）
  - `tests/runtime/test_checkpoints.py`（15）+ `tests/runtime/test_snapshots.py`（14）
  - `tests/runtime/test_recovery.py`（20）
  - `tests/runtime/test_fault_injection.py`（13）+ `tests/api/test_runtime_routes_u3.py`（6）
- U3 runtime 核心复跑：leases + wait_states + effects + checkpoints + snapshots + recovery = **89 passed**（51.31s，snapshot 案含真实 git 子进程）；fault_injection **13 passed**；Inspector U3+U2 端点 **12 passed**。
- 广义回归：`tests/`（全量，slow integration 自动跳过）——**1432 passed, 8 skipped, 0 failed**（717.25s / 0:11:57）；`--collect-only` 计 **1440** = 1432 passed + 8 skipped，全部 collected 用例均通过或跳过，无 failure/error。此数含 waiting refinement 及新增 `test_recovery_preserves_pending_wait`（早期 1397 为 refinement 前、更早工作树状态的复跑，期间工作树新增用例）。
- 新增/改动文件 ruff：**All checks passed!**（`main.py` 既有 3 处 RUF100、`routes.py` 既有 9 处告警均在 U3 新增行之外，未触碰；U3 新增 `except Exception:` 不带 noqa 以免新增 RUF100）。
- 已知**先前存在**、与 U3 无关的失败/环境偶发（U0/U1/U2 已记录，属用户未提交科研改动或本机环境，不在范围内）：`tests/mcp/test_tools.py::test_is_concurrent_safe_surfaces_as_readonly_hint`、`tests/api/test_role_presets.py::test_hire_creates_contact_with_preset_prompt`（顺序偶发）；另有 1 个无关 terminal/zsh 超时失败（环境/顺序偶发）。**本轮全量上述均未触发（0 failed）**；勿以 `... | tail` 的管道退出码误判全绿，应以 pytest 末行 summary 为准。

---

## 5. 新增/改动文件清单

新增：
- `polynoia/runtime/{leases,wait_states,effects,snapshots,checkpoints,recovery}.py`
- `polynoia/mcp/effect_bypass.py`
- `tests/runtime/{test_leases,test_wait_states,test_effects,test_checkpoints,test_snapshots,test_recovery,test_fault_injection}.py`
- `tests/api/{test_ask_wait_double_write,test_runtime_routes_u3}.py`
- `tests/mcp/test_effect_bypass.py`

改动（外科式）：
- `polynoia/storage/models.py`：追加 6 张 U3 表（lease/wait/checkpoint/effect/sandbox_binding/workspace_snapshot，无强制 FK）。
- `polynoia/runtime/events.py`：`_seed_registry` 增 U3 EventSpec（lease_* / wait_* / checkpoint_* / effect_* / run_recovering|recovered|unrecoverable / workspace.snapshot_created）。
- `polynoia/runtime/coordinator.py`：`_commit_envelope/start_attempt/finish_attempt` 增 `fencing_token` 同事务校验；新增 `get_active_branch_for_agent`（Effect 归属）。
- `polynoia/runtime/recorder.py`：`observe_ask_registered/observe_ask_answered`（ask 双写旁路）。
- `polynoia/api/routes.py`：三处 ask 端点旁路接入（register / live answer / orphan answer，`suppress(Exception)`）。
- `polynoia/mcp/server.py`：`_execute_with_approval` 经 `execute_with_ledger` 包装（窄腰）。
- `polynoia/runtime/inspector.py`：U3 wait/checkpoint/effect/lease 只读投影 + `get_recovery_point`。
- `polynoia/api/runtime_routes.py`：5 个 U3 只读端点。
- `polynoia/settings.py`：`runtime_u3_enabled` / `runtime_wait_durable_enabled` / `runtime_effect_ledger_enabled` / `runtime_recovery_enabled` / `runtime_lease_ttl_seconds`。
- `polynoia/main.py`：启动恢复扫描（flag-gated + 异常隔离）。