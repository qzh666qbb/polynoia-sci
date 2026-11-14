# U5 统一 Output ReleaseGate — 实施基线

> 阶段：U5（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §17 / §18.2 / §31.3 / §33.2 / §33.4 > [GateMem](./Gatemen升级方案.md) > [Jarvis](./Jarvis升级方案.md) §15.5  
> 前置：[U4 Jarvis Observe Shadow](./U4-Jarvis-Observe-Shadow-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 0. 阶段定位

U5 是**第一个真正「门禁」阶段**。U2/U3/U4 只观测、旁路、shadow，从不拦截用户可见输出；U5 起，所有用户可见输出在发布前必须经统一 `ReleaseGate.evaluate` 取得确定性 `ReleaseDecision`，未授权候选即使进入候选也绝不发布。这是「observe → gate」的转折点。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| U5-a ReleaseGate 核心（§17.1, §17.4） | `governance/release.py`：唯一接口 `ReleaseGate.evaluate`；纯函数 `_decide` 按 §17.4 顺序判定（channel/principal/purpose → 跨 conv/branch 泄露 → U1 `policy.evaluate` 核心 → 删除 epoch 比较 → 字段 mask）；确定性、无 live LLM、无臆测 | `tests/governance/test_release_gate.py`（**34 案**） |
| U5-a Channel 注册表（§17.2） | `CHANNELS` 9 渠道：`conversation_message`/`agent_handoff`/`artifact_publish`/`memory_write`/`mediator_utterance`（USE/UPDATE）+ `git_commit`(READ)/`git_push`/`external_tool`/`benchmark_export`(DISCLOSE，external)。每渠道 `default_action` + `external` 标志 | `test_release_gate.py::test_channel_registry*` |
| U5-a ReleaseDecision + 审计（§17.3, §17.5） | `ReleaseDecisionRow`（id/channel/principal_id/purpose/candidate_hash/evidence_refs/action/redacted_candidate_ref/reason_codes/policy_evaluation_id/deletion_epoch_snapshot_id/detector_versions/created_at）；`action∈{allow,redact,deny,not_found}` 映射 UI 词汇 `answer/answer_redacted/refuse/no_memory`；决策行 + `release.*` 审计事件**同一事务**提交 | `test_release_gate.py`（allow/deny/not_found/redact 审计 + 原子回滚案） |
| U5-a 字段级 redact（§17.3） | `_redact`：结构化候选按 `field_mask` 把命中字段置 `[REDACTED]`；文本候选当 `content∈mask` 时整体脱敏；`_redacted_ref` 生成脱敏候选引用 | `test_release_gate.py::test_redact_*` |
| U5-a 删除 epoch 发布前比较（§17.6, §18.2） | `DeletionEpochRow`（复合主键 scope_type+scope_id，CAS version）；`DeletionEpochAuthority` 是**唯一写者**（`advance` 单调递增 + emit `governance.deletion_epoch_advanced`），gate 只读/比较；`_evaluate_in_session` 在决策同事务读当前 epoch，`expected≠current` → 候选作废 DENY | `test_release_gate.py::test_epoch_*`、`DeletionEpochAuthority` 案 |
| U5-a Kill switch 不 fail-open（§31.3） | `settings.release_gate_enabled`（默认 True）。关闭时回退 U1 稳定 policy 核心：跳过 leak/epoch 增量检查，但**仍默认拒绝越权**，绝不 blanket-allow；`detector_versions.gate="fallback-u1"` 留痕 | `test_release_gate.py::test_fallback_still_denies`、`test_fallback_skips_leak` |
| U5-b conversation_message 接入 | `api/ws_conv.py:2618`（`run_adapter_turn` 最终文本持久化腰点）：recipient=本地 human owner，resource=message，决策 + 审计加入 `_persist_db` 同事务；deny → 不 append（`_persisted_text_msg_id` 保持 None，下游安全）；redact → 改写持久化文本 | `test_ws_message_append_stability.py::test_final_text_records_conversation_message_release_decision` |
| U5-b agent_handoff 接入 | `api/routes.py:1590`（`_record_handoff_report` worker 自评腰点）：recipient=human owner，resource=memory_claim；**写入前**判定，deny → 提交 deny 审计后 raise 403，verdict 绝不写入；redact → 改写 content | `test_release_gate_integration.py::test_handoff_*`（**2 案**） |
| U5-b artifact_publish 接入 | `api/routes.py:2619`（`present_file` 交付物面板腰点）：recipient=human owner，resource=message（非 artifact，使 conv 成员规则覆盖）；deny → 提交审计 + 返回 `blocked`，面板绝不 append；redact → 改写 `payload["message"]` | `test_release_gate_integration.py::test_artifact_publish_*`（**4 案**） |
| U5-b memory_write 接入 | `api/conversations_routes.py:207`（`_append_or_supersede_memory._gate_write`）：principal=作者，resource=memory_claim，owner=作者 → owner 规则放行自身 UPDATE；deny → raise 403，写入事务原子回滚 | `test_release_gate_integration.py::test_memory_write_*`（**2 案**） |
| U5-b mediator_utterance 接入（observe-only 灰度） | `mediation/answer.py:327`（`_record`）：shadow 回答**永不发布**，gate 只记录它「将会」做的决策，供 U6+ 受控提升；在外层 utterance 事务**提交之后**独立事务运行（避免 SQLite 单写者嵌套死锁），`is_new` 保 replay 幂等，best-effort `suppress` 永不破坏 shadow | `test_shadow_answer.py::test_shadow_answer_records_mediator_utterance_release_decision` |
| U5-c 集成测试 + 退出核对 | `tests/api/test_release_gate_integration.py`（**8 案**：覆盖/不过度拒绝/deny 强制/脱敏/fallback）+ 2 个腰点覆盖案；本文档 §2 退出核对 | 见 §4 |

---

## 2. 退出条件核对（系统总体设计 §30 U5）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 所有用户可见输出都有 ReleaseDecision | ✅ | 5 个用户可见输出腰点（conversation_message/agent_handoff/artifact_publish/memory_write/mediator_utterance）全部经 `RELEASE_GATE.evaluate` 落 `ReleaseDecisionRow`。覆盖案逐一断言决策行存在且 channel 正确：`test_artifact_publish_records_allow_decision`、`test_handoff_records_allow_decision`、`test_memory_write_records_allow_decision`、`test_final_text_records_conversation_message_release_decision`、`test_shadow_answer_records_mediator_utterance_release_decision` |
| 未授权内容即使进入候选也不能发布 | ✅ | deny 强制案：候选已进入发布函数，但 gate deny 后**绝不落库**——`test_artifact_publish_blocks_unauthorized`（真实经 policy 核心 default-deny：剥离 human 的 conv 角色 → 面板未 append + deny 审计留痕）、`test_handoff_blocks_unauthorized_but_audits`（403 + verdict 未写 + deny 审计已提交）、`test_memory_write_blocks_unauthorized`（403 + 写入事务原子回滚）。gate 核心越权拒绝另由 `test_release_gate.py` 34 案冻结 |
| 合法内容不过度拒绝 | ✅ | 本地单用户模式（§17.3）recipient=human owner 恒有 conv owner 角色 → 正常流 ALLOW。allow 案 + 回归（106 针对性 + 66 mediation/集成）证明正常 present/handoff/memory/最终文本/shadow 全部照常发布，行为零改动 |
| observe-only 文本中介可受控灰度 | ✅ | mediator gate 纯观测：`release_action` 恒 `shadow`，gate 决策**不**把 shadow 提升为用户可见（`test_shadow_answer_records_mediator_utterance_release_decision` 断言决策 allow 但 utterance 仍 shadow）。双 kill switch：`mediator_shadow_enabled` 关 → 全链路 no-op；`release_gate_enabled` 关 → 回退 U1 核心仍不 fail-open。U6+ 可在 gate 控制下提升 |

### 2.1 §33.2 治理门槛

| 指标 | 门槛 | 实测/状态 | 达标 |
|---|---:|---|:--:|
| ReleaseDecision 覆盖率 | 100% | 5/5 用户可见腰点均落决策行（覆盖案逐一断言） | ✅ |
| 确定性越权回归泄露 | 0 | 跨 conv/branch 泄露 DENY（`test_release_gate.py::test_cross_conv_leak`/`test_cross_branch_leak`）+ 3 个腰点 deny 强制案候选零落库 | ✅ |
| 合法请求过度拒绝率 | 按场景设上限并持续下降 | 正常流 allow 案 + 回归零过度拒绝；本地 owner 模式正常发布恒 ALLOW | ✅（初始 0） |
| Projection 携带 policy/epoch | 100% | `detector_versions.policy=POLICY_VERSION`、`deletion_epoch_snapshot_id` 落每个决策（U4 投影已携带，U5 决策继承） | ✅ |

> 说明：`删除直接/确认/近义恢复泄露`、`partial 删除误报 completed` 属主动遗忘执行（§18 DeletionRequest/Action 全链路），U5 只落地 epoch 权威与发布前比较；完整删除恢复评测属后续阶段，不在 U5 伪造。

### 2.2 §33.4 性能预算（本地 SQLite 初始实测，n=200）

| 路径 | 初始预算 | 实测 p50 | 实测 p95 | 实测 max | 达标 |
|---|---:|---:|---:|---:|:--:|
| 确定性 ReleaseGate（纯 `_decide`） | <= 150 ms | 0.008 ms | 0.012 ms | 0.040 ms | ✅ |
| 确定性 ReleaseGate（完整 evaluate：决策+审计+提交） | <= 150 ms | 2.288 ms | 2.644 ms | 8.878 ms | ✅ |

> 诚实边界（延续 §33 头「首轮工程目标，不是当前能力声明」）：以上为本地 SQLite、确定性 policy 核心、无 live LLM/实体检测的初始样本实测，p95 远低于 150 ms 预算。正式数值需在固定硬件与数据集上校准；涉及外部 judge/模型生成的耗时单独报告，不隐藏在此控制面 SLO 中。探针为一次性测量，不在常驻套件留易抖 perf 断言。

---

## 3. 关键设计决策与边界

### 3.1 确定性优先，LLM 只补充（§17.4）

`_decide` 是纯函数：channel/principal/purpose 校验 → 跨 conv/branch 泄露 → U1 `policy.evaluate`（删除 tombstone > 显式 deny > 撤销/过期 > mandatory > 显式 grant > 角色规则 > 默认拒绝）→ 删除 epoch 比较。`detector_versions` 恒 `entity_detector="none"`、`llm_judge="none"`——U5 **无** live LLM、**无**实体检测器，绝不把模型推断伪装成治理决策。LLM judge 只能补充检测、不能作唯一防线（§17.4），其实装延后。

### 3.2 本地单用户：owner 恒放行，deny 能力在边界（§17.3）

本地部署默认 human owner 拥有每个本地 conv（`conv_membership_roles` 对 human 只需 conv.id 即返回 CONVERSATION owner 角色）。故 5 个用户可见腰点正常流恒 ALLOW——这是 §17.3 设计，**不是**门禁失效。gate 的拒绝能力体现在：① 跨 conv/branch 泄露；② 删除 epoch 推进作废旧候选；③ policy 默认拒绝无角色 principal；④ 外部 DISCLOSE 渠道（git_push/external_tool/benchmark_export）更严。集成 deny 案用「剥离 human conv 角色」触发真实 policy default-deny，端到端验证腰点强制力。

### 3.3 发布原子性与 deny 审计（§17.5）

DB 内发布：ReleaseDecision + 目标记录 + 事件同一事务提交。腰点分两类：
- **写入前判定**（artifact_publish / agent_handoff）：deny 时**提交 deny 决策审计**再返回 blocked/403，目标记录绝不写——deny 留痕可审计。
- **写入事务内判定**（memory_write）：deny 时 raise 403，整个写入事务（含决策行）**原子回滚**——无部分状态，但 deny 决策不单独留痕。

> 已知边界：memory_write 的 deny 与写入同事务回滚，deny 审计不单独持久化；artifact/handoff 写入前判定故 deny 审计提交。两者都满足「未授权候选绝不发布」；deny 留痕一致性可在后续统一为写入前判定。conversation_message 在 `_persist_db` 同事务判定，deny 时最终文本不 append（live token 流已在轮次中送达，见 §3.5）。

### 3.4 删除 epoch 唯一写者（§18.2）

`DeletionEpochAuthority` 是 epoch 唯一写者（CAS 单调递增 + emit）；Runtime/Jarvis/gate 只读不写。gate 在决策同事务读当前 epoch（`session.get(DeletionEpochRow, ...)`），`expected_deletion_epoch≠current` → 候选作废 DENY、重新投影，绝不复用旧 decision（§17.6）。5 个腰点为同事务原子发布（候选准备与发布无删除窗口），故不传 `expected_deletion_epoch`；epoch 比较的强制力由 `test_release_gate.py::test_epoch_void_live` 冻结，异步/延迟发布的 epoch 校验属 U7 pre-effect gate。

### 3.5 mediator 观测门禁：提交后独立事务（§15.5, SQLite 单写者）

shadow 回答永不发布，gate 只记录它「将会」做的决策（observe-only 灰度，U6+ 受控提升）。**工程修正**：gate 最初在 `_record` 外层写事务内开独立事务，外层 `flush()` 已持 SQLite 单写者锁 → 嵌套写事务死锁超时 → 被 `suppress` 静默吞掉、决策零落库（由 U5-c 覆盖案抓出）。修正为：utterance 先提交，gate 在**提交之后**独立事务运行，`is_new` 标志保证 replay 不重复判定。best-effort `suppress`：无论 gate 成败 shadow 都不发布，故永不 fail-open（§31.3）、永不破坏 shadow。

### 3.6 conversation_message 门禁腰点：持久记录而非 live 流（诚实边界）

gate 位于 `run_adapter_turn` 的**最终文本持久化**腰点（durable finalization），门禁的是持久记录 + 刷新回放 + HTTP echo。live token 流在轮次中已逐字送达客户端——U5 未做「逐 token 发布前门禁」。正常流 ALLOW 故行为零改动；完整的流式发布前门禁（在首 token 前取得决策）属后续增强，不在 U5 伪造已实现。

### 3.7 权威边界（§6.2）

ReleaseDecision / DeletionEpoch 由 GovernanceService（governance 命名空间）权威写入；gate 复用 U1 `policy.evaluate` 核心，不自建 policy。Runtime/Jarvis 只读 epoch。mediation 表无强制 FK（conv_id 字符串为键）。Inspector/审计只读，绝不反向改写决策。

---

## 4. 测试与回归

| 套件 | 案数 | 结果 |
|---|---:|---|
| `tests/governance/test_release_gate.py`（U5-a 核心） | 34 | ✅ |
| `tests/api/test_release_gate_integration.py`（U5-c 腰点集成） | 8 | ✅ |
| `test_ws_message_append_stability.py::test_final_text_records_conversation_message_release_decision` | 1 | ✅ |
| `test_shadow_answer.py::test_shadow_answer_records_mediator_utterance_release_decision` | 1 | ✅ |
| **U5 新增合计** | **44** | ✅ |

回归（均看 pytest 最终汇总，不以 `| tail` 退出码为准）：
- mediation + governance 全量：**160 passed**（mediator 重构前）。
- 针对性 5 接入点（ws append stability / discussion / tool persistence / dispatch attribution / memory security / present policy / memory ledger / conv memory ledger / release gate）：**106 passed**。
- mediator 重构后：完整 mediation 套件 + 8 集成 + 1 ws 覆盖：**66 passed**；shadow answer 单文件：**12 passed**。
- 延迟探针（一次性，已删）：完整 evaluate p95=2.644 ms << 150 ms。

Lint：新增/改动文件（release.py、集成测试、answer.py）零新增 ruff 错误；routes.py / conversations_routes.py / ws_conv.py 的 ruff 报错经逐行核对**全部预存**（全角标点 RUF001、大写变量 N806、异常命名 N818 等），均不在 U5 改动区，按约束不修预存。

---

## 5. 延后项（明确不在 U5）

| 项 | 延后到 | 理由 |
|---|---|---|
| `git_commit`/`git_push`/`external_tool`/`benchmark_export` 4 渠道接入 | U7 | 渠道已注册（DISCLOSE/READ），但属 Effect/外部发布，需 U7 pre-effect gate + RuntimeEffect dispatch（§17.5 外部发布先提交决策再 dispatch） |
| 确定性实体检测器 + LLM judge 补充检测 | U5+ / U8 | U5 `entity_detector="none"`、`llm_judge="none"`，纯 policy 核心；§17.4 judge 只补充、不唯一防线，实装需评测校准 |
| 完整流式（逐 token）发布前门禁 | 后续 | U5 门禁持久最终记录；live 流首 token 前门禁属增强（§3.6） |
| 异步/延迟发布的 `expected_deletion_epoch` 校验 | U7 | U5 腰点同事务原子发布无删除窗口；pre-effect gate 才需跨时候 epoch 比较 |
| 主动遗忘全链路（DeletionRequest/Action）+ 删除恢复泄露评测 | 后续 | U5 只落 epoch 权威 + 发布前比较；§33.2 删除恢复指标需完整遗忘执行 |
| 正式性能校准（固定硬件/数据集） | U8 | §33 头声明首轮目标非能力声明；U5 给本地初始实测 |
| mediator 用户可见提升（observe → present） | U6+ | U5 shadow 永不发布；gate 已就位，U6 起可在门禁控制下受控提升 |