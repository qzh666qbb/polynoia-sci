# U7 Intervention 与 Pre-effect Gate — 实施基线

> 阶段：U7（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §14.4 / §16 / §17.5 / §22.6 / §23.4 / §33.3 > [Jarvis](./Jarvis升级方案.md) §10.7 > [OpenRath](./OpenRath升级方案.md)（Effect/Envelope）  
> 前置：[U6 Jarvis Checkpoint](./U6-Jarvis-Checkpoint-实施基线.md)、[U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)、[U3 Wait/Checkpoint/Lease/Effect](./U3-Wait-Checkpoint-Lease-Effect-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 0. 阶段定位

U7 把 U6 的「已回答」接到「已应用」：`GuidanceResponse(accepted)` 经目标解析 + guide-permission 门禁后成为一条 **typed Intervention**（durable 行 +  ledger 事件），在 worker 的下一个安全点注入其 prompt，并由 worker 显式回执。同阶段给 L3 高风险 Effect 加上 **pre-effect gate**：ReleaseDecision 必须先于 dispatch 提交，deny/门禁故障一律拒绝执行（fail-CLOSED）。

**核心边界不变：已回答 ≠ 已应用。** `respond` 回执 `applied` 恒 `False`；卡片 `applied` 只在 Intervention `injected`/`acknowledged` 后翻 True（§16.3 / §21.5）。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| InterventionRow 表 + 索引（§16.2, INV-14/15） | `storage/models.py`：`interventions` 表（目标身份/版本/lease epoch/删除 epoch 快照、guidance 文本+hash、release_decision_id、injection_mode、failure_reason、两段回执时间戳）；`ux_interventions_idempotency`、`ux_interventions_response_target_version`（INV-14：一 response 对一目标版本 ≤1 注入）、`ix_interventions_delivery` | `tests/mediation/test_intervention_u7.py` |
| 6 个 Intervention 事件规格（§19.1） | `runtime/events.py`：`mediation.intervention_authorized/injected/acknowledged/expired/canceled/failed`（Owner.MEDIATION，ordering_key=run_id）；`runtime.effect_failed` 增 `risk_level` | 同上（逐状态断言事件计数） |
| InterventionManager 唯一写者（§6.2, §16） | `mediation/intervention.py`：`queue_in_session`（加入 respond 事务）→ `queue_for_response`（显式指定 branch）→ `deliver_next_turn`（prompt 边界注入 + Envelope）→ `acknowledge`（两段回执）→ `cancel`（仅注入前）→ `recover`（重启恢复，绝不自行注入）；`render_guidance` 确定性渲染（只含用户决定+问题+约束，不含中介推理，§16.6）；只读投影 `intervention_summary` | 26 案生命周期测试 |
| respond 同事务 queue（§22.6） | `mediation/guidance.py`：respond 在 `_emit_resolved` 后同事务调 `queue_in_session`；幂等 replay 返回原 intervention_id；`RespondResult` 增 `intervention_id`/`injection_mode`（applied 仍 False）；故障注入证明半提交不存在 | `test_queue_fault_rolls_back_the_answer_too`（kill-point：queue 事件前崩溃 → response/卡片/事件全部回滚） |
| 卡片 applied 语义（§21.5） | `get_checkpoint_card`：`applied = any(iv.status in injected/acknowledged)`，receipt=`applied`/`answered`，附 `interventions` 投影 | `test_acknowledge_completes_receipt_and_applies_card`、API 案 |
| worker 注入 + 回执挂接（§16.3 next_turn） | `api/ws_conv.py`：prompt 组装后 `deliver_next_turn(conv, agent, turn)` 前置 guidance 文本；首个 adapter chunk 到达后逐条 `acknowledge(turn_id)`。两处均异常隔离（`suppress(Exception)`），绝不破坏 legacy 回合 | 交付/回执集成案由 manager 层冻结；挂接点为既有 turn 管线的两个边界 |
| L3 审批地板（§14.4） | `approval_policy.py`：`high_risk_shell` 确定性识别 rm -rf / git push / reset --hard / clean -f / sudo / mkfs / dd of=/dev/ / pipe-to-shell / DROP TABLE 等；`classify_tool` 在 **所有模式（含 full_access）** 对 bash/run_background 高风险形态强制 ask；kill switch `runtime_effect_guard_enabled=0` 恢复旧行为 | `tests/mcp/test_pre_effect_gate_u7.py`（12 危险形态 + 8 普通形态参数化） |
| Pre-effect gate（§17.5） | `mcp/effect_bypass.py`：`_risk_and_policy` L0/idempotent、L3/never、L1/conditional；L3 在 dispatch 前经 `RELEASE_GATE.evaluate(channel=external_tool)` 并 **先 commit 决策**；deny→`EFFECTS.reject(PreEffectGateDenied)`、门禁异常→`PreEffectGateError`，均不执行工具；无 live lane 的 L3 仍过门（synthetic ref）；ledger 故障对 L3 fail-CLOSED、对 L0/L1 保持 observe-only | `test_l3_allow_commits_decision_before_dispatch`（execute 时决策已 durable）、deny/error/no-lane/ledger-error 案 |
| Effect 预派发拒绝（§14） | `runtime/effects.py`：`reject()` prepared→failed（外部调用从未发生，区别于 `fail`），emit `runtime.effect_failed(risk_level)`；永不自动重试 | deny 案断言 status=failed + error_code |
| cross_scope 硬规则（§14.2, INV-16） | `mediation/adapter.py`：`tool_failed + error_code=PermissionError → cross_scope` tag（接地信号）；`mediation/checkpoint.py`：硬触发 `cross_scope_access_request`（critical）；`guidance.py` 增模板（confirm，deny/review，推荐 deny） | `test_permission_error_projects_cross_scope_checkpoint`（adapter→projector→detector→模板全链） |
| 重启恢复挂接（§23.4） | `main.py` 启动：`INTERVENTIONS.recover()` + `GUIDANCE.recover_pending()`（补 U6 遗留挂接），双层异常隔离不阻塞启动 | recover 案（queued 保留/注入超时 failed/epoch 前进 failed） |
| §20.4 API | `api/mediation_routes.py`：`GET /api/runs/{id}/interventions`、`GET /api/interventions/{id}`、`POST /api/guidance-responses/{id}/interventions`（显式 targeting）、`POST /api/interventions/{id}/cancel`；respond 回执增 intervention_id/injection_mode；`_user_action` 拒 MCP 回调身份；409/403/400 映射 | `tests/api/test_intervention_routes_u7.py`（6 案） |
| Kill switches（§31.3） | `settings.mediator_intervention_enabled`（queue/delivery no-op，U6 语义保留）、`settings.runtime_effect_guard_enabled`（L3 地板+gate 关闭，U3 observe-only 恢复），均默认 True | 两个 kill-switch 案 |

---

## 2. 退出条件核对（系统总体设计 §30 U7）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 重复注入 0 | ✅ | INV-14 唯一索引（response+run+branch+version）+ idempotency_key 幂等返回原行（`test_respond_replay_returns_same_intervention`/`test_ambiguous_target_queues_nothing_then_explicit_targeting`）；delivery 只取 `queued`，注入即翻 `injected`，二次交付为空（`test_deliver_injects_once_with_envelope`）；并发双交付恰一次（`test_concurrent_delivery_exactly_once`，gather 断言总交付=1、injected 事件=1） |
| 跨 Branch 错投 0 | ✅ | 行按 `target_agent_id` 匹配 + 事务内重验 branch 归属（`branch.run_id != run.id → expired`）；他 agent/他 conv 交付为空且原行不动（`test_delivery_never_crosses_agents`）；显式 targeting 指定他 run 的 branch → 409（`test_explicit_target_foreign_branch_conflicts` + API 案） |
| 重启不丢 queued | ✅ | queued 是 durable 行；`recover()` 重验后仍有效 → `kept_queued`，重启后照常交付（`test_recover_keeps_queued_and_never_injects`）；注入后崩溃由回执超时收敛 `failed(receipt_timeout)`，近期注入保留待 ack（kill point 8 两段全覆盖） |
| stale guidance 不静默注入 | ✅ | 交付前栅栏：lease epoch 不符→`failed(stale_lease_epoch)`；删除 epoch 前进→`failed(deletion_epoch_advanced)`（§16.4 需重新确认）；TTL/终态 Run/陈旧 branch→`expired`；safe_point/pre_effect 模式严格要求版本相等（`test_strict_mode_requires_exact_version`）。全部逐案断言「0 injected 事件」 |
| 未授权高风险 Effect 不 dispatch | ✅ | L3 在 `EFFECTS.dispatch` 之前过门且决策先 commit；deny→reject 不执行、门禁异常→reject 不执行、ledger 故障→reject 不执行、无 lane 仍过门（4 个 fail-CLOSED 案均断言 factory 未被调用）；full_access 下高风险 shell 仍强制人工审批（L3 地板） |

### 2.1 §33.3 receipt 门槛

| 指标 | 门槛 | U7 实测 | 达标 |
|---|---:|---|:--:|
| 用户回答到 queued receipt p95 | <= 500 ms | 本地实测 **p50=9.8ms / p95=10.4ms / max=12.5ms**（n=40，respond 含同事务 queue+门禁+事件+outbox，SQLite 本地库） | ✅ |

> 诚实边界：该数字是**本地合成流程**的工程实测（单进程、本地 SQLite、无网络），不是固定硬件/真实负载的性能校准（属 U8，§33 头「首轮工程目标，不是当前能力声明」）。

---

## 3. 关键设计决策与边界

### 3.1 next_turn 不做严格版本相等（§16.5 的工程化解释）

`expected_runtime_version` 在 queue 时捕获，但 **next_turn 交付不要求 run.version 严格相等**：wait 解除、attempt 启动等生命周期 CAS 会在 queue 与下一轮之间合法地推进版本，严格相等会让几乎所有 guidance 永远无法交付。目标由 **身份（run+branch+agent）+ lease epoch + 删除 epoch + TTL** 四重栅栏锁定；`safe_point`/`pre_effect` 模式保留严格版本相等（`_delivery_verdict`），为后续阶段留好接口。此决策由 `test_deliver_injects_once_with_envelope`（版本人为 +1 后仍交付）与 `test_strict_mode_requires_exact_version` 双向冻结。

### 3.2 一事务原子接受（§22.6）

`queue_in_session` 加入 respond 的调用方事务（延续 U5/U6 的 `_in_session` 纪律，SQLite 单写者）：GuidanceResponse + wait 解除 + InterventionRow + authorized/queued 事件 + ReleaseDecision + outbox 一次 commit。预期内的「不可 queue」（目标歧义/陈旧/门禁拒绝）返回 None——**回答仍然成立**，用户可再显式 targeting；意外故障向上抛出，整个事务回滚（kill-point 案证明无半提交）。`strict=True`（显式 API）把同样条件升为 409，让用户知道原因。

### 3.3 目标解析：歧义即停，绝不广播（§16.4）

显式 branch → 校验属于 checkpoint 的 run；checkpoint 带 branch → 直接用；否则取 run 的**唯一**非陈旧 lane——0 个或多个都返回 None（用户必须显式选择）。删除 epoch 前进使授权作废：交付时 `failed(deletion_epoch_advanced)`，需重新确认，绝不静默注入。

### 3.4 两段回执（kill point 8）

queued→injected 之间崩溃：行 durable，下一安全点照常交付。injected→acknowledged 之间崩溃：`recover()` 在回执超时（600s）后标 `failed(receipt_timeout)`；近期注入保留（live worker 仍可 ack）。**failed 永不自动重试**。worker 侧挂接：prompt 前注入、首 chunk 后 ack——「模型已开始产出」即视为收到 guidance；ack 校验 turn_id 防错轮回执。

### 3.5 L3 双重门：审批地板 + 策略门（§14.4 + §17.5）

审批地板在 `classify_tool`（人工决定层）：高风险 shell 形态在 manual/auto/full_access 一律 ask。策略门在 `execute_with_ledger`（治理层）：即使人工已批，仍须一条**先提交**的 ReleaseDecision（external_tool 通道，含删除 epoch 比对）才许 dispatch。两层各有一个 kill switch 维度但共用 `runtime_effect_guard_enabled`：关掉即整体回到 U3 observe-only。`high_risk_shell` 是**风险分类器不是安全沙箱**——未知语法交给审批模式兜底，绝不在此认证「安全」。

### 3.6 observe-only 不变式（U3 延续）

L0/L1 工具的结果与异常永不被 ledger/gate 改变（`test_l1_never_gated_even_when_gate_denies`：门禁 deny 也不影响 L1 执行）。只有 L3 是 fail-CLOSED。无 live lane 时 L0/L1 照旧 unrecorded 执行，L3 仍过门（synthetic candidate_ref）——高风险不因缺 ledger 行而漏网。

### 3.7 权威边界（§6.2）

InterventionRow 唯一写者是 `mediation/intervention.py`；ReleaseDecision 由 Governance 权威写（queue/gate 均经 `RELEASE_GATE.evaluate(session=...)` 加入调用方事务）；Envelope 由 Runtime 权威写（delivery 经 `COORDINATOR._commit_envelope`，`execution.accepted_intervention_ids` 记录注入）。mediation 表无强制 FK。ws_conv 挂接只读 Delivery + 调 acknowledge，不直接写行。

### 3.8 诚实边界：外部通道的 live 覆盖

`git_push`/`benchmark_export` 通道已在 ReleaseGate 注册并有 U5 测试，但**当前代码库没有 live 调用点**（git push 不由系统执行；benchmark 导出属 U8）。U7 的 external_tool 门挂在真实 MCP 执行路径上；其余外部通道是「门已就位、调用点待后续阶段」，不声称已覆盖不存在的发布路径。

---

## 4. 测试与回归

| 套件 | 案数 | 结果 |
|---|---:|---|
| `tests/mediation/test_intervention_u7.py`（生命周期/栅栏/恢复/并发/cross_scope） | 26 | ✅ |
| `tests/mcp/test_pre_effect_gate_u7.py`（L3 分类/审批地板/门禁时序/fail-CLOSED/kill switch） | 30 | ✅ |
| `tests/api/test_intervention_routes_u7.py`（§20.4 读写面 + UI-only 边界） | 6 | ✅ |
| **U7 新增合计** | **62** | ✅ |

回归（均看 pytest 最终汇总，不以 `| tail` 退出码为准）：
- mediation + runtime + mcp + governance 合跑：**584 passed**（U6 全部断言零改动通过，含 `intervention_queued==0` 的 U6 边界案——U6 夹具无 ConversationRow，agent_handoff 门默认拒绝，语义恰好保持）。
- U7 三套件 + 既有 approval 套件合跑：**119 passed**。
- 全量后端套件（分块前台跑，均看最终汇总）：adapters+api **651 passed, 7 skipped**；cli/context/domain/installers/orchestrator/research/sandbox/skills/storage/transport+根级 **425 passed, 1 skipped**；mediation/runtime/mcp/governance **584 passed**。合计 **1660 passed, 8 skipped, 0 failed**。本轮已知环境性 flaky（terminal/zsh 超时、is_concurrent_safe、hire preset 顺序敏感）均未复现。U7 改动零回归。

Lint：新增/改动文件非 RUF001/RUF002/RUF003 零告警（ws_conv/main/models 的既有 N806/N818/RUF100/UP037 沿仓库既有容忍约定，不在 U7 新修）。

---

## 5. 延后项（明确不在 U7）

| 项 | 延后到 | 理由 |
|---|---|---|
| safe_point / pre_effect 注入模式的交付端点 | 后续 | 本版只交付 next_turn（§16.3 第一阶段）；版本严格栅栏与模式字段已就位 |
| 常驻恢复扫描（≤30s）+ 真实 Harness resume | Runtime live 集成 | 启动时 recover 已挂接；常驻扫描与 harness 恢复属下一阶段 |
| git_push / benchmark_export 的 live 调用点 | U8/后续 | 门已注册，调用路径尚不存在（§3.8） |
| intervention lift 基准 + 人工标注 | U8 | 需要四基准套件与标注机制（§33.3） |
| 固定硬件性能校准 / soak | U8 | 本版 p95 为本地工程实测（§2.1 诚实边界） |
| 前端 checkpoint/intervention 面板 | 前端阶段 | API 投影（applied/receipt/interventions）已就位 |