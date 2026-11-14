# U2 最小 Runtime Ledger — 实施基线

> 阶段：U2（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §7.3 / §11 / §19 / §22.1 / §36 > [OpenRath](./OpenRath升级方案.md) > [GateMem](./Gatemen升级方案.md) §15.2  
> 前置：[U1 Principal、Policy 与投影](./U1-Principal-Policy与投影-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| Run/Branch/Attempt/Envelope/Event/Outbox 六表 | `storage/models.py`：`RuntimeRunRow`（root_run_id 血缘 + lease_epoch + policy_subject_id）、`RuntimeBranchRow`（lane_key 唯一）、`RuntimeAttemptRow`（turn_id 唯一 + attempt_no）、`RuntimeEnvelopeRow`（引用式 body + envelope_hash + branch/seq 唯一）、`RuntimeEventRow`（aggregate_seq + global_seq + payload_hash + idempotency_key）、`RuntimeOutboxRow`（event_id 唯一） | `tests/runtime/test_ledger.py` |
| Run 血缘与粒度（§7.3） | `runtime/coordinator.py::create_root_run`：一条用户消息 → root Run（`root_run_id==id`）；continue/retry-as-new/recovery → child Run（`parent_run_id` + 稳定 `root_run_id`）；(conv_id, root_turn_id) 幂等 | `test_ledger.py::test_root_run_lineage_and_idempotency`、`test_child_run_shares_stable_root_lineage` |
| dispatch → Branch（非并行 root） | `create_branch`：按 (run_id, lane_key) 幂等；worker lane 以 worker_turn_id 为 lane_key，挂 task_id + parent_branch_id | `test_ledger.py::test_branch_idempotent_per_lane`、`test_recorder.py::test_full_dispatch_replay_builds_lineage` |
| worker retry → 新 Attempt（不覆盖） | `start_attempt`：turn_id 幂等；retry 复用同 Run/Branch，attempt_no 递增，不新建 root | `test_ledger.py::test_retry_creates_new_attempt_on_same_branch`、`test_recorder.py::test_retry_placement` |
| 不可变引用式 Envelope + canonical hash | `_commit_envelope`：body 仅存 identity/lineage/governance/context/workspace/execution/integrity **引用**；`envelope_hash=payload_hash(body)`；branch.head CAS + version 自增；seq 单调 | `test_ledger.py::test_envelope_hash_canonical_and_seq_monotonic`、`test_branch_head_cas_advances` |
| EventStore + 事务性 outbox | `EventStore.append`：per-aggregate `aggregate_seq`、table-wide `global_seq`、`payload_hash`、idempotency_key 去重；event + outbox **同一 session/事务**；未知事件可记录 | `test_ledger.py`（event/outbox 原子、global_seq 全序、unknown recordable、dedup） |
| 当前路径旁路记录 | `runtime/recorder.py` + `storage/repo/domain_events.py` 三处接入（record_conversation_event / create_polynoia_turn / finish_polynoia_turn）；双层异常隔离 + kill switch | `test_recorder.py`（9 案，含异常不破坏 legacy、开关停用、重启安全） |
| 只读 Run Inspector + 对账 | `runtime/inspector.py` + `api/runtime_routes.py`：runs 列表、run 详情（run→branch→attempt→envelope）、timeline（global_seq 全序）、reconcile（对旧 Turn/Event 事实） | `tests/api/test_runtime_routes.py`（6 案） |
| Kill switch（§31.3） | `settings.runtime_ledger_enabled=True`；`POLYNOIA_RUNTIME_LEDGER_ENABLED=0` 一键停用旁路，业务路径不受影响 | `test_recorder.py::test_kill_switch_disables_ledger` |

---

## 2. 退出条件核对（系统总体设计 §30 U2）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 每个新执行可定位唯一 root Run lineage | ✅ | root Run `root_run_id==id`；child Run 共享稳定 root；(conv_id, root_turn_id) 幂等去重。`test_root_run_lineage_and_idempotency`、`test_child_run_shares_stable_root_lineage` |
| 每个 Agent task 可定位 Branch/Attempt | ✅ | dispatch → Branch（lane_key=worker_turn_id，挂 task_id）；turn_id → 唯一 Attempt；retry → 同 Branch 新 Attempt。`test_full_dispatch_replay_builds_lineage`、`test_retry_placement_via_recorder` |
| Event 可重建时间线 | ✅ | `global_seq` table-wide 全序；timeline 按 correlation_id==root_run_id + aggregate_id∈{run,branches} 过滤后按 global_seq 排序。`test_global_seq_total_order_and_aggregate_seq_monotonic`、`test_run_timeline_endpoint_ordered` |
| 旁路记录不改变业务行为 | ✅ | 双层异常隔离（recorder `@_isolated` + domain_events `_runtime_bypass`）；kill switch；旧事实（status/commit_sha/seq）replay 后不变。`test_legacy_facts_unchanged_by_bypass`、`test_recorder_exception_does_not_break_legacy`、广义回归 945 passed |
| 与旧 Message/Tool/Git 事实对账达到门槛 | ✅ | `reconcile` 比对旧 `PolynoiaTurnRow`/`ConversationEventRow` 与 ledger attempts/runs/branches，`threshold_met`（无 missing/mismatched）。`test_reconcile_endpoint_threshold_met`。**tool 级 Effect 对账延后 U3**（见 §3.2） |

---

## 3. 关键设计决策与边界

### 3.1 旁路接入点选在 domain_events（窄腰），而非 ws_conv

`storage/repo/domain_events.py` 是所有执行流的**窄腰**：`record_conversation_event`（user/message、agent/start、tool/call、task/dispatched、assistant/message）、`create_polynoia_turn`、`finish_polynoia_turn` 三个函数被全部 harness 家族共用。在此接入即获完整覆盖，且：

- **不改 ws_conv.py**：CHARTER 要求 ws_conv「pure move: no signature/call-timing change」，是承重墙，避开。
- **只在 fresh-create 路径接入**：`create_polynoia_turn` 的「已存在则早返回」分支不触发 tap，避免重复记账。
- **双层异常隔离**：recorder 内 `@_isolated`（flag-gate + try/except 吞异常返回 None）+ domain_events 外层 `_runtime_bypass`（连 lazy import 失败也兜住）→ 保证「旁路记录不改变业务行为」。
- **重启安全的归属解析**：Run/Branch/Attempt 全部经 DB 查询（turn_id / lane_key / root_turn_id）解析，无内存映射。`test_resolution_is_restart_safe` 换入全新 `RuntimeCoordinator()` 仍正确归属，证明进程重启不丢血缘。

### 3.2 延后项（明确不在 U2）

| 项 | 延后到 | 理由 |
|---|---|---|
| tool 级 Effect Ledger（包装 tool/Shell/Git/API）与 Effect 对账 | U3 | U2 只建 Run/Branch/Attempt/Envelope/Event 骨架；`reconcile.note="tool-level Effect reconciliation deferred to U3"`。tool/call 事件 U2 仅旁路观测，不包装为可恢复 Effect |
| durable WaitState / Checkpoint 两阶段提交 / RuntimeLease fencing | U3 | 表已预留 `lease_epoch`/`last_checkpoint_id`/`head_envelope_id` 字段，但接管 ask_user、fencing 旧 worker、dirty snapshot 属 U3 |
| recovery scanner 与 unknown reconciliation | U3 | U2 记录 unknown 事件但不做恢复扫描 |
| 表级 FK / retention / cascade | §18 / §28.3 | 六表**不加强制 FK**：旁路可观测性以 conv_id 字符串为键，旧事实表仍权威；retention/cascade 待统一治理阶段，避免无消费者的投机约束 |
| Trace / EvidenceBundle / shadow answer | U4 | assistant/message 的 Trace 重建属 U4 Jarvis Observe |
| Envelope/Outbox 的 ID 前缀 | 后续 | events.py 未定义 envelope/outbox 前缀，暂用裸 ULID；run_/br_/att_/evt_ 已有前缀 |

### 3.3 U2 的状态机简化（U3 精化）

- **Run 终态启发式**：`finish_attempt` 中当无 running attempt 时 Run 终态化（任一 failed → failed，否则 completed）。真实「等待输入/恢复中」的 waiting/recovering 语义待 U3 WaitState 接管后精化。
- **Branch 重激活**：retry 时 `start_attempt` 将 branch.status 复位 active。U2 允许 completed→active 的重激活以容纳重试；U3 引入 lease/checkpoint 后按 §11.5 严格化。
- **timeline 口径**：U2 timeline = run/branch/attempt 生命周期事件；tool/call→U3 Effect、assistant/message→U4 Trace 逐步并入。
- **权威边界**：旧 `polynoia_turns`/`conversation_events`/`process_runs` 仍是业务权威，ledger 是**只读旁路投影**，reconcile 以旧事实为基准核对 ledger 完整性，不反向改写旧表。

---

## 4. 测试与回归

- 新增 U2 单测/集成：`tests/runtime/test_ledger.py`（**12 案**）+ `tests/runtime/test_recorder.py`（**9 案**）+ `tests/api/test_runtime_routes.py`（**6 案**）= **27 案**。
- U2 + 窄腰回归：上述 27 案 + `tests/storage/test_domain_streams.py` = **33 passed**（本轮复跑 6.41s）。
- 广义回归保持绿：`tests/storage tests/runtime tests/governance tests/context tests/adapters tests/api tests/mcp` = **945 passed / 7 skipped / 0 failed**（warnings 均为用户未提交 tool_approvals/tool_permissions 改动里的 `datetime.utcnow` 弃用提示，与 U2 无关）。
- 新增/改动文件 ruff：**All checks passed!**（models.py / main.py 既有 UP037/RUF002/RUF100 告警均在 U2 新增行之外，未触碰）。
- 已知**先前存在**、与 U2 无关的失败（U0/U1 已记录，属用户未提交科研改动，不在范围内）：`tests/mcp/test_tools.py::test_is_concurrent_safe_surfaces_as_readonly_hint`、`tests/api/test_role_presets.py::test_hire_creates_contact_with_preset_prompt`（全量序偶发）。

---

## 5. 新增/改动文件清单

新增：
- `polynoia/runtime/{coordinator,recorder,inspector}.py`
- `polynoia/api/runtime_routes.py`
- `tests/runtime/{test_ledger,test_recorder}.py`
- `tests/api/test_runtime_routes.py`

改动（外科式）：
- `polynoia/storage/models.py`：追加 6 张 runtime_* 表（无强制 FK）。
- `polynoia/runtime/events.py`：`_seed_registry` 增 5 个 EventSpec（run_created / branch_created / attempt_started / attempt_finished / envelope_committed，Owner.RUNTIME）。
- `polynoia/storage/repo/domain_events.py`：`_runtime_bypass` 外层兜底 + 三处窄腰接入（旁路，不改业务返回值/时序）。
- `polynoia/settings.py`：`runtime_ledger_enabled=True`（kill switch）。
- `polynoia/main.py`：注册 `runtime_router`（只读 Inspector）。