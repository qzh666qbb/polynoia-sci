# U6 Jarvis Checkpoint — 实施基线

> 阶段：U6（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §14 / §15.4-15.5 / §16 / §17.2 / §19.2 / §20.4 / §21.4-21.7 / §33.3 > [Jarvis](./Jarvis升级方案.md) §10.5-10.6 / §23 > [OpenRath](./OpenRath升级方案.md)（WaitState）  
> 前置：[U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)、[U4 Jarvis Observe Shadow](./U4-Jarvis-Observe-Shadow-实施基线.md)、[U3 Wait/Checkpoint/Lease/Effect](./U3-Wait-Checkpoint-Lease-Effect-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 0. 阶段定位

U6 是中介从「shadow 记录」走向「assist 交互」的转折点。U4 的 InteractionCheckpoint 只 `detected`/`suppressed`，永不呈现、永不阻塞；U6 起，中介可在 **assist 会话**里把一张经 Output ReleaseGate 门禁的卡片呈现给用户，对「需要决定」的检查点映射一条 durable `RuntimeWaitState(wait_kind=mediator_checkpoint)` 阻塞 Run，并接受结构化 `GuidanceResponse` 解除等待。

**核心边界：已回答 ≠ 已应用。** U6 只到「用户回答了」（`GuidanceResponse` accepted、wait answered），**绝不**声称 worker 的当前动作已改变。把 guidance 真正注入执行是 U7 的 typed Intervention。故 U6 所有卡片/回执的 `applied` 恒 `False`（§16.3 / §21.5）。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| U6-a GuidanceRequest/Response 表 + 事件 + flags（§16, §19.1） | `storage/models.py`：`GuidanceRequestRow`/`GuidanceResponseRow`（`ux_guidance_responses_request_client` 唯一索引保幂等）、`MediatorSessionRow.muted`；`runtime/events.py`：`guidance` 命名空间归 `Owner.MEDIATION`，`guidance.requested`/`guidance.responded` 等 6 规格 + `greq_`/`gres_` 前缀，`checkpoint_resolved` 增 `reason`；`settings.mediator_checkpoint_enabled`（默认 True） | `tests/runtime/test_events.py`（guidance 命名空间）、`test_checkpoint_policy_u6.py` |
| U6-a checkpoint 策略升级（§14.4） | `mediation/checkpoint.py`：`_decide_soft` 增 `muted`/`pending_count`；`_MAX_PENDING=1`、`_SAME_SIGNATURE_COOLDOWN=600`；抑制原因 `user_muted`/`already_pending`/`duplicate_signature`/`budget_exhausted`/`cooldown`/`below_threshold`；硬规则永不进软抑制路径 | `test_checkpoint_policy_u6.py`（**12 案**：6+3 纯函数 + 3 集成） |
| U6-b session pause/resume/mute（§17.1, §21.6） | `mediation/session.py`：`pause`/`resume`/`close`/`mute` 幂等状态机 + `mediation.session_*` 事件；`open` 支持 `assist` 模式（observe/voice 仍拒，§15.5） | `test_guidance_u6.py`、`test_mediation_routes_u6.py` |
| U6-b checkpoint 呈现 + 阻塞（§15.5, §17.2, §19.2） | `mediation/guidance.py`：`GuidanceManager.present_checkpoint` 唯一呈现写者——需 assist+active；经 `RELEASE_GATE.evaluate(channel=mediator_utterance)`；生成确定性 `GuidanceRequest` + `checkpoint_prompt` utterance；`do_block=is_critical` 时 `WAITS._create_in_session` 映射阻塞 wait；仅提示不阻塞；run_terminal/branch_stale/already_pending/policy_denied 抑制；kill switch no-op | `test_guidance_u6.py`（**26 案**） |
| U6-b GuidanceResponse 生命周期（§16.1-16.2, §23.6） | `guidance.respond`：principal 鉴权 → `normalize_response`（single/multi/free_text/confirm）→ `client_request_id` 幂等（同 key 同 payload 返原结果，异 payload 409）→ 删除 epoch staleness 校验 → `GuidanceResponseRow(accepted)` + `WAITS._resolve_in_session(answered)` 同事务 → presented→answered；`dismiss`/`snooze`/lazy-expiry durable 终态；**永不 applied** | `test_guidance_u6.py`（respond/dismiss/snooze/expiry 案） |
| U6-c pending checkpoint 重启恢复（§21.7, §23.4） | `guidance.recover_pending(run_id=None)`：遍历 presented 卡片，Run 终态/TTL 过期/Run 消失 → wait `expired` + 卡片 `expired` + emit `checkpoint_resolved(reason=restart_recovery)`；仍有效则 kept；幂等、可scoped、**绝不自行 resume Run** | `test_guidance_u6c.py`（**7 恢复案**） |
| U6-c checkpoint card（已回答≠已应用，§21.4-21.5） | `guidance.get_checkpoint_card`：投影 checkpoint+request+wait+`answered`(状态)+`applied=False`+receipt，供 UI/API 明确区分两态 | `test_guidance_u6c.py`（**4 卡片案**） |
| U6-c precision/critical recall 标注（§14.4, §33.3） | `mediation/eval.py`：`evaluate_u6_policy` 离线确定性评测 5 场景（muted/pending/fatigue/duplicate/allowed），在抑制压力下测 `critical_recall`（硬门恒 1.0）、`soft_suppression_precision`、`duplicate_prompt_rate` + 抑制原因分布 + provenance；U4 评测函数零改动 | `test_guidance_u6c.py`（**5 评测案**） |
| U6-c §20.4 写 API（§23.1/§23.4/§23.6） | `api/mediation_routes.py`：session `pause`/`resume`/`close` + `PATCH`(mute)；checkpoint `GET list`/`GET card`/`POST responses`/`dismiss`/`snooze`；`_user_action` 拒 MCP 回调身份；principal=本地 human；`GuidanceConflictError→409`/`PermissionError→403`/`ValueError→400`/未知→404；**不暴露 present 写端点**（§23.5 用户不能构造 guidance） | `test_mediation_routes_u6.py`（**19 案**） |

---

## 2. 退出条件核对（系统总体设计 §30 U6）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 重复提示率达标 | ✅ | `evaluate_u6_policy` 实测 `duplicate_prompt_rate=0.0 <= 1%`（§33.3）；replay 二次 detect 按 signature 去重不新增行（`test_u6_policy_no_duplicate_checkpoint_rows` 断言全库 rows==distinct signatures）；`duplicate_signature` 同签名 600s 冷却（`test_soft_duplicate_signature_within_cooldown`/`_after_cooldown`）；snooze 后同签名再问被抑制（`test_snooze_dismisses_and_dedups_signature`） |
| 硬治理 checkpoint 不被预算抑制 | ✅ | `evaluate_u6_policy` 在 mute/pending/fatigue/dedup 四重压力下 `critical_recall=1.0`、`hard_suppressed_count=0`（`test_u6_policy_gates_met`/`_hard_recall_per_scenario` 逐场景断言 `hard_detected==hard_expected`、`hard_suppressed==∅`）；硬规则不进软抑制路径（`test_hard_governance_survives_mute_pending_and_budget`）；呈现层第二 critical 门不被 `already_pending` 抑制（`test_present_already_pending_suppresses_soft_not_critical`） |
| UI 明确区分「已回答」和「已应用」 | ✅ | 卡片 `answered` 取自检查点状态、`applied` 恒 `False`（`test_card_answered_is_not_applied`/`test_card_presented_critical_has_request_and_wait`）；API `responses`/`dismiss`/`snooze` 回执均 `applied=False`（`test_respond_answers_resolves_wait_not_applied` 等）；`respond` 永不 emit `intervention_queued`（`test_respond_answers_resolves_wait_and_never_applies` 断言计数 0）；§16.3/§21.5 在代码与回执双层冻结 |
| 用户可暂停/静音 mediator | ✅ | session `pause`/`resume`/`close` + `PATCH {muted}` 端点（`test_pause_resume_close`/`test_mute_via_patch`）；pause 只控中介观察、**不改 RuntimeRun**（`test_pause_does_not_change_run`，§20.4）；mute 抑制主动软检查点但保留强制硬门（`test_muted_suppresses_soft_but_not_hard_governance`，§21.6）；closed 会话再 pause→409、版本不符→409 |

### 2.1 §33.3 Mediation 质量门

| 指标 | 初始门槛 | U6 实测/状态 | 达标 |
|---|---:|---|:--:|
| critical checkpoint recall | >= 95% | `evaluate_u6_policy` 抑制压力下 **1.0**（硬门全触发、零抑制） | ✅ |
| 非关键 checkpoint precision | >= 80% | 软抑制 precision **1.0**（4/4 抑制场景均按标签应抑制） | ✅ |
| 重复 checkpoint | <= 1% | `duplicate_prompt_rate` **0.0**（signature 去重 + replay 零重复行） | ✅ |
| 进度回答 evidence coverage | >= 99% | U4 已落地并达标（`evaluate_corpus`），U6 零改动 | ✅（U4） |
| unsupported factual claim | <= 0.5% | U4 已落地并达标，U6 零改动 | ✅（U4） |
| 用户回答到 queued receipt p95 | <= 500 ms | **属 U7**：queued/applied receipt 是 Intervention；U6 只产 `answered` receipt，不 queue（见 §5） | ⏳ U7 |

> 诚实边界（延续 §33 头「首轮工程目标，不是当前能力声明」）：recall/precision/duplicate 为**确定性合成语料**离线实测（标签由构造已知，无 live LLM、无真实 Run），不是人工标注 JarvisBench 上的能力声明。完整标注基准 + intervention lift 属 U6/U8（`eval.py` 头注）。`budget_exhausted` 分支在当前 U4 信号白名单下端到端不可达（见 §3.4），由纯函数单测隔离覆盖。

---

## 3. 关键设计决策与边界

### 3.1 已回答 ≠ 已应用（§16.3 / §21.5，U6 核心边界）

`RespondResult.applied` 与卡片 `applied` 恒 `False`。`respond` 只把 `GuidanceResponse` 落 `accepted`、把 wait 解 `answered`、把卡片移 `answered`，并 emit `guidance.responded` + `checkpoint_resolved(answered, guidance_accepted)`——**绝不** emit `intervention_queued`、绝不改 worker 执行。把 guidance 注入下一安全轮次是 U7 typed Intervention 的职责。UI 据此区分「已回答」（用户给了决定）与「已应用」（worker 动作真的变了），后者 U6 永不声称。

### 3.2 检查点 + WaitState 原子映射（§19.2，SQLite 单写者）

「需要决定」的检查点在**同一事务**内：写 `GuidanceRequest` + `checkpoint_prompt` utterance + `WAITS._create_in_session(wait_kind=mediator_checkpoint, source=interaction_checkpoint, resume_strategy=same_attempt)` + 卡片 presented + 事件。`_create_in_session`/`_resolve_in_session`/`RELEASE_GATE.evaluate(session=...)`/`EventStore.append(session,...)` 全部**加入调用方事务**（不自开 `_op`/锁/commit），避免外层 flush 持锁时嵌套独立写事务死锁（延续 U5 §3.5 工程修正）。「仅提示」检查点不建 wait、Run 不阻塞（§19.2）。

### 3.3 assist 模式 + Output ReleaseGate（§15.5）

呈现需 assist+active 会话；shadow 会话调用 `present_checkpoint` 直接 raise（U4 shadow 永不呈现）。呈现前经 `RELEASE_GATE.evaluate(channel=mediator_utterance)`，未放行 → `policy_denied` 抑制、卡片绝不呈现、Run 绝不阻塞。本地 owner 恒过门（§17.3），`policy_denied` 由故障注入案冻结（`test_present_policy_denied_suppressed`）。kill switch `mediator_checkpoint_enabled=0` 使 present no-op，但 respond/dismiss/snooze 仍解 durable wait（不丢已呈现卡片）。

### 3.4 抑制策略与疲劳校准发现（§14.3-14.4，诚实记录）

`_decide_soft` 顺序：below_threshold → user_muted → 同签名 detected 更新原卡 → duplicate_signature(600s) → already_pending(max_pending=1) → budget_exhausted(max_proactive=3) → cooldown(180s) → detected。硬规则完全绕过此路径。

**校准发现**：软分权重含疲劳项 `H=-0.15`，且 U4 白名单下 `A=C=0`，软分上限 0.76。一旦累计 3 个 detected 软检查点，`recent_count>=3 → H=1.0`，软分跌至 0.61 < 0.72，**必然先命中 `below_threshold`**——故 `budget_exhausted` 端到端不可达，主动预算被疲劳项主导。这是当前信号集的真实性质，非缺陷：`evaluate_u6_policy` 的 `fatigue` 场景如实记录此行为并验证硬门仍全触发；`budget_exhausted`/`cooldown` 分支由纯 `_decide_soft` 单测隔离覆盖（`test_soft_budget_exhausted`/`test_soft_cooldown`/`_elapsed_allows`）。待 U8 落地 A/C 信号后预算分支才端到端可达（§14.4「calibrated via replay/shadow in U6/U8」）。

### 3.5 重启恢复（§21.7）

durable wait + 卡片跨重启存活。`recover_pending` 由 harness/scanner 驱动：Run 终态（`RUN_TERMINAL`）/TTL 过期/Run 行消失的 presented 卡片 → wait `expired` + 卡片 `expired` + `checkpoint_resolved(restart_recovery)`；仍有效卡片 kept（可由 `get_checkpoint_card` 重建）。幂等（二次调用无 presented 可处理）、可按 run scoped、**绝不自行 resume Run**（恢复只清理陈旧卡片，不代替用户决定）。

### 3.6 呈现不是客户端写（§23.5）

§20.4 写表面只含 session 生命周期 + checkpoint **resolve**（responses/dismiss/snooze）。**不暴露** client-facing present 端点——普通用户不能构造任意 guidance/target，呈现由中介管线（detect→present）驱动。API 测试用 manager 服务端呈现卡片，再验证客户端 resolve 路由，正是此边界。

### 3.7 本地单用户鉴权边界（延续 tool_permissions.py）

无全局用户认证（本地单用户）。写路由 principal=`DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID`；`_user_action` 拒 MCP 回调身份头（`X-Polynoia-Internal-Token`/`-Agent-ID`/`-Conv-ID`），防受控 MCP 身份误用 UI-only 路由。这**不**保护公共 UI API 免受任意宿主代码/匿名客户端——OS 沙箱与认证用户会话是独立部署议题。`respond`/`dismiss` 内仍校验 principal==会话 owner（`GuidancePermissionError→403`）。

### 3.8 权威边界（§6.2）

`GuidanceRequest`/`GuidanceResponse` + presented/answered/dismissed 由 MediationService（`guidance` 命名空间）权威写；durable `RuntimeWaitState` 由 Runtime 权威写（mediation 经 `_create_in_session`/`_resolve_in_session` 在其事务内映射，不自建第二套 wait）；`ReleaseDecision` 由 Governance 权威写。mediation 表无强制 FK（conv_id 字符串为键）。Inspector/eval 只读，绝不反向驱动状态机；eval 是离线工具，非 live 写 API。

---

## 4. 测试与回归

| 套件 | 案数 | 结果 |
|---|---:|---|
| `tests/mediation/test_checkpoint_policy_u6.py`（U6-a 策略 + U6-c 纯函数补全） | 12 | ✅ |
| `tests/mediation/test_guidance_u6.py`（U6-b 呈现/响应生命周期） | 26 | ✅ |
| `tests/mediation/test_guidance_u6c.py`（U6-c 恢复/卡片/评测） | 16 | ✅ |
| `tests/api/test_mediation_routes_u6.py`（U6-c §20.4 写 API） | 19 | ✅ |
| **U6 新增合计** | **73** | ✅ |

回归（均看 pytest 最终汇总，不以 `| tail` 退出码为准）：
- mediation 全套：**111 passed**（含 U4 shadow + U6 全部，eval/inspector 改动零回归）。
- 受影响套件合跑（mediation + U4/U6 mediation API + runtime API U2/U3 + release gate 集成 + governance 全量）：**262 passed**。`session_summary` 增 `muted`/`paused_at` 字段未破坏 U4 断言。
- 全量后端套件（排除已知 terminal/zsh 环境失败 `tests/api/test_terminal.py`）：**1608 passed, 8 skipped, 0 failed**（740s）。U6 改动零回归。

Lint：新增/改动文件（guidance.py、eval.py、mediation_routes.py、inspector.py、4 个测试文件）非 RUF001/RUF002 零告警；中文用户面文案的全角标点 RUF001/RUF002 沿代码库既有容忍约定（context/identity.py、research/ai_disclosure.py 同此，无 noqa），不在 U6 新修。

---

## 5. 延后项（明确不在 U6）

| 项 | 延后到 | 理由 |
|---|---|---|
| Intervention 状态机 + target resolver + 把 guidance 真正应用（applied） | U7 | U6 只到 answered；applied/queued receipt 是 typed Intervention（§16.3/§21.5），`applied` 恒 False |
| 用户回答到 queued receipt p95 <= 500ms | U7 | queued receipt 属 Intervention durable delivery；U6 无 queue（§33.3） |
| L3 Effect policy approval / pre-effect checkpoint | U7 | 需 Effect dispatch + pre-effect gate（§17.5 外部发布先决策再 dispatch） |
| observe / voice 模式 | U8 | `open` 仅支持 shadow(U4)/assist(U6)；observe/voice 受控灰度需后续（§15.5） |
| session create/current + utterances 进度问答 API | U8/observe | §20.4 列了 POST mediator-sessions / GET current / POST utterances；U6 聚焦 checkpoint resolve + pause/mute，进度问答属 observe 文本中介 |
| live LLM 生成 guidance | U8 | U6 用确定性模板（`_REQUEST_TEMPLATES`，无 live LLM、无臆测事实 INV-16）；模型生成需评测校准 |
| A/C 软信号 + budget_exhausted 端到端可达 | U8 | 当前白名单 A=C=0，疲劳项主导预算（§3.4）； richer 信号落地后校准 |
| 人工标注 JarvisBench + intervention lift | U6/U8 | U6 给确定性合成语料离线标注；完整基准与干预增益属后续（eval.py 头注） |
| 正式性能校准（固定硬件/数据集） | U8 | §33 头声明首轮目标非能力声明 |