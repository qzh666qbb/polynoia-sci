# NodeVerdict 蒸馏与学习借鉴方案

| 项 | 内容 |
| --- | --- |
| 调研对象 | [SnowLeopard-io/NodeVerdict](https://github.com/SnowLeopard-io/NodeVerdict) —— 浏览器本地 Node.js 诊断查看器（`diagnostics_channel.TracingChannel` 生态的消费端） |
| 版本 / 许可证 | v1.0.0（`package.json`）/ MIT |
| 蒸馏基准 commit | `8a953ad`（2026-08-07，「chore: 移除报告对比功能并新增源码归因与CPU差分支持」） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 核心机制逐行精读（加载器 / .ndv 编解码 / 流式 JSON / 差分对齐 / 因果重建 / 流式 RCA / 分布式根因 / Gate / Exporter / Trace-to-Code / 虚拟瀑布均由本人逐行读）+ 在 `/tmp` 用 Node 24 原生 type-stripping 直跑仓库 `.ts` 实测 .ndv 体积与流式基准 + README 33 项宣称逐条核查。**诚实边界**：差分 100k 基准未实测（`align.ts` 的无扩展名 runtime import 无法被 Node ESM 直解，仓库无 node_modules 且不在仓库内安装依赖）；`perf-gate.yml` 的 FAIL 评论缺陷是 bash 语义推断，未实际运行 CI |
| 对照基准 | Polynoia `feat/tool-approval-modes` 分支（`2b43ee8`，2026-11-14，含 DeepScientist 启发的科研 integrity 机制） |
| 路径约定 | NodeVerdict 侧均为仓库相对路径（本地浅克隆于 `/tmp/proj-research/repos/NodeVerdict`，临时）；Polynoia 侧相对其仓库根 |

---

## 0. 摘要（TL;DR）

NodeVerdict 是一个**完全在浏览器本地运行**的 Node.js 诊断查看器：React 19 + TS + D3 + Zustand，`src/` 实测 **25,244 行 / 153 文件**、**26 个页面**（home + 25 feature）、`test/` 38 文件 256 个 it/test 调用。它消费 `diagnostics_channel.TracingChannel` 产出的 start/end/asyncStart/asyncEnd/error 事件流，核心资产是一套**纯函数诊断引擎**：三格式归一加载（JSON / .ndv 二进制 / OTel）、可恢复流式 JSON 解析、带限 DP 差分对齐 + 噪声模型、**统一因果 IR**（因果 DAG 是拓扑唯一事实源，瀑布从 DAG 派生，边带置信度）、流式 RCA 不动点传播、Gate CLI 退出码门禁。数据不出机器，无后端存储。

**最值得 Polynoia 借鉴的五件事**（详见 §7）：

1. **「因果 DAG 唯一事实源 + 边置信度」范式**：瀑布/依赖图全部从 DAG 边派生，每条边标注来源（explicit-parent / async-context / containment / gap-healed）与置信度，推断关系绝不伪装成声明关系——与 Jarvis「不把模型推断伪装成执行事实」**结构同构**。Polynoia 的 `EventEnvelope.causation_event_id` 是显式父边，比 NodeVerdict 的区间包含启发式**更强**，缺的是执行级时间线/瀑布前端。
2. **带限 DP 差分对齐 + 噪声模型 + severity=confidence×impact**：基线 vs 候选实验的**事件级**对比（不只是指标级），GC/timer/空闲 gap 噪声掩码 + 值抖动过滤 + 结构变化五分类。Polynoia 的 `metric_contract.py` 管指标面，事件面差分是空白。
3. **Gate CLI 退出码语义（0/1/2）+ skipped≠fail + CI 接线**：把 `check_metrics` 从 MCP 工具升级为可在 CI 里跑的确定性门禁，附 markdown 报告。NodeVerdict 自己的 `perf-gate.yml` 有一个 bash -e 导致 FAIL 评论发不出的推断缺陷——**反面教材一并吸收**。
4. **流式导入大文件**：可恢复状态机 JSON 解析 + Worker + 250k 事件保留上限（聚合覆盖全量），实测 21.2MB / 200k 事件 324ms 且与全量解析 parity。Polynoia web 查看大台账/外部 trace 文件时可直接借组件与范式。
5. **置信度作为一等公民**：边置信度、RCA `evidenceConfidence=closed/minSamples`、拓扑置信度 clamp[0.3,0.95]（**永不宣称 100%**）。Polynoia `TraceFrameRow.confidence` 字段已存在（`storage/models.py:1280`），缺的是派生规则与呈现规范。

**路线差异警示**：NodeVerdict 是浏览器本地分析 Node.js V8 产物（heap/CPU/JIT），Polynoia 是 Python 3.12 FastAPI + 宿主 CLI agent。**前端 TS/React/D3 同构，组件可带署名直接借（注意 React 19→18 兼容核查）；后端算法是 TS→Python 重写，不是移植**。heap/CPU/JIT/live-agent 等 V8 专属能力整体不借鉴。Docker 在 Polynoia 已否决（`docs/design/right-rail-roadmap.md:31`），审批已强不借鉴更弱治理。

---

## 1. 项目概览

### 1.1 定位与产品形态

「浏览器中的 Node.js 诊断工作台」：拖入 trace 文件 → 本地解析 → 26 个分析页面。四个交付物：

| 交付物 | 形态 | 做什么 |
| --- | --- | --- |
| Web 应用（`src/`） | 纯静态 SPA，GitHub Pages 部署 | 26 页面：事件/瀑布/校验/堆/CPU/差分/拓扑/AI RCA/Gate 基线/Repro 等 |
| Gate CLI（`cli/`） | `node-verdict` bin → `cli/check.mjs`（16,057 行 esbuild bundle） | 读 trace → 阈值门禁 → 退出码 0/1/2 + JSON/markdown 报告 |
| Exporter SDK（`exporter/`） | 独立 npm 包，OTel SpanProcessor/SpanExporter | 把 OTel span 转成 NodeVerdict 事件对，采集端 |
| Live Agent（`server/live-agent.mjs`，806 行） | 可选 WebSocket 代理 | 实时 tracing/GC/火焰图/堆快照/CPU profile 采集 |

**无 URL 路由**：导航是 zustand `currentPage` 状态切换，`App.tsx:128-139` 懒挂载（只渲染访问过的页面）+ `display:none` keep-alive 保状态——避免闲置页面在启动时 spawn worker/timer/polling（注释明记）。这是「单工具多视图」而非「多路由应用」的形态选择。

### 1.2 规模与交付事实（实测核对）

| 维度 | 事实 | 备注 |
| --- | --- | --- |
| 代码量 | `src/` 25,244 行 / 153 文件（TS/TSX） | 不含 cli bundle / exporter / server |
| 页面 | 26（home + 25 feature 目录），`App.tsx:141-168` 逐一注册 | 无 router 依赖 |
| 测试 | `test/` 38 文件、256 个 it/test 调用；`src/` 内 0 测试文件 | 分布 top：differential 20、jit-patch 19、streaming-json 17、jit-analysis 12、data-loader 11 |
| 示例 | `examples/` 37 文件（36 样例 + LICENSE） | README:225 称「17 example files」、TUTORIAL.md:385 称「20 sample files」——**双双滞后** |
| CI | 仅 2 条 workflow：`deploy.yml` + `perf-gate.yml` | 无独立 lint/type/test workflow（测试靠本地 vitest） |
| 性能基准 | `test/streaming-bench.perf.test.ts`（BENCH_STREAM=1 门控）、`test/differential-bench.perf.test.ts`（BENCH_DIFF=1 门控） | 默认 CI 不跑；本调研实测流式 324ms（§3.2），差分基准未实测 |
| .ndv 体积 | 实测 44.2%（64MB JSON / 427k 事件 → 35.8MB .ndv） | README:244 宣称 ~45%，**吻合** |
| 版本治理 | v1.0.0，无 CHANGELOG / 无兼容承诺 / 无 SDK 契约文档 | .ndv version=1 硬拒绝是唯一二进制契约（§1.4） |

### 1.3 技术栈

| 层级 | 选型 |
| --- | --- |
| UI | React **19.2** · D3 7.9（SVG 瀑布/拓扑）· Zustand 5（slice 模式）· Tailwind 4 |
| 语言/构建 | TypeScript ~6.0.2 · Vite 8.2 · esbuild（cli bundle） |
| 解析 | 自研 IncrementalJsonParser · 自研 base64-VLQ source map 解码 · @babel/parser（JIT 补丁 AST 等价校验） |
| 压缩 | lz-string（分享链接） |
| 渲染 | react-markdown（报告/AI 输出） |
| 测试 | Vitest 4.1.10 + jsdom；性能基准环境门控 |
| **宣称偏差** | README 技术栈表列 **ECharts**——全仓库 grep 0 命中，package.json 无此依赖，图表实为 D3+自研 SVG |

### 1.4 版本与契约治理（诚实评估）

与同组织 ErgalicsStudio 的 SDK v1 冻结治理相比，NodeVerdict 的契约治理**明显更薄**：

- **唯一硬契约是 .ndv 格式版本**：`ndv-codec.ts:222` 对 version≠1 抛 `NdvError` 拒绝，截断校验四处（:217/:230/:233/:240）；格式布局以注释为规范（:12-41），无独立格式文档。
- **测试即契约**：`test/ndv-codec.test.ts` 9 个用例钉住往返一致性、**stack 丢失是显式测试断言**（:56-68，「serializes the error as "name: message" and drops the stack trace」）——有损行为被测试诚实固定，但 README 未提。
- **无 CHANGELOG、无语义化版本承诺、无 exporter SDK 契约冻结**；exporter 与主应用的事件 schema 靠 `TracingEvent` 类型隐式耦合。
- 结论：借鉴其**格式防御与测试钉契约**的做法，不借鉴其治理薄度；Polynoia 若引入交换格式应配独立契约文档（对齐 Ergalics 方案 P0-4 范式）。

---

## 2. 总体架构

### 2.1 分层

```mermaid
flowchart TB
    subgraph UI["26 页面 (src/features/*, App.tsx 懒挂载 keep-alive)"]
        A1["事件查看 / 瀑布 / 校验 / 搜索"]
        A2["差分调试 / 性能对比 / CPU差分 / 源码归因"]
        A3["堆分析 / 堆差分 / 快照历史 / 内存时间线 / GC日志"]
        A4["拓扑 / AI RCA / Gate基线 / Repro / OTel摄取 / 实时监控"]
    end
    subgraph State["Zustand (src/stores)"]
        B1["root-store: 按 feature 切 slice (tracingAnalysis/traceData/heapAnalysis/alertRules…)"]
        B2["ui-store: currentPage 导航 / darkMode / language"]
    end
    subgraph Pure["纯函数引擎 (src/shared, 零 React/DOM 依赖, Node 直测)"]
        C1["engine: data-loader · ndv-codec · otel-adapter · tracing-parser · causal-rebuilder · trace-aggregator · repro-extractor · heap-parser · jit-*"]
        C2["streaming: streaming-json · trace-analyzer · streaming-rca · trace-stream.worker"]
        C3["differential: align · fingerprint · noise-model · semantic-differ · regression-scoring · divergence"]
        C4["distributed: span-tree · root-cause · topology"]
        C5["gate: performance-gate · baseline | source: source-map-resolver · code-linker | ai: tracePrompt · rcaEngine · knowledge"]
    end
    subgraph IO["数据入口"]
        D1["文件: JSON / .ndv / OTel / heapsnapshot / cpuprofile / GC log / V8 JIT log"]
        D2["流式: file.stream() → Worker → IncrementalJsonParser"]
        D3["实时: server/live-agent.mjs WebSocket (可选)"]
        D4["采集: exporter/ OTel SpanProcessor → 事件对"]
        D5["门禁: cli/check.ts → 退出码 0/1/2"]
    end
    UI --> B1 --> Pure
    D1 & D2 --> C1 & C2
    D3 --> A4
    D4 --> D1
    C5 --> D5
```

### 2.2 四条贯穿性设计原则

1. **纯函数引擎 → store → 页面三层**：`src/shared/engine|streaming|differential|distributed|gate` 全部零 React/DOM/store 依赖，可在 Node 直测（本调研正是用 Node 24 type-stripping 直跑验证的）。256 个测试调用集中在引擎层。
2. **统一因果 IR 为唯一事实源**：`causal-rebuilder.ts` 产出的因果 DAG 是拓扑权威；瀑布（`trace-aggregator.ts:17` buildWaterfall）与依赖图（:155 buildDependencies）都从 DAG 边派生，不存在第二套「瀑布自己猜父子」的逻辑。
3. **置信度贯穿 + 降级显式建模**：边有 `edgeKind/edgeConfidence`，节点有 `virtual/orphan/cyclic` 标记，RCA 有 `evidenceConfidence`，拓扑置信度 clamp 上限 0.95。**推断关系不伪装成声明关系**——这是全项目最值得借鉴的哲学。
4. **诚实注释文化（但有漂移）**：.ndv 丢 stack 有专门测试、worker 拒绝 OTel 对象形态有显式提示、JIT 补丁 AST 校验失败标「equivalence could not be verified」；但也存在注释与代码漂移（SUB_STRUCTURE=3 vs 5、median vs 25 分位）与 README 口径漂移（§附录 B）。

---

## 3. 核心技术蒸馏（重点）

### 3.1 共享加载器与 .ndv 二进制格式

**设计模型**：三格式归一到 `TracingEvent{channel, eventType, context, timestamp, duration?, error?, operationId?}`。`data-loader.ts:18` detectTraceFormat 用 JSON.parse 后判 `format==='ndv'` / isOtelExport；`loadTracingData:45` 对 ndv 标记抛错引导走二进制入口（:50）。OTel 适配（`otel-adapter.ts`）支持三形态（resourceSpans / flat spans / jaeger data，:134-164），`timeToMs:50` 用量级启发式（≥1e16 纳秒 / ≥1e13 微秒），每 span 拆成 start+end/error 两事件（:72），operationId 缺失时 `Math.random`（:74），parentSpanId/traceId/serviceName 存入 context（:96-100）。

**.ndv 布局**（`ndv-codec.ts:12-41` 注释即规范，小端，WASM-ready）：

| 段 | 内容 |
| --- | --- |
| 头 16B | magic "NDV" + version=1(u8) + flags + stringCount(u32) + eventCount(u32) |
| 字符串驻留表 | channel / operationId / error / context-JSON 全部 intern 去重 |
| 事件记录（变长） | u8 type + u32 channelIdx + f64 timestamp + u8 flags + 可选 f64 duration / u32 opIdx / u32 errIdx / u32 ctxIdx |

**实测**（/tmp harness，Node 24 直跑仓库 .ts）：64MB JSON / 427k 事件 → .ndv 为原体积 **44.2%**（另两组 44.9% / 40.7%），README ~45% 宣称成立。encode 预计算一次分配（:102）；decode 截断/版本防御完备。

**诚实缺口**（源码可证）：

| 缺口 | 证据 | 影响 |
| --- | --- | --- |
| error 只存 "name: message"，**stack 丢失** | `ndv-codec.ts:124`；实测 490 个 stack → 0；测试 :56-68 显式断言 | Trace-to-Code 对 .ndv 导入失效；README 未提 |
| 重复 JSON.parse | detect :21 一次、load :53 一次、loadAndAnalyzeTrace :75 第三次 | 大文件 2-3 倍解析开销 |
| intern falsy 返回 0 | :88 | 空串与索引 0 混叠隐患（未观察到实际错误，标注为隐患） |
| context JSON.parse 失败静默置空 | :270-275 | 损坏 context 无告警 |

> **借鉴判定**：字符串驻留 + 变长记录 + 版本硬拒绝 + 截断防御的**紧凑交换格式范式**值得借鉴（Polynoia 台账跨工具导出场景，见 P1-4）；但「有损字段必须写进格式文档与 UI 提示」是它没做全的课——Polynoia 若做类似格式，stack/证据类字段**不可丢**（Jarvis 证据原则）。重复 parse 是反面教材。

### 3.2 流式导入：可恢复状态机 + Worker + 保留上限

**设计模型**：大文件不走 JSON.parse 全量，而是 `file.stream()` → module Worker → IncrementalJsonParser 逐 chunk 喂 → StreamingTraceAnalyzer 流式配对聚合。

- **IncrementalJsonParser**（`streaming-json.ts`，275 行）：可恢复状态机（depth/inString/escaped/valueBase），标量跨 chunk 续接（:209-245），缓冲 compact 阈值 1MB 且保 valueStart（:256），事件队列用 qHead 游标避免 `Array.shift` O(n)（qHead>4096 重置，:74）。
- **StreamingTraceAnalyzer**（`trace-analyzer.ts`，248 行）：流式 startMap 配对，**保留事件上限 250k**（:33-34，截断 :96/:198）但**聚合统计覆盖全量**；finish 时未闭合配对 + retained 排序（:111）。
- **Worker**（`trace-stream.worker.ts`，152 行）：`TextDecoder stream:true` 正确处理多字节 UTF-8 跨 chunk（:64-102）；进度 100ms 节流（:78-90）；**非 array 形态（OTel 对象）显式拒绝并提示走普通导入**（:109-120，诚实降级）。
- **hook**（`useStreamingTraceFile.ts`）：session id 防陈旧结果（:122/:134），worker 懒建 + 卸载 terminate（:50-63）。

**实测**：21.2MB / 200k 事件流式分析 **324ms**，与全量解析结果 **parity=true**（README:289 ~0.5s 宣称成立）；1 字符 chunk + 转义 + 多字节 torture 用例通过。`test/streaming-bench.perf.test.ts` 以 BENCH_STREAM=1 门控（:16），parity 断言 :66-79。

**诚实缺口**：

| 缺口 | 证据 |
| --- | --- |
| fastPathThreshold 默认 **16MB**，README:288 称 10MB；grep 无调用方覆写 | `useStreamingTraceFile.ts:35` —— **口径漂移** |
| durations 数组**不设上限**（保留事件截断但时长全留） | `trace-analyzer.ts` —— 内存仍 O(n)，「流式」只省事件对象 |
| 流式结果无 byChannel/byOperationId 索引、不预排序（依赖到达序） | 与全量管线 `indexEvents` 不对等，下游功能受限 |

> **借鉴判定**：状态机 + qHead 游标 + TextDecoder stream:true + session 防陈旧 + 「保留上限 ⊥ 聚合全量」是**可直接借的流式范式**（前端 Worker 代码同构可移植，见 P1-1）。但须补上它缺的索引与排序对等性，并把内存上限做全（durations 也要截断或分桶）。

### 3.3 差分调试：带限 DP 对齐 + 噪声模型 + 回归评分

这是 NodeVerdict 算法密度最高的子系统（`src/shared/differential/`，测试 20 个调用点），管线：**指纹归一 → 带限 DP 对齐 → 噪声掩码 → 语义 differ → 回归评分 → 因果分类**。

**① 指纹归一**（`fingerprint.ts`，125 行）：DEFAULT_IGNORE_KEYS 13 个运行特定键（:13-27：timestamp/time/now/hrtime/monotonicTime/requestId/request.id/traceId/trace.id/spanId/span.id/sessionId/correlationId）；canonicalizeValue 数字 1e4 精度截断（:43）、深度 8 截断（:35）、键排序；signatureOf :79 产结构指纹。

**② 带限 DP 对齐**（`align.ts`，342 行）：编辑距离代价 GAP=2 / SUB_VALUE=1 / **SUB_STRUCTURE=5**（:23；**头注释 :17 写 3——注释漂移**）。公共前后缀裁剪（:240-259）后，`largestFeasibleBand` 二分（:333）在 MAX_ALIGN_BAND=2048（:26）/ MAX_ALIGN_CELLS=40M（:28）预算内选最大可行带宽；Float64Array 双行滚动 + Uint8Array choices 回溯（:118）；溢出尾部转 gap（:283-291）；alignExact :37 是参考实现供测试对拍。**内存诚实核查**：choices 是 `(n+1)*width` 的 Uint8Array——**O(n·band)**，README:297「O(band) 内存」仅指 score 双行，属宣传偏差。

**③ 噪声模型**（`noise-model.ts`，141 行）：kindForChannel :27 前缀匹配 gc/timer/dns-net（可配）；GC≥15ms（:54）、空闲 gap>50ms 且**前事件已闭合**（end/asyncEnd/error，:85）才算噪声；per-trace 掩码，isMasked :130 线性扫。

**④ 语义 differ**（`semantic-differ.ts`，97 行）：isPathChanging :23 只认五类结构变化（error-introduced / stack-change / event-inserted / event-missing / channel-sequence）；值抖动键正则过滤（:63）+ significance<0.6 丢弃（:65）；minSig 0.3（:45）。

**⑤ 回归评分**（`regression-scoring.ts`，75 行）：**severity = confidence × impact**；confidence=max(0.2, 结构变化占比)（:60）；impact=min(1, meanSig×(0.6+0.4×breadth))，breadth=min(1, 受影响 channel 数/3)（:64-65）；minDeltaMs 地板（:46）。

**⑥ 因果分类**（`divergence.ts`，181 行）：差异区域分组（:24），代表对=首个引错（:45）；classifyCause :64：首区域=cause、同 channel/带错=effect、否则 **ambiguous（诚实三态）**；confidenceOf :166：error/missing≥0.85、stack≥0.8、sizeBonus≤0.15、orderPenalty≤0.3。

**入口**（`index.ts:58` analyzeDifferential）：regression 选项才启用噪声管线（:72-78，向后兼容）。`test/differential-bench.perf.test.ts` BENCH_DIFF=1 门控，验收 align<5000ms / similarity>0.9 / 恰 1 个 divergence——README「well under a second」比测试验收 5s 更强，**本调研未实测运行**。

> **借鉴判定**：**这是 Polynoia 基线 vs 候选实验对比最值得重写的算法管线**（P0-2）。事件级差分 + 噪声掩码 + 「结构变化才算回归、值抖动默认忽略」+ severity=confidence×impact + ambiguous 三态，与 metric_contract 的指标级门禁互补。TS→Python 重写（纯函数无 DOM 依赖，重写成本低）；ignore keys 换成 run_id/seed/conv_id 等 Polynoia 运行特定键；带宽预算机制照搬防 O(n²) 爆炸。

### 3.4 因果图重建：三种边 + 置信度 + 降级显式建模

**设计模型**（`causal-rebuilder.ts`，362 行 + `causal-types.ts` 74 行）：从扁平事件流重建因果 DAG，边按证据强度分级：

| EdgeKind | 证据 | 置信度 | 产出处 |
| --- | --- | --- | --- |
| explicit-parent | context 显式父键（PARENT_KEYS :70） | high | :204-214 |
| async-context | asyncId→triggerAsyncId（ASYNC_ID_KEYS :71 / TRIGGER_KEYS :72） | high | :219-226 |
| containment | 时间区间**全包含**（sweep stack，:232-247；注释强调 overlap-but-ends-earlier 不算父） | medium | :232-247 |
| gap-healed | 声明父缺失时造**虚拟节点**愈合 | low | :204-214 缺失分支 |
| out-of-order | 类型声明存在（causal-types.ts:16-26） | —— | **从未产出**（grep 证实仅类型与 confidenceOf case） |

**关键不变量**：

- **乱序容忍**：end 先到建占位节点（:142-155），start 后到回填（:109-117）——不假设事件按时间到达。
- **孤儿语义**：声明关系断裂的节点标 orphan 并愈合到 `virtual:orphan`（:261-268）；**真根不算孤儿**——孤儿是「证据断裂」不是「没有父」。
- **环检测**：DFS back-edge 标 cyclic（:308-325）；下游 `trace-aggregator.ts:66-74` 把环边降级为根 rather than 崩溃。
- **虚拟节点不出 span**（trace-aggregator.ts:58）：愈合节点只存在于因果层，不污染瀑布显示。
- 图级统计 confidenceCounts/gapHealCount/orphanCount（causal-types.ts）——**降级是可计数的**。

**诚实缺口**：build 每次全量 O(n log n) 重建（:184），流式 RCA 每个 snapshot 都调它（§3.5）——「流式」RCA 的因果层其实是反复全量重建，非增量。

> **借鉴判定**：**边分级 + 置信度 + 虚拟节点 + 孤儿/环显式建模**是与 Jarvis 证据原则同构的核心范式（P0-1/P0-4）。Polynoia 的优势：`EventEnvelope.causation_event_id`（`runtime/events.py:176`）是**显式声明父边**，对应 NodeVerdict 的 high 档——不需要 containment 启发式兜底，只需处理「causation 缺失」的 gap-healed 情形。置信度派生规则（confidenceOf :38）可直接映射为 TraceFrame 的 confidence 计算规范。

### 3.5 流式 RCA：滑窗基线 + 不动点 blame 传播

**设计模型**（`streaming-rca.ts`，304 行）：长 trace 在线根因预警。

- **基线**：25 分位全时基线（PERCENTILE_FOR_BASELINE=25，:40）——用低分位而非均值，抗异常值污染。
- **滑窗**：windowMs=10s（:78），样本环形缓冲 cap 10k（:86/:105-113）。
- **seed 评分**（:159-181）：latencyFactor 1.8（超基线 1.8 倍起算）、error 0.85、errorMargin 0.02。
- **blame 传播**：child→parent 不动点迭代 4 轮、damping 0.85（:191-204）；score=seed+0.6×blame（:233）——**子节点的异常向父节点追责**。
- **未闭合惩罚**：openPenalty 0.6（:210/:235）——挂起未结束的操作本身就是嫌疑。
- **证据置信度**：evidenceConfidence=closed/minSamples(3)——**样本不足时置信度线性打折**，不硬猜。
- **早期预警**（:253-274）：ratio≥3 或 err+0.1 → critical。

**诚实缺口**：duration 取 `event.duration ?? 0`（:104）而非 end-start 差——start 事件无 duration 字段时按 0 计，**依赖上游已填好 duration**；snapshot 每次全量 causal.build()（:126，§3.4 缺口）。

> **借鉴判定**：「低分位基线 + 滑窗 + blame 不动点 + 未闭合惩罚 + 样本量置信度」对 Polynoia **长运行 agent 执行的在线观察**有直接价值（P1-3）：Attempt 挂起=openPenalty 语义天然对应；evidenceConfidence 公式可原样进 Jarvis shadow 观察。重写时 duration 必须从生命周期事件对计算，不抄 `??0`。

### 3.6 分布式拓扑与根因：span 树 + 时钟校正 + 反向 PageRank

**① span 树**（`span-tree.ts`，214 行）：`(traceId, spanId)` **复合键**索引（:77-85）防跨 trace 的 spanId 复用；深度从根重算（:110-114）。**Lamport 式时钟校正** correctClockSkew :125：子 span 早于父开始时 re-anchor（MIN_DELTA_MS=0.001，:20），**保 duration 平移整棵子树**（:148），adjustedStart 幂等（:142），skewCorrectionMs 累计可审计。

**② 反向 personalized PageRank**（`root-cause.ts`，376 行）：seed=anomaly 分布，沿**调用反方向**传播 blame，DAMPING 0.85、24 轮（:21）。**诚实核查**：迭代式 `next[svc]=(1-d)·seed + d·Σ score[caller]/max(1,|callers[caller]|)`（:186）——归一化分母是 **caller 的入度**而非标准 PPR 的出度，**这是启发式变体不是标准 personalized PageRank**（callers[v]=调用 v 的服务集，:157-161）。

**③ 异常与评分**：computeBaselines 25 分位（:32-48；**:62 注释误写 median**）；latency 1x→3x 线性（:73）、error+0.15、unexplainedSelfMs 只算 >1.5x 部分（:80）、按 span 数归一（:97-99）；综合 score=0.28u+0.2m+0.15c+0.17e+0.2b（:337）；**confidence=clamp(0.45+0.3sep+0.15dataConf+0.1evid, 0.3, 0.95)**（:359）——上限 0.95 永不宣称确定。findCriticalPaths :105 是 **max-duration child 链**，非经典 latest-end 关键路径（简化）。cascade BFS≤6 步深≤4 anomaly>0.12（:221-250）；recommendations 是错误关键词匹配（:270-304，规则非推理）。

**④ 拓扑健康**（`topology.ts`，160 行）：err≥5% faulty / ≥1% warning；p95≥3×medianP95 faulty / ≥1.5× warning（:22）；跨服务边 kind 4/5=async（:18）。

> **借鉴判定**：Polynoia 是单宿主多 agent 而非微服务，「服务拓扑」映射为「agent/技能调用拓扑」较牵强（P2-2 观望）。但三个局部机制值得吸收：**复合键防 ID 复用**（Polynoia 的 ULID 前缀已更强）、**保 duration 的幂等时钟校正**（多 agent 时间线对齐刚需，P0-1 子项）、**置信度 clamp 上限**（P0-4 规范）。非标准 PPR 若借鉴应改用标准出度归一或 networkx，不抄启发式。

### 3.7 Gate CLI 与 CI Baseline

**设计模型**（`performance-gate.ts`，205 行 + `cli/check.ts`，156 行）：

- 默认阈值（:47）：p99MaxMs=500 / n1SqlMaxCount=3 / eventLoopDelayMaxMs=20。
- **N+1 检测**（:84-97）：父 span 下同 channel SQL 子操作计数≥阈值（SQL_CHANNEL_RE :53）——结构化检测而非正则猜日志。
- 事件循环延迟从 context.latency/delay/lag 提取（:99-106）；**无数据→skipped，不算 fail**（:167）——「测不到」与「测了不合格」严格区分。
- CLI 退出码（check.ts:7-10 注释 + :153）：**0=pass / 1=gate fail / 2=输入或配置错误**；--config/--threshold/--json/--report（:31-47）；.ndv 按扩展名走二进制（:104）；threshold 键校验（:119）。
- formatGateReport :182 产 markdown 表。

**CI 接线**（`.github/workflows/perf-gate.yml`，88 行）：PR 触发仅 json/ndv 路径（:4-7）；评论更新去重（:66-81）。**推断缺陷**：gate 步骤 `node cli/check.mjs … --report` 后接 `echo GATE_EXIT=$?`（:49-50），默认 bash -e 下 gate fail（exit 1）即步骤中止，后续 PR 评论步骤**无 always()**（:53）被跳过→**FAIL 报告发不出**（bash 语义推断，未实际运行 CI 验证）。报告是静态表，README:253 暗示的「diff-style report」不符。

**CI Baseline 页面**（`src/features/ci-baseline/index.tsx`，86 行 + `gate/baseline.ts`，94 行）：单 trace 上传→measureTrace+evaluateGate 展示+markdown 导出。**measureTrace 的 passed 硬编码 p99≤500 && n1==0**（baseline.ts:64），**无基线存储、无两 run 对比**——README §32「Compare current runs against a known-good standard」**半真**（有 gate 无 baseline compare）。

> **借鉴判定**：退出码三态 + skipped≠fail + 结构化 N+1 检测 + markdown 报告是**可直接套到 check_metrics 的 CI 化范式**（P0-3）。Polynoia 的 metric_contract 治理语义（baseline.status confirmed/waived + decision_ref）比它强得多，缺的只是 CLI 外壳与 CI 接线；perf-gate.yml 的 bash -e 缺陷是现成反面教材（用 `if ! cmd; then …` 或 continue-on-error + always() 评论）。

### 3.8 Exporter SDK：OTel 采集端

`exporter/src/{index,processor,spans}.ts`（45/75/158 行）：startNodeVerdict 注册 NodeTracerProvider；SpanProcessor **batchSize=1 即时 flush** + 1s 定时 `timer.unref`（不阻塞进程退出）；spansToNodeVerdictEvents 把每 span 转 start+end/error 事件对，hrtime 转 ms。**缺陷**：eventsToOtlpJson 对每事件（含 start 和 end）**各生成一个 span**，内部 grouped Map 是死代码——往返不等价（span→2 事件→2 span）。

> **借鉴判定**：「宿主 SDK 采集 → 统一事件模型 → 查看器」的三段式与 Polynoia「recorder 旁路 → EventEnvelope → 前端」同构，Polynoia 已有更强实现（旁路永不 gate 业务 + kill switch）。仅借 **batchSize=1 即时 flush + unref 定时器**的采集端低延迟范式与「往返等价性必须有测试」的教训（P2-1 OTel 互操作时）。

### 3.9 Trace-to-Code：无依赖 source map 解码 + V8 栈归因

- **base64-VLQ**（`source-map-resolver.ts`，234 行）：decodeVlqSegment :46（低 5 位 payload / 第 6 位续位 / 最低位符号）；parseSourceMap :79 严格实现 V3 语义——**generatedCol 每行重置、其余字段跨行累计**（:109）、hole 段（:131）；originalPositionFor :172 二分查找 col≤target；generatedLinesForOriginal :210 反向 O(全表)。零第三方依赖。
- **V8 栈解析**（`code-linker.ts`，171 行）：两种栈形态 + eval 帧；isNativeFrame（node::/星号/::）过滤；**node_modules 帧保留为应用代码**（isRuntimeFrame 对其返回 false）——诚实口径：依赖库代码也是用户可归因的代码；filtered 帧保留可见不隐藏。

> **借鉴判定**：Polynoia 的对应物是「实验结果 → 产出它的代码/技能/commit」归因。`benchmark/provenance.py` 的 git_provenance（:49）+ metric_impl_sha256（:93）已覆盖代码版本锚定；**缺的是栈级/行级归因**。Python traceback→源码映射比 V8+source map 简单得多（无需 VLQ），此机制整体**不借鉴实现**，仅借「过滤帧保留可见 + 归因置信度标注」的呈现原则。

### 3.10 虚拟滚动瀑布：D3 外观 + O(visible) DOM

`WaterfallChart.tsx`（191 行）：ROW_HEIGHT=30（:12）/ OVERSCAN=12（:14）；只渲染可见切片（:65-74），全高 SVG + 滚动容器（:83/:184）；**标签宽度用 probe 实测**而非字符数估算（:94-108）；零宽时间域守卫（:115-116）；footer 显示 shown/total（:188，截断诚实可见）。span 附 edgeKind/edgeConfidence（trace-aggregator.ts:93-94）——**瀑布条上直接可见父子关系是声明的还是推断的**。

> **借鉴判定**：**这是 P0-1 可直接借的前端组件**（MIT 带署名）。React 19→18 需核查（该组件只用基础 hooks，风险低）；D3 7.9 与 Polynoia web 栈兼容。probe 实测标签宽、shown/total 诚实 footer、零宽守卫三个细节照搬。

### 3.11 Repro Generator：想法好，实现演示级（双缺陷）

`repro-extractor.ts`（104 行）：selectReproEvents :39 最慢优先 + 尾部补齐（DEFAULT_MAX 2000，:17）；generateReproScript :55 生成重放脚本，context 截 12 键 / 值 500 字符 / 对象 2000 字符。**两个可证缺陷**：

1. 脚本用 `require('node:diagnostics_channel')`（:63），但页面下载名 **repro.mjs**（`repro-generator/index.tsx` a.download='repro.mjs'）——ESM 中 require 未定义，**脚本运行即崩**。
2. `delay=Math.round(ev.timestamp)`（:81）——examples 时间戳是 epoch ms（实测 1710000000000），setTimeout 溢出钳到 1ms，**时序重放完全失效**（应减去首事件时间戳取相对值）。

> **借鉴判定**：「从 trace 提取最慢操作 → 生成可独立运行的复现脚本」**想法**对 Polynoia experiment-run 技能有价值（P1-2），但**源码不可直接借**——两个缺陷说明该功能未经真实运行验证，判定**演示级**。Polynoia 版必须：相对时间 + 正确模块制式 + 生成后自动 smoke run。

### 3.12 AI RCA：grounding 模板 + 本地回退（真实现，双路径）

- **trace-to-prompt**（`tracePrompt.ts`，161 行）：spanTree + %of parent + errorList≤40（:88）+ channel 统计表；buildSystemPrompt 的 grounding 规则：**只引用 trace 内证据、不编造数字、区分根因/效果、dominant child 下钻**；用户 prompt 五段结构（症状/证据/根因/修复/置信度）。
- **rcaEngine.ts**（275 行）：localStorage 配置（:28）；SSE 手工解析（:76-135）；generateFixPlan 含「不确定就说不确定」指令；**本地启发式回退** analyzeTraceLocally :229（dominant channel=avg×ops / 最深 error / 最贵 span）——无 API key 也能用。
- **knowledge.ts**（65 行）：7 条生态规则（mysql2/redis/express/pg/kafkajs/http/event-loop）入 system prompt。

> **借鉴判定**：与 Jarvis 证据原则同构（「每个事实句必须直接对应 source ref、明确标记推断、明确标记未知」，`UPDATE/Jarvis升级方案.md:1190`）。Polynoia 治理更强，**只借 prompt 结构**：五段式输出契约 + 「%of parent」相对量证据 + 本地规则回退路径（P2-3）。

### 3.13 其余机制速览（诚实判定）

| 机制 | 证据 | 判定 |
| --- | --- | --- |
| Heap 泄漏三规则 | `heap-parser.ts:305-359`：同名>100 实例且>10MB→high unbounded-cache；closure>1MB→medium；listener 名+>5MB→medium；GC root 路径=首条入边回溯≤10 步（简化） | 真实现（启发式规则，非支配树分析） |
| JIT 补丁 AST 等价校验 | `jit-patch.ts:221-267` @babel/parser 解析比对；失败→「equivalence could not be verified」诚实标注 | 真实现（校验失败不伪装成功） |
| OTel 摄取页面 | `otel-ingest/index.tsx`（99 行）手动粘贴 batch+点击 ingest；`otel-pipeline.ts` **eventRate:0 硬编码**（eventRate 告警永不触发）；畸形数据 catch 静默保旧拓扑 | **半真**：非自动持续摄取，是手动批处理演示 |
| Live Agent | `server/live-agent.mjs`（806 行）WS 命令 start/stop-tracing、GC、flame-stream、leak-detector、heap-snapshot、cpu-profile；buildFlameTree :401 | 真实现（V8 专属，Polynoia 不借鉴） |
| 快照历史/告警 | root-store.ts:84-113：快照记录内存态；告警 5s 去重 + cap 50 | 真实现（内存态，刷新即失） |

---

## 4. 核心功能蒸馏（README 33 项宣称分组核查）

| 组 | 功能（README 序号归组） | 源码证据 | 判定 |
| --- | --- | --- | --- |
| 数据查看 | 事件查看器 / 瀑布 / 搜索过滤 / 时间序列 / 校验器 | tracing-parser.ts、WaterfallChart.tsx、search-filter/time-series/validator feature | **真实现** |
| 流式导入 | 大文件流式解析（10MB 阈值 / ~0.5s） | §3.2；实测 324ms parity；阈值实为 16MB | **真实现**（阈值口径漂移） |
| .ndv 格式 | ~45% 体积 / 二进制导入导出 | §3.1；实测 44.2%；stack 丢失未宣称 | **真实现**（有损未披露） |
| 差分 | 差分调试 / 性能对比 / 回归检测 / 噪声过滤 | §3.3 全管线 + 20 测试 | **真实现**（O(band) 内存宣称偏差；基准未实测） |
| 因果 | 因果图 / 孤儿检测 / 环检测 / 虚拟节点 | §3.4 | **真实现**（out-of-order 边类型从未产出） |
| 分布式 | 服务拓扑 / 根因分析 / 时钟校正 / 关键路径 | §3.6 | **真实现**（PPR 非标准变体；关键路径简化；注释 median 漂移） |
| 流式 RCA | 在线根因预警 | §3.5 | **真实现**（duration??0 依赖上游；因果层全量重建） |
| 门禁 | Gate CLI / CI Baseline / PR 评论 | §3.7 | Gate CLI **真实现**；CI Baseline **半真**（无基线对比）；PR 评论 FAIL 路径推断缺陷 |
| 采集 | Exporter SDK / OTel 摄取 / 实时监控 | §3.8/§3.13 | Exporter **真实现**（OTLP 往返不等价）；OTel 摄取**半真**（手动批+eventRate:0）；Live **真实现** |
| 归因 | Trace-to-Code / 源码归因 / CPU 差分 | §3.9 + cpu-profile-diff/source-attribution feature | **真实现** |
| 内存 | 堆分析 / 堆差分 / 快照历史 / 内存时间线 / GC 日志 | §3.13 + heap-* feature | **真实现**（泄漏规则启发式；历史内存态） |
| JIT | JIT 洞察 / 自动补丁 | jit-analysis/jit-patch（19+12 测试） | **真实现**（AST 校验失败诚实标注） |
| AI | AI RCA / 追问 / 修复计划 | §3.12 | **真实现**（双路径，本地回退） |
| 复现 | Repro Generator | §3.11 双缺陷 | **演示级** |
| 报告 | 报告导出 / 分享链接 | report feature + lz-string | **真实现**（README 称 diff-style 报告实为静态表） |

---

## 5. 设计哲学与工程亮点（跨模块提炼）

1. **置信度是数据类型，不是文案**：edgeConfidence / evidenceConfidence / confidence clamp[0.3,0.95] / ambiguous 三态——每个推断都带可计算的把握度，且**上限封顶永不宣称确定**。
2. **降级显式建模而非静默吞掉**：virtual/orphan/cyclic 节点、skipped≠fail、worker 拒绝 OTel 时显式提示、JIT 校验失败明说——与 Polynoia「诚实能力标签」同源。
3. **纯函数 + 测试钉契约**：引擎零依赖可 Node 直测；.ndv 有损行为写成测试断言；性能基准环境门控不污染 CI。
4. **单一事实源派生一切**：因果 DAG→瀑布/依赖图；TracingEvent→所有分析——不存在两套互相打架的拓扑逻辑。
5. **反面教训同样密集**：注释漂移（SUB_STRUCTURE/median）、README 漂移（ECharts/10MB/17 示例/O(band)）、死代码（exporter grouped Map、out-of-order 边）、未运行验证的功能（Repro 双缺陷、perf-gate FAIL 评论）。**代码诚实度高于文档，但「测试覆盖到的地方诚实、没覆盖的地方失守」**——Repro/CI 评论恰是测试盲区。

---

## 6. 对照 Polynoia：能力映射与路线差异

### 6.1 Polynoia 现状速写（feat/tool-approval-modes @ 2b43ee8，锚点已逐一抽查）

Python 3.12/FastAPI 单体 Runtime（SQLite WAL + SQLAlchemy async，幂等迁移 ADR-007）+ React **18.3**/Vite/zustand 唯一 Web UI，Tauri 桌面壳 / Capacitor 移动壳复用同一 dist。agent 计算全部外包宿主已认证 CLI（PAP/ACP），每 agent 每会话一个 Git worktree。

| 子系统 | 状态 | 关键证据（本调研核实） |
| --- | --- | --- |
| 工具审批三模式 | 已实现+回归；确定性风险分类、SHA256 参数绑定、fail-closed；非 OS 沙箱 | `apps/server/polynoia/approval_policy.py`、`mcp/approval.py`、`docs/design/tool-approval-modes-2026-11-13.md` |
| 事件契约 | **EventEnvelope 统一信封**：event_type 命名空间所有权强制、schema_version+upcaster、**causation_event_id/correlation_id**、payload_hash canonical JSON、 sensitivity/retention | `runtime/events.py:159-202`（信封）、:229-252（EventSpec 所有权校验）、:307+（种子注册表） |
| 事务运行时 OpenRath（U2/U3） | 真实持久化：Run/Branch/Attempt/Envelope/Event/Outbox/Lease/WaitState/Checkpoint/Effect 十表；**旁路 recorder** 永不 gate 业务 + kill switch + restart-safe | `runtime/recorder.py:1-20`（两条硬保证 docstring）、`storage/models.py:755-1123` |
| **Trace 投影模型** | **已有规范化展示单元**：TraceProjectionRow（projection_level 由 policy 决定、source_manifest 只存引用+摘要）+ TraceFrameRow（kind/phase/status/**confidence**/risk_tags/source_refs/facts/frame_hash 幂等） | `storage/models.py:1229-1294`（confidence 字段 :1280） |
| 指标契约 + 基线门禁 | 真实且强：全部契约指标必报（反 metric-shopping）、baseline.status confirmed/waived + decision_ref；**MCP 工具形态，无 CLI 退出码** | `research/metric_contract.py:1-16`、`mcp/tools.py:1860`（_CheckMetricsTool） |
| 基准复现 provenance（U8） | manifest + 逐文件 SHA-256 + git_provenance + metric_impl_sha256 + verify_artifact；诚实边界（container digest unknown） | `benchmark/provenance.py:49/:93/:140/:246` |
| 治理 / 中介 | GateMem（U1）+ ReleaseGate 检测层与流式首-token 门禁（U5，默认 OFF）+ Jarvis shadow（U4+） | `governance/`、`mediation/`、`UPDATE/U5-ReleaseGate-检测层与流式门禁-实施基线.md`、web `preview/MediationPanel.tsx` |
| 科研工作流 | 技能驱动：22 个 builtin_skills + 五角色预设；实验台账 runs/ledger.csv 技能约定 | `builtin_skills/`（22 目录）、`builtin_role_presets/research/`、web `preview/DataPanel.tsx:9/:150-154`（ledger.csv 只读表） |
| Web 观察面 | commitStory 团队时间线（git log→叙事）、MemoryInspector、QualityPanel、DataPanel；**无执行级 trace 瀑布/因果 DAG UI**（grep waterfall/causal 仅命中 REST  hydration 因果边界注释） | `apps/web/src/lib/commitStory.ts:1-17`、`components/MemoryInspectorModal.tsx`、`views/QualityPanel.tsx` |
| 质量 | server **1758** 测试函数（实测 grep 计数）；web vitest；ruff+biome+mypy | `apps/server/tests/`、Makefile |
| 计算执行 | 宿主 subprocess；**Docker runner 已回滚**（2026-05-31 实现→06-01 回滚） | `docs/design/right-rail-roadmap.md:31` |

### 6.2 能力映射表

| NodeVerdict 能力 | Polynoia 现状 | 差距判定 |
| --- | --- | --- |
| 执行级瀑布时间线（虚拟滚动） | TraceFrameRow 有 occurred_at/phase/kind，**无时间线前端** | **空白**（数据模型已就绪） |
| 因果 DAG 唯一事实源 + 边置信度 | causation_event_id 显式父边**更强**；无 DAG 视图、无边级置信度 | **部分**：缺派生与呈现 |
| 置信度派生规则（confidenceOf/evidenceConfidence/clamp） | TraceFrameRow.confidence 字段存在（默认 1.0），**无派生规范** | **部分**：缺规则与 UI |
| 事件级差分对齐 + 噪声模型 + severity 评分 | metric_contract 是**指标级**；无事件序列差分 | **空白** |
| Gate CLI 退出码 + CI 门禁 | check_metrics 是 MCP 工具（agent 调用），**无 CI 可执行外壳** | **部分**：治理语义更强，缺外壳 |
| CI Baseline 对比 | provenance 有 manifest+verify，**无基线↔候选漂移对比**（Ergalics 方案 P0-2 已覆盖此缺口） | **部分**（与 Ergalics 借鉴项合流） |
| 流式导入大 trace | web 无大文件流式查看；台账在 SQLite | **空白**（需求强度待评估，P1） |
| .ndv 紧凑交换格式 | SQLite 已紧凑；跨工具交换走 JSON artifact | **后置**（仅互操作场景需要） |
| Repro 脚本生成 | provenance 锁输入不产脚本；experiment-run 技能约定 | **部分**：借想法不借代码 |
| 流式 RCA 在线预警 | Jarvis shadow 只读观察；无滑窗 blame 评分 | **空白**（算法面） |
| 时钟校正（保 duration 幂等平移） | 多 agent 时间线无 skew 处理 | **空白**（小机制） |
| OTel 互操作 | 非 OTel 生态；EventEnvelope 自有契约 | **路线差异**（可选导出桥） |
| heap/CPU/JIT/GC 分析 | Python 宿主，无 V8 产物 | **路线差异**（不借鉴） |
| Live Agent WS 采集 | recorder 旁路 + SSE 更强（治理/kill switch） | **已覆盖** |
| AI RCA grounding | Jarvis 证据原则 + source ref 治理**更强** | **已覆盖**（仅借 prompt 结构） |
| 审批/治理 | 三模式审批 + ReleaseGate + 删除 epoch **远强于 NodeVerdict（无治理）** | **已覆盖**（不借鉴） |

### 6.3 路线差异与约束（借鉴的前提）

1. **计算在宿主，不在浏览器**：NodeVerdict 的浏览器本地分析是其隐私叙事核心；Polynoia 的分析算法应落在服务端纯函数模块（pytest 直测），浏览器只做呈现。**前端组件（TS/React/D3）同构可带署名直接借；后端算法是 TS→Python 重写**——两者成本与风险完全不同，逐项区分。
2. **事件模型映射可行性（已对照实际模型核实）**：

| TracingEvent 字段 | EventEnvelope 对应 | 备注 |
| --- | --- | --- |
| channel | event_type（命名空间.名） | 直接映射，namespace 即 channel 分组 |
| operationId | correlation_id / aggregate_id | Attempt 生命周期用 aggregate_id |
| 显式父边 | **causation_event_id** | high 置信度，无需 containment 启发式 |
| timestamp | occurred_at（**ISO 字符串**） | 需转 epoch ms；recorded_at 可算记录延迟 |
| start/end 配对 | runtime.run_started / attempt 终态事件 | 生命周期事件对需 recorder 侧补齐（现有种子注册表 :392-418 只有 started/wait/unknown，**end 类事件需核实 U2 后续注册**） |
| duration | 由事件对计算 | **不抄 `??0`** |
| error | payload + RuntimeEffectRow 状态 | effect_unknown 等已有 |

3. **React 19→18**：NodeVerdict 用 React 19.2，Polynoia web 是 18.3.1。候选借用组件（WaterfallChart 等）只用基础 hooks/refs，无 19 专属 API（use()/Actions），兼容风险低但**落地前须逐组件核查**。
4. **Docker 已否决**（right-rail-roadmap.md:31）、**审批已强**：NodeVerdict 无任何审批/治理层，其「浏览器即沙箱」叙事不构成借鉴项。
5. **技能驱动≠产品面**：Polynoia 已有此诚实口径；本方案所有新增产品面（瀑布/差分/门禁 CLI）都以**已有结构化数据模型**（TraceFrame/EventEnvelope/metric_contract）为支撑，不新增 prompt 约定。

---

## 7. 学习借鉴方案

优先级定义：**P0** = 直接落地、高价值、契合现有架构；**P1** = 产品面增强、中成本；**P2** = 战略选项、需架构决策。每项含：借鉴什么 / 为什么 / Polynoia 落点（路径已核实存在）/ 工作量 / 风险与诚实边界。

### 7.1 P0：直接落地（4 项）

#### P0-1 执行级 trace 瀑布 + 因果 DAG 观察面

- **借鉴什么**：WaterfallChart 虚拟滚动组件（ROW_HEIGHT/OVERSCAN/probe 标签宽/shown-total footer，§3.10）+ 「因果 DAG 唯一事实源、瀑布从 DAG 派生」架构（§3.4）+ 边置信度可视化（edgeKind 着色：声明=实线、推断=虚线）+ 保 duration 的幂等时钟校正（§3.6）。
- **为什么**：Polynoia 的 TraceFrameRow/TraceProjectionRow 数据模型已就绪（含 confidence/phase/source_refs），但用户看不到「一次 Run 里各 Attempt/Effect 的时间分布与因果链」——这是 OpenRath 台账价值的最大呈现缺口，直接服务 U8 前端中介面板与「受治理、可审计」叙事。causation_event_id 显式父边意味着 Polynoia 版**比 NodeVerdict 更可信**（无 containment 猜测）。
- **Polynoia 落点**：web 新增 `apps/web/src/components/trace/TraceWaterfall.tsx`（借 WaterfallChart 骨架，MIT 署名 header）+ `CausalDagView.tsx`（D3 分层布局）；server `runtime/inspector.py` 增 trace 查询端点（读 RuntimeEventRow/TraceFrameRow，**经 TraceProjection 治理层，不裸读台账**）；映射器 `runtime/trace_view.py`（EventEnvelope→展示 span，纯函数，§6.3 映射表）。
- **工作量**：中（后端映射+端点 ~1 周，前端 ~1.5 周）。
- **风险/边界**：React 19→18 逐组件核查；**诚实标注**：causation 缺失的边标 low 置信度虚线（gap-healed 语义），绝不画成实线；投影级（status/summary/governed_detail）决定可见字段，瀑布不得绕过 projection_level 泄露 governed_detail 内容。

#### P0-2 实验差分：事件级对齐 + 噪声模型 + severity 评分

- **借鉴什么**：§3.3 全管线——指纹归一（ignore keys + 精度截断 + 键排序）、带限 DP（GAP/SUB_VALUE/SUB_STRUCTURE 代价 + 前后缀裁剪 + 带宽二分预算）、噪声掩码（GC/timer/空闲 gap 且前事件已闭合）、语义 differ 五类结构变化 + 值抖动过滤、severity=confidence×impact、cause/effect/ambiguous 三态。
- **为什么**：metric_contract 回答「指标是否达标」，但回答不了「基线与候选的执行过程哪里分叉、分叉是噪声还是回归」。事件级差分让「候选实验慢在哪一步、多了哪类调用、错误从哪引入」成为机器可判定结论，直接强化 U8 Benchmark 与科研 integrity 叙事。
- **Polynoia 落点**：新增 `apps/server/polynoia/research/trace_diff.py`（纯函数，零 SQLAlchemy，pytest 直测；TS→Python 重写）；ignore keys 换 run_id/attempt_id/conv_id/seed/timestamp 等；噪声模型适配 agent 场景（LLM 重试/轮询等待/审批等待=可配噪声类）；输出接 `mcp/tools.py` 新工具 diff_runs + web 差分面板（复用 P0-1 瀑布双栏）；severity 阈值进 metric_contract 的可选扩展字段（**契约变更仍是人类决策**）。
- **工作量**：中（算法重写+测试 ~2 周，UI ~1 周）。
- **风险/边界**：LLM 执行天然非确定——值抖动过滤须比 NodeVerdict 更激进，**默认只报结构变化**；带宽预算照搬防 O(n²)；**诚实标注**：ambiguous 就是 ambiguous，不强行归因；差分基准须自建（NodeVerdict 的 BENCH_DIFF 验收 5s 可作参考口径，其「well under a second」宣称未实测不可引用）。

#### P0-3 Gate CLI：check_metrics 的 CI 化外壳

- **借鉴什么**：退出码三态（0=pass/1=fail/2=输入错误）、skipped≠fail、--json/--report markdown、阈值键校验、CI 评论去重；**反面教材**：bash -e 吞 FAIL 评论（§3.7）。
- **为什么**：check_metrics 目前只能由 agent 在会话内调用——人类 CI/脚本无法直接执行同一门禁。「同一契约、两个入口（MCP 工具 + CLI）」让基线门禁脱离 agent 自觉，成为仓库级硬约束。
- **Polynoia 落点**：新增 `apps/server/polynoia/benchmark/__main__.py` 子命令或 `scripts/check_metrics_cli.py`（薄外壳，**直接 import `research/metric_contract.py` 的 validate_submission，零逻辑复制**）；退出码 0/1/2；--report 产 markdown（含 missing_metric_ids/non_numeric/contract_errors 与 baseline.status）；CI 示例用 `if ! python …; then …` + 评论步骤 always()，避开 perf-gate.yml 缺陷；`Makefile` 加 `make check-metrics`。
- **工作量**：小（~2-3 天，纯外壳+测试）。
- **风险/边界**：CLI 不做任何契约放宽——waived 语义原样透传；**诚实标注**：无数据指标报 skipped 而非 pass（NodeVerdict 语义），契约缺指标仍是 fail（Polynoia 语义更强，保留）。

#### P0-4 置信度派生与呈现规范（Jarvis 证据原则的量化落地）

- **借鉴什么**：confidenceOf 边分级（声明 high/推断 medium/愈合 low）、evidenceConfidence=closed/minSamples 样本量打折、clamp[0.3,0.95] 上限封顶、降级可计数（confidenceCounts/gapHealCount/orphanCount）。
- **为什么**：TraceFrameRow.confidence 已存在但默认 1.0 无派生规则——「字段存在」≠「诚实标注」。把 NodeVerdict 的量化规则映射到 Jarvis「事实/推断/未知」三态，让每个 TraceFrame 的把握度可计算、可审计、可呈现。
- **Polynoia 落点**：`runtime/` 新增置信度派生纯函数（输入：source_refs 完整性/事件闭合状态/样本量；输出：confidence+reason codes）；TraceFrame 写入路径接线；web TraceFrame 卡片置信度徽章（与 P0-1 边着色同一套视觉语言）；规范文档进 `UPDATE/` 对应 U4/U8 基线增补。
- **工作量**：小（~1 周）。
- **风险/边界**：**推断帧 confidence 上限 0.95、事实帧=1.0 但必须带 source_ref**——两态判据是「有无执行证据」而非模型自评；规则版本化（detector_versions 思路，U5 已有），避免置信度口径静默漂移。

### 7.2 P1：产品面增强（3 项）

#### P1-1 流式导入大 trace / 台账文件

- **借鉴什么**：§3.2 范式——可恢复状态机、qHead 游标、TextDecoder stream:true、Worker + session 防陈旧、「保留上限 ⊥ 聚合全量」、进度节流；**补其缺口**：durations 也要上限、流式结果补索引与排序对等。
- **为什么**：Polynoia web 查看大型外部 trace（OTel JSON / 实验事件流 / 历史台账导出）时全量 JSON.parse 会卡 UI；NodeVerdict 实测 21MB/324ms 证明范式可行。前端 Worker 代码同构可移植（React 无关纯 TS）。
- **落点**：web `apps/web/src/lib/streaming/`（借 streaming-json.ts 骨架，MIT 署名）+ `useStreamingTraceFile` 等价 hook；阈值口径**写进文档与代码同源**（避免 16MB vs 10MB 漂移）；与 P0-1 瀑布接线（流式聚合先行、明细按需）。
- **工作量**：中（~1.5 周）。**边界**：Polynoia 主台账在 SQLite 分页查询即可，此能力**只服务外部文件查看**，不替换台账读取路径；OTel 对象形态须支持（NodeVerdict worker 拒绝之，Polynoia 版补上或同样显式提示）。

#### P1-2 Repro 脚本生成（借想法，修双缺陷）

- **借鉴什么**：「从 trace 提取最慢/关键操作 → 生成可独立运行的复现脚本」想法 + 最慢优先+尾部补齐选择策略 + context 截断防膨胀；**不借源码**（§3.11 双缺陷：ESM/require 混用、epoch 时间戳溢出）。
- **为什么**：experiment-run 技能已有 runs/ledger.csv 与 provenance 清单，但「复现」仍是人类读 manifest 手动重跑。生成确定性部分的复现脚本（数据加载+计算步骤，**不含 LLM 调用**）让 U8 复现闭环有可执行产物。
- **落点**：`research/repro_script.py`（纯函数：trace→脚本 AST/模板）；experiment-run 技能调用；生成后**自动 smoke run**（宿主 subprocess，审批策略管辖）；时间用相对首事件偏移；模块制式与目标运行时一致。
- **工作量**：中（~1.5 周）。**边界**：**诚实标注**：脚本只复现确定性计算部分，LLM 步骤以「录制输出回放」占位并显式标记 non-deterministic；不宣称位级复现。

#### P1-3 长运行观察：滑窗基线 + blame 传播 + 未闭合惩罚

- **借鉴什么**：§3.5——25 分位低分位基线、10s 滑窗、child→parent 不动点 blame（damping 0.85）、openPenalty、evidenceConfidence 样本量打折、earlyWarnings 分级。
- **为什么**：Jarvis shadow 目前只读观察无量化预警；长 Run 中「哪个 Attempt 在拖垮整体、哪个挂起最可疑」可用此算法在线回答，且 openPenalty 与 WaitState/未闭合 Attempt 语义天然对应。
- **落点**：`runtime/` 或 `mediation/` 新增纯函数观察器（消费 EventEnvelope 流，**旁路模式：永不 gate 业务**，复用 recorder.py 两条硬保证）；预警经 SSE 进 MediationPanel；duration 从事件对计算（不抄 ??0）；因果层增量维护（不抄每 snapshot 全量重建）。
- **工作量**：中（~2 周）。**边界**：预警是**推断**不是事实，进 Jarvis 三态标注（P0-4 规范）；样本不足时 evidenceConfidence 打折而非硬报。

### 7.3 P2：战略选项（3 项）

#### P2-1 OTel 互操作导出桥

- **借鉴**：exporter 的「统一事件→OTLP」映射想法；**修复其缺陷**（每事件一 span、grouped 死代码）——Polynoia 版按 operationId 聚合回单 span，往返等价性写测试。
- **落点**：`benchmark/` 或 `runtime/` 导出器，EventEnvelope→OTLP JSON，供外部可观测工具（Jaeger/Grafana Tempo）查看 Polynoia 执行。
- **工作量**：中。**边界**：导出经 TraceProjection 治理层（敏感 payload 不出机器）；非核心叙事，观望外部需求。

#### P2-2 agent 调用拓扑 + 根因评分

- **借鉴**：topology 健康分级（err%/p95 相对基线）+ 反向 blame 思想；**不抄非标准 PPR**（入度归一启发式），若做用标准 personalized PageRank（networkx）。
- **边界**：Polynoia 单宿主多 agent，「服务」映射为 agent/技能较牵强；关键路径用经典 latest-end 而非 max-duration 链。**观望**，待多 agent 规模上来再评估。

#### P2-3 AI RCA prompt 结构增强

- **借鉴**：五段式输出契约（症状/证据/根因/修复/置信度）+ %of parent 相对量证据 + 本地规则回退路径 + 「不确定就说不确定」指令。
- **落点**：Jarvis/mediation prompt 模板与 `builtin_skills/` 实验分析技能；7 条生态规则换成 Polynoia 领域规则（审批等待/LLM 重试/worktree 冲突等）。
- **边界**：Jarvis 治理（source ref 强制、推断标记）已更强，**只借结构不借治理**；本地回退不得绕过证据原则。

### 7.4 跨切面工程实践清单（低成本高杠杆，随各项落地）

| 实践 | NodeVerdict 证据 | Polynoia 落点 |
| --- | --- | --- |
| 纯函数引擎 Node/pytest 直测 | shared/ 零 React 依赖；本调研 Node 24 直跑验证 | research/trace_diff、runtime/trace_view 等新模块零 SQLAlchemy |
| 有损行为写成测试断言 | ndv-codec.test.ts:56-68 stack 丢失显式测试 | 任何降级/截断/脱敏行为必须有命名测试钉住 |
| 性能基准环境门控 | BENCH_STREAM=1 / BENCH_DIFF=1 | 重基准 pytest marker 门控，默认 CI 不跑 |
| 降级可计数 | confidenceCounts/gapHealCount/orphanCount | TraceFrame 降级 reason codes 聚合进 QualityPanel |
| 置信度上限封顶 | clamp[0.3,0.95] | P0-4 规范：推断永不 1.0 |
| queue 游标防 shift O(n) | streaming-json.ts:74 qHead | web 流式缓冲照搬 |
| TextDecoder stream:true | worker :64-102 多字节跨界 | 任何流式文本解析必用 |
| session 防陈旧异步结果 | useStreamingTraceFile:122/134 | web 异步加载统一 session token（store.ts 已有 hydration 因果边界，同源） |
| 懒挂载 keep-alive | App.tsx:128-139 防闲置 worker/timer | web 重面板（瀑布/拓扑）按需挂载 |
| probe 实测标签宽 | WaterfallChart:94-108 | 借组件时保留，不退回字符数估算 |
| skipped≠fail | performance-gate.ts:167 | check_metrics CLI 与差分噪声判定统一语义 |
| CI 失败报告必达 | perf-gate.yml:49-53 **反面教材** | 门禁步骤 if 包裹 + 评论 always() |
| 阈值口径代码↔文档同源 | 16MB vs README 10MB **反面教材** | 阈值常量单一来源，文档引用生成 |

### 7.5 明确不借鉴清单

| 不借鉴 | 原因 |
| --- | --- |
| heap/CPU/JIT/GC/V8 栈分析 | Python 宿主无 V8 产物；Python traceback 归因远比 source map 简单，provenance 已锚定代码版本 |
| Live Agent WS 采集 | recorder 旁路 + SSE 已有更强实现（治理/kill switch/restart-safe） |
| Repro Generator 源码 | 双缺陷未经运行验证（演示级）；只借想法（P1-2） |
| 非标准 PPR / max-duration 关键路径 | 启发式变体；若做用标准算法（P2-2） |
| exporter eventsToOtlpJson 实现 | 每事件一 span + 死代码，往返不等价；只借映射想法（P2-1） |
| .ndv 丢 stack 的有损设计 | 证据字段不可丢（Jarvis 原则）；Polynoia 交换格式必须无损或显式声明 |
| 无治理/无审批的「浏览器即沙箱」叙事 | Polynoia 审批三模式 + ReleaseGate 远强；Docker 已否决 |
| ECharts 技术栈宣称 | 仓库无此依赖（文档不符），图表实为 D3 |
| lz-string 分享链接 | Polynoia 无浏览器分享场景；台账导出走治理层 |
| 内存态快照历史/告警 | 刷新即失；Polynoia 持久化台账已更强 |

### 7.6 落地顺序建议（与 U 系列对齐）

```
阶段一（~3-4 周，P0 主干）：
  P0-4 置信度规范（先行，供后续所有呈现用）
  P0-1 瀑布+因果 DAG ──┬── P0-2 事件差分（复用瀑布双栏与映射器）
                       └── P1-3 在线观察（复用因果层，可提前并行）
  P0-3 Gate CLI（独立并行，2-3 天即可交付）
      ↓ 产出：执行级可审计观察面 + 基线↔候选事件差分 + CI 硬门禁
阶段二（~3-4 周，P1）：
  P1-1 流式导入（接 P0-1 瀑布）→ P1-2 Repro 脚本（接 U8 provenance）
      ↓ 产出：大 trace 可看 + 确定性复现可执行
阶段三（视决策，P2）：
  P2-1 OTel 导出桥（外部需求驱动）→ P2-3 prompt 结构（随 Jarvis 迭代）→ P2-2 拓扑（观望）
跨切面（§7.4）随各阶段持续落地。
```

与现有规划对齐：P0-1/P0-4 服务 U2/U3 台账呈现与 U4 Jarvis 证据原则（`UPDATE/U4-Jarvis-Observe-Shadow-实施基线.md`）；P0-2/P1-2 服务 U8 Benchmark（`UPDATE/U8-Benchmark-实施基线.md`）与 metric_contract；P0-3 与 U5 ReleaseGate 流式门禁（`UPDATE/U5-ReleaseGate-检测层与流式门禁-实施基线.md`）同属「门禁确定性化」路线；P1-3 进 Jarvis shadow 观察层。**每项保持「技能驱动≠产品面」口径：新增产品面全部以已有结构化模型为支撑。**

---

## 8. 源码学习路径（建议阅读顺序）

| 步 | 读什么 | 收获 |
| --- | --- | --- |
| 1 | `README.md`（852 行）+ `src/app/App.tsx`（182 行） | 产品面全貌 + 无路由懒挂载形态 |
| 2 | `src/shared/types.ts` + `engine/tracing-parser.ts`（147 行，逐行） | TracingEvent 统一模型 + Normalize→Pair→Stats→Index 纯函数管线 |
| 3 | `engine/data-loader.ts`（77 行）+ `engine/ndv-codec.ts`（296 行，逐行）+ `test/ndv-codec.test.ts` | 三格式归一 + 二进制契约 + 有损行为测试钉法 |
| 4 | `streaming/streaming-json.ts`（275 行，逐行）+ `trace-analyzer.ts` + `trace-stream.worker.ts` | 可恢复流式解析全链 |
| 5 | `engine/causal-rebuilder.ts`（362 行，逐行）+ `causal-types.ts` + `trace-aggregator.ts` | 因果 IR 唯一事实源 + 边置信度 + 降级建模 |
| 6 | `differential/align.ts`（342 行，逐行）+ `fingerprint.ts` + `noise-model.ts` + `semantic-differ.ts` + `regression-scoring.ts` + `divergence.ts` | 差分全管线（本项目算法密度最高处） |
| 7 | `streaming/streaming-rca.ts`（304 行） | 滑窗基线 + blame 不动点 + 证据置信度 |
| 8 | `distributed/span-tree.ts` + `root-cause.ts` + `topology.ts` | 时钟校正 + 反向 blame（注意非标准 PPR） |
| 9 | `gate/performance-gate.ts` + `cli/check.ts` + `.github/workflows/perf-gate.yml` | 退出码门禁 + CI 接线（含反面教材） |
| 10 | `features/trace-viewer/components/WaterfallChart.tsx`（191 行） | 虚拟滚动瀑布（可直接借的组件） |
| 11 | `source/source-map-resolver.ts` + `code-linker.ts`（选读） | 无依赖 VLQ + 栈归因 |
| 12 | `ai/tracePrompt.ts` + `rcaEngine.ts` + `knowledge.ts`；`exporter/src/`；`test/*.perf.test.ts` | grounding 双路径 + 采集端 + 基准门控 |

---

## 附录 A：关键文件索引

| 主题 | 文件 |
| --- | --- |
| 统一模型/管线 | `src/shared/types.ts`、`engine/tracing-parser.ts`、`engine/data-loader.ts`、`engine/otel-adapter.ts` |
| .ndv 格式 | `engine/ndv-codec.ts`、`test/ndv-codec.test.ts` |
| 流式 | `streaming/streaming-json.ts`、`streaming/trace-analyzer.ts`、`streaming/trace-stream.worker.ts`、`hooks/useStreamingTraceFile.ts`、`test/streaming-bench.perf.test.ts` |
| 因果 IR | `engine/causal-rebuilder.ts`、`engine/causal-types.ts`、`engine/trace-aggregator.ts` |
| 差分 | `differential/{align,fingerprint,noise-model,semantic-differ,regression-scoring,divergence,index}.ts`、`test/differential-bench.perf.test.ts` |
| RCA/分布式 | `streaming/streaming-rca.ts`、`distributed/{span-tree,root-cause,topology}.ts` |
| 门禁 | `gate/{performance-gate,baseline}.ts`、`cli/check.ts`、`cli/check.mjs`、`.github/workflows/perf-gate.yml`、`features/ci-baseline/index.tsx` |
| 采集/互操作 | `exporter/src/{index,processor,spans}.ts`、`features/otel-ingest/index.tsx`、`engine/otel-pipeline.ts`、`server/live-agent.mjs` |
| 归因 | `source/{source-map-resolver,code-linker}.ts`、`features/source-attribution/` |
| 呈现 | `features/trace-viewer/components/WaterfallChart.tsx`、`app/App.tsx`、`stores/{root-store,ui-store}.ts` |
| Repro/AI/内存 | `engine/repro-extractor.ts`、`features/repro-generator/index.tsx`、`ai/{tracePrompt,rcaEngine,knowledge}.ts`、`engine/heap-parser.ts`、`engine/jit-patch.ts` |

## 附录 B：宣传 vs 实现核查表（诚实性审计）

| 宣称 | 实测 | 判定 |
| --- | --- | --- |
| .ndv ~45% 体积（README:244） | 实测 44.2%/44.9%/40.7%（三组，427k 事件级） | **真实现** |
| 流式 ~0.5s / 21MB（README:289） | 实测 21.2MB/200k 事件 324ms，parity=true | **真实现** |
| 流式阈值 10MB（README:288） | 代码默认 16MB，无调用方覆写（useStreamingTraceFile.ts:35） | **口径漂移** |
| 对齐「O(band) 内存」（README:297） | score 双行 O(band)，但 choices 回溯 O(n·band)（align.ts:118） | **宣传偏差** |
| 差分「well under a second」 | 测试验收 align<5000ms（BENCH_DIFF 门控）；本调研未实测 | 宣称强于验收（未核实） |
| 技术栈含 ECharts | package.json 无、全仓库 grep 0 命中；实为 D3+SVG | **文档不符** |
| 「17 example files」（README:225） | examples/ 36 样例；TUTORIAL.md:385 又称 20 | **文档滞后**（两处互相矛盾） |
| .ndv 无损往返 | error.stack 丢失（ndv-codec.ts:124，实测 490→0）；测试显式断言、README 未提 | **诚实简化**（代码层）/ 披露缺口（文档层） |
| CI Baseline「compare against known-good standard」 | measureTrace passed 硬编码阈值（baseline.ts:64），无基线存储/对比 | **半真** |
| PR 评论门禁报告（README:253） | perf-gate.yml bash -e 下 FAIL 即中止、评论步骤无 always()（:49-53，推断未运行）；报告静态表非 diff-style | **推断缺陷** + 文档不符 |
| Repro Generator 可运行复现脚本 | .mjs 下载名 + require 语法（运行即崩）；epoch 时间戳 setTimeout 溢出（时序失效） | **演示级** |
| OTel 持续摄取 | 手动粘贴 batch+点击 ingest；eventRate:0 硬编码（告警永不触发） | **半真** |
| exporter OTLP 导出 | 每事件（start/end 各一）生成一个 span，grouped Map 死代码，往返不等价 | **诚实简化**（功能可用，语义缩水） |
| 因果边类型 out-of-order | 类型声明存在但从未产出（grep 证实） | 死代码 |
| SUB_STRUCTURE 代价 | 头注释 :17 写 3，代码 :23 实为 5 | 注释漂移 |
| root-cause 基线「median」 | :62 注释误写，实为 25 分位（:40 同款 PERCENTILE_FOR_BASELINE=25） | 注释漂移 |
| 「personalized PageRank」 | 归一化用 caller 入度而非标准出度（root-cause.ts:186），启发式变体 | **宣传偏差**（算法命名） |
| 关键路径 | max-duration child 链（:105），非经典 latest-end 关键路径 | 诚实简化（未标注） |
| 拓扑/根因置信度 | clamp[0.3,0.95] 上限封顶（:359）；evidenceConfidence 样本量打折 | **诚实口径** |
| worker 流式支持 OTel | 非 array 形态显式拒绝并提示走普通导入（worker:109-120） | **诚实口径** |
| JIT 自动补丁 | AST 等价校验失败→「equivalence could not be verified」（jit-patch.ts:221-267） | **诚实口径** |
| AI RCA | 真双路径：LLM SSE + 本地启发式回退；grounding 规则入 system prompt | **真实现** |
| 流式 RCA「流式」 | 因果层每 snapshot 全量重建（streaming-rca.ts:126）；duration??0 依赖上游 | 口径漂移（聚合流式、因果非增量） |
| 流式内存上限 | 事件保留 250k 截断，但 durations 数组无上限 | 诚实简化（未标注） |

> **审计结论**：NodeVerdict 的**引擎核心（加载/流式/差分/因果）代码诚实度高**——有损行为有测试钉住、降级显式建模、置信度封顶；但**外围功能（Repro/CI 评论/OTel 摄取）是测试盲区，恰好是失守重灾区**，README 存在多处口径漂移与一处技术栈虚标（ECharts）。对 Polynoia 的启示：**「测试覆盖到的地方诚实」不够，诚实性必须覆盖到交付物全链**——尤其是「生成给用户运行的产物」（Repro 脚本）与「CI 失败路径」这类低频但高影响路径，必须有 smoke 验证。这与 Jarvis「不把推断伪装成事实」同源，但 NodeVerdict 用正反两面证明了它的边界。

---

*本方案基于 commit `8a953ad` 源码蒸馏；NodeVerdict 处于积极开发（基准 commit 2026-08-07），落地前建议对目标模块复核最新源码。所有 Polynoia 落点均已对照 `feat/tool-approval-modes`（`2b43ee8`）核实存在性；差分基准与 perf-gate CI 缺陷两处未实测项已在正文与附录 B 显式标注。*