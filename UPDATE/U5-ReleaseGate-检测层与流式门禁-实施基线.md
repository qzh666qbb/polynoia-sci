# U5 ReleaseGate 检测层与流式门禁 — 实施基线

> 阶段：U5 增强（系统总体设计 §17.4 step 4/6/7、OpenRath §16.4；路线图 #7）  
> 状态：已完成（本部分退出条件全部满足；检测层与流式门禁均**默认 OFF**，legacy 行为零改动）  
> 上位规范：[系统总体设计](./系统总体设计.md) §17.4 / §17.6 / §31.3 > [OpenRath](./OpenRath升级方案.md) §16.4 > [U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)  
> 前置：[U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)、[U1 Principal-Policy](./U1-Principal-Policy与投影-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 0. 阶段定位

本阶段把 U5 §3.1 明确**延后**的两件事落地为**可选补充层**，并补齐 OpenRath §16.4 的流式发布门禁：

1. **确定性实体检测器**（#7a）+ **opt-in LLM judge**（#7b）接入 ReleaseGate（#7c）：`detector_versions` 不再恒 `"none"`，可产出 `entity_*` / `judge_sensitive` reason codes 并触发 `redact`。
2. **流式首-token 门禁**（#7d）：在第一个 token 流式发布**之前**决定 LIVE / BUFFER / HOLD，高敏 / 删除相关候选绝不「先裸流再事后检查」。

**核心边界不变：检测只补充、policy 决定；LLM judge 绝不作唯一防线（§17.4 step 7）；流式门禁只收窄 live 披露，durable ReleaseGate 仍是最终权威。** 三个新行为全部默认 OFF：关闭时 legacy 决策与流式逐字节不变（bypass-don't-break-legacy）。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| #7a 确定性实体检测器（§17.4 step 4/6） | `governance/entity_detector.py`：纯离线 `detect_entities(content, fields)`，`ENTITY_DETECTOR_VERSION="entity-det-v1"`；三类高置信模式 secret（sk-/Bearer/key=value）/ path（绝对路径 + Windows 盘符）/ pii（CN 手机/身份证/email）；每 (kind, field) 一条 `EntityHit`，`field_mask` 命中字段（正文命中→`content`），`reason_codes` 按 kind 排序去重（`entity_secret`/`entity_path`/`entity_pii`）。**hit 只携带 kind+field，绝不携带原始敏感值** | `tests/governance/test_entity_detector.py`（**10 案**：benign/secret 正文/bearer+kv/path/windows/pii 三形/结构化字段仅命中键/混合排序/非字符串忽略/hit 不含原值） |
| #7b opt-in LLM judge（§17.4 step 7） | `governance/llm_judge.py`：`EntityJudge` Protocol；`DeterministicJudge`（默认 no-op，`model_id="none"`，什么都不加）；`LLMJudge`（opt-in，可注入 `Transport`，OpenAI 兼容 `/chat/completions`，temperature=0，prompt 约束「只回 JSON `{sensitive,body,fields}`、**绝不回显敏感材料**」）；`_parse_verdict` 解析失败/空/异常→确定性 no-op 回退 `fallback_reason="llm_unavailable"`（**never fail-open**）；`select_judge` 需 `release_llm_judge_enabled` AND endpoint 配置；`JUDGE_REASON_CODE="judge_sensitive"`，`LLM_JUDGE_VERSION="llm-judge-v1"` | `tests/governance/test_llm_judge.py`（**14 案**：no-op/敏感正文+字段/仅字段/不敏感/空回退/None 回退/异常回退/非 JSON 回退/缺 sensitive 键回退/prompt 约束且不回显/verdict 不含原值/select disabled/unconfigured/enabled） |
| #7c 检测层接入 ReleaseGate（§17.4） | `governance/release.py`：新增纯补充函数 `_detect_supplement(outcome, content, fields)`，在 `_decide`（policy 核心 + epoch 比较）**之后**运行；**只加** reason codes / field mask 并把 ALLOW→REDACT，**绝不**削弱 DENY/NOT_FOUND（对其直接跳过检测）；在 policy REDACT 之上**加性合并** mask；`_evaluate_in_session` 仅当 `enabled and release_entity_detector_enabled` 时调用，`detector_versions.entity_detector`/`llm_judge` 由 `"none"` 改为实际版本（judge no-op 时仍 `"none"`）。`_decide` 纯函数与 §17.6 epoch 顺序**零改动** | `tests/governance/test_release_detection.py`（**13 案**）；`test_release_gate.py` **34 案默认 OFF 零改动通过** |
| #7c 检测层 kill switch（§31.3） | `settings.release_entity_detector_enabled=False`（关→`detector_versions` 恒 `"none"`，决策逐字节同 legacy）、`release_llm_judge_enabled=False`（关→确定性 no-op）、`release_llm_judge_model="gpt-4o-mini"`。gate kill switch `release_gate_enabled=0` 回退 fallback-u1 时**同时跳过检测增量**（检测属 U5 enrichment） | `test_release_detection.py::test_default_off_*`、`test_gate_fallback_skips_detection`、`test_judge_disabled_is_noop`、`test_judge_failure_falls_back_never_fail_open` |
| #7d 流式门禁决策 + 控制器（OpenRath §16.4） | `governance/stream_gate.py`：`StreamContext`（restricted_memory/high_sensitivity/deletion_related）+ 纯 `decide_stream_mode`（high_sens\|deletion→HOLD；restricted_memory→BUFFER；else LIVE，删除/高敏优先于受限记忆）；`StreamController`（`bind(emit, note)`/`emit`/`allows_live`/`flush`）：LIVE 全放行；HOLD 扣留 prose、放行非文本；BUFFER 缓冲文本窗口→`detect_entities` 扫描→干净则 flush+转 LIVE、敏感则升级 HOLD 丢弃缓冲；`flush` 收尾短回答；**同时守卫 WS emit 与重连 resume 缓存两条 live 面**（`allows_live`），HOLD 刷新也不泄露 | `tests/governance/test_stream_gate.py`（**19 案**：mode 映射 5 + LIVE/HOLD/BUFFER 干净 flush/敏感升级/非文本放行/flush 短回答/注入 detector + factory 6） |
| #7d 流式门禁 ws_conv 接入（additive，默认 OFF） | `api/ws_conv.py`：流循环前 `build_stream_controller(conv_id=...)`（OFF→`None`）；`_live_note_chunk` 调用加 `allows_live` 守卫；`await emit(chunk)` 腰点改为 `stream_ctrl is None` 时原样 emit、否则 `stream_ctrl.emit`；循环后 `stream_ctrl.flush()`。`full_text` 取自 `response_buffer`（与 emit 解耦），故 HOLD 不影响 durable gate 候选 | `tests/api/test_ws_message_append_stability.py` 新增 **3 端到端案**（真实 ws_conv 循环 + 假 adapter）；原 **36 案 + 其余 ws 回归共 59 案默认 OFF 通过** |
| #7d 流式门禁信号接地 + kill switch | `build_stream_controller`：OFF→`None`（无 DB 查询，legacy 零开销）；ON 时 `deletion_related` 由 `DELETION_EPOCH.current("conversation", conv_id)!="0"` 接地、`restricted_memory` 由 `count_conv_memory(active)>0` 接地（保守代理）、`high_sensitivity` 为可插拔输入。`settings.release_stream_gate_enabled=False`、`release_stream_buffer_window=200` | `test_stream_gate.py::test_factory_*`（disabled→None / no-signal→LIVE / deletion→HOLD / memory→BUFFER / explicit high-sens→HOLD / deletion 优先 memory） |

---

## 2. 退出条件核对

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 检测层默认 OFF，legacy 决策零改动 | ✅ | `release_entity_detector_enabled=False` 时 `detector_versions` 恒 `"none"`、无 `entity_*` reason、无额外 mask；`test_release_gate.py` 34 案 + `test_default_off_secret_still_allow` 冻结 |
| 检测只补充、policy 决定，judge 非唯一防线 | ✅ | `_detect_supplement` 在 `_decide` 之后、只加不删；DENY/NOT_FOUND 跳过检测（`test_enabled_deny_unchanged`/`test_enabled_not_found_unchanged`）；judge 失败/未配置→确定性 no-op，policy+检测器仍运行（`test_judge_failure_falls_back_never_fail_open`） |
| 检测可触发 redact 且加性合并 | ✅ | secret 正文→REDACT `[REDACTED]` + `entity_secret` + `release.redacted` 审计 field_mask；policy REDACT 之上合并 detector mask（`test_enabled_merges_with_policy_redact` 同时 mask secret+token） |
| 高敏/删除候选不先裸流再事后检查（§16.4） | ✅ | HOLD 端到端：deletion epoch>0 → 真实循环中 `text-delta` 零发射、resume 缓存不含 prose，durable gate 仍发布完成候选（`test_stream_gate_hold_suppresses_live_prose_but_durable_releases`） |
| 受限记忆缓冲窗口扫描（§16.4） | ✅ | BUFFER 端到端：active memory → 缓冲，敏感窗口升级 HOLD 丢弃 prose（`test_stream_gate_buffer_sensitive_window_escalates_to_hold`）；干净窗口 flush+转 LIVE（单元案） |
| 流式门禁默认 OFF，legacy 流式零改动 | ✅ | OFF→`build_stream_controller` 返回 `None`，emit/note 走原路径；`test_stream_gate_off_streams_live_prose` + 59 ws 回归案 |
| 两条 live 面都守卫（emit + resume） | ✅ | `allows_live` 守卫 `_live_note_chunk`；HOLD/BUFFER 端到端断言 `routes._live_resume_frames` 不含敏感 prose |

### 2.1 测试统计（本阶段）

| 套件 | 案数 | 状态 |
|---|---:|:--:|
| `test_entity_detector.py`（#7a） | 10 | ✅ |
| `test_llm_judge.py`（#7b） | 14 | ✅ |
| `test_release_detection.py`（#7c） | 13 | ✅ |
| `test_stream_gate.py`（#7d 单元） | 19 | ✅ |
| `test_ws_message_append_stability.py` 新增（#7d 端到端） | 3 | ✅ |
| **本阶段新增小计** | **59** | ✅ |
| `test_release_gate.py`（U5 legacy 回归） | 34 | ✅ 零改动 |
| ws/streaming 回归（resume/append/routing/runtime） | 59 | ✅ 零改动 |
| **`tests/governance/` 全量** | **188** | ✅（128.8s） |

> ruff：新增模块 `entity_detector.py`/`llm_judge.py`/`stream_gate.py` 及测试 lint+format 全过；`release.py`/`settings.py` 改动 lint 过；`ws_conv.py` 新增行零新增告警（该文件 30 处 RUF 全角标点告警为 legacy 既存，不在本阶段触碰）。

### 2.2 诚实边界

- **默认 OFF 是能力边界，不是性能声明**：三个 flag 关闭时系统行为与本阶段前完全一致；本阶段不声称已在线启用检测/流式门禁。
- **judge 质量未校准**：`LLMJudge` 测试用可注入 transport，无真实 provider；live-LLM 判定的准确率/召回率需在固定数据集 + 标注上校准（属后续 Benchmark），本阶段只冻结「补充 + 确定性回退 + 绝不 fail-open + 不回显敏感材料」的工程契约。
- **BUFFER 窗口扫描用确定性检测器**（#7a 同源），不是 live-LLM groundedness 评分；窗口阈值 `release_stream_buffer_window=200` 字符为初始工程值，未做负载校准。
- **上下文信号接地范围**：`deletion_related`（epoch）与 `restricted_memory`（active conv-memory 计数，保守代理）今日已接地；`high_sensitivity` 为可插拔输入——尚无 conv 级敏感标志，未自动派生（不伪造信号）。
- **流式门禁只收窄 live 披露**：HOLD/BUFFER 不改变 durable ReleaseGate 的最终权威；durable 候选仍由 U5 gate（含本阶段可选检测层）判定。BUFFER 干净窗口 flush 后转 LIVE，其 prose 仍受 durable gate 兜底。
- **未新增 perf 校准**：本阶段不留易抖 perf 断言；检测层为纯 regex（快），judge 默认 no-op，流式 OFF 时零额外 DB 查询。

---

## 3. 关键设计决策与边界

### 3.1 检测是 policy 之后的加性补充（§17.4）

`_decide` 保持纯函数与 §17.4 顺序（channel/principal/purpose → 跨 conv/branch 泄露 → U1 policy 核心 → §17.6 epoch 比较）**完全不变**。`_detect_supplement` 在其后运行，语义严格单调：

- 仅当 base effect ∈ {ALLOW, REDACT} 才检测；DENY/NOT_FOUND 直接跳过（已被拒，无需 mask，也不浪费 judge 调用）。
- 只**追加** reason codes / field mask（去重保序），只把 ALLOW→REDACT；绝不把 DENY→ALLOW、绝不删除 policy 的 mask。
- 检测器与 judge 的 mask/reason **加性合并**到 policy 结果之上。

这保证「检测只补充、policy 决定」与「judge 非唯一防线」在代码层面不可违反。

### 3.2 detector_versions 诚实留痕

- 检测层 OFF：`entity_detector="none"`、`llm_judge="none"`（同 U5）。
- 检测层 ON：`entity_detector="entity-det-v1"`；`llm_judge` = judge 实际 `model_id`（no-op 回退/未配置时仍 `"none"`，live 时为模型 id）。
- gate fallback-u1：检测增量整体跳过，`entity_detector="none"`。

审计行因此能精确区分「检测器是否运行、judge 是否 live」，不伪造能力。

### 3.3 流式门禁守卫两条 live 面（§16.4）

裸流风险不止 WS `emit`：重连 resume 缓存（`_live_note_chunk` → `RUNTIME.live` → `_live_resume_frames`）会在刷新时回放累积 prose。控制器用同一 `allows_live(payload)` 谓词守卫**两处**，HOLD/BUFFER 未解析时 prose 既不进 WS 也不进 resume 缓存。非文本帧（start/finish 信封、tool 卡、permission）恒放行，保证 UI/turn 机制不被破坏；`full_text` 取自上游 `response_buffer`（与 emit 解耦），故 HOLD 不影响 durable gate 候选完整性。

### 3.4 模式选择与升级

`decide_stream_mode`：删除/高敏 → HOLD（最高优先）；受限记忆 → BUFFER；否则 LIVE。BUFFER 是**可升级**的过渡态：窗口扫描干净 → flush 缓冲 + 转 LIVE（后续 prose  live）；敏感 → 升级 HOLD（缓冲 prose 丢弃，永不展示）。LIVE/HOLD 为终态。`flush` 在 turn 收尾解析未达窗口的短回答，避免缓冲 prose 丢失。

---

## 4. 延后项（不在本阶段声称）

| # | 项 | 原因 / 归属 |
|---|---|---|
| 1 | live-LLM judge 准确率/召回率校准 | 需固定数据集 + 标注 + 真实 provider，属后续 Benchmark；本阶段只冻结工程契约 |
| 2 | `high_sensitivity` conv 级敏感标志自动派生 | 尚无该领域信号；今日为可插拔输入，不伪造 |
| 3 | `restricted_memory` 精确到「本 turn prompt 实际引入受限记忆」 | 今日用 active-memory 计数保守代理；精确投影需 context assembler 信号 |
| 4 | BUFFER 窗口阈值 / 分段扫描策略负载校准 | 初始 200 字符工程值；正式数值需固定硬件 + 真实负载 |
| 5 | 流式门禁在线灰度 + 指标（首-token 延迟、HOLD 命中率） | 默认 OFF；灰度与指标属上线运营，不在本阶段伪造 |
| 6 | 检测层 / 流式门禁的 §33 治理/性能门槛正式校准 | 需四基准套件 + 固定硬件，属独立 Benchmark 子阶段 |
