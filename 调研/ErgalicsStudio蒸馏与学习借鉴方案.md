# ErgalicsStudio 蒸馏与学习借鉴方案

| 项 | 内容 |
| --- | --- |
| 调研对象 | [SnowLeopard-io/ErgalicsStudio](https://github.com/SnowLeopard-io/ErgalicsStudio) —— 浏览器中的科学计算工作站 |
| 版本 / 许可证 | v2.1.0（2026-11-09 发布）/ MIT |
| 蒸馏基准 commit | `172e4ab`（2026-11-15，Merge PR #69 feature/ai-agent） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 源码级精读（插件契约 / DAG 编译器 / 增量执行器 / 共享 IR 由本人逐行读）+ 四路并行子系统蒸馏（科学内核 / 科研工具+AI / 平台基础设施 / Polynoia 现状）+ 宣传口径逐条核查 |
| 对照基准 | Polynoia `feat/tool-approval-modes` 分支（写作平台已并入；含 DeepScientist 启发的科研 integrity 机制） |
| 路径约定 | Ergalics 侧均为仓库相对路径（本地浅克隆于 `/tmp/ergalics-studio`，临时）；Polynoia 侧相对本仓库根 |

---

## 0. 摘要（TL;DR）

ErgalicsStudio 是一个**完全运行在浏览器里**的科研工作站：React 18 + TS 5.7 strict + Vite 6 + Zustand 5，约 **33 万行 TS**、**263 个测试文件**、**163 个内置插件（19 学科）**、**33 个独立科研工具（7 组）**、**190 个示例数据集**。它不是 demo 堆砌：数值内核从零实现（特殊函数 / BDF / GMRES / NUTS / PCG32），可复现性是一条贯穿数据流（运行台账 → 血缘 → repro.lock → 补充材料包），插件 SDK 有冻结契约与兼容承诺，安全边界在源码里诚实标注。

**最值得 Polynoia 借鉴的五件事**（详见 §7）：

1. **「可复现是数据流而非孤立功能」**：所有运行统一记入一份带种子/参数/指标/输入输出哈希的台账，血缘图、A/B 对比、报告、补充包、复现锁全部从同一台账派生。Polynoia 的 OpenRath 台账已记 agent 回合，但**科研数据血缘（file→run→file）仍是技能约定 + CSV**。
2. **repro.lock v2 的漂移校验语义**：六类漂移 × 四种状态、CPU/GPU 双容差、可移植导出/导入 + 一键重跑。Polynoia 的 `benchmark/provenance.py` 已有清单与 SHA-256，缺的是**泛化到全部实验运行 + 漂移判定 + 复现产品面**。
3. **科研就绪四级徽章 + 统一科学输出栏**：每张图附带结构化数值结论（R²/RMSE/CI/收敛诊断），能力分级机器可判定。Polynoia 已有更强的 `metric_contract.py` 治理契约，缺的是**呈现总线与跨来源统一**。
4. **SDK 契约治理范式**：唯一事实来源 + 版本冻结 + 兼容承诺 + 迁移指南 + 零依赖脚手架 + 签名门禁。可直接套到 Polynoia 的 Skills / MCP 工具 / Adapter 三层扩展点。
5. **诚实性工程文化**：`fallbackReason` 写入运行记录、CPU/GPU 只承诺统计一致、注释即缺陷档案（EG 编号钉住历史 bug）、文档与代码漂移主动核查。与 Polynoia「诚实能力标签」路线同源，可系统化。

**路线差异警示**：Ergalics 是浏览器重计算（Pyodide/webR/WebGPU/DuckDB-WASM），Polynoia 是服务端宿主 CLI agent + Git worktree。**不要整体照搬计算路线**；借鉴其数据契约、治理范式与产品面，计算执行仍留在宿主。Docker 容器化在 Polynoia 已被明确否决（`docs/design/right-rail-roadmap.md`），本方案不涉及。

---

## 1. 项目概览

### 1.1 定位与产品形态

「浏览器中的科学计算工作站」：交互式数据探索 · WebGPU 原生计算 · 沙箱化插件系统 · 端到端可复现科研。四个入口模式对应四类用户：

| 模式 | 适合谁 | 做什么 |
| --- | --- | --- |
| 标准 Standard | 我有数据→我要结果 | 拖入文件按魔数+扩展名路由到匹配插件，最快路径 |
| 流程 Flow | 管线搭建者 | 63 个区块组合可视化数据流 DAG，拓扑运行、逐节点检查 |
| 积木 Block | 学习者 | 类 Scratch  Blockly 编辑器，「运行」帽子区块唯一入口 |
| 代码 Code | 脚本编写者 | Monaco + Python(Pyodide)/R(webR)/JS，切换语言经共享 IR 即时互译 |

三个 Web 界面合并部署到同一 GitHub Pages：官网（画廊/主题市场/插件市场，`website/`）+ 工作站（`<repo>/app/`）+ 文档（VitePress 独立 workspace `docs/`），`scripts/merge-deploy.mjs` 合并、`verify:site` 发布前探测 8 条关键路径，跨站导航回归在 CI 报错而非静默失效。

### 1.2 规模与交付事实（实测核对）

| 维度 | 事实 | 备注 |
| --- | --- | --- |
| 代码量 | `src/` 约 332,360 行 TS/TSX | 不含 docs/website/native |
| 测试 | 263 个 `*.test.ts(x)`，约 3852 个 it/test 调用点 | README 宣称 258 文件/4052 测试，口径有漂移 |
| 插件 | 163 个（153 科学自动加载 + 10 趣味手动），README 称 19 学科 | `src/plugins/builtin/` 22 个子目录（含 shared/fun；数学与统计在源码分 math/stats 两目录） |
| 科研工具 | 33 个，7 组（measure/model/data/signal/deliver/publish/utils） | `docs/technical/05` 仍写 26/6，源码已扩 |
| 示例 | 190 个数据文件 + 11 个 `.clproj` 工程 + 9 个 Python 程序 | `examples/` |
| E2E | 14 个 Playwright-core 脚本（headless Edge/系统 Chrome） | 默认注册 11 个，`--continue` 跑全部出汇总表 |
| CI | 5 条 GitHub Actions：ci / bench / deploy / release / security | security 每周 cron：OSSF Scorecard + CycloneDX SBOM + npm audit 阻断 |
| 性能预算 | 首屏 gzip 196.5KB / 246 个懒分包 | `budget-baseline.json`，超预算构建失败 |
| 版本治理 | Keep a Changelog + 语义化版本；SDK v1 契约冻结于 2026-09-12（commit `c7b7327`） | v0 实验期→v1 无破坏性变更 |

### 1.3 技术栈

| 层级 | 选型 |
| --- | --- |
| UI | React 18 · react-router-dom 7 · Zustand 5 |
| 语言/构建 | TypeScript 5.7 strict · Vite 6 |
| 3D | Three.js r185 + GLTF/STL/OBJ/PLY 加载器 + Draco/meshopt 解码 |
| 编辑器 | Monaco 0.52 · Blockly 13（懒加载 ~828KB chunk） |
| 计算 | WebGPU/WGSL（14 内核）· Rust crate `native/ergalics-core`（源码交付，发行走 stub）· TF.js 4.22（AI Trainer 懒加载） |
| 语言运行时 | Pyodide（CPython Worker）· webR 0.6（vendored，缺失回退 IR 引擎） |
| SQL | DuckDB-WASM（懒加载单例）+ Apache Arrow 21 |
| 科研 I/O | h5wasm · netcdfjs · fitsjs · parquet-wasm · zarrita（全部动态 import） |
| 版本控制 | isomorphic-git + LightningFS（浏览器）· simple-git（Node，回退 isomorphic） |
| 绘图/导出 | 自研 SVG 引擎 + jsPDF（光栅嵌入）· svg2pdf.js 在依赖里但**已刻意弃用** |
| 打包 | fflate（cspkg ZIP / 补充包）· lz-string（**仅分享链接**，非项目存储） |
| 测试 | Vitest 4（node 环境）+ Playwright-core + fake-indexeddb + jsdom |
| 文档 | VitePress（独立 workspace） |

### 1.4 版本与契约治理

- **SDK v1 冻结**（`docs/sdk/v1-contract.md`）：唯一事实来源 = 宿主 `src/types/plugin.ts`，文档是规范化转述，出入以源码为准。冻结后 API 面享受兼容性承诺。
- **迁移指南**（`docs/sdk/migration.md`）：逐 commit 契约演进时间线（v0 必需→v1 可选、同步→可异步），明确「没有破坏性变更」。
- **零依赖脚手架**（`templates/plugin-starter/`）：devDeps 只有 typescript；`sdk.d.ts` 是宿主契约的全局声明副本；入口编译为函数体（`new Function('api', source)` 执行，`return plugin;` 结尾）；四步流程 开发→构建→签名→发布，签名 CLI `scripts/sign-cspkg.mjs`。

---

## 2. 总体架构

### 2.1 分层

```mermaid
flowchart TB
    subgraph UI["React UI (src/pages · src/components)"]
        A1["工作台外壳: 顶栏/活动栏/多视图侧栏(文件·Git·插件)/标签页中央区/右侧参数面板/状态栏"]
        A2["四模式画布: 标准 · 流程DAG · Blockly · Monaco"]
        A3["33 科研工具整页 (ToolShell 统一布局, 可内嵌为中央区标签页)"]
    end
    subgraph State["状态与核心服务"]
        B1["Zustand stores: app/project/plugin/settings/editor/figure/notebook/lineage/terminal/…"]
        B2["核心服务: storage(IDB) · events · i18n · perf · fileFormat · vfs · git · sandbox · gpu · research/scienceOutput"]
    end
    subgraph Pure["纯 TS 核心 (零 React/DOM/store 依赖, Node 直测)"]
        D1["blocks: catalog(63) · compiler · executor · ops · render"]
        D2["editor: ir · codegen · parse · flow/convert · runtime/interpreter · studio-api"]
        D3["科研内核: stats · numerics · io · plot · repro · uncertainty · units · data-quality · errors · validation · chunked · dataeng · inference · lineage · experiment · figure · …"]
    end
    subgraph Runtime["运行时层"]
        C1["插件运行时: builtin(163) · marketplace · cspkg 加载器(Worker沙箱+签名) · 注册表/生命周期"]
        C2["语言运行时: Pyodide Worker · webR · IR 解释器 · DuckDB-WASM · worker-pool"]
        C3["GPU: gpu.ts 设备生命周期 · compute.ts PluginApi.gpu · wgsl.ts 14 内核 · CPU 回退"]
    end
    UI --> B1 --> Pure
    B1 <--> B2
    B2 --> C1 & C2 & C3
    A2 --> D1 & D2
    D1 --> C1
```

### 2.2 三条贯穿性设计原则

1. **纯核心 → store → 页面三层**：所有科学内核是纯函数/纯数据（零 React、零 DOM、零 store 依赖），可在 Node/Vitest 直测；副作用（IndexedDB、Pyodide、DuckDB、Git）全部隔离在 store/engine 单例层。这是 263 个测试文件能覆盖数值正确性的结构前提。
2. **宿主 ↔ 插件契约化**：插件只通过 `PluginApi` 与宿主交互，沙箱插件仅经类型化 RPC；宿主管理 Three.js 场景、2D canvas、GPU 设备、文件加载、参数持久化、运行记录。插件不触碰原始 GPU/DOM 对象。
3. **注册表单一事实源**：科研工具（`toolRegistry.ts`）、区块（`blocks/catalog`）、插件（`builtin/index.ts`）、市场（`marketplace.ts`）都是注册表驱动——路由/重定向/启动器/内嵌/分组全部从一条记录派生，新增工具 = 1 条记录 + 2 个 i18n 键。

---

## 3. 核心技术蒸馏（重点）

### 3.1 共享 IR 与四模式互译 —— 皇冠明珠

**设计模型**：明确借鉴 Microsoft MakeCode 的 blocks⇄text 模型（`src/editor/ir/types.ts:1-11` 注释自述）。IR 是积木/流程/代码三模式的**唯一事实来源**：JSON 可序列化 AST，可持久化、可跨 Worker 传输、可版本 diff。

**IR 结构**（`src/editor/ir/types.ts`，161 行）：

- `IRNode` 是按 `kind` 判别的联合，**刻意受限**：字面量/变量/集合/运算符/控制流/函数 + 超出积木质面的表达式（`Import`/`Ternary`/`FString`/`ListComp`/`Join`/`Lambda`）+ 数据源（`LoadCSV`/`LoadXYZ`/`Random`/`Range`）+ 变换（`Filter`/`Normalize`/`Sort`/`Select`/`AddColumn`）+ 统计（`Summary`/`Histogram`）+ 可视化（`PlotScatter`/`PlotLine`/`PlotHistogram`/`PlotPointCloud`）+ `GpuRun`/`StudioCall`。
- **兜底节点** `RawCode`（语句级）/ `RawExpr`（表达式级）：任何 IR 无法表达的结构（推导式变体、装饰器、R 管道…）**原样保留绝不丢失**，运行时跳过并在控制台报告一次降级计数。`RawExpr` 与 `RawCode` 分开，是为了积木转换器能emit带 output 连接的值区块而非语句区块。
- `IRProgram { version, body, functions, sourceLang, hash }`：`hash` 是内容指纹（非加密摘要，`ir/hash.ts`），同步引擎用它判断「哪一侧变了」而无需深比较。`makeProgram` 纯同步盖哈希。

**转换矩阵**（全部纯函数）：

| 转换 | 模块 | 规模 |
| --- | --- | --- |
| IR ↔ 流程 DAG | `src/editor/flow/convert.ts`（`irToFlow`/`flowToIR`/`mergeFlowIR`） | 525 行 |
| Blockly JSON ↔ IR | `src/editor/block/convert.ts` | — |
| 代码 → IR | `src/editor/code/parse.ts`（手写 tokenizer + 递归下降） | 1662 行 |
| IR → 代码 | `src/editor/codegen/core.ts` 共享 walker + python/r/js 薄包装 | 824 + 35 行 |
| IR 直接解释 | `src/editor/runtime/interpreter.ts` | 861 行 |

**语义一致性不变量**（`studio-api.ts:1-12` 注释明示）：IR 变换/统计节点是**表级**的，与 `studio.*` API 一一对应；流程区块执行器与 `studio.*` 背后是**同一份纯函数** `@/blocks/ops`；`studio.plot` 经 `render.ts` 的 RenderedView → 插件桥接，落到与流程 `viz.*` 完全相同的插件。因此「生成的代码」与「IR 解释器」语义永远一致。

**同步引擎的防丢失设计**（`src/stores/editorStore.ts` + `useFlowSync.ts`）：

- `syncFromFlow` 用 **`mergeFlowIR` 合并而非拍平**（`convert.ts:444-459`）：DAG 只能表达数据管线节点，print/loop/if/function/RawCode 语句留在原位，只替换管线语句；新增节点补在末端。
- **精确记忆 DAG**：`flowGraphs[id]` 保存原始图，因为 IR 对 flow-only 区块有损，重进流程模式不从 IR 重建画布。
- **图签名守卫** `flowGraphSignature`（`convert.ts:462-467`）：节点/连线/参数排序后 JSON 串，完全相同视为未编辑，忽略注水产生的防抖回声。
- **防清空守卫**：语言切换弹悬浮预览窗（Monaco 呈现可编辑参考翻译），显式「应用」才换缓冲；翻译为空**绝不静默清空**非空缓冲，只有「放弃并清空」经一次性 `forceBlank` 标记真正清空，另有一键撤销清空。
- 键盘输入 **150ms 防抖**同步回 IR，打字过程中积木/流程保持实时。

**代码生成的方言处理**（`codegen/core.ts`）：R 无 `and/or` 关键字→`&&/||`、模 `%%`、整除 `floor(a/b)`、`TRUE/FALSE`；JS 整除 `Math.floor`；Python `not` vs JS/R `!`；负字面量parenthesize防 `--5` 自减语法错误；R 无 Python 切片→DSL 辅助。

**解析器的诚实边界**（`parse.ts:1-16` 注释自述）：只解析**自家 codegen 产出的 `studio.*` DSL**，不是任意 Python/R/JS。具备缩进（Python）/括号（JS/R）感知的多行区块解析、共用表达式递归下降、三语言法术差异（`let`/`<-`/`->`/`%%`/`%/%`/`|>`/`%>%`/`next`）。无法辨识的结构整块保留为 RawCode。**完整自由语法永远在 Python 标签页（Pyodide）可用**；R 自由语法走 webR。

**往返测试固化**（`tests/editor/roundtrip-all-langs.test.ts`）：每个示例 × 每个起始语言 × 每个中间语言，比较**运行时语义**且检查返回文本已是规范形（**幂等，无重新格式化漂移**）；另有 `R_PY_LEAK` 正则守卫——生成的 R 必须是真 R，不得泄漏 Python-ism（`zip(`/`.append()`/`[:]`/`True` 等）成为死文本（IR 解释器能「放过」但真 webR 会拒绝）。配套 `sync-threeway`/`flow-convert`/`editorStore`/`examples-roundtrip` 单测 + `verify-lang-modes` E2E。

> **借鉴判定**：IR 三语言互译机制本身对 Polynoia 过重（Polynoia 不做积木教学），但「**受限 AST + 兜底节点 + 内容哈希同步 + 合并而非拍平 + 幂等往返测试**」这套**无损双向同步范式**适用于任何「图形编排 ⇄ 文本/代码」双视图产品（见 §7.3）。

### 3.2 流程 DAG：纯函数编译器 + 增量执行器

**编译器**（`src/blocks/compiler.ts`，272 行）：`compile(graph, registry) → CompileResult`，**纯函数、永不 throw**，错误以带代码的诊断返回：

- 诊断码：`duplicate_node` / `unknown_block` / `unknown_from_node` / `unknown_to_node` / `unknown_from_port` / `unknown_to_port` / `port_type_mismatch` / `type_mismatch` / `duplicate_input` / `missing_required_input` / `missing_executor` / `cycle_detected`，每条带 `nodeId`/`portId` 可定位。
- **两级类型校验**：`port.type`（数据种类）+ `port.dataType`（语义类型）分别检查；类型不匹配时仍记录 attempted input，避免 required-input 检查对同一端口二次误报。
- Kahn 拓扑排序（入度表 + 队列），`order.length !== nodeIds.length` 即有环。
- 编译产物 `CompiledRegion { id, nodes, executionOrder }`，节点含合并后参数（`defaultParams` + 实例参数）、输入/输出映射、执行器引用。

**执行器**（`src/blocks/executor.ts`，155 行）：`DagExecutor` 增量重算，注释里钉着三个微妙不变量：

| 机制 | 实现 | 为什么微妙 |
| --- | --- | --- |
| 增量缓存 + 脏值传播 | `cache: Map<nodeId, DataValue>` + `dirty: Set`；`invalidate(nodeId)` 用栈遍历**全部传递下游** | 改一个区块只重跑自身及下游 |
| 执行前先摘脏标记 | `runPass` 里 `dirty.delete(id)` **在 execute 之前** | 否则执行器内部 `markDirty()` 会被「已脏→跳过」守卫吞掉，失效静默丢失（注释明记此 bug） |
| 失败重标脏 | catch 里 `invalidate(id)` 再 throw | 失败节点下次 run() 重试，而非从后续 pass 静默消失 |
| 输出驱逐 | result === undefined 时 `cache.delete` | 停止产出的节点绝不供应陈旧值 |
| 并发合流 | `inFlight` promise，第二次 `run()` **加入**在途 pass 而非竞争 | 共享 cache/dirty 不被撕裂 |
| 真取消 | `cancel()` 置 aborted，**每个节点开始前检查** | 「停止」不再只丢结果——长链（N-body/大导入）曾烧 CPU 到完成（注释明记） |
| 节点上下文 | `getInput(portId)` 查上游缓存 / `getParam` / `markDirty` / `gpu` / `storage` / `onProgress` | 执行器无副作用，渲染经 `render.ts` 桥接 |

> **借鉴判定**：这是**可直接移植的编排内核范式**。Polynoia 的 OpenRath Run/Branch 图、科研工作流 DAG 可视化都可用「纯函数编译 + 诊断码 + 增量执行 + 合流 + 真取消」加固（见 §7.3）。

### 3.3 插件契约与 SDK v1 治理

**契约全貌**（`src/types/plugin.ts`，681 行，本人逐行读）：

- `PluginManifest`：id/name/version/author/description + `research?`（科研元数据）+ `signature?`（Ed25519）+ `entry`（内置=符号 id 由 `builtin/index.ts` 解析；cspkg=包内相对路径，拒绝对对路径/盘符/`..`）+ `formats?`（扩展名+MIME+**魔数字节前缀**）+ `category`（scientific/fun/utility）+ `sandbox`（isolated 默认/trusted）+ `nameI18n`/`descriptionI18n`。
- **科研就绪四级** `ResearchTier`（`plugin.ts:36-49`）：`research`（文献算法+参考解交叉验证+真实残差认证+bench/tests）/ `quasi-research`（真实数据+正确内核，可能缺部分科学输出/诊断/repro 钩子）/ `demonstration`（可载数据但输出主要是视觉）/ `educational`（参数滑块驱动、内置/近似数据、零维模型）。`PluginResearchMeta` 另声明物理量单位、内置验证基准 id、`reproducible`（同种子同输入确定性）、适用范围说明（中英双语）。**未评级=无徽章**（第三方包）。
- **参数面板 DSL**：8 类控件（range/select/number/checkbox/text/file/button/toggle），每个带 i18n 标签、`group`（同组并排自动换行）、`inline`、**`visibleWhen` 条件可见性**（`key`+`in`/`notIn`+`all` 合取子规则，数组=析取，表达「A AND (B OR C)」）。`isParamVisible` 纯函数解析——面板只显示当前真正生效的控件。
- `Plugin` 生命周期：**必需三件套** `manifest`/`init(api)`/`getParams()`，其余全部可选（宿主 `?.` 探测）——最小第三方包只实现 `render` 即可。可选：destroy/activate/deactivate/render/updateParams/compute(input,onProgress)/loadData/getSupportedFormats/renderToScene/onProjectSave/onProjectLoad。
- `PluginApi`（宿主能力面）：locale/`t`/onLocaleChange · setStatus · reportGpuTime/reportDataScale · notify(带 action) · **onCancel**（长计算应在步间检查取消标志干净退出）· **isActive**（后台插件完成回调**绝不画到活跃插件画布上**）· **log**（结构化、按 `plugin:<id>` 作用域、宿主缓冲并随运行历史导出——插件自己的 trace 挺过 reload 并随 bug 报告交付）· exportFile · **cache**（插件作用域 memoization，**全异步**因为沙箱里经 RPC；不持久化）· **gpu?**（仅 WebGPU 可用时存在，Worker 沙箱内恒 undefined）· openFile/readText/readBinary · getParam/setParam（项目作用域，沙箱里跨 RPC 变 Promise）· reload（自恢复：卸载→重建→重激活，不整页刷新）。
- **观测契约**：`PluginRunRecord { id, pluginId, pluginVersion(复现锚点), kind: data-import|compute|custom, label, startedAt, endedAt, durationMs, ok, error, detail }`；`ParameterSnapshot`（每插件版本化参数快照）。
- `Scene3DHandle`：宿主管理的 Three.js 场景（scene/camera/controls/renderer），`setVisible`（非 3D 插件激活时宿主自动隐藏，3D 坐标系绝不渗入 2D 视口）、`dispose`、`render`、`snapshot({transparent,width,height})`（离屏全质量导出）、`exportModel('glb'|'stl')`。
- `GpuComputeApi`：`available`/`backend: 'wasm'|'webgpu'|'none'`/createBuffer/compileKernel/run；`ComputeBufferHandle` 带 **destroy()**（注释明警：不调用则每个 compute pass 泄漏显存直到设备销毁）。

**治理范式**（§1.4 已述）：唯一事实来源 + 冻结 + 兼容承诺 + 逐 commit 迁移时间线 + 零依赖脚手架 + 签名 CLI。契约演进史本身被文档化（v0 四必需→v1 可选、同步→可异步、Scene3DHandle unknown→具体类型）。

### 3.4 沙箱隔离与 Ed25519 签名门禁

**.cspkg 包校验**（`src/core/cspkg.ts`）：

- 硬上限：16MB 包 / 64MB 解压 / 512 文件（:23-25）；**解压前扫 ZIP 中央目录**防 zip 炸弹（`scanZipCentralDirectory` :44）。
- `validateManifest`（:84）：id 正则、entry 拒 `..`/绝对路径/盘符、sandbox 枚举、**research 层级必须带非空 benchmarks**（防「自称研究级却无验证」）。
- `normalizeFileKeys`（:126）：**null-prototype map** 丢弃 `__proto__` 等危险键（原型污染防御）。

**Worker 优先隔离 + 类型化 RPC**（`src/core/sandbox.ts` + `plugin-worker.ts`）：

- 协议：host→worker `{id, method, args}` / 回 `{id, ok, result|error}`；worker→host 事件 `api|fn|log|api-reply|set-locale`。
- **回调穿越结构化克隆**：`{__fn: id}` token（`encodeArgs`/`decodeArgs` :97/:143），单调 id 防复用。
- **三档超时**：30s 默认 / 600s load·compute / 3s destroy（:57-63）。
- **failFast**（:414）：onerror/onmessageerror 时拒绝全部 pending、撤画布、terminate。
- worker 侧 `dispatchChain` **串行化防重入**（plugin-worker.ts:290）；boot **强制覆写 manifest.id** 防冒充（:267）；i18n 词典随 boot 下发使 `t()` 同步。
- **渲染桥**：宿主建 canvas → `transferControlToOffscreen` 转移进 Worker（:456）；沙箱内 `dom`/`three` 句柄恒 undefined（plugin-worker.ts:158-160）。
- **回退诚实性**：`evaluatePluginLegacy`（:207）`new Function` + 15 个遮蔽全局，**仅当 `isSandboxSupported()` 为假**才启用并标记 `legacy-fallback` 告警；**Worker 存在但 boot 失败时拒绝重跑**（cspkg.ts:344-353）——堵死「抛异常逃逸沙箱」。

**Ed25519 签名门禁（FR-05）**（`plugin-signing.ts` + `crypto-primitives.ts`）：

- **纯 TS BigInt 实现 Ed25519 + SHA-256**（避开 WebCrypto 兼容坑）；签名载荷 = `stableStringify`(去 signature 的 manifest) + entry 字节（:74），**CLI 与浏览器字节级一致**。
- 指纹 `ed25519:<SHA256(pub) 前 16 字节 hex>`；manifest 内嵌 `pub` 时与 fingerprint **交叉校验**（抓「声称可信指纹却嵌不同密钥」）。
- **两把钉扎公钥**（:327-351）：官方发行键 + 网站 demo 键。demo 键种子随网站公开，故 `allowTrustedMode: false` 使其签名包**永远只能进沙箱**（`trustedModeAllowedForKey` cspkg.ts:206）——签名与权限**正交**，公开密钥被结构性禁入 trusted。
- 篡改/畸形恒拒；未签名/未知键需**显式信任确认**（`CspkgSignatureError.needsTrustConfirmation`）；用户信任键持久化 IndexedDB，失败降级内存。内置插件 manifest 另有钉扎自校验（`verifyBundledManifestSignature` :279）。

**安全边界诚实声明**（`SECURITY.md:45-51` + README）：Worker 与页面**共享同源 IndexedDB**；`new Function` 回退**不是安全边界**；「插件作者是半可信协作者而非对手，最后防线是同源策略不是沙箱」；trusted 模式 = 全页面权限。

> **借鉴判定**：Polynoia 的 Skills 包导入 / MCP 工具信任可直接套用「ZIP 中央目录预扫 + null-prototype map + manifest 校验 + 签名⊥权限 + 显式信任确认」；RPC 三档超时/failFast/单调 fn token/串行 dispatch 可加固 PAP/ACP 适配器（见 §7.4）。

### 3.5 WebGPU 计算层与 Rust 核心

- **设备生命周期**（`gpu.ts`）：`initGpu` 合并在途请求（:41-73）；**epoch 守卫**防 reset 被迟到 init 覆盖（:46,112）；`device.lost` → 置不可用回落 CPU（:143）；`GPUOutOfMemoryError` → oom 标记（:125）。
- **计算面**（`compute.ts`）：`getGpuCompute()` 按设备缓存；WASM 绑定齐全走 `WasmCompute(backend:'wasm')`，否则 `NativeCompute('webgpu')`——**发行版实际走后者**。read 按 usage 分流（MAP_READ 直映射 / COPY_SRC→专用回读缓冲，finally destroy 防泄漏 :227-264）；write 显式校验 COPY_DST 与越界；run 支持稀疏 binding；每次 dispatch 触发状态栏活动指示。
- **14 个可复用 WGSL 内核**（`wgsl.ts`，2399 行）：particle / nbody(3D 全对) / histogram / heatmap / pointCloud / fluidCollide / fluidStream / fluidCurl(D2Q9 LBM) / wave(2D leapfrog) / matmul / fft(基2) / kmeans / binning / spmv。**每个内核配 pack/unpack 与数学一致的 CPU 版**（如 `advanceNBodyCPU`:365、`nbodyTotalEnergy`:421）。乒乓缓冲在插件侧：双 storage buffer 交替 dispatch，步进不回读，停止时一次读回交 Three.js。
- **引擎选择阈值**（`gpu-kernels.ts:82`）：matmul 16384 / fft 1024 / kmeans 2048 / binning 10000 / spmv 65536，`selectEngine` 小规模自动走 CPU；描述符绑定布局直取 wgsl.ts 常量防漂移。
- **Rust 核心的诚实口径**：`native/ergalics-core/` 五模块（lib/device/buffer/compute/utils），wasm-bindgen 导出；但 `utils.rs` 的 `detect_file_kind` **只识别 ZIP 与 '{' 两种魔数**（薄实现）。`scripts/make-wasm-stub.mjs` 幂等：真产物在即跳过，否则生成 `core_version()='wasm-stub'`、无 GPU 绑定的占位模块。**Rust 是「源码交付、不参与发行计算」**；唯一装 Rust 的 CI 是 deploy.yml（真 build:wasm）。
- WebGPU 不可用时 `api.gpu === undefined`，插件回退 CPU——行为一致，无需 GPU。

### 3.6 可复现性主干：RunRecord → 血缘 → repro.lock → 补充包

这是 Ergalics 最有体系价值的设计：**「可复现」不是孤立功能，而是一条数据流**。

**① 统一运行台账**（`src/core/experiment/record.ts:14-41`）：

```
RunRecord {
  id, source: flow|block|code|notebook|sweep|model|uncertainty|sql|inference (9 类),
  params, metrics, seed,
  inputFileIds, outputFileIds,
  inputsHash, outputsHash (FNV-1a),
  durationMs, failed (失败也留档)
}
```

存 IndexedDB `runs`（不入 `.clproj`）。`diff.ts:43 diffRuns` 键集并集排序做参数/指标 **A/B 对比**。

**② 血缘图**（`src/core/lineage/graph.ts:69 buildLineage`）：file→run→派生 file 双向边，悬空引用跳过；`layoutDag`（:144）Sugiyama 式：环安全最长路径分层 + 单趟重心排序 + 行居中。`analysis.ts` 另有 BFS 上下游可达/影响分析、git 提交标注、GraphML 导出。**「这张图由哪次运行、基于哪些数据产出？」始终可答。**

**③ repro.lock v2**（`src/core/repro/lock.ts`）：

- `canonicalJson` 递归键排序哈希；`collectCodeArtifacts` 收 flow/block/code/notebook 四类代码哈希。
- `verifyLock` **六类漂移**（data / code / params / seed / versions / dependency）× 四状态（changed / missing / added / incompatible）；版本偏斜仅 warn，更新 schema 拒绝。
- `reproduceWithLock` 注入 runner 顺序重跑；`relativeMetricError = |a−b| / max(1,|b|)`；**CPU 容差 1e-9、GPU 自动放宽 1e-6**。
- `snapshot.ts` 产**单文件 HTML 内嵌 lock + 页内验证器**，绝不嵌原始数据。
- 配套内核（`repro/`）：`mulberry32` 种子 RNG + 全局 setSeed/currentSeed；`hashString` FNV-1a 32 位 8hex；`createManifest {seed, 版本, 输入/输出哈希, graph}`；`dagToPython` Kahn 拓扑 + emitBlock 映射 scipy（χ² 显式 `correction=False`、bh→fdr_bh 对齐内核语义），未知块降级 TODO 注释、数据源留空 DataFrame——**是脚手架非全自动重放**（约覆盖 13 种区块）。

**④ 补充材料包**（`src/core/package/supplement.ts:123 buildSupplement`）：遍历 VFS 工作区树（与文件管理器所见一致），按 data/code/files 分桶，`manifest.json` 内嵌项目元数据 + **全部 runs + 血缘图** + 作者许可，可选 `buildLock` 生成 repro.lock，fflate zipSync；排除 .git/.ergalics。

**⑤ Git 钩子闭环**：pre-commit 校验 repro.lock 存在、pre-push 跑核心单测（**浏览器内 hooks 仅元数据，isomorphic-git 从不执行**——源码明注，见 §3.7）。

> **诚实缺口**：数据工程三件套（ETL/Schema/Synth）页面**尚未调用 recordRun**，不汇入台账/血缘——主干仍有支流未接。

### 3.7 Git 化项目与 VFS 存储

- **GitAdapter 单一接口**（`git/types.ts:165`，约 34 方法）：仓库生命周期（init/clone/isRepo）+ 读取（status 矩阵 staged/worktree 双字母 / log / diff hunk / branches / remotes）+ 写入（add/commit/checkout/branch/merge）+ 远程（push/pull/fetch）+ hooks + config + 文件级读写/重命名/readDir。
- **双实现**：浏览器 isomorphic-git + LightningFS（IndexedDB 'ergalics-git'，937 行）；Node 端 type-only import + 运行时 `require('simple-git')`，缺失回退 isomorphic。CORS 代理默认 cors.isomorphic-git.org，localStorage 可覆写。
- **规范提交**（`autoCommit.ts:38 generateCommitMessage`）：`<type>: details`，9 类（save/run/figure/manuscript…）；`commitWorkingTree` 干净树返回 null **去重空提交**。
- **项目↔仓库同步**：projectStore 保存后 `syncProjectSnapshot` 把项目写入 VFS `project.clproj`（projectStore.ts:520）；run/figure/save 触发 `commitWorkingTree`（:1030）——**快照镜像与 Git 提交解耦，Git 失败不阻塞 IndexedDB 主路径**。
- **Vfs 抽象**（`vfs/types.ts:26`，9 方法）：LightningVfs 与 Git **共享同一 IndexedDB 库**（零迁移）；`safeVfsRelPath` 防穿越；rename = copy+delete；Node 用 memory.ts。
- **存储韧性**（`storage.ts`）：IDB v5 七 store；事务 **oncomplete 才 resolve** 保证持久性；失败 promise 不缓存。OPFS 布局 `/ergalics/<pid>/<fid>/<i>.bin + meta.json`；`opfs-migration.ts:64` **逐文件 FNV-1a 哈希往返验证后才删 IDB 原件**，失败保留、幂等可重试。
- **纠偏**：`.clproj` 实为 **pretty JSON + NaN/Infinity 标签串无损序列化**（`types/project.ts:146-155`）；lz-string **仅用于分享链接**。README「项目经 lz-string 压缩」与源码不符。

### 3.8 科学计算内核

全部纯 TS、零 React，Node 直测。重实现与薄封装如实区分：

| 模块 | 核心机制（函数级） | 深度判定 |
| --- | --- | --- |
| **stats/special.ts** | `logGamma` Lanczos(g=7)+反射；不完全 Γ 级数/修正 Lentz 连分式（FPMIN=1e-300，1e-15 收敛）；`regularizedIncompleteBeta` betacf 连分式+对称分支防尾部下溢；`normalInv` Acklam 分段有理式；`studentTInv` 正态分位数做种+**动态扩张 bracket** 二分至浮点精度耗尽（修复固定 ±20 窗口截断 df=1 重尾）；χ²/F 逆固定 [0,1e6] 300 次二分 | 重实现，scipy/R 表值钉精度 |
| **stats 检验** | Welch 默认（双常量样本 0/0 自由度回退 pooled df）；Mann-Whitney 正态近似+连续性+结校正；BH step-up 后缀 running-min；`sanitizeP` NaN→1 防毒化；功效=非中心 t 正态近似（双侧含下尾项，EG1-104）；`extent` 手写循环避开 `Math.min(...arr)` 125k 参数上限崩溃 | 重实现 |
| **numerics**（约 3900 行） | LU 部分主元 / Householder `qrSolve`(rankTol) / Thomas；ODE：RK45(Dormand-Prince)、**变阶变步 BDF1-5**（变系数按实际节点间距重算 stencil，免历史重采样）、Radau IIA5；L-BFGS-B（投影线搜索替代 Cauchy 点，注释诚实标注简化）、SLSQP、NNLS；Brent-Dekker zeroin；样条/RBF；CSR+CG+**右预处理 GMRES(m)**（MGS+再正交化+Givens，保真残差）+ILU(0) | 教科书级重实现 |
| **io/scientific.ts** | `loadScientificData`：512B 魔数检测→switch 五加载器→统一 `RawVariable{Float64Array, shape, labels, attrs}`。**懒加载=解析库动态 import**（h5wasm/parquet-wasm/zarrita），数据本身仍整读（`readHead` 实为全量 arrayBuffer 且读两次）。Parquet `intoIPCStream→tableFromIPC` 合并全部 record batch（修复首批截断）；`asFloat64` 显式 Number(BigInt) 防 int64 抛错；Zarr 依赖 consolidated metadata，group 根缺失显式报错而非静默空结果；blob URL finally revoke | 适配层（价值在 float64 归一/BigInt 防御/错误语义） |
| **plot** | `niceNum/niceTicks`(1/2/5×10ᵏ)+退化域对称扩张；`renderSVG` 纯字符串拼接；`estTickWidth` **无 DOM 字宽表**定左边距；文本/属性分别转义；Okabe-Ito 色盲调色板；mplot3d 式正交投影 3D surface。**PDF 是光栅不是矢量**：`buildPDF` 用 canvas rasterizePNG(dpi/96) 嵌 PNG 进 jsPDF——注释明言 svg2pdf 把 π 映射成 Symbol 字体 ¼、重排柱形故弃用 | SVG 重实现；PDF 光栅容器 |
| **uncertainty** | percentile bootstrap（mulberry32，NaN replicate 剔除，scratch 复用）；`bootstrapEngine` auto 阈值 iters≥32768，6 种固定统计量走 WGSL，median 限 n≤1024（编译期烘焙 `array<f32,n>`+手写迭代快排 sortN），任意 JS 统计量强制 CPU 并记 **fallbackReason**；GPU 失败非 Abort 一律回落 CPU；≤65536 次/块，块间进度+AbortSignal+setTimeout(0) 让出主线程 | 重实现（GPU 面限固定内核族） |
| **uncertainty/pcg.ts** | **PCG-XSH-RR**：64 位 LCG 用 u32 对 16-bit schoolbook 乘法模拟，TS 与 `PCG32_WGSL` **逐行对应**；契约明确：同引擎同种子**位级一致**，CPU(mulberry32) vs GPU(PCG32) 仅**统计一致** | 重实现，双语言契约 |
| **uncertainty 诊断** | `splitRHat` 链对半劈；ESS 用 Geyer 初始正序列截断+`autocorrelationFFT` 圆卷积；`hdiSorted` 最窄滑窗；gpu-mcmc 每线程一链、链状态驻留 buffer、每 dispatch 2048 步 | 重实现 |
| **units** | 7 维指数向量 Float64Array [m,kg,s,A,K,mol,cd] + SI scale；递归下降 tokenizer 解析 `J/(mol·K)`、`m/s^2`；词头 Q..y 最长优先匹配；**°C/°F 仅按差值处理**（Δ°F=5/9K），偏移换算明确放弃（与线性量纲代数不兼容）；sigfig 字符串分解有效数字 | 重实现 |
| **chunked** | 异步生成器 `chunkedRead/chunkedReadStored` 共用 `chunkedReadFromLines`；50k 行/块；前 1000 行样本锁列型（任一有限数值 token→f64）；header 一次性判定（EG2-20 修复标签行反复吞头）；`dataLines` 生成器免整文件 split；列投影 take[]；idb/opfs 双后端语义一致 | 重实现 |
| **inference/nuts.ts** | Betancourt 多项式轨迹采样、递归树倍增 MAX_DEPTH=10、双端动量 U 形判据、ΔH>1000 发散；warmup **Dual Averaging**（γ=0.05,t0=10,κ=0.75）+findReasonableEpsilon；模型编译含约束变换 Jacobian 项、**数值梯度**；链为**顺序执行纯 TS**（非 Worker/WASM，注释自认）；**PSIS-LOO 是简化版**（权重 0.2·max 截断、无 GPD 重拟合、Pareto-k 用 Hill 粗估，文件头明示）；WAIC 标准式；PPC 在 diag.ts | 重实现（LOO 简化诚实标注） |
| **model** | OLS Householder QR（免正规方程）全系数表+杠杆/Cook 距离；Logistic IRLS+Wald+分离检测；Ridge 种子化 K 折 CV 选 λ；`StreamingNormalEquations` 供分块大数据 OLS | 重实现 |
| **profiler** | 单遍流式 Welford + 蓄水池分位数/MAD + 修正 z 离群 + HLL 基数 + Space-Saving TopK；确定性 0-100 质量分 | 重实现 |
| **signal** | radix-2 FFT / Welch 50% 重叠 / SG 最小二乘卷积系数 / X-11 式加性分解 / PACF Durbin-Levinson | 重实现 |

**数值基准钉法**（抽查证实）：`tests/stats/special.test.ts` 用 scipy/R 表值钉精度（erf(1)=0.8427007929@1e-7、tInv(0.975,10)=2.228138852@1e-6、χ²/F inv-cdf 往返）；`tests/uncertainty/gpu-engine.test.ts:92-107` 同种子下新引擎与 legacy `bootstrapCI` `toBeCloseTo(…,10)` 位级对齐，GPU 真机测试 `describe.skipIf(!hasGpuEngine())` 门控、端点相对误差<1e-3 统计一致；`tests/repro/lock.test.ts` 按 AC 逐条钉六类漂移。

### 3.9 可靠性层：错误分类法 / Result / 校验 / 数据质量

| 模块 | 机制 | 证据 |
| --- | --- | --- |
| **errors/AppError** | 18 个**稳定 code** + severity + retriable + details；`causes()` 防环生成器 + 可序列化 cause 链 | AppError.ts:21,88 |
| **errors/Result** | `Result<T,E>` ok/err/wrapSync/partitionResults——**把预期失败变值**而非异常 | result.ts:13 |
| **errors/registry** | 按 `code\|message` 签名去重计数 + 100 条环形缓冲 + 全局捕获 | registry.ts:52 |
| **validation** | `(value, path) => issues[]` 函数组合（objectSchema/arrayOf/union/chain）；`IssueBag.merge` 前缀拼接路径；`parseJsonText` 从 SyntaxError 正则抽 offset→行列+预览，空串显式报错防静默清参 | validation/parse.ts:52 |
| **data-quality** | 声明式 `ColumnExpectation/TableExpectations`（含复合 uniqueKeys）；`evaluateQuality` **lazy 全收集**；`QualityIssue` 带 rowIndices（cap 50）+ 真实 rowCount；profile 单遍画像+IQR 离群+反推 schema；`splitRows` 按 error 级行证据分 accepted/rejected（**dead-letter 模式**，warning 不隔离） | types.ts:22-56, evaluate.ts:53,329, quarantine.ts:29 |

**GIGO 防线闭环**：Result 值化边界错误 → lazy 校验全收集 → 行级证据 → quarantine 隔离，**99.9% 好行不被坏行阻断**。

> 纠偏：README 宣称「退避加抖动重试」在 errors/ 未见，实际只有根级 `lazyRetry.ts` 固定 400ms 线性退避×3 + ChunkLoadError。

### 3.10 Python/R 运行时与终端

**Pyodide**（`src/core/pyodide/`）：

- 会话级单客户端（code-runtime.ts），跨模式/项目切换存活；**中断 = terminate + 重生**，无需 SharedArrayBuffer（pyodide-client.ts:480-489）；boot 地址与 Promise 记忆化，重启不重复初始化。
- 注入 **526 行 `studio` 模块**（studio.py.ts）：DataTable 镜像 JS 语义，`_FILES` 预注入使 `studio.load` 同步。
- pandas/matplotlib/sympy/scipy wheel **同源 vendored**；`detectAutoLoadImports` 解析 import 后按需 `loadPackagesFromImports`（pyodide-worker.ts:78-119）；pinned 包 localStorage 持久化开机自动装；preflight 用 GET force-cache 探测（SW 只缓存 GET）。
- REPL 续块（TerminalPanel.tsx:80）：尾 ':' 或括号未闭合 → Enter 续行。

**R**（`src/core/r/`）：`createRRuntime` 先试 vendored webR 0.6（探测 globalThis.WebR → 同源 webr.js），失败记录 **fallbackReason** 回退 `BuiltinIRRuntime`（R 文本→parseCodeToIR→共享 IR 解释器，永不 reject）。**诚实标注**：webR 无 JS→R 回调注册，`studio.plot` 在全运行时是 **no-op**，完整 studio 语义只在 IR 引擎（webr-runtime.ts:20-25,66）。

**终端**（`src/core/terminal/`）：多会话**共享一个解释器**，只隔离 transcript/cwd/历史；'run' 会话即全局运行控制台镜像。shell 无关命令归一（ls/dir、cat/type、clear/cls）；Python 侧命令翻译成小 Python 程序走同一 REPL 通道，保守解析不劫持 `dir(x)`；host-commands（open/touch/reset/pip/env/git）直达工作台；run-file 按扩展名分派 py→Pyodide、js→IR、r→R。**不是真 shell**（shell 命令是 Python 翻译）。

**worker-pool**：≤min(cores,4) 懒槽位 + FIFO，协议 `{id,task}/{id,progress}/{id,ok,result|error}`，无 Worker 内联降级。

**perf**：rAF 1s 窗口 FPS/帧时 + 终身统计；**「GPU 内存」实为 navigator.deviceMemory 粗估**（注释自认 WebGPU 不暴露显存）；JS heap 仅 Chromium；内核执行 100 条环形记录。

**界面韧性**（`lazyRetry.ts`）：懒加载模块失败 3 次递增退避，穷尽抛 ChunkLoadError → ErrorBoundary **恢复卡片**（用户选重挂载/刷新，**绝不自动整页刷新**以免丢仿真与未存工作）。

### 3.11 质量体系：测试 / 基准 / CI / 安全

| 项 | 机制 |
| --- | --- |
| 单测 | Vitest node 环境，263 文件按领域平铺 + core/blocks/chem 等子目录；**studio.py 测试用真 CPython + numpy**；fake-indexeddb 模拟 IDB |
| 数值基准 | scipy/R 表值钉精度；CPU/GPU 双容差；GPU 真机测试门控（§3.8） |
| 语义基准 | 三语言往返幂等 + R_PY_LEAK 守卫（§3.1）；lock 六类漂移逐 AC 钉（§3.6） |
| bench | `src/core/bench` 四类（import/compute/render/memory）；`bench-compare.mjs` 坏方向 >±10% 才 fail；**按平台分基线**（baseline.linux-x64.json 等）；HTML 报告附 release |
| 构建预算 | `budget-baseline.json` 首屏 gzip 196.5KB / 246 懒分包，超预算构建失败（`build-budget`） |
| ci.yml | citation 检查→tsc→eslint→stub→vitest→build:web→build-budget；独立 e2e-smoke job（系统 Chrome） |
| deploy.yml | **唯一装 Rust**：真 build:wasm→app/+website 根→merge→verify-site 8 路径 |
| release.yml | stub 构建 + dist 归档 + CITATION.cff + 可选 Zenodo |
| security.yml | 每周 cron：OSSF Scorecard、CycloneDX SBOM、npm audit high/critical 阻断（**带文档化 GHSA 豁免账本**，当前为空） |
| E2E | 14 脚本；`e2e-run.mjs` 默认 11，`--continue` 跑完全部出汇总表，`--parallel <n>`；lang-modes/r-runtime/site 不在默认集 |

---

## 4. 核心功能蒸馏

### 4.1 33 科研工具注册表（7 组）

**契约**（`src/pages/research/toolRegistry.ts:29-72`）：`ResearchTool { id, path, legacyPath, icon, titleKey, descKey, group, inGrid, requireProject, component(lazyRetry 分包) }`。33 条记录驱动 `/studio/:toolId` 单路由、旧 `/#/<id>` 自动重定向、启动器分组；`openToolEmbedded`（:212）切 standard 模式 → `appStore.setEmbeddedTool` → 导航 `/workbench`，实现**工作台内嵌为中央区标签页**。`ToolShell` 统一「返回 + 图标标题 + 语言主题 + StatusBar」三段布局；requireProject 由路由渲染 EmptyProject 门禁。

| 组 | 工具 | 机制要点 |
| --- | --- | --- |
| measure | 不确定性 / 数据画像 | bootstrap CI·MC 传播·MCMC（CPU/WGSL 双引擎，R-hat/ESS）；流式列画像·相关矩阵·质量评分 |
| model | 模型实验室 / Inference Forge / 模型推理 / 参数扫描 | OLS·逻辑·岭·多项式回归+残差诊断；HMC/NUTS+WAIC/LOO/PPC；WebGPU 跑 ONNX；网格/列表/LHS 批量实验+响应面 |
| data | SQL 工作台 / 数据血缘 / Figure Studio / 分析 / 清洗向导 / ETL / Schema / 合成数据 / 工作区文件 | 见 §4.2/4.3；DuckDB-WASM 查询项目文件自动接血缘 |
| signal | 信号实验室 / Notebook / 实验记录 | FFT/Welch/SG/ACF/PACF/季节分解；Markdown+Python 混合单元格（专用 Pyodide）；运行历史 A/B |
| deliver | 报告生成器 / 可复现锁 / 补充材料打包 / 课程模式 / 作品画廊 | 单文件自包含 HTML；repro.lock 导出/导入/漂移/一键复现；论文随附 ZIP；lock-vs-lock 离线批改；本地画廊 |
| publish | LaTeX 编辑器 / 引用管理 / 协作科研笔记 / 预印本发布 | 见 §4.6 |
| utils | 单位换算 / 计算器 / 格式转换 / 有效数字 / 摩尔质量 / 快速统计 | 免项目小工具 |

### 4.2 数据工程四件套（`src/core/dataeng/`，纯函数、全有测试）

| 工具 | 核心机制 | 证据 |
| --- | --- | --- |
| **ETL** | `EtlStep` 10 种**可序列化**变换（filter/map/reduce/join/groupBy/pivot/melt/impute/normalize/coerceType）；`applyStep`→`runPipeline` 逐步记录 rows/ms；map 用 `new Function` 解构列名的表达式沙箱；导出 `toPandasCode/toRCode/toSqlCode`（SQL 为 CTE 链，**pivot/melt 因列值未知输出占位模板**——诚实）；`stepsToFlowGraph` 映射积木 DAG | etl.ts:58,314,746,931,1019,1112,1228 |
| **Schema** | `inferSchema`：7 类列型+regex 指纹、主键候选（uniqueRatio=1 且无缺失）、函数依赖 A→B（**≤40 列防 O(c²n)**）、Pearson≥0.7；`toJsonSchema`(draft-07)、`validateAgainstSchema` 行级校验；`diffSchemas` **7 类漂移**（增/删列、型变、可空性、类目扩/缩、范围漂移）按 info/warning/error 分级；`suggestContract` 数据契约 | schema.ts:58,87,429,529,630,784-942,968 |
| **合成数据** | `fitNumeric` 对 normal/lognormal/uniform/exponential 按 **KS 择优**；高斯 Copula：秩→Φ⁻¹ 正态得分→相关阵→`jacobiEigen`+`makePsd`（特征值钳 1e-8 再归一对角）→`choleskySafe`（递增 jitter 兜底）→采样 z=L·N(0,I)→Φ(z)→经验分位逆变换；**ε-差分隐私** Laplace 逆变换噪声（24-bin 直方图边缘/类目频率/缺失率加噪）；**k-匿名**（数值准标识符 8-bin 中点泛化 + 小于 k 的等价类抑制）；`qualityMetrics` KS/TVD/相关差/缺失率差综合评分（**空列不计入防虚高**） | synth.ts:356,525,583,629,655,687,712,745,823,965 |
| **清洗向导** | 5 类步骤判别联合，**不可变前缀重放**即前进/回退/撤销；`script.ts` 导出语义逐格对齐的 Python 脚本（studio.load） | cleaning/steps.ts:1-15, script.ts |

> 缺口：ETL/Schema/Synth 页面未调用 recordRun，尚不汇入台账/血缘。

### 4.3 Figure Studio 与投稿链

- **期刊模板**（`figure/compose.ts:51 JOURNAL_TEMPLATES`）：IEEE/Elsevier 单双栏 **mm 栏宽** + Okabe-Ito 色板。
- **组合**（`composeFigure` :161）：嵌套 `<svg x y>` viewport 拼单张 SVG，a/b/c 标签、**网格钳 20 防恶意 spec**、tag 转义。
- **导出**（`exportFigure` :247）：SVG / PDF / 600dpi PNG——**PDF 内嵌同 dpi 栅格**而非矢量。
- **推送桥**（`sheet.ts:50 pushPanelsToFigure`）：插件→figureStore 统一推送，全部科研级插件带「发送至 Figure Studio」动作。
- **投稿预检**（`submit/checklist.ts`）：image/annotation/text/metadata 四组规则（dpi、色模式、字体嵌入、标签格式、最小字号 pt、格式白名单），**失败项带 fix key + 控件 DOM id 可定位**。
- **图注起草器**（`caption.ts draftCaption`）：纯模板 + 统计叙事填充，**无 LLM**。
- 另有 3D 场图面板。

### 4.4 推断 / 建模 / 扫描 / 画像 / 信号

机制见 §3.8 表（NUTS/OLS/Profiler/Signal 均真实现）。补充产品面：

- **Sweep**：`expandPlan` grid/list 全笛卡尔积、全 LHS 分层抽样，**混合显式拒绝**；`runner.ts` 注入 executor、**按 cell key 断点续跑**；响应面（`pages/sweeps/surface.ts`）是 1 轴均值折线 / 2 轴多线+热力网格，**非拟合曲面**。
- **SQL 工作台**（`sql/engine.ts:206`）：懒加载单例动态 import DuckDB-WASM；`registerFileText` + `read_csv_auto/read_json_auto` 建表；**FNV 内容指纹防同名异容**；**消失文件 DROP 防跨项目泄漏**（:257-283）；查询 timeout/AbortSignal 竞速，**超时即 hardReset terminate worker 丢单例**（:288-346）；`arrowTableToResult`(:149) 处理 bigint 安全界/Date/blob；结果存回 CSV 并 recordRun（outputFileIds 接血缘）。
- **Notebook**：cell 模型 + `mdToHtml`（marked+DOMPurify，mermaid/TeX 先抽占位节点再异步升级）；执行在 `stores/notebookStore.ts:41-59` **专用 createCodeRuntime 实例**（懒建、卸载保活、项目切换才 terminate）；stopRun 直接杀 worker 解死循环；完成汇入台账（source notebook）。
- **Report**（`report/builder.ts:462`）：六类章节→单文件 HTML；JSON 走 `<script type="application/json">` 且 **`<`→`\u003c` 防逃逸**（:126-129）；`reportJs`(:288) **零依赖 vanilla 控制器**实现筛选链+表格排序。

### 4.5 AI 助手：离线规则 + 在线 tool-calling（真实现，双路径）

| 路径 | 机制 | 边界 |
| --- | --- | --- |
| **离线** | 5 类意图（相关/回归/分布/检验/滤波）中英关键词+槽位正则 → `synthesizeCode` 生成 studio.* 代码；**API 白名单从真实 studio.py 源码正则提取**（intents.ts:55-79）——绝不发明 API | 覆盖面窄，规则模板级 |
| **在线** | OpenAI 兼容 fetch（provider.ts:204），**双门禁**（显式授权 + 已配置端点）；`agent.ts` 真 tool-calling 循环 **MAX_STEPS=8**，mutating/vision 工具按权限过滤，**11 个宿主工具**（激活插件/设参/按按钮/读数据/读科学输出/run_code/截屏）返回 **MCP 内容块**；失败降级离线 | 步数上限硬编码 |

### 4.6 发布链：LaTeX / 引用 / CRDT / 预印本（含诚实判定）

| 功能 | 判定 | 证据 |
| --- | --- | --- |
| **LaTeX 编辑器** | **半真**：`renderLatex` 产出可编译 .tex（6 期刊模板）；预览是 KaTeX + 自写子集 HTML 渲染器；**PDF 无 TeX 引擎**——jsPDF 文本 API 按模板双栏/字号重排预览内容，图以 SVG 栅格化嵌入，是「近似预览的排版」而非 LaTeX 编译产物。v2.1.0 changelog 称嵌入 CJK 字体、300DPI 图 | publish/latex.ts:1-13, pdf.ts:1-16 |
| **引用管理** | **真实现**：容错 BibTeX 解析（括号/引号/#拼接）、7 种引用风格与 LaTeX **共用同一 BibEntry 模型**、DOI 经 doi.org **CSL-JSON 内容协商**（citation.ts:515-523，fetch 可注入）、库内引用图（:591） | core/citation.ts |
| **CRDT 协作笔记** | **真自研 RGA**（非 Yjs）：每码点一原子（id=counter@site，after 指针），删除留墓碑，(clock,site) 定序，全量快照合并**幂等可交换**，收敛性有测试（tests/publishCore.test.ts:392）；replaceAll 前后缀最小 diff。**但传输仅 BroadcastChannel 同源跨标签页**（collab.ts:408-416），无跨设备网络层；全量快照 O(n)/消息、墓碑不回收——**单机演示级协作，算法本体扎实** | publish/collab.ts |
| **预印本发布** | `buildArxivPackage` 本地 fflate 打 .tex+bib+图+repro.lock+徽章 SVG+CITATION.cff，**不上传** | core/publish/ |
| **课程模式** | 核验是 **lock-vs-lock**（数据指纹+params/seed+指标容差，身份无关，**不执行代码**） | course/verify.ts:1-13 |
| **作品画廊** | localStorage 本地镜像 + **默认私有净化**（剥原始数据表），v1 无上传 | core/gallery/ |

### 4.7 163 插件与科研元数据分级

按学科分组（下列 20 组合计 163；README 口径称 19 学科，源码将数学与统计分 math/stats 两目录、仿真引擎单列）：图表 22 / 数学统计 19 / 物理 16 / 化学 5 / 生物 6 / 医学公卫 6 / 地理 16 / 环境 8 / 天文 3 / 材料 3 / 工程仿真 9 / 经济金融 2 / 心理行为 2 / 社会科学 5 / 计算机科学 7 / 仿真引擎 4 / 数据智能 8 / 特效渲染 7 / 音乐艺术 5 / 趣味 10。每个插件：

- 附示例数据集（`examples/data/` 190 文件），经「示例」对话框一键加载产出真实可视化；**模拟类严格数据驱动：初始为空、绝不伪造默认场景，重置仅重放已加载数据**。
- 声明 `manifest.research` 四级徽章 + 单位 + 验证基准 id + 适用范围（中英双语语义色徽章）。
- 向**统一科学输出栏**发布结构化结论（`research/scienceOutput.ts`）：模块级 Map + 监听器集，`setScienceOutputs(pluginId, ScienceMetric[])`（key/label/预格式化 value/unit/severity/hint）按插件隔离；**JSON 比对幂等发布**防重复动画（:80-82），seq 计数、订阅者异常隔离；`ScienceOutputStrip.tsx` 订阅渲染，数字 650ms count-up（尊重 reduced-motion），并可经 `stageLabHandoff` + `openToolEmbedded` 把数据**深链进 model-lab/uncertainty/signal**。
- 两个赛题级求解器（EM Eigensolver：thick-restart Lanczos/块 LOBPCG/Jacobi-Davidson+MINRES；Fluid CFD Coupler：1D 管网↔3D 场双向耦合+守恒审计）内核跑在 Pyodide Worker，独立专题文档 docs/technical/09、10。

---

## 5. 设计哲学与工程亮点（跨模块提炼）

1. **诚实性是一等工程约束**：`fallbackReason` 写入运行记录；CPU/GPU 只承诺统计一致而非位等（pcg.ts:12 契约）；浏览器 Git hooks 仅元数据、webR studio.plot no-op、显存监控是启发式、WASM 是 stub、PDF 是光栅、PSIS 简化、NUTS 顺序链——**全部在源码注释/SECURITY.md 主动声明**。README 与代码的漂移（.clproj 压缩、svg2pdf 矢量、五类漂移）反而说明文档滞后于代码，而非代码造假。
2. **注释即缺陷档案**：EG1-104（功效丢下尾）、EG1-71（NetCDF 静默空导入）、EG2-20（header 重吞）等编号把历史 bug 与修复理由钉在代码旁，回归测试与文档合一。执行器里「执行前先摘脏标记」「真取消」注释都明记修复前的错误行为。
3. **可复现是数据流**：RunRecord 统一 9 类来源，血缘/报告/补充包/课程核验/repro.lock 全部从同一台账派生（§3.6）。
4. **机器可判定的分级**：科研四级徽章、schema 漂移 info/warning/error、投稿检查带可定位 fix key、科学指标 severity、质量分 0-100——**不是纯展示，是可编程门禁**。
5. **注册表驱动 + 纯核心三层**：新增工具/区块/插件 = 一条记录；内核零副作用可 Node 直测（§2.2）。
6. **防御性细节密度极高**：ZIP 中央目录预扫、null-prototype map、SVG 网格钳 20、JSON `\u003c` 转义、DuckDB 超时杀 worker、DP 空列不计分、extent 手写循环避 125k 参数上限、IDB 等 oncomplete、哈希验证后删源、epoch 守卫、单调 fn token、boot 失败拒绝降级。
7. **测试钉语义而非钉实现**：三语言往返幂等 + R_PY_LEAK、scipy/R 表值、双容差、GPU 门控、lock 逐 AC。
8. **界面韧性以用户工作为先**：懒加载失败给恢复卡片绝不自动刷新；快照镜像与 Git 解耦失败不阻塞主路径；旁路记录永不 gate 业务（这点 Polynoia recorder.py 同源）。

---

## 6. 对照 Polynoia：能力映射与路线差异

### 6.1 Polynoia 现状速写（feat/tool-approval-modes，已核实）

Python 3.12/FastAPI 单体 Runtime（SQLite WAL + SQLAlchemy async，40+ 表，幂等迁移 ADR-007）+ React18/Vite/zustand 唯一 Web UI，Tauri 2 桌面壳 / Capacitor 6 移动壳复用同一 dist。**agent 计算全部外包给宿主已认证的 Claude Code/Codex/OpenCode CLI**（PAP/ACP 协议适配），每 agent 每会话一个 Git worktree。

| 子系统 | 状态 | 关键证据 |
| --- | --- | --- |
| 工具审批三模式 manual/auto/full_access | 已实现+回归；确定性风险分类、SHA256 参数绑定一次性授权、fail-closed；**非 OS 沙箱** | `apps/server/polynoia/approval_policy.py`、`mcp/approval.py`、`docs/design/tool-approval-modes-2026-11-13.md` |
| 文献库 + 双模式 RAG | 真实：PDF 题录抽取、页码切块、fastembed/ONNX 本地或 API 嵌入、float32 BLOB+numpy 余弦、BibTeX | `research/pdf_ingest.py`、`embeddings.py`、`indexer.py`、`api/literature_routes.py` |
| 科研 integrity（DeepScientist 启发） | 真实：RCS 式证据摘要+矛盾检测、Crossref/S2 DOI 核验、AI-DISCLOSURE.md sidecar、写作四指标 | `research/evidence.py`、`citations.py`、`ai_disclosure.py`、`writing_eval.py` |
| **指标契约 + 基线门禁** | **真实且强**：metric_contract.json 每个论文面向指标带 provenance（origin_path/derivation+source_ref），主实验必须报告**全部**契约指标（反 metric-shopping），baseline.status confirmed/waived + decision_ref | `research/metric_contract.py` |
| 治理 GateMem（U1） | 真实：Principal/Policy/记忆投影/删除_epoch/ReleaseGate | `polynoia/governance/` |
| 事务运行时 OpenRath（U2/U3） | 真实持久化：Run/Branch/Attempt/Envelope/Event/Outbox/Lease/WaitState/Checkpoint/Effect；**旁路 recorder** 翻译 legacy 事件为台账事实，restart-safe，kill switch，永不 gate 业务 | `polynoia/runtime/`（recorder.py/events.py/leases.py/checkpoints.py/effects.py）、`storage/models.py:755-1123` |
| 人机中介 Jarvis（U4+） | 部分 shadow（只读观察不干预），前端面板已有 | `polynoia/mediation/`、web `preview/MediationPanel.tsx` |
| 科研工作流 | **技能驱动**：22 个 builtin_skills（literature-review、experiment-data/design/run、academic-writing 含 STEM/人文双 profile、scientific-delivery…）+ 五角色预设 + 一键科研团队原子端点 | `builtin_skills/`、`builtin_role_presets/research/`、`api/research_workspace.py` |
| 写作平台 | feat/writing-platform **已并入**；上述 integrity 即其成果；**无独立写作编辑器面板**，大纲审批/评审轮次状态机仍是 prompt 约定 | git log；`调研/多智能体写作平台借鉴蓝图.md` §1 |
| 基准复现 provenance（U8） | 真实：manifest.json + 逐文件 SHA-256 + predictions.jsonl + report.json；**诚实边界**（container_image_digest="unknown"、git best-effort、secrets 脱敏 INV-20、metric_impl_sha256 内容哈希跨机稳定）；`canonical_json` 已存在 | `benchmark/provenance.py`、`runtime/events.py` |
| 实验台账 | **技能约定 + CSV**：experiment-run 强制 runs/ledger.csv（run_id/parent_run/commit/seed/数据版本），**非结构化 DB 血缘** | `builtin_skills/experiment-run/` |
| 计算执行 | 全部服务端 `asyncio.create_subprocess_shell`（进程组管理+输出限额）；pandas/scipy/matplotlib 由 agent 写脚本在宿主跑；**无 Pyodide/浏览器计算、无容器（Docker runner 已回滚）、无 GPU 调度** | `mcp/tools.py`、`docs/design/right-rail-roadmap.md` |
| 质量 | server 约 1758 测试函数（pytest 按模块分目录）、web vitest 47+ 文件、ruff+biome+mypy、`make test/lint/types`；质量面板含 agent benchmark + 写作指标 | `apps/server/tests/`、Makefile |

### 6.2 能力映射表

| Ergalics 能力 | Polynoia 现状 | 差距判定 |
| --- | --- | --- |
| RunRecord 统一台账（9 来源/seed/哈希） | OpenRath recorder 记 **agent 回合**；实验台账是 CSV 技能约定 | **部分**：科研运行（实验/数据/SQL/绘图）未统一入结构化台账 |
| 血缘 DAG（file→run→file）+ 影响分析 | 无 DB 级血缘；runtime 有 Event 溯源但非数据血缘 | **空白** |
| repro.lock 六类漂移 + 一键复现 | provenance.py 有清单+SHA-256+canonical_json，**仅基准**；无漂移判定/复现产品面 | **部分**：缺泛化+漂移+UI |
| 科学输出总线（每图附数值结论） | metric_contract.py 治理契约**更强**；evidence/writing_eval 产指标；**无统一呈现总线** | **部分**：缺呈现层与跨来源统一 |
| 科研四级诚实徽章 | 「诚实能力标签」已有（技能驱动≠产品面口径） | **部分**：可升级为机器可判定分级 |
| SDK 冻结契约 + 迁移指南 + 脚手架 | Skills/MCP/Adapter 三层扩展点清晰（ADR-013 角色化白名单），**无冻结契约/兼容承诺/starter** | **空白**（治理范式） |
| Ed25519 签名 + 信任确认 | 审批 SHA256 参数绑定已有；**技能包无签名/来源认证** | **空白** |
| 沙箱 RPC 加固（超时/failFast/fn token） | PAP/ACP 适配器已有；worktree 非安全沙箱 | **部分**：可加固协议层 |
| Figure Studio + 投稿预检 | academic-writing 技能产图（宿主 matplotlib）；**无期刊模板/预检/图注产品面** | **空白** |
| Schema 推断/数据契约/漂移 | experiment-data 技能驱动；**无结构化 schema 工具** | **空白** |
| 数据质量引擎（期望/行隔离） | 无 | **空白** |
| 错误分类法 + Result | runtime/effects+outbox 有错误处理；**无稳定 code/severity/retriable 分类法** | **部分** |
| 单位系统/有效数字 | 无 | **空白** |
| ETL 步骤链 + 代码导出 | agent bash 不透明；**无可审计变换链** | **空白** |
| 实验 A/B diff + 参数扫描 UI | runtime/inspector.py 有观察面；**无 diffRuns/LHS 扫描产品面** | **部分** |
| Git 化项目 + 规范提交 + 自动提交 | **worktree 每轮重置+自动集成+冲突闭环+diff 审查（更强）** | **已覆盖**（宿主侧）；可借鉴提交信息生成与触发点 |
| 浏览器 Pyodide/webR/WebGPU/DuckDB | 无（纯宿主 subprocess） | **路线差异**（非简单空白） |
| 四模式 + 共享 IR | 无图形编排；工作流是 prompt 技能 | **路线差异** |
| CRDT 协作 | 写作蓝图刻意后置 | **后置** |
| 注册表驱动工具/视图 | api/research_workspace 原子端点 + 技能注册 | **部分** |
| 数值内核（stats/numerics/NUTS） | 宿主 scipy/numpy 由 agent 调用 | **已覆盖**（不需自研） |
| 质量体系（ bench 基线/构建预算/E2E --continue） | pytest+vitest+make；**无性能基线/构建预算** | **部分** |

### 6.3 路线差异与约束（借鉴的前提）

1. **计算在宿主，不在浏览器**：Polynoia 的 agent 写脚本经 subprocess 在宿主跑，worktree 隔离。Ergalics 的 Pyodide/webR/WebGPU/DuckDB-WASM 是浏览器重计算路线——**整体照搬会撕裂架构**。借鉴其**数据契约/治理/产品面**，计算执行留在宿主。
2. **Docker 已明确否决**（right-rail-roadmap.md：延迟/复杂度，改终端面板）——本方案不含容器化。
3. **Git 在宿主更强**：worktree 每 agent 每会话 + 自动集成 + 冲突闭环，比浏览器 isomorphic-git 强。不借鉴浏览器 Git 实现，但借鉴**规范提交信息生成 + 自动提交触发点 + hooks 语义**（注意 Ergalics 浏览器 hooks 仅元数据，Polynoia 宿主 hooks 可真执行）。
4. **数值计算不需自研**：宿主已有 scipy/numpy/matplotlib，agent 调用即可。Ergalics 从零实现特殊函数/BDF/GMRES 是浏览器无 scipy 的被迫选择——Polynoia **不借鉴重实现**，借鉴其**数值基准钉法与双容差契约**。
5. **隐私叙事同源**：Polynoia「文献不出机器」与 Ergalics 浏览器本地计算同向；若未来做浏览器轻量验证（§7.3），审批风险分类器可复用。
6. **技能驱动 ≠ 产品面**：Polynoia 已有此诚实口径；Ergalics 四级徽章把它**机器可判定化**，正是升级方向。

---

## 7. 学习借鉴方案

优先级定义：**P0** = 直接落地、高价值、低成本、契合现有架构；**P1** = 产品面增强、中成本；**P2** = 战略选项、需架构决策。每项含：借鉴什么 / 为什么 / Polynoia 落点 / 工作量 / 风险与诚实边界。

### 7.1 P0：直接落地（5 项）

#### P0-1 科研数据血缘：把实验台账从 CSV 技能约定升级为结构化 DB + DAG

- **借鉴什么**：RunRecord 契约（9 类 source、seed、params、metrics、input/outputFileIds、FNV 输入输出哈希、**失败也留档**）+ `buildLineage` file→run→file 双向边 + BFS 上下游影响分析 + Sugiyama 布局 + GraphML/JSON 导出。核心原则：**一切从同一台账派生**。
- **为什么**：Polynoia OpenRath 已记 agent 回合，但「这张图由哪次实验、基于哪个数据版本产出」目前靠 experiment-run 技能的 CSV 约定——不可查询、不可视化、不可审计。这是参赛「可复现科研」叙事的最大产品面缺口，且与 U2/U3 事件溯源天然衔接。
- **Polynoia 落点**：新增 `apps/server/polynoia/research/lineage.py`（纯函数 buildLineage/impact，零 SQLAlchemy 依赖可直测）+ storage 新表 `scientific_runs`/`run_artifacts`（幂等迁移 ADR-007）+ `api/lineage_routes.py` + web `views/LineageView.tsx`。experiment-run/data-analyst 技能改为**调用记录端点**而非写 CSV；runtime/recorder 的旁路模式复用（永不 gate 业务）。
- **工作量**：中（后端 ~2 周 + 前端 ~1 周）。
- **风险/边界**：先接 experiment-run/SQL/绘图三类来源，ETL 式全来源可渐进；哈希用 SHA-256（Polynoia 已有 canonical_json）而非 FNV-1a（Ergalics 用 FNV 是浏览器性能选择，服务端无此约束）。**诚实标注**：血缘只覆盖已记录运行，未接技能的历史 CSV 不回填。

#### P0-2 repro.lock 泛化：从基准专用到全实验运行 + 六类漂移 + 一键复现

- **借鉴什么**：lock v2 语义——canonicalJson 键排序哈希、**六类漂移**（data/code/params/seed/versions/dependency）× 四状态（changed/missing/added/incompatible）、版本偏斜仅 warn、`relativeMetricError=|a−b|/max(1,|b|)` 双容差、verifyLock/reproduceWithLock、**单文件 HTML 内嵌 lock + 页内验证器（绝不嵌原始数据）**、导出/导入产品面。
- **为什么**：`benchmark/provenance.py` 已有 manifest+SHA-256+canonical_json+诚实边界，但**仅基准**、无漂移判定、无复现动作。泛化到 experiment-run 后，「锁定→交付→检漂移→一键重跑」成为可演示的闭环，直接服务 U8 与「受治理、可审计」目标。
- **Polynoia 落点**：新增 `research/repro_lock.py` 扩展 provenance.py（lock 对象 = 数据哈希 + 代码/技能版本哈希 + prompt 哈希 + params + seed + 模型版本 + 依赖版本）；`api/repro_routes.py` 导出/导入/verify/reproduce；web 复现锁面板（漂移徽章六类四态）。技能版本哈希复用 approval_policy 的 SHA256 绑定思路。
- **工作量**：中（~2 周，大量复用 provenance/canonical_json）。
- **风险/边界**：agent 运行非确定性（LLM 输出）——lock 只能锁**输入与契约**，重跑容差需对 LLM 指标放宽或只锁确定性部分（数据/代码/seed/确定性指标）。**诚实标注**：复现是「同输入重跑 + 指标容差比对」，不是位级回放；容器 digest 继续标 unknown（无容器 runtime）。

#### P0-3 科学输出呈现总线：让每张图/每个结果附带结构化数值结论

- **借鉴什么**：`scienceOutput.ts` 呈现范式——按来源隔离的 `ScienceMetric {key,label,value,unit,severity,hint}`、**JSON 比对幂等发布**、订阅者异常隔离、输出栏 count-up（尊重 reduced-motion）、**深链 handoff**（把数据送进分析工具）。
- **为什么**：Polynoia 的 metric_contract/evidence/writing_eval 已产结构化指标（治理面比 Ergalics 强），但**散落在各面板**，没有「每张图下方一条统一输出栏」的呈现。补上后：agent 产的每张图都带 R²/RMSE/CI/证据分，质量面板与写作评测可消费同一总线，「诚实能力标签」落到每个结果旁。
- **Polynoia 落点**：web `components/ScienceOutputStrip.tsx` + zustand store（按 runId/pluginId 隔离）；server 经 runtime recorder/SSE 推送指标事件；metric_contract 的指标 id 作为 key 来源（**不新建契约，复用现有**）；evidence/writing_eval 结果接入。
- **工作量**：小（~1 周，纯呈现层 + 事件接线）。
- **风险/边界**：severity/hint 需与 metric_contract 的 provenance 对齐，避免两套指标语义；幂等发布防 SSE 重连重复动画。

#### P0-4 技能/工具 SDK 契约治理：冻结 + 唯一事实来源 + 迁移指南 + 脚手架 + 签名

- **借鉴什么**：SDK v1 范式——契约唯一事实来源（一个 types 文件）、版本冻结 + 兼容承诺、逐 commit 迁移时间线、**零依赖 starter 模板**、manifest 校验（id 正则/路径穿越/危险键）、**四级诚实徽章**、Ed25519 签名 + 指纹交叉校验 + **签名⊥权限**（公开 demo 键结构性禁入 trusted）+ 显式信任确认。
- **为什么**：Polynoia 扩展点 = Skills 包 + MCP 工具 + Adapter Protocol（ADR-013 角色化白名单），但无冻结契约/兼容承诺/starter/来源认证。技能生态要长大，必须先有契约治理；签名门禁与审批 SHA256 绑定天然互补（**来源可信 ⊥ 单次授权**）。四级徽章把「技能驱动≠产品面」诚实口径机器可判定化。
- **Polynoia 落点**：`skills.py` 增 skill manifest schema（id/version/entry/permissions/research-tier/benchmarks/signature）；`docs/sdk/skill-v1-contract.md` + migration.md；`templates/skill-starter/`（零依赖）；`scripts/sign-skill.py`（Ed25519，复用 provenance 哈希思路）；导入校验加 ZIP 中央目录预扫 + null-prototype 等价防御（Python dict 无原型污染，但路径穿越/zip 炸弹仍需防）。徽章呈现接 P0-3 输出栏。
- **工作量**：中（契约+校验 ~1.5 周，签名 ~1 周，starter/文档 ~0.5 周）。
- **风险/边界**：签名密钥管理（官方发行键 vs 用户信任键）需设计；**诚实标注**：worktree 非 OS 沙箱，签名只证来源不证行为安全，最后防线仍是审批策略 + 同源/宿主边界（照搬 Ergalics SECURITY.md 的诚实口径）。

#### P0-5 错误分类法 + Result + 数据质量引擎（GIGO 防线）

- **借鉴什么**：AppError 18 稳定 code + severity + retriable + 防环 cause 链；Result ok/err/wrapSync/partitionResults **把预期失败变值**；registry 签名去重 + 环形缓冲；validation `(value,path)=>issues[]` 组合器 + IssueBag 路径前缀；data-quality 声明式期望 + **lazy 全收集** + rowIndices 行级证据 + **splitRows dead-letter 隔离**（error 隔离、warning 不隔离）。
- **为什么**：OpenRath effects/outbox 需要可重试判定与稳定错误码；experiment-data 技能处理真实数据时「99.9% 好行不被坏行阻断」是刚需。当前错误处理散在各处，无分类法。
- **Polynoia 落点**：`domain/errors.py`（AppError dataclass + Result 类型，Python 可用 `returns` 库或自研轻量）；`research/data_quality.py`（纯函数期望/画像/隔离，零 SQLAlchemy）；runtime/effects 重试判定接 retriable；experiment-data 技能调用质量端点。
- **工作量**：中（~2 周）。
- **风险/边界**：Python 异常文化深厚，Result 只用于**预期失败边界**（数据校验/工具返回），不替换全部异常；rowIndices cap 防大报告膨胀。

### 7.2 P1：产品面增强（5 项）

#### P1-1 Figure Studio 式出版绘图 + 投稿预检

- **借鉴**：期刊模板（IEEE/Elsevier mm 栏宽 + Okabe-Ito 色板）、多面板组合（a/b/c 标签、网格钳制、转义）、**投稿预检四组规则带 fix key 可定位**、图注起草器（纯模板+统计，无 LLM）、插件→figure 统一推送桥。
- **落点**：academic-writing/scientific-delivery 技能升级——宿主 matplotlib 产图时套模板；新增 `research/figure_check.py`（dpi/色模式/字体嵌入/标签格式/最小字号，机器可判定）；web 图表面板 + 预检清单 UI。
- **工作量**：中（~2 周）。**边界**：Ergalics PDF 是光栅容器（svg2pdf 因 Symbol 字体 bug 弃用）——Polynoia 宿主 matplotlib **可直接矢量 PDF，比它强**，不借鉴其光栅妥协。

#### P1-2 Schema 推断 + 数据契约 + 漂移检测

- **借鉴**：7 类列型+regex 指纹、主键候选、函数依赖（≤40 列防 O(c²n)）、JSON Schema draft-07 生成、行级校验、**7 类漂移 info/warning/error 分级**、数据契约建议。
- **落点**：`research/schema.py`（纯函数）+ experiment-data 技能调用 + web Schema 面板；数据版本漂移接 P0-1 血缘（数据集版本节点）。
- **工作量**：中（~1.5 周）。**边界**：函数依赖探测是启发式（Pearson≥0.7），标注为候选非定论。

#### P1-3 实验记录 UI + A/B 对比 + 参数扫描

- **借鉴**：`diffRuns` 键集并集排序 A/B；Sweep grid/list/**LHS 分层抽样**、按 cell key 断点续跑、响应面（均值折线/热力，**非拟合曲面**——诚实）。
- **落点**：web `views/RunsView.tsx`（接 P0-1 台账）+ `research/sweep.py`（LHS 纯函数）+ experiment-design 技能产扫描计划；runtime/inspector 观察面复用。
- **工作量**：中（~2 周）。**边界**：agent 实验扫描成本高（每 cell 一次 LLM 运行），先支持确定性计算扫描，LLM 扫描需预算门禁（runtime/budget.py 已有）。

#### P1-4 单位系统 + 有效数字

- **借鉴**：7 维指数向量 + 递归下降单位解析（`J/(mol·K)`）+ 词头最长优先 + **°C/°F 仅差值**（偏移换算明确放弃）+ sigfig 字符串分解。
- **落点**：`research/units.py`（纯函数，~400 行可移植）；STEM 分析/写作技能调用做量纲校验，catch agent 单位错误；接 P0-5 数据质量期望。
- **工作量**：小（~1 周）。**边界**：温度偏移换算不做（与线性量纲代数不兼容），诚实标注。

#### P1-5 ETL 步骤链 + 代码导出（可审计数据整理）

- **借鉴**：10 种**可序列化**变换步骤、逐步 rows/ms 记录、**导出 pandas/R/SQL 代码**（pivot/melt 占位模板诚实）、不可变前缀重放撤销、清洗向导→Python 脚本逐格对齐。
- **落点**：`research/etl.py`（步骤契约+执行+导出）；data-analyst/experiment-data 技能的数据整理变为**可审计步骤链 artifact**（而非不透明 bash），接 P0-1 血缘。
- **工作量**：中（~2 周）。**边界**：map 表达式沙箱在宿主侧用受限 eval 或 asteval，不照搬浏览器 new Function。

### 7.3 P2：战略选项（需架构决策，4 项）

#### P2-1 浏览器 Pyodide 轻量验证沙箱（可选差异化）

- **借鉴**：Pyodide Worker 生命周期（中断=terminate+重生、boot 记忆化）、studio 模块注入、按需 loadPackagesFromImports、同源 vendored wheel、**fallbackReason 记录**。
- **为什么考虑**：与「文献不出机器」同向；快速可视化/验证无需宿主往返与审批摩擦；审批风险分类器可 gate 包安装。
- **为什么谨慎**：与宿主 CLI 主路线并行会增架构面；Ergalics 自身 webR studio.plot no-op 说明桥接复杂；bundle 重量（Pyodide ~10MB+）。
- **落点（若做）**：web 独立「轻量验证」面板，仅确定性计算/绘图，**不接 agent 主执行路径**；审批策略复用 approval_policy 风险分类。
- **决策建议**：**观望**。除非参赛演示需要「零宿主依赖即时验证」卖点，否则 P0/P1 优先。

#### P2-2 DAG 可视化编排（借编译器/执行器范式，不借 IR/Blockly）

- **借鉴**：纯函数编译 + 诊断码 + Kahn 拓扑 + 增量缓存/脏值传播 + 并发合流 + 真取消（§3.2）；**受限 AST + 兜底 + 内容哈希同步 + 合并而非拍平 + 幂等往返测试**（§3.1）若做「图形 ⇄ 文本」双视图。
- **为什么考虑**：OpenRath Run/Branch 图、科研工作流目前不可视化编辑；DAG 视图让编排可检查、可介入（接 Jarvis U4）。
- **为什么谨慎**：完整 IR 三语言互译对 Polynoia 过重（不做积木教学）；工作流是技能 prompt，图形化需先有结构化工作流契约。
- **落点（若做）**：web 只读 DAG 观察面（runtime/inspector 数据）→ 渐进可编辑；编译器/执行器范式用于前端增量布局与取消语义。
- **决策建议**：先做**只读观察面**（低成本高价值），可编辑编排待工作流契约结构化后再议。

#### P2-3 CRDT 协作笔记（用 Yjs，借收敛测试纪律）

- **借鉴**：RGA 收敛性测试（幂等可交换合并）、墓碑/定序思想；**不借其 BroadcastChannel-only 传输**（单机演示级）。
- **落点（若做）**：写作平台协作面板用 **Yjs + y-websocket**（成熟网络层），借 Ergalics 的收敛测试纪律钉正确性。
- **决策建议**：写作蓝图已刻意后置协作，**维持后置**。

#### P2-4 WebGPU 计算

- **判定**：与 Polynoia 服务端路线无关，除非 P2-1 落地且需浏览器重计算。**不借鉴**，仅存档其「14 内核 + CPU 数学一致回退 + 引擎阈值 + epoch 守卫」范式备查。

### 7.4 跨切面工程实践清单（低成本高杠杆，随各项落地）

| 实践 | Ergalics 证据 | Polynoia 落点 |
| --- | --- | --- |
| **注释即缺陷档案**（EG 编号钉历史 bug + 回归测试） | special.ts/power.ts/reader.ts/executor.ts | 服务端修复处加编号注释 + 对应回归测试，文档与代码合一 |
| **数值基准钉法**（scipy/R 表值 + 双容差 + 环境门控） | tests/stats、tests/uncertainty | research/ 纯函数测试用 scipy 表值钉精度；确定性/LLM 指标分容差 |
| **诚实性审计**（fallbackReason 入记录、文档漂移核查） | pcg.ts:12、webr-runtime.ts、lock.ts | 每个降级路径记 reason 入台账；定期 README↔代码口径核查（本方案附录 B 即范例） |
| **注册表单一事实源** | toolRegistry.ts | 技能/视图/端点注册表化，新增=一条记录 |
| **纯核心→store→页面三层** | dataeng/inference/lineage 零依赖 | research/ 新模块纯函数零 SQLAlchemy，Node/pytest 直测；副作用隔离在 api/store 层 |
| **RPC 加固**（三档超时/failFast/单调 fn token/串行 dispatch/epoch 守卫） | sandbox.ts、gpu.ts | PAP/ACP 适配器（`adapters/`、`mcp/`）加超时分级、失败快拒、回调 token 防复用、在途合流 |
| **包导入防御**（ZIP 中央目录预扫/大小上限/路径穿越/危险键） | cspkg.ts | 技能包导入（`skills.py`、installers/）加 zip 炸弹与穿越防御 |
| **签名⊥权限 + 显式信任确认** | plugin-signing.ts、cspkg.ts:206 | P0-4 技能签名；公开/演示密钥结构性禁入高权限 |
| **存储韧性**（IDB oncomplete、哈希验证后删源、失败 promise 不缓存） | storage.ts、opfs-migration.ts | web 若引入 IndexedDB/OPFS 缓存时照搬；服务端迁移幂等已有 ADR-007 |
| **界面韧性**（懒加载恢复卡片，绝不自动刷新） | lazyRetry.ts | web 懒加载视图失败给恢复卡片，保用户未存工作 |
| **E2E --continue + 汇总表** | e2e-run.mjs | web E2E 跑完全部出汇总，不因单失败截断 |
| **按平台分性能基线 + 构建预算** | bench-compare.mjs、budget-baseline.json | 关键路径性能基线（分平台）+ web 首屏 bundle 预算门禁 |
| **规范提交信息 + 自动提交触发点** | autoCommit.ts（9 类 type，干净树去重） | worktree 集成提交按 run/figure/save/manuscript 分类生成信息（宿主 git 可真执行 hooks，比浏览器强） |
| **旁路记录永不 gate 业务** | recorder.py（Polynoia 已有，同源） | 新台账/血缘记录复用此模式：kill switch + 吞异常 + restart-safe |

### 7.5 明确不借鉴清单

| 不借鉴 | 原因 |
| --- | --- |
| 163 插件学科广度 / 自研数值内核 | Polynoia 是 agent 平台，计算靠宿主 scipy/numpy + 技能；自研 153 科学插件是浏览器无宿主依赖的被迫选择，与定位不符 |
| Rust WASM stub 策略 | Polynoia 无此包袱；其 Rust utils 仅 2 魔数本就是薄实现 |
| 浏览器 isomorphic-git 实现 | 宿主 worktree 更强；只借提交信息生成/触发点/hooks 语义 |
| Blockly 积木模式 / 完整 IR 三语言互译 | 教学定位，与科研 agent 平台不符；只借无损同步范式（P2-2） |
| Docker 容器化 | Polynoia 已明确否决（right-rail-roadmap.md） |
| 课程模式 / 作品画廊 | 教育场景，非参赛重点；lock-vs-lock 核验思想已被 P0-2 吸收 |
| 光栅 PDF 妥协 | 宿主 matplotlib 可直接矢量 PDF，比它强 |
| 自研 CRDT 传输层 | BroadcastChannel-only 是演示级；用 Yjs（P2-3） |
| lz-string 项目压缩 | 其自身文档与代码不符（实为 pretty JSON）；Polynoia SQLite 无此需求 |

### 7.6 落地顺序建议（与 U 系列 / 写作蓝图对齐）

```
阶段一（~4-6 周，P0 主干）：
  P0-1 血缘台账 ──┬── P0-2 repro.lock 泛化（依赖台账）
                  └── P0-3 科学输出栏（消费台账指标）
  P0-5 错误分类法+数据质量（独立并行，供实验技能用）
  P0-4 SDK 契约治理（独立并行，技能生态前提）
      ↓ 产出：可复现闭环可演示（锁定→交付→检漂移→一键重跑→血缘溯源）
阶段二（~4-6 周，P1 产品面）：
  P1-2 Schema + P1-5 ETL（接血缘）→ P1-1 Figure Studio + 投稿预检 → P1-3 实验 A/B + 扫描 → P1-4 单位
      ↓ 产出：实验数据→分析→出版级图表→投稿预检 全链产品面
阶段三（视决策，P2）：
  P2-2 只读 DAG 观察面（低成本先做）→ P2-1 浏览器轻量验证（观望）→ P2-3 协作（维持后置）
跨切面（§7.4）随各阶段持续落地。
```

与现有规划对齐：P0-1/2 服务 U8 复现与「可审计」；P0-3 接写作蓝图质量面板；P0-4 接 ADR-013 扩展点治理；P1 系列把写作蓝图「缺失 13 项」中的数据分析/出版面补成真实产品面（而非技能约定）。**每项落地都保持「技能驱动≠产品面」诚实口径，新增产品面必须有机器可判定契约支撑。**

---

## 8. 源码学习路径（建议阅读顺序）

| 步 | 读什么 | 收获 |
| --- | --- | --- |
| 1 | `README.zh-CN.md` + `docs/technical/02-系统架构.md` | 全局分层与交付口径 |
| 2 | `src/types/plugin.ts`（681 行，逐行） | 宿主↔插件契约全貌：科研元数据/参数 DSL/生命周期/观测记录/GPU 面 |
| 3 | `docs/sdk/v1-contract.md` + `migration.md` + `templates/plugin-starter/` | 契约治理范式 |
| 4 | `src/blocks/compiler.ts` + `executor.ts`（427 行，逐行） | 纯函数编译 + 增量执行 + 微妙不变量 |
| 5 | `src/editor/ir/types.ts` + `flow/convert.ts`(mergeFlowIR/signature) + `stores/editorStore.ts`(sync*) + `tests/editor/roundtrip-all-langs.test.ts` | 无损双向同步范式 |
| 6 | `src/core/experiment/record.ts` + `lineage/graph.ts` + `repro/lock.ts` + `package/supplement.ts` | 可复现数据流主干 |
| 7 | `src/core/sandbox.ts` + `cspkg.ts` + `plugin-signing.ts` + `SECURITY.md` | 沙箱/签名/诚实边界 |
| 8 | `src/core/errors/` + `validation/` + `data-quality/` | GIGO 防线 |
| 9 | `src/core/stats/special.ts` + `numerics/`（选读）+ `tests/stats/` | 数值重实现与基准钉法 |
| 10 | `src/core/dataeng/` + `figure/` + `research/scienceOutput.ts` + `ai/` | 科研工具产品面 |
| 11 | `src/core/gpu.ts` + `compute.ts` + `wgsl.ts`（选读）+ `git/` + `pyodide/` | 运行时与基础设施 |
| 12 | `docs/technical/08-测试与质量保障.md` + `.github/workflows/` + `bench/` | 质量体系 |

---

## 附录 A：关键文件索引

| 主题 | 文件 |
| --- | --- |
| 插件契约 | `src/types/plugin.ts` |
| SDK 治理 | `docs/sdk/v1-contract.md`、`docs/sdk/migration.md`、`templates/plugin-starter/` |
| DAG 编译/执行 | `src/blocks/compiler.ts`、`src/blocks/executor.ts`、`src/blocks/ops.ts`、`src/blocks/catalog/` |
| 共享 IR | `src/editor/ir/{types,hash,validate,serialize}.ts`、`src/editor/codegen/core.ts`、`src/editor/code/parse.ts`、`src/editor/flow/convert.ts`、`src/editor/runtime/{interpreter,studio-api}.ts`、`src/stores/editorStore.ts` |
| 沙箱/签名 | `src/core/sandbox.ts`、`src/core/plugin-worker.ts`、`src/core/cspkg.ts`、`src/core/plugin-signing.ts`、`src/core/crypto-primitives.ts`、`SECURITY.md` |
| GPU | `src/core/gpu.ts`、`src/core/compute.ts`、`src/core/wgsl.ts`、`src/core/gpu-kernels.ts`、`native/ergalics-core/`、`scripts/make-wasm-stub.mjs` |
| 可复现主干 | `src/core/experiment/{record,diff}.ts`、`src/core/lineage/{graph,analysis}.ts`、`src/core/repro/{random,manifest,exporter,lock,snapshot}.ts`、`src/core/package/supplement.ts` |
| Git/VFS/存储 | `src/core/git/{types,index,isomorphic-adapter,autoCommit,templates}.ts`、`src/core/vfs/`、`src/core/storage.ts`、`src/core/opfs.ts`、`src/core/opfs-migration.ts` |
| 科学内核 | `src/core/stats/`、`src/core/numerics/`、`src/core/io/scientific.ts`、`src/core/plot/`、`src/core/uncertainty/`、`src/core/units/`、`src/core/chunked/`、`src/core/inference/nuts.ts` |
| 可靠性 | `src/core/errors/{AppError,result,registry}.ts`、`src/core/validation/`、`src/core/data-quality/` |
| 数据工程 | `src/core/dataeng/{etl,schema,synth}.ts`、`src/core/cleaning/` |
| 科研工具 | `src/pages/research/toolRegistry.ts`、`src/components/ToolShell.tsx`、`src/core/figure/`、`src/core/submit/checklist.ts`、`src/core/research/scienceOutput.ts`、`src/core/sql/engine.ts`、`src/core/notebook/`、`src/core/report/builder.ts`、`src/core/sweep/` |
| AI/发布 | `src/core/ai/{intents,provider,agent,chat}.ts`、`src/core/ai/tools/hostTools.ts`、`src/core/publish/{latex,pdf,collab}.ts`、`src/core/citation.ts` |
| 运行时 | `src/core/pyodide/`、`src/core/r/`、`src/core/terminal/`、`src/core/worker-pool.ts`、`src/core/perf.ts`、`src/core/lazyRetry.ts` |
| 质量体系 | `tests/`、`bench/`、`budget-baseline.json`、`.github/workflows/{ci,bench,deploy,release,security}.yml`、`scripts/e2e-run.mjs` |

## 附录 B：宣传 vs 实现核查表（诚实性审计）

| 宣称 | 实测 | 判定 |
| --- | --- | --- |
| 「项目经 lz-string 压缩」 | `.clproj` 是 pretty JSON + NaN/Infinity 标签串；lz-string 仅分享链接 | **文档不符** |
| 「svg2pdf.js 矢量 PDF 管线」 | plot/figure PDF 均为 canvas 光栅嵌 jsPDF；svg2pdf 因 Symbol 字体 π→¼ bug 刻意弃用（注释明记） | **文档滞后** |
| 「五类漂移」 | lock v2 实为六类（增 dependency） | 文档滞后 |
| 「退避加抖动重试」 | errors/ 无；仅 lazyRetry 固定 400ms 线性×3 | 文档不符 |
| 「io 读文件头」 | readHead 实为全量 arrayBuffer 且读两次 | 命名误导 |
| 「浏览器内 WASM 运行 NUTS」 | 顺序执行纯 TS（注释自认），非 Worker/WASM | **宣传偏差** |
| 「PSIS-LOO」 | 简化版：0.2·max 截断、无 GPD 重拟合、Hill 粗估（文件头明示） | 诚实简化 |
| 「CRDT 实时协作」 | 自研 RGA 算法扎实，但传输仅 BroadcastChannel 同源跨标签页，无网络层 | **演示级** |
| 「LaTeX 导出 PDF」 | 无 TeX 引擎；jsPDF 按模板重排预览内容 + 图栅格化 | **近似排版** |
| 「Rust 原生核心」 | 源码交付，发行走 stub；utils 仅 2 魔数；唯一真 build:wasm 在 deploy.yml | 诚实口径 |
| 「浏览器 Git hooks」 | 仅元数据，isomorphic-git 从不执行（源码明注） | 诚实口径 |
| 「webR 完整 R」 | studio.plot 在全运行时 no-op，完整语义只在 IR 引擎 | 诚实口径 |
| 「GPU 内存监控」 | navigator.deviceMemory 粗估（注释自认） | 诚实口径 |
| 「Worker 沙箱安全」 | 共享同源 IndexedDB；new Function 回退非安全边界；SECURITY.md 明言最后防线是同源策略 | 诚实口径 |
| 「4052 测试 / 258 文件」 | 实测 263 文件 / ~3852 it·test 调用点 | 口径漂移 |
| 「26 工具 / 6 组」（docs/technical/05） | 源码 33 工具 / 7 组 | 文档滞后 |
| 数据工程接入血缘 | ETL/Schema/Synth 页面未调用 recordRun | **主干缺口** |
| AI 助手 | 真双路径：离线白名单从 studio.py 源码提取（不发明 API）；在线真 tool-calling MAX_STEPS=8 + 11 宿主工具返 MCP 内容块 | **真实现** |
| 数值内核 | stats/numerics/NUTS/PCG32/units/chunked 重实现，scipy/R 表值钉精度 | **真实现** |
| 可复现主干 | RunRecord→lineage→lock→supplement 真数据流，六类漂移逐 AC 测试 | **真实现** |

> 审计结论：Ergalics 的**代码诚实度高于文档宣传度**——绝大多数「缩水」在源码注释里主动声明，文档滞后于代码演进。这种「诚实性作为工程约束」的文化，恰是 Polynoia「诚实能力标签」路线最该系统化的部分。

---

*本方案基于 commit `172e4ab` 源码蒸馏；Ergalics 处于积极开发（v2.1.0 发布于 2026-11-09），落地前建议对目标模块复核最新源码。所有 Polynoia 落点均已对照当前分支核实存在性，避免重复造轮子。*