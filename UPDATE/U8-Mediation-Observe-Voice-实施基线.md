# U8 Mediation（Observe / 进度问答 / live LLM / A·C 信号 / Voice 框架）— 实施基线

> 阶段：U8（系统总体设计 §30）的**中介与语音框架**部分  
> 状态：已完成（本部分退出条件全部满足）  
> 范围边界：U8 的 **Benchmark / 性能校准 / soak / 规模化实验**（§33–§34）属独立子阶段，见 §5 延后项，另行基线，不在本文声称完成。  
> 上位规范：[系统总体设计](./系统总体设计.md) §15.3 / §15.5 / §20.4 / §22 / §31.3 / §33.3 > [Jarvis](./Jarvis升级方案.md) §22（语音）/ §23（API） > [OpenRath](./OpenRath升级方案.md)（ReleaseGate / Effect）  
> 前置：[U4 Observe/Shadow](./U4-Jarvis-Observe-Shadow-实施基线.md)、[U6 Checkpoint](./U6-Jarvis-Checkpoint-实施基线.md)、[U7 Intervention/Pre-effect Gate](./U7-Intervention-Pre-effect-Gate-实施基线.md)、[U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 0. 阶段定位

U8 中介部分把 U4 的「shadow 投影」推进到「**受控可见的进度问答**」，并补齐三件事：

1. **observe 模式落地**：mediator session 可开 `observe`（仅进度问答，不含 checkpoint/intervention/voice），回答经 **ReleaseGate** 受控发布，证据绑定（INV-16），无证据即明示「未知」，绝不臆测。
2. **可插拔 live LLM 回答**：默认确定性合成（`deterministic-shadow`），opt-in 切到 OpenAI 兼容 LLM；失败/空/未配置一律**确定性回退**，grounding 指标只对确定性 claims 计量（诚实边界）。
3. **Voice 框架**：可替换 ASR/VAD/TTS 适配器 + barge-in + 文本回退 + 音频 retention/deletion + 高风险语音操作屏幕确认。**无真实音频 provider**，默认 OFF，文本回退诚实标注。

同阶段把 U6 遗留的 **A（ambiguity）/ C（context pressure）软信号**接地，使 `budget_exhausted` 抑制分支**端到端可达**（此前仅纯单元可触发）。

**核心边界不变：语音是可替换 I/O，不是事实层；已回答 ≠ 已应用（U7 语义保留）。** 关闭 Voice 不影响文本中介；关闭 observe 回退 shadow；关闭 live LLM 回退确定性合成。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| A/C 软信号接地 + budget_exhausted 端到端可达（§14.4, U6 延后项） | `mediation/checkpoint.py`：`a_ambiguity` 由非陈旧 lane 数接地（≥2 lane→用户必须选，绝不广播）、`C` 由 compaction/invalidation 体量接地（含死区，单次失效不触发）；`_soft_score`→`_decide_soft` 在主动预算耗尽时返回 `suppressed/budget_exhausted`。`mediation/eval.py`：`evaluate_u8_soft_signals`（`U8_METRIC_IMPL_VERSION="u8-soft-signals-v1"`） seeding 旧软触发填满预算后证明 A>0、C>0、reason==budget_exhausted | `tests/mediation/test_soft_signals_u8.py`（11 案：ambiguity 随 lane 上升/忽略非 dispatch 帧、context_pressure 死区/compaction 接地、normal run 信号为 0、repeat_fail 不变、budget_exhausted 端到端、eval provenance offline） |
| observe 模式 + ReleaseGate 受控发布（§15.5, §17） | `mediation/observe.py`：`ObserveGateway.answer` 仅当 `mediator_observe_enabled` 且 `mode∈{observe,assist,voice}` 才 `can_release`；`freeze_evidence`→`build_claims`→composer→`grounding_metrics`→`prompt_hash`→`_record`（按 session+prompt_hash+kind 幂等去重）；发布经 `RELEASE_GATE.evaluate(channel="mediator_utterance", session=...)` 加入调用方事务，`release_action=decision.action`，`_RELEASED_ACTIONS={allow,redact}`；shadow/deny 不暴露正文 | `tests/mediation/test_observe_u8.py`（13 案：observe/assist 发布、shadow 仅记录 content=None、observe 关闭回退 shadow、kill-switch no-op、deny 无返回、redact 返回脱敏、无证据 unknown、cursor 钉住 claims、replay 幂等、注入 composer、绝不 block/present） |
| 证据绑定 + 无证据明示未知（§15.3, INV-16） | `mediation/answer.py`：`build_claims(frames)` 只引用 `trace_seq<=bundle cursor` 的 TraceFrame；`compose_answer` 无 claims→`UNKNOWN_ANSWER="No execution evidence is available yet."`；`composer.grounding_metrics(claims,bundle)`→(coverage, unsupported) 确定性计量 | `test_observe_u8.py::test_no_evidence_*`/`test_cursor_pins_claims`；`test_composer_u8.py` grounding 案 |
| 可插拔 live LLM 合成 + 确定性回退（§15.3） | `mediation/composer.py`：`AnswerComposer` Protocol；`DeterministicComposer`（默认，`model_id="deterministic-shadow"`, `live_llm=False`）；`LLMComposer`（opt-in，可注入 `Transport`，OpenAI 兼容 `/chat/completions`，temperature=0，`_build_prompt` 约束「ONLY grounded facts」）；失败/空/异常→确定性回退 `fallback_reason="llm_unavailable"`；`select_composer` 需 `mediator_live_llm_enabled` AND `openai_api_key`；`llm_endpoint_configured()` | `tests/mediation/test_composer_u8.py`（13 案：确定性 join/空 unknown、grounding full/unsupported/no-claims、LLM live 成功/空回退/None 回退/异常回退/prompt 约束、select_composer disabled/unconfigured/enabled-configured） |
| §20.4 session create/current + utterances 进度问答 API | `api/mediation_routes.py`：`POST /api/conversations/{conv_id}/mediator-sessions`（`SessionCreateBody` mode 默认 shadow，extra=forbid；ValueError→400，None→409）、`GET .../mediator-sessions/current`（run_id→get_active，否则按 conv+HUMAN 取最新 active，None→404）、`GET /api/mediator-sessions/{id}/trace`、`POST .../utterances`（`UtteranceCreateBody` question≤2000；`_user_action` 拒 MCP；OBSERVE.answer；404/409 映射；shadow/deny content=None）、`GET .../utterances`（`released_only` 默认 True 只暴露 allow/redact，after 游标，shadow 永不暴露） | `tests/api/test_mediation_routes_u8.py`（22 案：create+current/幂等/默认 shadow/非法 mode 400/voice·observe 关闭 400/MCP 403/extra 422/current 无 session 404/trace/utterance observe 发布·shadow 无正文·幂等·未知 404·MCP 403·paused 409·extra 422/list released-only·隐藏 shadow·after 游标·未知 404） |
| session mode 校验升级（§15.5，U4 契约推进） | `mediation/session.py` 经 `SESSIONS.open` 校验 mode：bogus→ValueError；observe 需 `mediator_observe_enabled`、voice 需 `mediator_voice_enabled`，否则 ValueError。U4「observe 一律拒绝」契约由 U8 显式推进为「observe 受 flag 门控接受」 | `tests/mediation/test_trace_projection.py::test_session_mode_validation`（bogus 拒/observe 接受/observe·voice 受 flag 门控） |
| Voice 框架：可插拔 ASR/VAD/TTS（§22.4） | `mediation/speech.py`：`ASRAdapter`/`TurnDetector`/`TTSAdapter` Protocol；`TextFallbackASR`（chunk 按 UTF-8 文本解码，**诚实标注非真实音频**）、`SemanticTurnDetector`（保守，finalize 前 end_of_turn=False）、`TextFallbackTTS`（spoken 列表，interrupted 后丢弃）；`SpeechGateway(asr_factory,vad_factory,tts_factory)` 全可注入 | `tests/mediation/test_speech_u8.py`（19 案，含 adapters injectable） |
| Voice barge-in + 文本回退（§22.2） | `SpeechGateway.barge_in` **只** `tts.interrupt()`，**绝不**停 worker；`submit_text` 文本回退；`final_utterance` progress→`OBSERVE.answer`→`sanitize_for_speech`→`tts.synthesize`；`VOICE_MODEL_ID="voice-text-fallback"` | `test_barge_in_stops_tts_not_worker`、`test_text_fallback_progress_answered_and_spoken`、`test_voice_off_leaves_text_intact` |
| Voice 安全：屏幕确认 + 低置信护栏 + 无音频留存 + 脱敏（§22.3） | `classify_command`：删除/覆盖/force push/rm -rf→`HIGH_RISK`，pause→`PAUSE_WORKER`，cancel→`CANCEL`，否则 `PROGRESS_QUERY`；`_WORKER_CONTROL={PAUSE_WORKER,CANCEL,HIGH_RISK}` 一律 `needs_screen_confirmation`+`new_id("voice_confirmation")`，**语音绝不自动审批**；`confirm_command` owner-only（PermissionError）；`confidence<0.6`（`LOW_CONFIDENCE_THRESHOLD`）或空 transcript→不生成 guidance；`push_audio` **不留存原始音频**，`purge` 清理；`sanitize_for_speech` 掩 secret（sk-/Bearer/password·secret·api_key·token=）→`[redacted]`、全路径→`[path]` | `test_high_risk_needs_screen_confirmation`、`test_pause_needs_confirmation`、`test_confirm_owner_only`、`test_low_confidence_no_guidance`、`test_empty_transcript_no_guidance`、`test_push_audio_no_retention_and_purge`、`test_sanitize_secrets_paths`、`test_tts_sanitizes_released_answer` |
| Voice 默认 OFF + 受 flag/mode 门控（§31.3） | `SpeechGateway.start` 需 `mediator_voice_enabled` AND session mode==voice AND active；`runtime/events.py` 增 `ID_PREFIXES["voice_confirmation"]="vc_"`（`id_kind` 反查唯一安全） | `test_start_requires_voice_enabled`、`test_start_requires_voice_mode`、`test_require_active_session`；`tests/runtime/test_events.py`（ID_PREFIXES 迭代加性安全） |
| Kill switches（§31.3） | `settings.mediator_observe_enabled=True`（关→observe 回退 shadow）、`mediator_live_llm_enabled=False`（关→确定性合成）、`mediator_voice_enabled=False`（关→Voice 整体 no-op，文本中介不受影响）；`mediator_llm_model="gpt-4o-mini"` | observe/composer/speech 各自 kill-switch 案 |

---

## 2. 退出条件核对（系统总体设计 §30 U8，本部分）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 关闭 Voice 不影响文本中介 | ✅ | `mediator_voice_enabled=False` 时 `SpeechGateway.start` 拒绝、`final_utterance` no-op；observe/assist 文本路径与 Voice 完全解耦（`test_voice_off_leaves_text_intact`、`test_start_requires_voice_enabled`）。文本中介回归零改动通过 |
| 高风险语音操作有屏幕确认 | ✅ | `_WORKER_CONTROL`（HIGH_RISK/PAUSE_WORKER/CANCEL）一律 `needs_screen_confirmation`，mint `vc_` 确认 id，`confirm_command` owner-only 才记录 approved；语音本身永不自动审批（`test_high_risk_needs_screen_confirmation`/`test_pause_needs_confirmation`/`test_confirm_owner_only`） |
| 进度回答证据绑定、无臆测（§15.3, INV-16） | ✅ | claims 只引用 `trace_seq<=cursor` 的帧；无证据→`UNKNOWN_ANSWER`；发布前经 ReleaseGate，deny/shadow 不暴露正文（observe 13 案 + composer grounding 案） |
| benchmark artifact SHA 完整 | ⏸ 延后 #5 | 属 Benchmark 子阶段（§34），本部分不声称 |
| 可靠性/治理/效用/交互指标同时报告 | ⏸ 延后 #5 | 四基准套件 + 标注 + 校准属 #5；本部分仅给出确定性 grounding 工程实测（§2.1） |

### 2.1 §33.3 Mediation 门槛 — 本部分可诚实计量的子集

| 指标 | 门槛 | 本部分实测 | 达标 |
|---|---:|---|:--:|
| 进度回答 evidence coverage | >= 99% | 确定性 claims 对冻结证据 bundle **coverage=1.0**（full-coverage 案，`grounding_metrics`） | ✅（合成） |
| unsupported factual claim | <= 0.5% | 确定性合成 **unsupported=0**（claims 全部由帧接地；unsupported 案证明计量器能识别越界引用） | ✅（合成） |

> **诚实边界**：上述 coverage/unsupported 是对**确定性 claims**（`build_claims`/`compose_answer`）在本地合成证据上的工程计量，**不是**对 live LLM 散文的 groundedness 评分，也不是固定硬件/真实负载/人工标注的校准。LLM 散文的 groundedness、critical checkpoint recall、非关键 precision、重复 checkpoint、用户回答→queued receipt p95 等**完整 §33.3 门槛属 #5 Benchmark**（需四基准套件 + 标注机制 + 固定硬件校准），本部分不声称达标。

---

## 3. 关键设计决策与边界

### 3.1 observe 是「受控可见」，不是「自由发布」（§15.5 + §17）

`ObserveGateway.answer` 的 `can_release` 双门：`mediator_observe_enabled` AND `mode∈{observe,assist,voice}`。即便 can_release，仍须一条 **ReleaseGate 决策**（`channel="mediator_utterance"`，`session=` 加入调用方事务）才暴露正文：`allow`/`redact`→released（redact 用 `decision.redacted_content`），`deny`→不返回正文。shadow 模式只记录投影、`content=None`，`GET .../utterances` 的 `released_only` 默认 True 使 shadow **永不**经列表暴露。本地 human 经 `conv_membership_roles` 获 CONVERSATION owner→gate ALLOW，这是受控灰度的最小可见路径，不是 fail-open。

### 3.2 证据绑定优先于流畅（§15.3, INV-16）

回答的事实层是 `build_claims(frames)`：每条 claim 携带 `source_refs`，只引用 `trace_seq<=bundle cursor` 的 TraceFrame。`compose_answer` 无 claims→`UNKNOWN_ANSWER`，**绝不**用模型常识补洞。`grounding_metrics` 确定性计量 coverage/unsupported，作为发布前的事实门。live LLM 只在确定性 claims 之上做表述合成，`_build_prompt` 显式约束「ONLY grounded facts」。

### 3.3 可插拔合成 + 确定性回退（§15.3）

`AnswerComposer` Protocol 解耦合成策略。`select_composer` 仅当 `mediator_live_llm_enabled` AND `llm_endpoint_configured()`（有 `openai_api_key`）才返回 `LLMComposer`，否则 `DeterministicComposer`。`LLMComposer` 注入 `Transport`（默认 httpx OpenAI 兼容），**失败/空/异常一律回退确定性**并记 `fallback_reason="llm_unavailable"`——live LLM 是增强不是依赖，关掉或挂掉都不破坏进度问答。`model_id`/`live_llm`/`fallback_reason` 随回答投影，调用方可审计实际合成路径。

### 3.4 Voice 是可替换 I/O，不是事实层（§22.1）

管线 `Mic→ASR→semantic end-of-turn/barge-in→text UserUtterance→Mediator(OBSERVE)→text MediatorUtterance→TTS→Speaker`。ASR/VAD/TTS 全是 Protocol + 工厂注入，真实 provider 可替换。**当前无真实音频 provider**：`TextFallbackASR` 把 chunk 当 UTF-8 文本（诚实标注），`TextFallbackTTS` 捕获文本到 spoken 列表。安全不变量（barge-in 只停 TTS、屏幕确认、低置信护栏、无留存、脱敏）**与适配器无关**，换真实 provider 后仍由 `SpeechGateway` 强制。

### 3.5 barge-in 只停播报，不停 worker（§22.2）

`barge_in` 仅 `tts.interrupt()`。停 worker 是显式命令（`PAUSE_WORKER`/`CANCEL`/`HIGH_RISK`），且必须经**屏幕确认**（`needs_screen_confirmation` + `confirm_command` owner-only）。语音不是强身份因子，绝不自动审批高风险操作。

### 3.6 音频留存与脱敏（§22.3）

`push_audio` **不保存原始音频**（默认无留存），`purge` 清理状态。`sanitize_for_speech` 在 TTS 前掩 secret（`sk-`/`Bearer`/`password|secret|api_key|token=`）→`[redacted]`、unix/win 全路径→`[path]`，普通文本保留。低置信（<0.6）或空 transcript 不生成 guidance。transcript 经文本中介路径，遵守 GateMem 与删除链。

### 3.7 A/C 软信号接地，budget_exhausted 端到端可达（§14.4，U6 延后项闭合）

U6 的 `budget_exhausted` 抑制分支此前仅纯 `_decide_soft` 单元可触发（A/C 未接地→软分恒低→预算永不耗尽）。U8 把 **A** 接地到非陈旧 lane 数（≥2→歧义上升，用户必须选）、**C** 接地到 compaction/invalidation 体量（含死区，单次失效不触发），使主动预算在真实多 lane/高体量场景下可被填满，`_decide_soft` 端到端返回 `suppressed/budget_exhausted`。`evaluate_u8_soft_signals` 以 offline provenance 冻结该可达性（`U8_METRIC_IMPL_VERSION="u8-soft-signals-v1"`）。

### 3.8 权威边界（§6.2）

observe 回答的唯一写者是 `mediation/observe.py`（`_record` 经 EventStore append + ReleaseGate 决策）；ReleaseDecision 由 Governance 权威写（`RELEASE_GATE.evaluate(session=...)`）；证据 bundle 由 Projector 权威冻结（`freeze_evidence`）；Voice 确认 id 经 `new_id("voice_confirmation")`，`SpeechGateway` 不直接写 mediation 事实行，只调 `OBSERVE.answer` 与 tts。mediation 表无强制 FK。

### 3.9 诚实边界汇总

- **无真实音频 provider**：Voice 是文本回退框架，`TextFallbackASR`/`TextFallbackTTS` 不处理真实音频波形；真实 ASR/VAD/TTS 接入属后续。
- **LLM 散文 groundedness 未评分**：§33.3 的 coverage/unsupported 只对确定性 claims 计量；live LLM 散文的 groundedness 需 #5 的 judge + 标注，本部分不声称。
- **完整 §33.3 / §34 基准未跑**：四基准套件、intervention lift、receipt p95 校准、soak、多模型/多 worker/多 mediator 实验属 #5。
- **observe 灰度最小路径**：本地 human owner→gate ALLOW 是受控可见的最小证明，不是生产多租户灰度校准。

---

## 4. 测试与回归

| 套件 | 案数 | 结果 |
|---|---:|---|
| `tests/mediation/test_soft_signals_u8.py`（A/C 接地 + budget_exhausted 端到端 + eval provenance） | 11 | ✅ |
| `tests/mediation/test_composer_u8.py`（确定性/LLM 合成 + grounding 计量 + select_composer 门控） | 13 | ✅ |
| `tests/mediation/test_observe_u8.py`（observe/assist/shadow 发布 + ReleaseGate + 证据绑定 + 幂等） | 13 | ✅ |
| `tests/mediation/test_speech_u8.py`（Voice 框架 + barge-in + 屏幕确认 + 低置信 + 无留存 + 脱敏） | 19 | ✅ |
| `tests/api/test_mediation_routes_u8.py`（§20.4 session/utterances 读写面 + UI-only 边界） | 22 | ✅ |
| **U8 中介部分新增合计** | **78** | ✅ |

回归（均看 pytest 最终汇总，不以 `| tail` 退出码为准；长套件分块前台跑）：

- **受影响套件合跑**：mediation **193** + runtime/mcp/governance **496** + mediation/intervention API 路由（`test_mediation_routes` + `_u6` + `_u8` + `test_intervention_routes_u7`）**55** = **744 passed**。U4/U6/U7 全部断言零改动通过（含 U4 `test_session_mode_validation` 的契约推进案）。
- **全量后端套件**（分块前台跑，均看最终汇总）：

| 分块 | 结果 |
|---|---|
| adapters | 135 passed, 7 skipped |
| api | 544 passed |
| cli/context/domain/installers/orchestrator/research/sandbox/skills/storage/transport + 根级（credentials/skills/tool_policy） | 425 passed, 1 skipped |
| mediation | 193 passed |
| runtime/mcp/governance | 496 passed |
| **合计** | **1793 passed, 8 skipped, 0 failed** |

> 本轮已知环境性 flaky（terminal/zsh 超时 `test_shell_starts_in_requested_cwd`、is_concurrent_safe、hire preset 顺序敏感）**均未复现**。U8 中介部分改动**零回归**。

Lint：新增/改动文件（composer / observe / speech / mediation_routes / events / settings / eval / checkpoint）`ruff check` **全绿（All checks passed）**。本阶段顺带清掉新代码自带的 4 处告警（composer 两处 unused `noqa: BLE001`、eval `B007` 未用循环变量、observe `F401` 未用 `Any` 导入）；仓库既有 N806/N818/UP037 容忍约定不在本阶段新修。

---

## 5. 延后项（明确不在本部分）

| 项 | 延后到 | 理由 |
|---|---|---|
| 四基准套件（GateMem / Polynoia-GovBench / Runtime Recovery / JarvisBench）+ artifact SHA | **#5 U8 Benchmark** | §34 评测矩阵 + 复现清单，需独立数据集与标注 |
| intervention lift 基准 + 人工标注 | **#5** | 需四基准套件与标注机制（§33.3） |
| 完整 §33.3 门槛（critical recall / 非关键 precision / 重复 checkpoint / receipt p95）+ 固定硬件性能校准 + soak | **#5** | 本部分 coverage/unsupported 为确定性合成工程实测（§2.1 诚实边界） |
| 多模型 / 多 worker / 多 mediator 实验 + 系统消融（§34.2） | **#5** | 规模化实验属 Benchmark 子阶段 |
| 真实音频 provider（ASR/VAD/TTS 波形处理） | 后续 | 本版为可插拔框架 + 文本回退，安全不变量已冻结（§3.4/§3.9） |
| 前端中介 / checkpoint / intervention 面板 | **#6** | API 投影（session/utterances/applied/receipt/interventions）已就位 |
| 流式首-token 前门禁 + 确定性实体检测器 + LLM judge 补充 | **#7** | 增强项，非 U8 中介退出条件 |
| safe_point / pre_effect 注入模式交付端点 | 后续 | U7 只交付 next_turn；版本严格栅栏与模式字段已就位 |
| `POST /api/interventions/{id}/retry`（§20.4 列出） | 后续（U7 范围） | 当前 interventions 路由有 cancel 无 retry；failed 永不自动重试（U7 §3.4），显式 retry 端点待后续 |