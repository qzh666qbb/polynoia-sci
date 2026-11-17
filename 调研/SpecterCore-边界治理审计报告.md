# SpecterCore · 边界治理审计报告（架构印证）

> 落点：`调研/SpecterCore蒸馏与学习借鉴方案.md` §7.1 P0-1、§7.2 P1-1/P1-2/P1-3、§7.6 落地顺序。
> 性质：**纯审计，不是新功能**。本方案借鉴总价值低（§6.3 诚实结论），重心在 §7.5 不借鉴清单
> 与 §6 架构印证；**无代码提取项**。§7.6 要求「审计先行」：四项纯审计不改码，已覆盖项归档为
> 「架构印证」，仅对确认缺口进入阶段 2。
> 审计日期：2026-11-16 · 分支 `feat/distillation-plans`。
> 锚点已按文档警告「落地任何借鉴项前请重新核对锚点行号与现状」逐项复核（见各节 file:line）。

## 结论速览

| 审计 | 核查项 | 判定 | 关键证据 |
| --- | --- | --- | --- |
| A · P0-1 | 宿主会话终态三分语义（成功/截停/故障，截断≠成功） | **已覆盖 ✓** | `base.py:79` 三态 reason；`budget.py:287` 截停 reason；各适配器只在可信协议信号上映射，不猜宿主状态 |
| B · P1-1 | 能力缺失=事实陈述，与审批拒绝=策略决定分开 | **已覆盖 ✓** | `skills.py:65` 能力探测 + `identity.py:222` 优雅降级；`approval.py:19` ApprovalDeniedError 独立于故障 subtype |
| C · P1-2 | 事件 payload 集中契约（可检测漂移）+ 监听器异常隔离 | **已覆盖 ✓** | `events.py` U0 EventRegistry（~70+ 类型各带 payload_schema）；`domain_events.py:29` + `recorder.py:41` 双层隔离 |
| D · P1-3 | 失败现场自动固化为可复盘产物，走脱敏/权限边界，不阻断业务 | **已覆盖 ✓** | `acp.py:343` `_safe_protocol_value` 脱敏；`effect_bypass.py:180` request_hash + error_code；`inspector.py:275` 读投影省略 fencing_token |

**四项全部已覆盖，无确认缺口 → 阶段 2 为空 → 本方案以「印证结论」关闭（§7.6）。不改任何业务代码。**

---

## 审计 A · P0-1 宿主会话终态三分语义 —— 已覆盖 ✓

借鉴 `guest-process.ts:100-106` cleanExit：只有被编排方显式声明完成才算成功；预算截停、确定性
故障、启发式退出分列不同终态。Polynoia 对应面**已区分**，且只在协议信号可信的适配器上成立。

**PAP 终态契约（三分已冻结在类型层）**：
- `adapters/base.py:79` `SessionEndedEvent.reason: Literal["complete", "aborted", "error"]` —— 会话级三态。
- `adapters/base.py:95` `TurnCompletedEvent.stop_reason: str = "complete"` —— 完成附 stop_reason。
- `adapters/base.py:98-102` `TurnFailedEvent.error: dict` —— 故障带结构化 error（subtype/message/retryable）。

**截停≠成功（预算耗尽独立终态，绝不折叠进 complete）**：
- `runtime/budget.py:287-294` `_exhausted_reason` 返回 `token` / `wall_clock` / `run` 三类截停原因；
  `record_turn` best-effort 计量，cost 未知为 None 不伪造。
- `api/ws_conv.py` 预算耗尽 → `_budget_stop=True` / `_allow_dispatch=False`，强制收敛 nudge
  「预算耗尽（强制收敛）」+ reason + 强制 ask_user，**绝不静默当成功**。
- `api/ws_conv.py` CancelledError 中止 → `reason="aborted"` / `status="aborted"` / `retryable=True`，
  与 complete / error 分列。

**各适配器只在可信协议信号上映射，不猜宿主状态**：
- `adapters/claude_code.py` ResultMessage `is_error` → TurnFailed（`error_during_execution` → respawn）；
  否则 TurnCompleted `stop_reason=msg.subtype or "complete"`（协议级结束帧，强信号）。
- `adapters/acp.py:2028` `stop_reason=str(result.stop_reason or "complete")`；故障 subtype 分列
  `harness_policy_violation` / `translator_error` / `acp_timeout` / `acp_error`（:2005-2049）。
- `adapters/codex.py` `turn.completed` → TurnCompleted，`turn.failed` → TurnFailed；流末无终态帧 →
  `process_crash`，或按 returncode 兜底（rc==0→complete 否则 failed）。**不伪造 limited 态**。

**诚实边界（与文档 §7.1 一致）**：stdout 解析型弱信号适配器不计入 cleanExit；SpecterCore 自己的
`eip==0` 启发式退出正是弱信号反例。Polynoia 三分语义只在 PAP/ACP 协议级结束帧可信处成立，
**不为凑齐三分而猜测宿主状态**。

> 判定：已区分 → 按 §7.1「降级为补一条设计注释引用此范式，不改代码」。现有 docstring 已充分说明
> 三态契约与截停语义，**不再叠加冗余引用注释**（架构印证归档于本报告）。

---

## 审计 B · P1-1 能力缺失的结构化诚实降级 —— 已覆盖 ✓

借鉴 `interceptor.ts:69-71`：未覆盖能力返回协议内错误码（ERROR_NOT_IMPLEMENTED）+ 发事件，
不抛裸异常不假装成功。Polynoia 对应面**已区分「拒绝」「不支持」「故障」三类**。

**能力缺失=事实陈述（探测 + 优雅降级，不假装成功）**：
- `skills.py:65-66` `supports_native_skills(adapter_id)` 探测 `NATIVE_SKILL_LAYOUTS`；
  `skills.py:73` `native_skill_layout` 对不支持的 adapter 抛 ValueError（程序员守卫，非业务故障）。
- `context/identity.py:222-227` `native = supports_native_skills(adapter_id) and bool(...)`；
  `if not instructions and not native:` 才回退 inline instructions —— **能力缺失时优雅降级到 fallback，
  不崩溃不伪造原生能力**。
- `adapters/acp.py:309-313` `placed_skills = ... if supports_native_skills(...) else []` ——
  不支持原生技能则置空，不假装放置成功。
- `adapters/base.py:25-36` `AdapterCapabilities` 前置声明 streaming/tool_calling/permissions/hooks/
  mcp/sub_agents/file_edit_formats/custom_endpoint，经 `AdapterMeta`（:39-49）surface 到
  EnablePanel + Marketplace —— **能力在装配前诚实声明**，非运行期才发现缺失。

**审批拒绝=策略决定（fail-closed，与能力缺失/故障错误码分开）**：
- `mcp/approval.py:19` `ApprovalDeniedError` 独立异常类，覆盖：路径缺失/非空校验、host-unsafe 命令、
  审批服务不可用（:97）、回调身份缺失（:102）、响应不匹配（:116/121）、未批准（:123）、
  **参数审批后被改（:127-128 TOCTOU 防御）**、consume 失败（:132）。全部 fail-closed。
- 故障 subtype（`translator_error` / `acp_error` / `acp_timeout` / `process_crash`）与审批拒绝
  **不同错误通道**：前者是 TurnFailedEvent.error，后者是 ApprovalDeniedError。两者不混淆。

**诚实边界（与文档 §7.1 P1-1 一致）**：审批拒绝是策略决定（已强），能力缺失是事实陈述；
两者错误码必须分开 —— **现状已分开**。不引入 SpecterCore 的 mapError 正则匹配错误消息字符串
（§7.5 脆弱反面教材）；Polynoia 坚持结构化信号判错（异常类型 / subtype 字段 / 能力探测布尔）。

> 判定：已区分 → 不改代码。架构印证归档于本报告。

---

## 审计 C · P1-2 事件契约集中化与监听器隔离 —— 已覆盖 ✓

借鉴 `contracts/events.ts` KernelEvents 集中表 + `event-bus.ts` 监听器逐个 catch、快照迭代。
Polynoia 对应面**集中契约更丰富，隔离更彻底**，且**不引入 DI 容器/插件拓扑**（§7.5）。

**集中化 typed 事件契约（schema 漂移可检测）**：
- `runtime/events.py` U0 Event Registry —— 跨域事件契约（系统总体设计 §19）。`EventSpec`（:230）
  每类型声明 owner / schema_version / `payload_schema: Mapping[str,str]`（:236）/ sensitivity /
  retention / ordering_key / idempotency / allowed_consumers / upcaster / UI_projection；
  `EventRegistry`（:255）+ `register`（:266）集中注册 ~70+ 事件类型。**较 SpecterCore contracts/events.ts
  更丰富**（多了 sensitivity/retention/idempotency/upcaster）。
- 不变量：未知事件类型「ignorable but recordable」—— 消费者绝不因未注册类型或新增 payload 字段崩溃
  （§19.3）；排序按 per-aggregate 单调 `aggregate_seq`，不依赖 WS 到达顺序（§19.4）。
- `storage/repo/domain_events.py:45-71` 第二层契约：`CONVERSATION_EVENT_TYPES` /
  `WORKSPACE_EVENT_TYPES` frozenset + `_CONVERSATION_REQUIRED_FIELDS` dict，在 DB 边界校验
  （unsupported type / missing required field → raise ValueError），每流单调 seq。

**监听器异常隔离（旁路永不 gate 业务，双层防护）**：
- Polynoia **无通用 pub-sub EventBus / 多监听器扇出**（Python 单体显式装配，§7.5 不借 DI 容器）。
  规范写者提交事实后，唯一观察者 = Runtime Ledger 旁路，**双层隔离**：
  - 外层 `storage/repo/domain_events.py:29-43` `_runtime_bypass`：try/except 包住**懒 import + 调用**，
    即使 runtime 模块加载失败也不破坏已提交的 legacy 写。
  - 内层 `runtime/recorder.py:41-54` `_isolated[T]`：flag-gate（`runtime_ledger_enabled` kill switch）
    + 吞掉**每一个**异常（logger.debug），旁路绝不逃逸进业务路径。
- **事实先提交，旁路后运行**：`domain_events.py:136/272/302` `session.commit()` 在
  `:155/274/304` `_runtime_bypass(...)` **之前**。台账失败绝不能 gate/block/rewrite 已提交的业务事实。
- recorder 两条硬保证（docstring）：① 旁路记录不改变业务行为；② restart-safe resolution ——
  Run/Branch/Attempt 定位从台账自身查询（按 turn id / lane key），**绝不依赖内存 map**，可跨重启重建续跑。

**避开 kernel:stop 零监听器 quirk（clear 后再 emit 静默 no-op）**：
- Polynoia 旁路是**直接 await 调用**（非 fire-and-forget 可能零监听器的事件），不存在「clear 后 emit
  落空」的 quirk。乱序信号（dispatcher turn 尚未 ledgered）**锚定 root Run** 而非静默丢弃
  （`recorder.py` observe_conversation_event 的 task/dispatched 分支）。

> 判定：集中契约 + 隔离均已覆盖 → 不改代码。架构印证归档于本报告。

---

## 审计 D · P1-3 失败自动 dump 可复盘产物的触发面 —— 已覆盖 ✓

借鉴 `engine.ts:124-130` WASM 验证失败自动 dump 模块 hex；`run-exe.ts diagnose()` 故障点反汇编。
Polynoia 对应面**三类失败触发面均自动固化可复盘现场**，且**比 SpecterCore 裸 hex dump 更守纪律**：
现场以「哈希 + 结构化 error_code + 白名单摘要 + 脱敏原始帧」留存，**绝不裸 dump 敏感参数**。

**① 协议解析失败（原始帧留存，但先脱敏再持久化）**：
- `adapters/base.py:59-60` PAP 契约层即规定：`raw` is a bounded, redacted copy of the source
  protocol object and is never required for the normal UI path —— **脱敏是契约，非某适配器私货**。
- `adapters/acp.py:343-361` `_safe_protocol_value`：`_RAW_SECRET_MARKERS = (key, token, secret,
  password, authorization, cookie)`（:340）任一命中 → `"***"`；depth>12 → `[depth-limit]`；
  dict/list 截 256 项；字符串截 4096；docstring「Bound and redact protocol diagnostics before they
  can reach persistence」。
- `adapters/acp.py:364-373` `_safe_raw`：`_RAW_MAX_BYTES = 32*1024`（:339）超限 → `{truncated, preview}`。
  经 `_event_context`（:385）`raw=_safe_raw(update)` 附到 PAP 事件 → 持久化。
- 解析失败 → 结构化 TurnFailed（subtype=`translator_error`/`acp_error`/`acp_timeout`/
  `harness_policy_violation` + message，:2005-2049）→ recorder.observe_turn_finished 落终态 Attempt + Envelope。

**② 审批绑定失败（SHA256 输入留存，原始参数只送审批服务）**：
- `mcp/approval.py:87` `arguments_digest(name, args)` 绑定已批准参数；`consume()`（:127）重校验
  digest，不等 → ApprovalDeniedError（TOCTOU 防御）。
- `mcp/approval.py:110-114` `append_audit("tool.approval", {tool, request_id, args_hash: digest,
  mode, reason, status})` —— **审批现场以 args_hash（SHA256）+ mode/reason/status 留存**；
  原始 args 只 POST 给审批服务，本地审计记哈希不记裸参数。
- `mcp/effect_bypass.py:134/139` 预效应门拒绝/错误 → `EFFECTS.reject(error_code="PreEffectGateDenied"
  / "PreEffectGateError")`，L3 fail-closed（:96-97 deny OR error 均拒绝，绝不无门放行）。

**③ 工具执行失败（request_hash + error_code + 白名单摘要）**：
- `mcp/effect_bypass.py:180` `request_hash = _args_hash(arguments)`（canonical JSON 的 SHA256[:32]，:49-54）
  落 Effect；`idempotency_key`（:188）含 request_hash。
- 异常 → `EFFECTS.fail(error_code=type(exc).__name__)` 后 `raise`（:213-215，业务异常原样传播，台账不掩盖）。
- 超时/失联 → `EFFECTS.mark_unknown`（:217，INV-09 lost-contact → unknown，**绝不假装干净失败**，因工具可能部分执行）。
- 成功 → `EFFECTS.complete(result_summary=_summary(result))`（:219）；`_summary`（:74-77）**白名单**
  `_SUMMARY_KEYS=(kind, commit_sha, path, error, exit_code)`（:38）—— 白名单外原始结果字段**不持久化**。

**dump 失败绝不阻断业务（旁路纪律同 OpenRath）**：
- `mcp/effect_bypass.py:80-85` `_safe(coro)` 吞掉任何台账回执错误，绝不掩盖工具结果/异常。
- L0/L1 observe-only（:5）：台账 prepare/dispatch 失败 → 回退 `execute()` 不记录（:198-208）；
  工具异常 → `_safe` 记录后 `raise`（不掩盖）。L3 fail-CLOSED：台账/门错误 → rejected，绝不无门运行。
- 叠加审计 C 的 recorder._isolated + domain_events._runtime_bypass 双层隔离。

**读投影权限边界（敏感能力不外泄）**：
- `runtime/inspector.py:275-277` lease_summary **刻意省略 fencing_token**（提交能力，INV-08 ——
  经读 API 暴露会让任何客户端伪造提交）；checkpoint_summary 省略 bulky manifest_json，只留 hash。
- `runtime/inspector.py:329-352` effect_summary 暴露 request_hash/response_hash/error_code（哈希 +
  结构化码，非裸参数）。

**Checkpoint 失效留痕（invalidation is not deletion）**：
- `runtime/checkpoints.py:256-288` `invalidate(reason)` 保留审计记录 + 写明为何不可恢复
  （`invalidation_reason[:256]`，发 `runtime.checkpoint_invalidated` 事件）。
- `runtime/checkpoints.py:141` `manifest_hash = payload_hash(manifest)` —— 冻结可恢复现场的 canonical
  SHA256；commit（:224）重校验哈希完整性。

> 判定：三类失败触发面均自动固化现场，脱敏/权限边界**已实现**（文档将其列为风险，现状已覆盖），
> 旁路不阻断业务 → 不改代码。架构印证归档于本报告。
>
> **锚点更正（诚实标注）**：文档 §7.2 P1-3 落点写 `mcp/approval_policy.py`，实际文件为
> `apps/server/polynoia/approval_policy.py`（根）+ `mcp/approval.py`；失败现场固化主体在
> `mcp/effect_bypass.py`。已按现状复核，非文档行号照搬。

---

## 回归测试钉住（既有 pin，本次审计实跑全绿）

本方案纯审计不改码，以下不变量由**既有测试**钉住。本次审计实跑验证（非新增测试）：

| 审计 | pin（file::test） | 钉住什么 |
| --- | --- | --- |
| A | `test_event_translation_codex.py::test_process_crash_when_no_terminal_event` | 无终态帧 → crash，不伪造 complete |
| A | `test_event_translation_codex_appserver.py::test_stream_end_without_terminal_is_crash` | 流末无终态 → crash |
| A | `test_state_machine.py::test_attempt_terminal_is_immutable` | 终态不可变（截停/故障不被改写为成功） |
| A | `test_ledger.py::test_terminal_run_never_returns_to_running` | 终态 Run 绝不回 running |
| B | `test_opencode_acp_runtime.py::test_setup_advertises_only_capabilities_polynoia_implements` | 只声明真实实现的能力 |
| B | `test_evidence.py::test_annotate_degrades_on_bad_json` | 坏输入优雅降级，不崩溃不假装成功 |
| C | `test_recorder.py::test_legacy_facts_unchanged_by_bypass` | 旁路不改 legacy 事实 |
| C | `test_recorder.py::test_recorder_exception_does_not_break_legacy` | recorder 异常不破坏 legacy |
| C | `test_recorder.py::test_kill_switch_disables_ledger` | kill switch no-op 整条旁路 |
| C | `test_recorder.py::test_out_of_order_dispatch_anchors_run` | 乱序信号锚定 root Run（避零监听器 quirk） |
| C | `test_recorder.py::test_resolution_is_restart_safe` | 定位从台账查询，跨重启可续 |
| D | `test_effect_bypass.py::test_exception_records_failed_and_reraises` | 失败现场记录 + 业务异常原样传播 |
| D | `test_effect_bypass.py::test_timeout_records_unknown` | 超时 → unknown（INV-09），非干净失败 |
| D | `test_effect_bypass.py::test_ledger_failure_never_breaks_tool` | dump 失败绝不阻断业务 |
| D | `test_acp_full_runtime.py::test_meta_is_preserved_and_secrets_are_redacted` | 原始帧留存 + apiKey→`***`（脱敏边界） |
| D | `test_acp_full_runtime.py::test_harness_diagnostics_are_actionable_and_secret_redacted` | 诊断可操作 + 密钥脱敏 |
| D | `test_pre_effect_gate_u7.py`（全文件） | L3 fail-closed（deny/error 均拒绝） |
| D | `test_checkpoints.py`（全文件） | invalidation_reason 留痕 + manifest_hash 完整性 |
| D | `test_approval.py`（全文件） | arguments_digest 绑定 + consume 重校验 |
| D | `test_fault_injection.py`（全文件） | crash 窗口 → unknown，凭证据 reconcile |

**实跑结果（诚实标注）**：
- C/D 批次 `test_effect_bypass.py + test_pre_effect_gate_u7.py + test_acp_full_runtime.py（2 脱敏 pin）
  + test_checkpoints.py + test_approval.py` → **134 passed**，EXIT=0。
- C `test_recorder.py` → **9 passed**，EXIT=0。
- A/B 批次（6 个终态/能力/降级 pin）→ **6 passed**，EXIT=0。
- D `test_fault_injection.py`（crash 窗口 → unknown / 凭证据 reconcile）→ **13 passed**，EXIT=0。
- 合计 **162 pin 全绿**。无新增测试、无代码改动（纯审计）。

---

## §7.5 明确不借鉴清单 —— 逐项确认（本方案重心）

| 不借鉴项 | 本次审计确认 |
| --- | --- |
| x86/x64 JIT 全管线 / PE loader / SEH / ROP 光栅 / OPFS | 计算外包宿主 CLI，不自研数值内核；零落点 ✓ |
| patches/probes 二进制补丁（含 cmd cookie 补丁） | 绕过 guest 安全检查的 hack，与 fail-closed 相反，**反面教材**，不借 ✓ |
| 真实 Windows 二进制 provisioning | 微软二进制再分发许可风险，无需求，不借 ✓ |
| 更弱的授权语义 | SpecterCore 无审批（任何 API 直接放行）；Polynoia 审批已强，只强不弱 ✓ |
| DI 容器 + 插件拓扑（kernel/container、plugin-registry） | Python 单体显式装配；审计 C 确认**未引入**，仅借事件表与隔离思想 ✓ |
| WorkerPool/WebGPU/USB/audio 占位层 | 对方自己都是占位，无蒸馏价值，不借 ✓ |
| mapError 正则匹配错误消息字符串 | 脆弱反面教材；审计 B 确认 Polynoia 坚持结构化信号判错 ✓ |
| 遗留 JS shell（伪装 Windows 横幅） | 演示级伪装，与产品面诚实口径相悖，不借 ✓ |
| bench「CI 门禁」注释 | 宣称与 CI 实际不符，无门禁可借，不借 ✓ |

---

## 移交清单

| 缺口 | 严重度 | 修复项 | 状态 |
| --- | --- | --- | --- |
| （无） | — | — | 四项审计全部已覆盖，**无确认缺口** |

**阶段 2 为空**。按 §7.6「无缺口则本方案以『印证结论』关闭」，SpecterCore 方案到此关闭。

---

## 诚实结论

1. **借鉴总价值：低 —— 这是诚实结论，不是调研不足**（§6.3）。SpecterCore 把不可信计算拉进浏览器
   沙箱自执行（需自建 CPU/内存/API 全套，占其代码量 70%+）；Polynoia 把不可信计算推给宿主 CLI，
   自己只做编排/拦截/审批/台账。两者是同一问题的两个相反解，重实现部分对 Polynoia 全部无落点。
2. **有落点的「边界治理」部分（终态语义/诚实降级/事件契约/失败留痕），Polynoia 多数已覆盖且审批更强**。
   四项审计均以「架构印证」关闭，**无代码提取项、无业务代码改动**。
3. 文档列为风险的「dump 含敏感参数须走脱敏/权限边界」，现状**已实现**（`_safe_protocol_value` 密钥标记
   脱敏 + PAP 契约层 raw 脱敏 + 读投影省略 fencing_token + Effect 白名单摘要）。Polynoia 以「哈希 +
   结构化码 + 脱敏帧」留痕，比 SpecterCore 裸 hex dump 更守纪律。
4. 既有 162 pin 全绿钉住上述不变量；本审计未新增测试、未改码，符合 §7.6「纯审计不改码」。