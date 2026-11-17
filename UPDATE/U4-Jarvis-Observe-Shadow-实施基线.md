# U4 Jarvis Observe Shadow — 实施基线

> 阶段：U4（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §10-11 / §15 / §33.3 / §34 > [Jarvis](./Jarvis升级方案.md) §10 / §14 > [GateMem](./Gatemen升级方案.md)  
> 前置：[U3 Wait、Checkpoint、Lease 与 Effect](./U3-Wait-Checkpoint-Lease-Effect-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| U4-a Trace adapter（§11.3-11.4, §11.6 头） | `mediation/adapter.py`：`collect_run` 从 Runtime Ledger 按 global_seq 重建事实、按 Run lineage + branch 聚合归属过滤；`collect_legacy` 无 Run 时回退 legacy 流。`_SAFE_PAYLOAD_KEYS` 白名单**只**放行元数据，reasoning/content/text/stdout/system_prompt 在源头丢弃；`redact_secrets` 剥离 sk-/Bearer/api_key/password/ghp_/JWT，保留 sha256 证据 digest。`TraceFact` 确定性归一化（kind/phase/status/risk_tags/source_refs/runtime_seq） | `tests/mediation/test_trace_projection.py`（**17 案**） |
| U4-a MediatorSession（§15.2, §15.5） | `mediation/session.py`：U4 **只**开 `shadow` 模式，非 shadow 抛 `ValueError`；按 (principal, lineage) 幂等一活跃会话；`close` 幂等；`advance_trace_cursor` 单调；emit session_opened/closed | `test_trace_projection.py::test_session_*` |
| U4-a TraceProjection / TraceFrame / EvidenceBundle + 授权收窄（§10.4-10.5, §11.5-11.7） | `mediation/projector.py`：每次投影经统一 `policy.evaluate`（conversation 资源，fail-closed 无角色默认 deny）；**level 由 POLICY 决定**（ALLOW→governed_detail / REDACT→summary / DENY→status 空投影），`_narrow_level` 单调收窄（下游绝不扩权）；`_scope` 按 conv+run+branch 防泄露；canonical `frame_hash`/`projection_hash` 重放幂等、trace_seq 单调；`freeze_evidence` 钉 `trace_cursor`、bundle_hash 幂等、redaction_manifest | `test_trace_projection.py`（rebuild/replay/narrowing/leak/cursor 全覆盖） |
| U4-b shadow 进度回答（§15.3, §15.5） | `mediation/answer.py`：**确定性、证据绑定**回答（`model_id="deterministic-shadow"`，无 live LLM）。`build_claims` 纯函数把白名单 frame 转成计数/状态事实 claim，每条引用 frame_ids + source_refs；无证据→显式 `UNKNOWN_ANSWER`、零 claim、confidence 0（绝不臆测）。grounding 校验 claim source ⊆ bundle.source_refs；`release_action="shadow"` 永不用户可见；按 (session, prompt_hash) 幂等 | `tests/mediation/test_shadow_answer.py`（**11 案**） |
| U4-b InteractionCheckpoint detector（§15.4, Jarvis §14） | `mediation/checkpoint.py`：三类触发（hard_governance / hard_engineering / soft_experience）。硬规则（§14.2）critical、score 1.0、**不被普通预算抑制**；软评分严格按 §14.3 权重 `S=clip(0.24F+0.18T+0.16A+0.22R+0.12Q+0.08C−0.15H,0,1)`，阈值 0.45/0.72、预算 3、冷却 180s、signature 去重（§14.4），抑制原因落库。A/C 无 U4 白名单信号→0（绝不臆造信号, INV-16）；`cross_scope_access_request` 无 U4 信号→延后 U7。U4 只 `detected`/`suppressed`，**绝不 presented、绝不阻塞**（无 RuntimeWaitState） | `tests/mediation/test_checkpoint_detector.py`（**17 案**） |
| U4-b shadow orchestrator | `mediation/shadow.py::observe_run`：open session→project_run（默认 governed_detail，仍受 policy 收窄）→answer→detect，全量记录、零展示、零阻塞；kill switch 关→None | `test_shadow_answer.py::test_observe_run_*` |
| U4-c groundedness 离线评测（§33.3, §34） | `mediation/eval.py`：`evaluate_corpus` 驱动 project→answer→detect（并 replay 一次验去重），度量 §33.3 五门槛；`build_default_corpus` 8 案标注语料（每硬规则 + 软高/软低 + clean，标签由构造已知）；`evaluate_run` 对真实 Run 测 groundedness；报告含 §34.3 式可复现 provenance（dataset_sha256 / model / policy / schema / metric 版本 / 确定性 seed / live_llm=False） | `tests/mediation/test_eval.py`（**11 案**） |
| U4-c 只读 Trace Inspector（§20.3） | `mediation/inspector.py`：session/projection/frame/bundle/checkpoint/utterance 纯读投影 + `get_overview`；`api/mediation_routes.py` 6 个只读端点；`main.py` 注册。**绝不触发管线、绝不 release**，utterance 恒 shadow | `tests/api/test_mediation_routes.py`（**8 案**） |
| Kill switch（§31.3） | `settings.mediator_shadow_enabled`（默认 True）。关闭时 session/projector/answer/detector/observe_run/eval 全链路 no-op（None），不触碰 legacy | `test_*_kill_switch_noops`（session/projector/answer/detector/observe 各案） |

---

## 2. 退出条件核对（系统总体设计 §30 U4）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| Trace 可从 Runtime facts 重建 | ✅ | `adapter.collect_run` 按 global_seq + lineage/branch 归属重建；标准 Run 产出 5 个白名单 frame（run_started/task_dispatched/progress…），`project_run` 落 TraceFrame。`test_trace_rebuilt_from_runtime_facts`、`test_eval.py::test_evaluate_run_grounding`（真实 Run groundedness 1.0） |
| 事件重放不重复 | ✅ | canonical frame_hash/projection_hash + bundle_hash + prompt_hash + checkpoint signature 全链路幂等：重投影 new_frames=0、同 projection_id；重答同 utterance_id、无 dup utterance_recorded；重检测同 checkpoint_id、无 dup checkpoint_detected、行数=唯一签名数。`test_replay_is_idempotent`、`test_answer_replay_is_idempotent`、`test_soft_dedup_updates_original`、`test_duplicate_rate_zero_on_replay`（duplicate_rate 0.0） |
| 无跨 Conversation/Branch 泄露 | ✅ | `_scope` 按 conv+run(+branch) 过滤后才建 frame；混入他 conv/他 branch 事实被丢弃；DENY fail-closed 空投影。`test_no_cross_conversation_leak`、`test_no_cross_branch_leak`、`test_policy_deny_yields_empty_projection`；adapter 源头丢弃 reasoning/credentials（`test_adapter_drops_reasoning_and_redacts_secrets`） |
| answer 不对用户展示，只有 shadow 评测 | ✅ | MediatorUtterance `release_action` 恒 `shadow`、`model_id="deterministic-shadow"`；session 只开 shadow（observe 抛错）；checkpoint 只 detected/suppressed、presented_at 恒 None、零 RuntimeWaitState；Inspector 只读不 release。`test_shadow_answer_grounded_and_recorded`、`test_utterances_endpoint_is_shadow_only`、`test_eval_is_shadow_only`、`test_observe_run_full_pipeline_is_shadow_only`、`test_session_rejects_non_shadow_mode` |

### 2.1 §33.3 Mediation 质量门槛（8 案标注语料实测）

| 指标 | 门槛 | 实测 | 达标 |
|---|---:|---:|:--:|
| 进度回答 evidence coverage | >= 99% | 1.0 | ✅ |
| unsupported factual claim | <= 0.5% | 0.0 | ✅ |
| critical checkpoint recall | >= 95% | 1.0 | ✅ |
| 非关键 checkpoint precision | >= 80% | 1.0 | ✅ |
| 重复 checkpoint | <= 1% | 0.0 | ✅ |

`all_met=True`。provenance：`dataset_sha256=sha256:ef57917c72213eae41d674bd5c5d59cd87dd660becc28ef081f71f15521abc7b`、`model_id=deterministic-shadow`、`policy_version=u1`、`event_schema_version=1`、`metric_impl_version=u4-c-groundedness-v1`、`random_seed=deterministic`、`live_llm=false`。

> 说明：U4 用**确定性 shadow 引擎 + 构造即知标签的合成语料**度量 groundedness 与 checkpoint precision/recall，诚实反映当前可测能力。完整人标 JarvisBench、intervention lift、用户回答→queued receipt p95（§33.3 末行）属 U6/U8，不在 U4 伪造。

---

## 3. 关键设计决策与边界

### 3.1 Shadow-only：observe 用户可见前必须接 Output Gate（§15.5）

U4 全部中介产物**只记录、不展示、不阻塞**：进度回答 `release_action=shadow`，checkpoint 只 `detected`/`suppressed`（无 `presented`、无 `RuntimeWaitState(wait_kind=mediator_checkpoint)`）。用户可见 observe 需 U5 ReleaseGate；阻塞式 checkpoint 需 U6 映射 durable WaitState。`observe_run` 是评测入口，不是 live 用户路径。

### 3.2 确定性、证据绑定的回答（§15.3, 竞赛诚实）

U4 回答引擎**无 live LLM**：`build_claims` 是纯函数，只陈述 frame 直接显示的计数/状态，每条 claim 引用 frame_ids + source_refs，且 source 必须 ⊆ 冻结 EvidenceBundle（trace_seq <= cursor）。无证据→显式 unknown、confidence 0，绝不把模型推断伪装成执行事实。这既满足 §15.3 mediator 不变量，也符合竞赛「真功能 vs 技能驱动」诚实边界。

### 3.3 level 由 POLICY 决定 + 单调收窄（§11.5, §10.5）

投影可见级别由统一 `policy.evaluate` 的 effect 决定（ALLOW/REDACT/DENY），**不由 mediator prompt 决定**；`_narrow_level(requested, ceiling)=min` 保证下游绝不扩权。DENY/NOT_FOUND fail-closed 为空投影（零 frame），绝不部分泄露。governed_detail 的 facts 仍受 `_SAFE_PAYLOAD_KEYS` 白名单 + secret redaction 约束。

### 3.4 硬规则不可抑制 + 软评分门禁（Jarvis §14.2-14.4）

硬治理/硬工程触发 critical、score 1.0，`detect` 中恒 `detected`，**忽略软预算/冷却**。软触发严格按文档权重与阈值，经 `_decide_soft`（below_threshold→budget_exhausted→cooldown→detected）门禁，同 signature 更新原 checkpoint（§14.4）。每个抑制原因落 `suppression_reason`。A（歧义）/C（上下文压力）无 U4 白名单信号→恒 0，绝不臆造（INV-16）。

### 3.5 旁路观测，不改业务行为（延续 U2/U3 哲学）

U4 中介机器**已建已测但不自动接入 live legacy 路径**：`observe_run`/eval 由测试与离线工具驱动，legacy 执行流零改动。mediation 表无强制 FK（conv_id/run_id 字符串为键，旧事实表仍权威）。kill switch 关闭即全链路 no-op。这是真正的非侵入 shadow。

### 3.6 权威边界（§6.2）

TraceProjection/TraceFrame/EvidenceBundle/InteractionCheckpoint/MediatorSession/MediatorUtterance 均由 MediationService（mediation 命名空间）权威写入；Jarvis **不**自建 Run/Lease/Wait/Effect 表。Inspector 只读，绝不反向改写；eval 是离线工具，**不**作为 live 写端点暴露。

### 3.7 延后项（明确不在 U4）

| 项 | 延后到 | 理由 |
|---|---|---|
| 用户可见 observe + ReleaseDecision | U5 | §15.5 observe 用户可见前必须接 Output Gate |
| 阻塞式 checkpoint（RuntimeWaitState 映射）+ GuidanceRequest/Response + 重启恢复 + 暂停/静音 | U6 | U4 只 detected/suppressed；§30 U6 才映射 durable WaitState |
| `cross_scope_access_request` 硬规则 + Intervention + Pre-effect Gate | U7 | 跨 scope 内容上游已过滤，U4 无此白名单信号；需更 rich Effect/approval 信号 |
| 完整人标 JarvisBench + intervention lift + receipt p95 | U8 | U4 用合成标注语料测 groundedness/precision/recall；live LLM judge 与规模化属 U8 |
| live LLM 进度回答 | U5+ | U4 确定性 shadow，避免无 Output Gate 时模型臆测外泄 |
| `mediation.checkpoint_presented` / `mediation.intervention_queued` 事件启用 | U6/U7 | EventSpec 已前向声明，U4 不 emit |

### 3.8 置信度派生规范（NodeVerdict P0-4 增补，2026-11-17）

`TraceFrameRow.confidence` 字段早已存在但 adapter 硬编码 `1.0`——「字段存在」≠「诚实标注」。本次把 NodeVerdict（MIT）`confidenceOf` / `evidenceConfidence` / `clamp[0.3,0.95]` 的量化规则**重写为 Python 纯函数** `polynoia/runtime/confidence.py`（零 SQLAlchemy/I/O），让每个 frame 的把握度**可计算、可审计、可呈现**，并与 Jarvis「事实/推断/未知」三态对齐。

**两态判据 = 有无执行证据，而非模型自评：**

| band | 判据 | confidence | 呈现 |
|---|---|---|---|
| `fact` | 有完整 source_ref（真实事件 + digest）**且**结果已闭合 | `1.0` | 实线 / 绿 |
| `inferred` | 有证据但结果未闭合 / 愈合边 / 样本不足 | `clamp[0.3, 0.95]`，**永不 1.0** | 虚线 / 琥珀 |
| `unknown` | 无 source_ref（无执行证据） | `0.0`（低于 inferred 地板） | 灰 / 不猜测 |

- **派生输入**：`source_ref_complete` / `closed` / `sample_count`（可选，窗口聚合用）。`evidence_confidence = closed/minSamples(3)` 线性打折，样本不足不硬猜。
- **未闭合折扣**：`effect_unknown`（lost contact）的**结果**未建立 → `0.6` inferred（reason `unclosed_outcome`）；其余已记录事件是事实 → `1.0`。
- **因果边**（P0-1 trace view 用）：`declared`（causation_event_id 显式父边）= fact `1.0` 实线；`gap_healed`（声明父缺失·愈合）= inferred `0.4` 虚线。**不引入 containment 启发式**（Polynoia 显式父边比 NodeVerdict 更强），**不定义从未产出的边类型**（NodeVerdict `out-of-order` 死代码是反面教材）。
- **规则版本化**：`CONFIDENCE_RULES_VERSION="confidence/v1"`，改规则必须 bump，避免口径静默漂移（detector_versions 纪律，U5）。
- **接线**：`mediation/adapter.py` 的 `_event_fact` / `_legacy_fact` 改调 `derive_frame_confidence(...)`（写入路径）；读路径（P0-1 inspector / trace_view）与 web 徽章 `lib/confidence.ts` 共用同一套 band→视觉映射（`band_for_confidence` 是精确逆映射）。
- **诚实边界**：inferred 上限 `0.95` 永不宣称确定；fact `1.0` 必须带 source_ref；unknown `0.0` ≠ inferred 地板 `0.3`（「测不到」≠「测了不合格」）；置信度是**派生量**不是模型自报，呈现层只渲染服务端已算出的值，不重新臆测。
- **测试**：`tests/runtime/test_confidence.py`（16，纯函数钉三态/clamp/样本折扣/边类型/版本/逆映射）+ `test_trace_projection.py::test_adapter_derives_confidence_from_closure`（lost-contact 0.6 vs completed 1.0）+ web `lib/confidence.test.ts`（7，band 逆映射/百分比封顶/视觉语言）。

---

## 4. 测试与回归

- 新增 U4 单测/集成（**64 案**）：
  - `tests/mediation/test_trace_projection.py`（17，U4-a）
  - `tests/mediation/test_shadow_answer.py`（11）+ `test_checkpoint_detector.py`（17）（U4-b，28）
  - `tests/mediation/test_eval.py`（11）+ `tests/api/test_mediation_routes.py`（8）（U4-c，19）
- U4 mediation 套件 + 路由复跑：**64 passed**（14.62s）。
- U4-b 共享面回归（events.py/models.py 改动）：`tests/runtime/ + tests/governance/ + tests/mediation/` = **265 passed**（74.22s）。
- U4-c 注册回归（main.py 增 mediation_router）：`tests/api/` 全量 = **481 passed, 1 failed**（320.09s）。唯一失败 `test_terminal.py::test_shell_starts_in_requested_cwd` 为**先前存在、与 U4 无关**的 terminal/zsh 环境偶发（pty 写入 `pwd; ls` 后 shell 未及时执行、只回显命令）；单独复跑确认非 U4 引入，8 个 mediation 路由案全过证明 app 构建正常。
- 新增/改动文件 ruff：**All checks passed!**（`models.py` 既有 UP037×3 / RUF002×1、`main.py` 既有 RUF100 均在 U4 新增行之外，未触碰；U4 新增 `except Exception:` 不带 noqa 以免新增 RUF100）。
- 已知**先前存在**、与 U4 无关的失败/环境偶发（U0-U3 已记录）：`test_tools.py::test_is_concurrent_safe_surfaces_as_readonly_hint`、`test_role_presets.py::test_hire_creates_contact_with_preset_prompt`（顺序偶发）、terminal/zsh 超时。勿以 `... | tail` 管道退出码误判全绿，应以 pytest 末行 summary 为准。

---

## 5. 新增/改动文件清单

新增：
- `polynoia/mediation/{adapter,session,projector}.py`（U4-a）
- `polynoia/mediation/{answer,checkpoint,shadow}.py`（U4-b）
- `polynoia/mediation/{eval,inspector}.py`（U4-c）
- `polynoia/api/mediation_routes.py`
- `tests/mediation/{__init__,conftest,test_trace_projection,test_shadow_answer,test_checkpoint_detector,test_eval}.py`
- `tests/api/test_mediation_routes.py`
- `UPDATE/U4-Jarvis-Observe-Shadow-实施基线.md`

改动（外科式）：
- `polynoia/storage/models.py`：追加 6 张 mediation 表（MediatorSessionRow / TraceProjectionRow / TraceFrameRow / EvidenceBundleRow / InteractionCheckpointRow / MediatorUtteranceRow，无强制 FK；frame 双唯一索引 run_seq + run_hash，checkpoint signature 唯一索引）。
- `polynoia/runtime/events.py`：增 mediation EventSpec（session_opened/closed、trace_projected、evidence_frozen、utterance_recorded、checkpoint_detected；前向声明 checkpoint_presented/intervention_queued）+ ID 前缀（ms_/proj_/trace_/evd_/icp_/mu_）。
- `polynoia/settings.py`：`mediator_shadow_enabled`（默认 True，总闸）。
- `polynoia/main.py`：注册 `mediation_router`（只读 Inspector）。
