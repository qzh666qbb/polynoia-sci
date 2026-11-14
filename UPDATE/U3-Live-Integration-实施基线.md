# U3 Live Integration 实施基线（常驻恢复扫描 + 真实 Harness resume + SandboxBinding lifecycle）

> 阶段定位：兑现 U3 基线 §3.7 延后项「周期性 live 恢复扫描 + 真实 Harness resume」，
> 并补齐 §13.4 恢复验证所依赖的 SandboxBinding 真实行。本阶段是**集成**而非新旁路：
> 恢复决策逻辑（U3 冻结）一字未改，只是把保守默认 hook 换成真实实现，并把扫描从
> 「仅启动一次」升级为「常驻周期」。
>
> 关联规格：系统总体设计 §13.4-13.5（恢复）、§28（<=30s 发现过期 lease）、
> §9.8 / OpenRath（SandboxBinding）、§31.3（kill switch）。

## 1. 已完成

| # | 项 | 实现 | 验证 |
|---|----|------|------|
| 1 | 常驻恢复扫描（§28） | `main.py` lifespan 新增 `_recovery_sweeper` 任务；每 `runtime_recovery_scan_interval_seconds`（默认 **15s** ≤ 30s）调用 `recovery.recovery_sweep_once()`；shutdown 取消 | `test_scan_interval_default_meets_spec` |
| 2 | 单趟扫描双半隔离 | `recovery_sweep_once()`：RECOVERY.scan_once + INTERVENTIONS.recover 各自 try/except，一半失败不跳过另一半；两者内部已有 flag 门 | `test_sweep_once_runs_both_halves` / `test_sweep_once_isolates_each_half` |
| 3 | ResumeHook 真实实现 | `runtime/resume.py::request_resume` 注入 `RECOVERY.set_resume_hook`（启动时）；恢复后放弃死 worker 的 running Attempt、落 durable intent + `runtime.run_resume_requested` 事件 | `test_request_resume_sets_intent_and_abandons_attempts` / `test_scanner_end_to_end_leaves_redrivable_run` |
| 4 | Attempt 放弃不越权终态化 Run | `COORDINATOR.finish_attempt(..., advance_run=False)`：只终态化 Attempt/Branch，Run 状态仍归恢复所有（running，等待重驱） | `test_finish_attempt_advance_run_false_keeps_run_running` |
| 5 | 保守跳过（§13.5 不猜 resume） | pending WaitState（wait 拥有阻塞）/ legacy turn 仍 running（活 worker 存在）/ 已有 intent（跨扫描幂等）/ Run 已终态 / 无 Attempt → 一律不落 intent | 4 个 skips 测试 + `test_request_resume_idempotent` |
| 6 | Durable intent + 原子认领 | `RuntimeRunRow.resume_requested_at`（模型 + `_SCHEMA_PATCHES` 幂等 ADD COLUMN）；`claim_resume` 条件 UPDATE CAS 清零，多标签页竞态恰好一个赢 | `test_claim_resume_exactly_once` |
| 7 | WS 连接重驱（真实 Harness） | `ws_conv` 接收循环前 + `agent_status_query` 时消费 intent：`resume_target_turn`（最新 Attempt 的 legacy turn）→ 复用 **retry_turn 同一执行原语** `_replay_turn`（close_session + spawn retry turn），无第二执行路径、不伪造 running 循环 | `tests/api/test_ws_resume_driver.py` 6 案 |
| 8 | retry 核心提取 | `retry_turn` 处理器与 resume 驱动共享 `_replay_turn(prior_turn) -> reason|None`；原协议行为（错误文案/原因码/祖先链回溯 user_message_id）不变 | 既有 `test_retry_turn_is_distinct_from_user_message` 通过 |
| 9 | SandboxBinding 真实行 | `runtime/bindings.py`：turn start → active（含 run/branch/worktree/git_branch/base_sha）；turn end（recorder.observe_turn_finished）→ frozen；conv delete → released；同 lane 旧 binding 在 turn start 释放（disposable-branch reset 销毁其状态） | 5 个 binding 测试 |
| 10 | Worktree 路径只读解析 | `Sandbox.workspace_worktree_path`：porcelain 列表取已注册路径（含 legacy suffix-only），否则返回 canonical 路径；**不创建任何东西** | binding 测试断言 worktree_path/root_path |
| 11 | Kill switches | `runtime_resume_enabled`（默认 True）独立于 `runtime_recovery_enabled` / `runtime_u3_enabled` / `runtime_ledger_enabled`；binding 观察器受 U3+ledger 双门 | `test_request_resume_kill_switch` / `test_resume_kill_switch_leaves_intent` / `test_binding_kill_switch` |
| 12 | 旁路隔离不变量 | resume hook / binding 三写手全部自吞异常（debug 日志）；恢复决策已提交，hook 失败绝不把 recovered 变 scanner_error | `test_request_resume_isolated_on_failure` / `test_binding_isolated_on_failure` |

## 2. 退出条件

| 条件 | 状态 | 证据 |
|------|------|------|
| §28：过期 lease 在 <=30s 内被常驻扫描发现 | ✅ | 默认 interval 15s；`recovery_sweep_once` 复用 U3 `scan_once`（其 13+ 案冻结决策契约不变） |
| 恢复后真实 Harness 重驱，而非伪造 running | ✅ | intent → WS 认领 → `_replay_turn` 走真实 adapter retry（与 retry_turn 同一原语）；`test_connect_drives_resume_intent` 断言 close_session + retry_of_turn_id + 原始输入 |
| 重驱恰好一次（多连接竞态） | ✅ | `claim_resume` CAS：`test_claim_resume_exactly_once`、`test_second_connection_does_not_redrive`、`test_claimed_intent_not_redrive` |
| 不向活 worker / pending wait 之上伪造 resume | ✅ | `test_request_resume_skips_live_turn` / `test_request_resume_skips_pending_wait` / `test_live_turn_not_redriven` |
| SandboxBinding 支撑恢复 workspace 验证 | ✅ | turn start 落 active 行（run_id/branch_id/worktree_path/base_sha），`_default_verify_workspace` 的查询路径有真实数据；lifecycle active→frozen→released 全覆盖 |
| 旁路失败不破坏 legacy | ✅ | 全部隔离测试通过；全量回归无新增失败 |

## 3. 关键设计决策

### 3.1 为什么是「durable intent + on-connect 驱动」而不是服务端常驻执行器
legacy 执行架构中 `run_adapter_turn` 是 `ws_conv` 内的闭包，**不存在服务端 turn 驱动器**；
执行状态（RUNTIME）按 conv 存活、可跨 WS 断连，但进程重启后闭包不复存在。因此真实重驱
只能发生在「有 WS 连接」时。恢复扫描（无需 WS）负责落 intent；WS 连接/状态查询负责消费。
这避免了为 resume invent 第二条执行路径（规格 §6.3 禁止的重复实现）。

### 3.2 为什么放弃 Attempt 用 advance_run=False
崩溃后 startup reaper 以**裸 SQL** 把 legacy turn 置 failed（不通知 ledger），孤儿 Attempt
在 ledger 里仍 running。若不放弃：retry 完成后 `finish_attempt` 仍见 running Attempt → Run
永不终态 → lease 每 TTL 过期 → 无限恢复循环。放弃时若走默认 run 终态化启发式，会把 Run
误判 failed/completed 且 retry 的 `start_attempt` 无法复活终态 Run。故 `advance_run=False`
让 Run 状态归恢复所有；retry 的正常 start/finish 从这里继续推进。

### 3.3 保守跳过 = §13.5 fail-closed 的延伸
- legacy turn 仍 running：lease 过期 alone 不是死亡证明（可能只是 hang），绝不在活 turn 上叠 resume。
- pending WaitState：wait 拥有阻塞，回答 wait 才是唤醒路径；恢复只把 Run 置 waiting。
- 无输入可重放的 turn：驱动侧跳过并记日志，intent 已消费；不伪造输入。

### 3.4 SandboxBinding 的释放语义
worktree 按 (agent, conv) 复用、branch 一次性（turn start reset）。同 lane 旧 binding 在
新 turn start 时置 released——其 workspace 状态即将被 reset 销毁，released 是诚实描述。
conv delete 显式 release 全部。adapter close（storage-agnostic 层）不直接写 DB，由下一次
turn start 的惰性释放覆盖。

### 3.5 事件与 schema
- 新事件 `runtime.run_resume_requested`（owner=RUNTIME，payload: run_id/turn_id/agent_id/checkpoint_id/new_epoch），注册进 REGISTRY。
- `runtime_runs.resume_requested_at DATETIME` 经 `_SCHEMA_PATCHES` 幂等迁移（PRAGMA table_info 检测）。
- 新 id 前缀 `sandbox_binding → sbx_`。

## 4. 诚实边界（本阶段不做 / 做不到）

| 边界 | 说明 |
|------|------|
| live-hang（进程未死、turn 卡住） | lease 过期会被扫描发现并确立恢复点，但 legacy turn 仍 running → 不落 intent、不重驱；直到 turn 终态或进程重启。这是 §13.5 的保守选择，不是 bug |
| intent 消费需要客户端连接 | 恢复后若用户从不打开该 conv，重驱不会发生（intent 持久等待）。无「无人值守自动重驱」——那需要服务端执行器，超出本阶段 |
| waiting Run 的 lease 周期 | pending wait 期间 lease 每 TTL 过期 → 恢复循环把 Run 置 waiting（不伪造 running）；wait 回答后下一轮恢复才落 intent。事件略噪但语义正确 |
| 恢复验证的 deletion epoch | 仍用 U3 静态默认 hook（冻结 epoch）；live tombstone epoch 属任务 #3（主动遗忘全链路） |
| Effect 对账 | 仍证据-only、unknown 阻塞恢复（INV-09 不变）；provider 对账未接入 |

## 5. 回归

- 新增测试：**27**（`tests/runtime/test_live_integration.py` 21 + `tests/api/test_ws_resume_driver.py` 6），全过。
- 分块全量回归（前台，避免后台 runner 早杀）：
  - `tests/adapters tests/api`：**656 passed, 7 skipped**，1 failed = `test_terminal.py::test_shell_starts_in_requested_cwd`（**已知无关 terminal/zsh 环境失败**，项目记忆在案；stash 本阶段改动后仍失败，证实非本次引入）。
  - `tests/runtime tests/mediation tests/mcp tests/governance`：**605 passed**。
  - 其余目录：**440 passed, 1 skipped**。
  - 合计 **1701 passed, 8 skipped**，除已知环境失败外 0 失败。
- 既有 `tests/sandbox/test_merge_helpers.py::test_commit_pending_worktrees_only_owner` 单独跑会因
  「no such table: workspace_events」失败——**既有测试隔离弱点**（依赖前序测试 bootstrap 共享 per-PID DB），
  与本次改动无关（stash 后仍失败；与 bootstrap 测试同跑即过；全量套件中通过）。
- ruff：新增/改动文件无新增告警（UP047 已用 PEP 695 泛型修复；其余为既有告警）。

## 6. 延后项

| 项 | 延后到 | 理由 |
|----|--------|------|
| live deletion epoch 注入恢复 hook | 任务 #3 主动遗忘全链路 | 需要真实 tombstone/epoch 权威 |
| provider Effect 对账 | 后续 | 需要 provider 查询/远端 ref/人工确认证据源 |
| 服务端无人值守执行器 | 不在路线图 | 与 legacy 闭包执行架构冲突；on-connect 重驱已满足「真实 resume」 |