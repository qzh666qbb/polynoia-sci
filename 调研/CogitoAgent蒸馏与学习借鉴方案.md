# CogitoAgent 蒸馏与学习借鉴方案

| 项 | 内容 |
| --- | --- |
| 调研对象 | [SnowLeopard-io/CogitoAgent](https://github.com/SnowLeopard-io/CogitoAgent) —— 本地优先的自主 AI Agent（CLI + Electron 桌面 + 微信/Webhook 多通道） |
| 版本 / 许可证 | v2.3.2 / Apache-2.0（可带署名提取代码，但 TS→Python 需重写） |
| 蒸馏基准 commit | `996b15d`（2026-08-13，docs: add acknowledgments，实测 `git log -1`） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 源码级精读：工具注册/Schema 派生、分层沙箱、插件信任治理、权限门禁、主循环、推测执行、集群编排、会话压缩、观测、凭据与 Electron/WS 硬化均由本人逐行读并记录行号；规模实测（不抄 README）；README/SECURITY.md 宣称逐条核查（附录 B） |
| 对照基准 | Polynoia `feat/tool-approval-modes` 分支（实测 `git branch --show-current`；写作平台已并入，含科研 integrity 机制） |
| 路径约定 | CogitoAgent 侧均为仓库相对路径（本地浅克隆于 `/tmp/proj-research/repos/CogitoAgent`，临时）；Polynoia 侧相对本仓库根 |

---

## 0. 摘要（TL;DR）

CogitoAgent 是一个**本地优先的个人自主 Agent**：TypeScript/Node≥20 + Electron 42，实测 `src/` 约 **23,428 行 TS**、`electron/` 约 **10,350 行 JS**、**49 个测试文件 / 938 个 it·test 调用点**、**138 个静态注册工具 + 16 个科学插件工具 = 154 个（23 声明类别）**、**29 个 persona 预设**。它的核心不是工具广度，而是一套**治理密度很高的 agent 运行时**：原生 function calling + JSON Schema 校验 + 工具注解、isolated-vm 拒绝降级的分层沙箱、fail-closed 的插件信任模型、四条执行路径统一的权限咽喉点、事件驱动主循环的所有权令牌、推测执行（PASTE）、以及大量「注释即诚实档案」的工程文化。同时它也有明确的缺口：`tracing.ts` 在 README 架构图里出现但**仓库中不存在**、科学工作流 JSON **无运行时消费者**、科学插件的 Python 路径**全量继承环境变量绕过净化**、子 agent 工具调用**绕过统计与 Schema 校验**。

**最值得 Polynoia 借鉴的五件事**（详见 §7）：

1. **插件/技能安装的 fail-closed 信任治理**（R5.4）：默认不可信、白名单显式信任、全局 allow 对不可信来源自动降级为 ask、全局 deny 恒生效、纯函数分层权限解析。Polynoia 的 `skills.py` 可 git clone 任意来源技能包而无信任分级——这是审批强项之外的**来源治理**缺口。
2. **voting / panelDiscussion 多 agent 共识机制**：并行委派 + 投票聚合是真实现（尽管 regex 提取脆弱）。Polynoia 有 `discuss` 圆桌但**无表决聚合**；findings 评审场景可借鉴其「并行收集→结构化聚合→多数结论」骨架，用 JSON 结构化输出替换 regex。
3. **成本观测的完整闭环**：价格表 + env 覆盖 + 跨日归档 dailyHistory + 增量合并加载 + 串行写队列 + exit 同步刷盘。Polynoia `runtime/budget.py` 已有 token/cost 台账，缺的是**价格化成本、历史归档与「成本偏离」软触发观察面**（接 mediation shadow，永不 gate 业务）。
4. **Python 子进程净化的逐项细节**：secureEnv 白名单 + PYTHONNOUSERSITE + 删 PYTHONPATH/PYTHONSTARTUP + PATH 截断 + 双超时 + O_EXCL 临时文件。Polynoia `env_for_agent` 已是白名单构造式（HOME 隔离比它强），借鉴降级为 **PYTHON\* 注入面加固细节**——这是一次「独立核实后推翻预期优先级」的诚实修正。
5. **诚实性工程文化**：isolated-vm 不可用即拒绝绝不降级、ESM import 不可取消的诚实注释、无价格数据时预算告警恒不触发、凭据加密自认「等同于混淆」、REQUIREMENTS.md 用 R 编号钉需求并自我诊断代差。与 Polynoia「诚实能力标签」同源，可系统化。

**路线差异警示**：CogitoAgent 是**进程内自研 agent loop**（自己调 LLM API、自己执行工具），Polynoia 是**计算外包宿主 CLI**（Claude Code/Codex/OpenCode，PAP/ACP 适配）+ 每 agent 每会话 git worktree。它的主循环/推测执行/会话压缩多数**不能直接搬**——宿主 CLI 自带这些能力；借鉴重心在**治理层（信任/权限/观测/共识）与素材层（科学插件/工作流/persona）**。isolated-vm 是 Node 专属，只作分层沙箱思想参考。Docker 在 Polynoia 已明确否决（`docs/design/right-rail-roadmap.md:31-37`），本方案不涉及。**审批机制不借鉴**：Polynoia 的 fail-closed + SHA256 参数绑定一次性授权比 CogitoAgent 的 allow/deny/ask 更强（§6.3）。

---

## 1. 项目概览

### 1.1 定位与产品形态

「本地优先的自主 AI Agent」：数据不出机器（除 LLM API 调用），一个 agent 实例多通道接入。

| 通道 | 形态 | 证据 |
| --- | --- | --- |
| CLI | 终端 REPL，`/help` `/status` `/persona` `/spawn` 等命令 | `src/agent/commands.ts` |
| Electron 桌面 | 四窗口（主/设置向导/悬浮球/独立聊天），严格 CSP + contextIsolation | `electron/main.js` |
| Web/API | 本机 HTTP :9527 + WebSocket（随机 token 鉴权） | `src/io/ws-server.ts` |
| 微信 | 跨通道消息与**危险操作远程审批** | `src/agent/tools/wechat.ts`、`src/agent/state.ts:116-121` |
| Webhook / Heartbeat | 外部事件触发 + 60s 扫 TODO.md 主动派活 | `src/agent/heartbeat.ts` |

所有入口经 **LaneQueue 按 key FIFO 串行**（`agent:main` 单泳道），保证同一 agent 不并发处理多输入（`src/agent/lane.ts`）。

### 1.2 规模与交付事实（实测核对）

| 维度 | 事实 | 备注 |
| --- | --- | --- |
| 代码量 | `src/` 23,428 行 TS；`electron/` 10,350 行 JS | find + wc 实测，不含测试与 node_modules |
| 工具 | TOOL_REGISTRY **138 条**静态注册 + 科学插件 **16 个**（rdkit-chem 5 / biopython-bio 7 / pubmed-research 4）= 154 | README 称「120+ 工具 / 23 类别」——数量成立且保守 |
| 类别 | TOOL_CATEGORIES **23 类**（19 静态 + chemistry/bioinformatics/literature + mcp） | `src/agent/registry.ts:6-30` |
| 工具模块 | `src/agent/tools/` 26 个非测试 .ts（含 index/path/code-exec-utils 等 5 个辅助） | README 称「21 tool modules」口径基本成立 |
| 测试 | **49 个测试文件**（45 `.test.ts` + 4 `.test.js`），**938 个 it/test 调用点** | README「870+ tests / 49 suites」成立（保守） |
| persona | **29 个 `persona.md`** | README 宣称 29，实测一致 |
| 工作流 | `workflows/scientific-workflows.json` 5 条声明式定义 | **全仓库 grep 无运行时消费者**（附录 B） |
| CI | `.github/workflows/` 仅 ci-cd/labeler/stale/welcome；ci-cd = lint→tsc→eslint→test | **无 npm audit / CodeQL / dependabot.yml**，README:394/487-488 宣称不符 |
| 观测 | stats.ts 514 行（23 类统计/token/cost/dailyHistory）；thought-trace.ts 55 行（内存 200 步环） | **`src/agent/tracing.ts` 不存在**（find+grep 双重证实），README 架构图引用它 |
| 需求治理 | REQUIREMENTS.md：R 编号需求 + 状态追踪表 + 诚实代差自我诊断 | 「Python 仅环境变量清理」「记忆关键词 includes」等自认 |

### 1.3 技术栈

| 层级 | 选型 |
| --- | --- |
| 语言/运行时 | TypeScript（ESM）· Node ≥ 20 |
| 桌面 | Electron 42（contextIsolation/sandbox 全开，nodeIntegration 全关） |
| LLM 接入 | OpenAI 兼容原生 function calling（R2.1/R2.2 彻底移除文本标记协议）；`src/api/client.ts` 指数退避 + 429 Retry-After 优先 |
| JS 沙箱 | isolated-vm（独立 V8 堆，memoryLimit 128MB）；不可用即拒绝，另有显式关沙箱的白名单 vm 路径 |
| Python | 系统 python3 子进程 + 环境变量净化；科学插件经 `plugins/shared/python-runner.js` |
| 存储 | 文件系统 JSON（会话/统计/模式库）+ sql.js（SQLite WASM，参数化查询） |
| 凭据 | AES-256-GCM + PBKDF2 100k 迭代，机器特征密钥（源码自认「等同于混淆」） |
| 测试 | Jest（ESM 模式），49 套件 |

### 1.4 需求与版本治理

REQUIREMENTS.md 以 R 编号管理需求（R1.6 Schema 校验、R1.7 工具注解、R1.9 富错误码、R2.3 预算、R2.7/R2.8 推测执行、R3.4 模型感知压缩、R3.8 子 agent 摘要、R5.4 插件权限……），每条带状态追踪；CHANGELOG.md 逐版本记录 R 编号落地。最突出的是**诚实自我诊断表**：主动列出「Python 沙箱仅环境变量清理，非 OS 隔离」「记忆检索是关键词 includes 打分，非向量」等代差——文档不粉饰实现深度。

---

## 2. 总体架构

### 2.1 分层

```mermaid
flowchart TB
    subgraph ENTRY["入口层（LaneQueue 按 key FIFO 串行）"]
        CLI["CLI commands.ts"]
        WS["ws-server.ts :9527<br/>随机 token / x-ws-token header"]
        WX["微信 wechat.ts"]
        HB["heartbeat.ts 60s 扫 TODO.md"]
    end
    subgraph CORE["Agent 运行时"]
        AG["Agent.ts thinkCycle<br/>cycleSeq 所有权令牌"]
        LOOP["runNativeTurnLoop<br/>maxSteps=20 + evaluateBudget"]
        GATE["executeTool 权限咽喉点<br/>deny拒 / ask+危险合并确认"]
        SPEC["speculation.ts PASTE<br/>PatternStore LRU 2000"]
        SESS["session.ts<br/>150轮/模型感知窗口压缩"]
    end
    subgraph TOOLS["工具层（138 静态 + 16 插件）"]
        REG["registry.ts TOOL_REGISTRY<br/>DANGEROUS_OPERATIONS 14 项"]
        SCHEMA["tool-schema.ts<br/>注解派生 + JSON Schema 校验"]
        SBX["sandbox.ts<br/>isolated-vm / Python secureEnv"]
        PLUG["plugin.ts<br/>15s import 超时 / 信任白名单"]
        ORCH["orchestrator.ts 子agent<br/>delegate/voting/panel/pipeline"]
    end
    subgraph OBS["观测与持久化"]
        STATS["stats.ts 23类/token/cost/dailyHistory"]
        TRACE["thought-trace.ts 内存200步环"]
        CRED["credentials.js AES-256-GCM（混淆级）"]
    end
    ENTRY --> AG --> LOOP --> GATE
    LOOP -.草稿预测.-> SPEC
    GATE --> REG --> SCHEMA
    SCHEMA --> SBX & PLUG & ORCH
    GATE --> STATS
    AG --> SESS
    AG --> TRACE
```

注意：README 的架构图画了 `tracing.ts` 节点，**该文件不存在**；真实观测面是 stats.ts + thought-trace.ts（§3.11）。

### 2.2 四条贯穿性设计原则

1. **单一事实源**：DANGEROUS_OPERATIONS 是危险判定唯一来源，tool-schema 的 destructiveHint 从它派生（`tool-schema.ts:81-102`）；getToolsByCategory 从注册表动态派生防两份清单分叉（`registry.ts:316-330`）；preprocessToolArgs 共享消除主/子 agent 参数预处理分叉（`registry.ts:379-421`）。
2. **fail-closed**：isolated-vm 加载失败拒绝执行绝不降级 vm（`sandbox.ts:54-68,349-358`）；插件默认不可信（`plugin.ts:497-508`）；无交互通道时 ask 与 deny 一并拒绝（`Agent.ts:203-224`、`mcp.ts:453-462`、`orchestrator.ts:864-878`）。
3. **注释即诚实档案**：ESM 求值不可取消（`plugin.ts:150-160`）、严格优先级会饥饿（`lane.ts`）、凭据加密「等同于混淆」（`credentials.js`）、无价格数据预算恒不触发（`Agent.ts:647-655`）——缺陷与边界写在代码里而非藏在文档外。
4. **事件驱动 + 所有权令牌**：thinkCycle 用 cycleSeq 防旧周期 finally 误清新周期标志；确认链用代际计数防跨周期串扰；SSE reader 显式 `stream.return()` 防 TCP 泄漏。

---

## 3. 核心技术蒸馏（重点）

### 3.1 工具注册表与 Schema 派生

- **注册表**：`registry.ts`（439 行）TOOL_REGISTRY 138 条，每条含 name/category/description/parameters(JSON Schema)/handler；TOOL_CATEGORIES 23 类（:6-30）。DANGEROUS_OPERATIONS 14 项清单（:243-258），每项带中文 hints 说明危险原因；`COGITO_CONFIRM_DANGEROUS=false` 可全局关确认且优先级最高（:301-314）。
- **注解派生**：`tool-schema.ts:81-102` deriveToolAnnotations 产出 MCP 风格 readOnlyHint/destructiveHint/idempotentHint/openWorldHint，destructiveHint **以 DANGEROUS_OPERATIONS 为唯一事实源**，不另维护清单。
- **入参校验**：validateArgsAgainstSchema（:156-194）在执行前校验 required/类型/枚举，宽容数字字符串（LLM 常把数字输出为字符串）；buildOpenAITools（:239-266）支持 strict 模式。
- **富错误码**：toRichError（:303-330）把异常归类为 ETIMEOUT/ENOTFOUND/EDENIED/EINVALID/ENETWORK/EEXEC/EUNKNOWN，用**词边界匹配**防 `ModuleNotFoundError` 里的 "NotFound" 误判为网络错误——错误分类法带防误报细节。
- **输出限额**：`tool-utils.ts` TOOL_OUTPUT_LIMITS 按工具类型截断，防单工具输出撑爆上下文。

> **借鉴判定**：注册表单一事实源 + 注解从危险清单派生 + 富错误码是**模式借鉴**（Polynoia 工具在 MCP 层，`mcp/tools.py` 已有 dispatch/discuss 等）。Polynoia 的 approval_policy 已有确定性风险分类，可借鉴「注解元数据与风险分类同源派生」防两套清单漂移；富错误码分类法可接 OpenRath effects 重试判定。

### 3.2 分层代码沙箱：isolated-vm 拒绝降级

`sandbox.ts`（652 行）三条路径分明：

| 路径 | 隔离强度 | 关键实现 |
| --- | --- | --- |
| runJavaScriptIsolated（:93-237） | 独立 V8 堆，memoryLimit 128MB + cpuTimeout | 用户代码经 `jail.set('__userCode', code)` **作为数据传入**（:119-121），isolate 内 eval，杜绝字符串内联注入；结果 JSON 字符串中转跨界 |
| runPythonSandbox（:529-554） | **仅环境变量净化 + 超时，非 OS 隔离**（REQUIREMENTS.md 自认） | 见 §3.3 |
| runJavaScriptDirect（:374-476） | Node vm 模块，**显式关沙箱才走** | 白名单开关，默认不可达 |

getIvm（:54-68）动态 import isolated-vm，**失败即拒绝执行**（:349-358），注释明确「绝不静默降级到 vm」——原生模块编译失败时宁可功能不可用也不弱化边界。executeCodeSandbox（:619-639）按语言分派，JS 默认 10000ms。

> **借鉴判定**：isolated-vm 是 Node 专属，Polynoia（Python + 宿主 CLI）**不借鉴实现**。借鉴两点思想：(1) **沙箱能力缺失时 fail-closed 而非降级**——Polynoia worktree 非 OS 沙箱已是诚实口径，任何未来隔离层也应如此；(2) **用户代码作为数据传入而非字符串拼接**——Polynoia 技能脚本生成/注入参数时同理（参数经 argv/stdin JSON，不内联进代码文本）。

### 3.3 Python 子进程净化：逐项细节与一个真实缺口

secureEnv 构造（`sandbox.ts:529-554`）：

| 项 | 值 | 目的 |
| --- | --- | --- |
| 白名单保留 | HOME/TMPDIR/TEMP/PATH + PYTHONUTF8/PYTHONIOENCODING/PYTHONUNBUFFERED/PYTHONDONTWRITEBYTECODE/PYTHONHASHSEED=0 | 最小环境，编码/缓冲确定性 |
| PYTHONNOUSERSITE=1 | 非科学模式默认 | 禁用户 site-packages 注入 |
| 删除 | PYTHONPATH/PYTHONHOME/PYTHONSTARTUP/PYTHONRC/VIRTUAL_ENV | 阻断启动期代码注入面 |
| PATH 截前 3 段（:552-553） | 只留系统路径 | 防工作区恶意可执行文件劫持 |
| scientificMode=true（:541-544） | 放宽（保留用户环境以用 numpy/rdkit） | 科学计算可用性妥协，**显式开关** |

执行侧（`code-exec-utils.ts`，81 行）：默认超时 30000ms / 输出上限 100000 字符（:28-29）；**双超时**（setTimeout 主动 kill + execFile 自带 timeout 兜底）+ AbortSignal；cwd=os.tmpdir()；临时脚本 `O_EXCL`（'wx'）写入，EEXIST 回退重试（:47-65）防符号链接竞态。

**真实缺口**：科学插件走的是另一条路——`plugins/shared/python-runner.js` 头 100 行明示 `env: {...process.env}` **全量继承**，sandbox.ts 的净化被绕过（stdin JSON 传参防注入、ETIMEDOUT 升级 SIGKILL/taskkill 倒是做了）。README:72「sanitized environment for Python subprocesses」对插件路径不成立（附录 B）。

> **借鉴判定**：**模式借鉴 + 独立核实后降级**。原预期这是 P0 直接落地点，但实测 Polynoia `sandbox/_core.py:2261-2301` env_for_agent 已是**白名单构造式**（PATH/LANG/LC_ALL/TERM + 代理白名单 + HOME 重定向到隔离凭据目录），比 CogitoAgent 的「继承后删除」更彻底。剩余价值：PYTHONNOUSERSITE/PYTHONPATH/PYTHONSTARTUP 等 **PYTHON\* 注入面逐项加固**用于宿主 agent 跑科学脚本的场景（降为 P1，§7.2）。「两条执行路径一条净化一条裸奔」的教训本身值得记入 Polynoia 审计清单：**净化必须收敛到唯一咽喉点**。

### 3.4 插件加载与信任治理（R5.4）

`plugin.ts`（755 行）是本项目治理密度最高的文件：

- **加载超时**：PLUGIN_IMPORT_TIMEOUT_MS=15000（:144），动态 import 与 Promise.race 竞速；`?seq=` 查询串破坏 ESM 缓存支持热重载（:147）；importPromise.catch 防超时后迟到的拒绝变成 unhandledRejection（S4 修正，:150-160）。**诚实注释**：ESM 模块求值一旦开始不可取消，超时只是不再等待，完全隔离需 Worker/子进程。
- **命名空间保护**：插件工具禁止覆盖内置工具，hasOwnProperty 判定（:223-231）；卸载时校验工具归属，防插件 A 卸载插件 B 的工具（:274-284）。
- **信任模型 fail-closed**：isPluginTrusted（:497-508）仅 trustedPlugins 配置 / COGITO_TRUSTED_PLUGINS 白名单内为可信；**默认不可信**。
- **分层权限解析纯函数** resolveToolPermission（:534-553）：`global > pluginDefault > untrustedFallback > allow`——全局 deny 恒生效；全局 allow 对不可信插件**降级为 ask**（getUntrustedPluginPermission 默认 ask，:511-516；getToolPermission 降级逻辑 :605-612）。
- **一个真实边界**：pluginDefaultProvider 注入路径提前 return（:585-587）会跳过不可信降级检查——调用方自带默认值时信任降级不生效，属实现缝隙（未在任何文档声明）。
- **技能加载**：loadSkills（:634-701）读 SKILL.md front-matter 注入系统提示——技能是**事实包**不是可执行插件，与 Polynoia skills.py 同构。

> **借鉴判定**：**高价值模式借鉴（P0）**。Polynoia 审批强（单次授权 SHA256 绑定）但**来源信任分级缺失**：skills.py 可 clone 任意 git 来源。借鉴「默认不可信 + 显式白名单 + 全局放行对不可信来源自动收紧 + 纯函数分层解析」四件套；「签名/来源可信 ⊥ 单次授权」与 ErgalicsStudio 方案 P0-4 结论互相印证。15s 加载超时 + 迟到拒绝吞掉 + 归属校验可直接翻成 Python（技能安装/校验路径）。

### 3.5 统一权限门禁与危险确认链

- **咽喉点**：`Agent.ts` executeTool（:169-296）是主路径所有工具执行的必经点：deny 直接拒；ask 与 DANGEROUS_OPERATIONS 危险确认**合并为一次询问**（:203-224，避免双重弹窗）；执行带 signal 尾参 + Promise.race 支持中断（:232-253）。
- **四路径统一**：主 Agent（executeTool）、子 agent（`orchestrator.ts:864-878`）、MCP（`mcp.ts:453-462`）、推测执行（仅 allow+speculatable 才预执行，§3.7）全部走同一 resolveToolPermission；**无交互通道的路径 ask 与 deny 一并拒绝**——不会因子 agent 没有弹窗能力就放行。
- **确认链**：`state.ts`（211 行）confirmationChain 串行 Promise 链防并发确认互相覆盖（:47-86）；confirmationGeneration 代际计数防旧确认结果污染新请求（:54-55）；earlyConfirmationResult 处理「确认先于请求到达」竞态（:61-62,94-100,163-168）；CONFIRM_TIMEOUT 5 分钟（:113）；pushConfirmation 跨通道广播——**微信上也能批准终端发起的危险操作**（:116-121）。

> **借鉴判定**：**审批语义不借鉴**——Polynoia approval_policy.py 的 fail-closed + SHA256 参数绑定一次性授权 + 全模式高危 shell 底线**更强**（CogitoAgent 的 ask 批准不绑定参数，批准后可换参数执行）。借鉴三点：(1) **四路径统一门禁**的审计方法——Polynoia 应核查 dispatch 子 agent / MCP / discuss 是否都过 approval_policy（`mcp/approval.py` 已有，子 agent 路径需自查）；(2) **确认串行链 + 代际计数 + 早到结果**的竞态防御，适用于 Polynoia 审批 WebSocket 推送；(3) ask 与危险确认合并一次询问的 UX。

### 3.6 事件驱动主循环：所有权令牌与资源回收

`Agent.ts`（1292 行）：

- **thinkCycle**（:989-1026）：事件触发而非轮询；cycleSeq 所有权令牌——旧周期的 finally 只清理**自己那代**的标志，防止误清已启动的新周期（经典 async 竞态的教科书防御）。
- **scheduleNextCycle**（:1028-1068）：忙时退避重排 50ms×retry，上限 500ms，最多 60 次（约 25s）后放弃并告警——不无限自旋。
- **handleUserInput**（:382-410）：微任务竞态防御分支，输入到达与周期启动交错时不丢消息。
- **runNativeTurnLoop**（:636-922）：原生 tool_calls 循环，maxSteps=20；每步 evaluateBudget；executeNativeToolCallsServer（:552-605）并行 allSettled + 旧 AbortController 主动 abort；**SSE 取消显式 `stream.return()`**（:780-793）防 reader 悬挂导致 TCP 连接泄漏。
- **executeNativeInvocation 校验链**（:493-546）：工具存在性→Schema 校验→权限→预处理→执行→截断→统计，顺序固定。

> **借鉴判定**：主循环本身**不借鉴**（Polynoia 计算外包宿主 CLI，loop 在 Claude Code/Codex 内部）。借鉴三个可迁移细节：(1) **cycleSeq 代际令牌**用于 Polynoia 会话级异步任务（worktree 集成/mediation shadow）的过期回调防御；(2) **流式取消显式释放 reader**——PAP/ACP 适配器中断 agent 时同理；(3) 退避重排带上限与告警，不静默死等。

### 3.7 推测执行 PASTE（R2.7/R2.8）

`speculation.ts`（259 行）：草稿模型预测下一个工具调用，主模型确认后直接复用结果，省一轮往返。

- **安全分类** classifyTool（:25-31）：按注解分 speculatable（只读幂等）/dryrun/forbidden；**仅 allow + speculatable 才预执行**——推测执行不绕过权限门，危险工具结构性不可推测。
- **上下文签名**（:48-61）：stableStringify 规范化后 SHA256 取前 16 hex 作 PatternStore 键。
- **PatternStore**（:73-183）：LRU 2000 条 + 3s 防抖原子落盘（临时文件+rename）；命中率≥0.8 且样本≥5 才自动启用——**数据驱动开关**而非拍脑袋常开。
- predictNextTool（:208-259）finally 里 stream.return() 释放草稿模型流。

> **借鉴判定**：**不借鉴实现**（Polynoia 无自研 tool loop，推测执行无处安放；且宿主 CLI 的 prompt caching 已覆盖部分收益）。借鉴思想：**「预执行/缓存复用必须以权限分类为前提」**——Polynoia 若未来做技能结果缓存或 findings 复用，缓存键须含审批语义（不可信来源的结果不得被可信路径复用），SHA256 上下文签名 + 命中率门槛的启用策略可参考。

### 3.8 预算与成本（R2.3）

- `budget.ts` evaluateBudget 纯函数：steps（默认 20）/tokens/cost 三维上限，任一超限即停。
- `src/api/router.ts`：13 模型价格表 + COGITO_MODEL_PRICE_IN/OUT 环境变量覆盖。
- `src/utils/token.ts`（13 行）：中文/1.5 + 其他/4 的启发式估算（诚实粗估，非 tokenizer）。
- **诚实边界**：无价格数据时**告警且 cost 预算恒不触发**（`Agent.ts:647-655`）——宁可声明预算失效也不假装在管控。

> **借鉴判定**：Polynoia `runtime/budget.py`（260 行）已有 token_cap/wall_clock/run_cap + tokens_used/cost_usd 台账 + record_turn，且「usage 不可得时按轮计量、预算绝不静默 no-op」的诚实降级**同源且更早**。增量借鉴：**价格表 + env 覆盖**（budget.py 的 cost_usd 需要单价来源）、**跨日 dailyHistory 归档**（§3.11）、以及把成本数据接 mediation 观察面做软触发（P0-3）。

### 3.9 子 agent 编排与集群协作

`orchestrator.ts`（1052 行）+ `cluster.ts`（178 行薄包装）：

- **进程内对象非独立进程**：SubAgent 共享宿主事件循环，靠限额约束：maxIterations=5 / maxToolOutput=5000 / maxSubAgents=12 / maxParallelTasks=8 / taskTimeoutMs=10min（:151-161）。
- **防递归 spawn**：子 agent 工具表过滤掉 cluster 类工具（:722-730）+ 执行侧兜底再拦一次（:852-862）——**双重防御**，防清单过滤被绕过。
- **结果摘要**：summarizeAgentResult 截 1200 字符（:168-188）；R3.8 完整 transcript 留子侧，父侧按需取回——上下文成本显式控制。
- **终止条件**：重复工具签名检测即终止（:792-800，防死循环）；迭代耗尽补一次「收尾调用」让子 agent 交结论（:945-982）；requestStop 主动 abort LLM 流防僵尸（:96-111）；中断不算成功（:290-299）；_checkInterrupt 三情形（:330-341）。
- **三种协作模式**：
  - pipeline（:431-507）：顺序执行，上游结果注入下游上下文，fail-fast。
  - panelDiscussion（:370-426）：**单轮并行观点收集**，各 persona 独立发言后汇总——不是多轮迭代讨论（README「panel discussion」措辞偏强，附录 B）。
  - voting（:515-602）：并行 delegateTask → regex `投票[：:]`/`理由[：:]` 提取 → 字符串 tally 计数 → 多数结论。**真实现**，但提取脆弱（模型换个措辞就统计不到）。
- **观测与校验缺口**：orchestrator 执行路径**无 recordToolCall/recordTokenUsage/validateToolArgs**——子 agent 的工具调用不进统计、不过 Schema 校验（权限门倒是过了）。主/子路径治理不对称（附录 B）。

> **借鉴判定**：**voting/panel 骨架高价值（P0-2）**。Polynoia `context/orchestrator.py` + `mcp/tools.py:1582` 有 discuss 圆桌（讨论结论收尾）但**无表决聚合**；findings 多 agent 评审（证据充分性/矛盾裁决）正需要「并行独立判断→结构化投票→多数+理由留档」。用 JSON schema 约束投票输出替换 regex；票数与理由入 OpenRath 台账（旁路）。限额/防递归/摘要截断/中断语义与 Polynoia dispatch 的既有约束对照查漏。

### 3.10 会话持久化与压缩（R3.4/R3.8）

`session.ts`（选读 :180-300, :590-920）：

- COMPRESS_TURNS=150 / KEEP_RECENT_TURNS=10（:219-220）；**模型感知窗口表** MODEL_CONTEXT_WINDOWS（:227-235），未知模型回退 100k token（:242）——README「150 turns / 100k tokens」中 100k 实为**回退值**而非固定阈值（口径漂移，已进化）。
- shouldCompress（:631-643）轮数或 token 任一超阈触发；**alignCutToToolBoundary**（:797-811）把切割点对齐到 tool 消息边界——防压缩后留下孤儿 tool result 导致 API 400。
- compressHistory（:813-856）：LLM 分块摘要（3000 token/块+合并），失败回退朴素摘要；原文进 _archive 归档不丢。
- addToolResultMessage 对 toolCallId 正则校验（:601-621）防协议破坏；异步写队列 + 连续失败阈值告警（:180-193）。

> **借鉴判定**：压缩实现**不借鉴**（宿主 CLI 自带上下文管理）。借鉴两点：(1) **tool 边界对齐**思想——Polynoia 若做会话 transcript 截断/导出（mediation projector、写作评审轮次），切割必须保持消息协议完整性；(2) **归档不删除 + 摘要失败回退 + 写失败告警**的持久化韧性，适用于 OpenRath 台账与文献库写路径。

### 3.11 观测：stats 真实、trace 轻量、tracing.ts 不存在

- `stats.ts`（514 行）：23 类工具计数/耗时/错误 + recordTokenUsage estimateCost（:374-395）+ **dailyHistory 跨日归档**（:260-286，供热力图）；**增量合并加载**（:117-147，启动读盘后与内存新数据合并，防窗口期丢计数）；串行写队列 + 100ms 防抖 + **exit 同步刷盘**（:188-254）。
- `thought-trace.ts`（55 行）：MAX_TRACE_STEPS=200 内存环形缓冲 + WS 广播，**无持久化**——重启即失，定位是实时观察面不是审计日志。
- **`src/agent/tracing.ts` 不存在**：README:171/291 mermaid 与 :370 文件表均引用它；find + grep 双重证实全仓库无此文件。观测宣称「lightweight event tracing」由 thought-trace 部分兑现（附录 B）。

> **借鉴判定**：stats 的**增量合并加载 + 串行写队列 + exit 刷盘 + 跨日归档**是低成本高杠杆的持久化韧性模式（P0-3 成本观察面直接采用）；thought-trace 的「内存环 + 实时推送、诚实标注非持久」与 Polynoia mediation inspector 只读观察面同构，不重复建设。

### 3.12 路径边界：realpath 防逃逸与一个口径问题

`path.ts`（77 行）：resolveInWorkspace（:17-44）接受**双根**——配置的 workspace + process.cwd()；realPathClosest（:66-75）解析**最深存在祖先**的 realpath 再拼回剩余段，防符号链接逃逸与 TOCTOU（新建文件尚不存在时也能校验）；isWithin（:47-51）带路径分隔符边界 + toLowerCase（Windows 大小写）。

> **借鉴判定**：realpath 最深祖先解析是**可翻译的 Python 模式**（Path.resolve + os.path.commonpath），Polynoia worktree 边界校验（`mcp/tools.py` read/write/bash 的路径检查）可对照查漏。注意其**双根口径比「工作区边界」宣称宽**（cwd 也在界内）——Polynoia 不应借鉴双根，worktree 单根更严格。

### 3.13 凭据加密与 Electron/WS 硬化

- **凭据**（`electron/shared/credentials.js`，109 行）：AES-256-GCM + PBKDF2 100k 迭代；密钥 = hostname+username+appId+**硬编码 salt** 派生——注释自认「**等同于混淆**」（能读文件的攻击者能重算密钥）；enc:v1: 前缀版本化；**加密失败返回空串绝不明文落盘**；apiKey 绝不入 config.json（`electron/main.js:251-252` 主动清除历史混入）。
- **Electron**（`electron/main.js`）：四窗口全部 nodeIntegration:false / contextIsolation:true / sandbox:true（:700-704 等）；严格 CSP（:73，connect-src 'self' http://localhost:9527）；IPC sender 窗口校验（:1027,:1073-1075）；will-navigate/setWindowOpenHandler 拦截外链。设置向导 IPC **明文回显凭据**（:1210-1215）——注释诚实声明理由（.env 0600 本机可见），但与 README:392「masked when echoed back to the UI」口径冲突（CLI /status 确实掩码为 ***尾 4 位，`commands.ts:467`）。
- **WS**（`src/io/ws-server.ts:29-146,:470-473`）：每次启动随机 token；**仅接受 x-ws-token header，拒绝 URL query**（防 token 进访问日志）；token 文件 0600；退出清理。
- **日志**：`src/io/logger.ts`（228 行）有 rotateIfNeeded 轮转；**未发现任何脱敏/mask 实现**（grep redact/maskSensitive 等全 src 无命中）——「never logged」宣称未核实（无主动脱敏防线，靠调用侧自觉）。

> **借鉴判定**：凭据加密**不借鉴**（混淆级，Polynoia 沙箱凭据目录隔离 + 0600 是更诚实的路线；若需静态加密应用 OS keychain）。借鉴：(1) **加密失败绝不明文落盘**的 fail-closed；(2) **token 只走 header 不走 query**——Polynoia WS/SSE 鉴权自查；(3) Electron 硬化清单若 Polynoia Tauri 壳扩展时对照（Tauri 默认更严）。**审计教训**：「never logged」需要 logger 层主动脱敏兜底，Polynoia 台账 secrets 脱敏（provenance INV-20）已有，业务日志面可自查。

### 3.14 输入泳道与主动心跳

- `lane.ts`（138 行）：按 key FIFO 串行队列，agent:main 统一所有入口；严格优先级模式**注释自认有饥饿风险**。
- `heartbeat.ts`：60s 周期扫 workspace 的 TODO.md，maxTasksPerTick=1，把待办转成 agent 输入——对齐 OpenClaw 的主动式 agent 形态；`Agent.ts:1220-1235` start 时挂载。

> **借鉴判定**：LaneQueue 与 Polynoia 会话级串行语义重叠，不借鉴。Heartbeat 的「**TODO.md 即任务队列**」是有趣的轻量主动性模式（P2 观望）：Polynoia 科研团队若需长周期自主推进（实验排程/文献增量追踪），可用 worktree 内约定文件驱动，而非新建调度系统。

---

## 4. 核心功能蒸馏（真实性判定）

| 功能 | 实现深度 | 判定 |
| --- | --- | --- |
| 原生 function calling 循环 | tool_calls + Schema 校验 + 并行 allSettled + 中断，R2.1/R2.2 彻底移除文本标记 | **真实现** |
| 154 工具（文件/Git/DB/OCR/Office/浏览器/图像/邮件/微信/调度/监控） | 注册表 138 条逐一有 handler；db.ts sql.js prepare+bind 参数化；browser 系列独立状态管理 | **真实现**（广度大，单工具深度不一） |
| 科学插件 rdkit-chem/biopython-bio/pubmed-research | 16 工具经 python-runner 子进程真实执行（stdin JSON 传参）；但 env 全量继承绕过净化 | **真实现，净化缺口** |
| 科学工作流（drug-discovery/literature-review/protein-analysis/molecular-docking-prep/research-panel） | `workflows/scientific-workflows.json` 140 行纯声明；**全仓库无运行时消费者** | **演示级**（蓝图未接线） |
| 记忆检索 | `memory.ts` 关键词 includes 打分（10/5/3），REQUIREMENTS.md 自认非向量 | **诚实简化** |
| 多 agent 集群 | delegate/pipeline 真实现；voting 真实现（regex 脆弱）；panelDiscussion 单轮收集 | **真实现 / panel 措辞偏强** |
| 29 persona | 29 个 persona.md 实测；isValidPersonaName 正则防路径穿越（`persona.ts:8-12`） | **真实现** |
| 会话压缩 | 150 轮 + 模型感知窗口 + tool 边界对齐 + LLM 摘要 + 归档 | **真实现** |
| 观测 | stats 持久化真实；thought-trace 内存环；tracing.ts 不存在 | **部分**（文档不符） |
| 凭据加密 | AES-256-GCM 真实但密钥混淆级；SECURITY.md「系统密钥链」未实现 | **诚实简化 / SECURITY 口径不符** |
| 微信通道 + 跨通道审批 | wechat.ts 真实接入，pushConfirmation 跨通道 | **真实现** |
| CI 安全扫描 | 无 npm audit/CodeQL/dependabot（README:394,487-488 宣称） | **文档不符** |

---

## 5. 设计哲学与工程亮点（跨模块提炼）

1. **治理密度 > 功能广度**：154 个工具不是亮点，亮点是每个执行路径都过同一个权限纯函数、危险清单只有一份、注解从清单派生。功能可以堆，治理一致性堆不出来。
2. **fail-closed 作为默认姿态**：沙箱缺失拒执行、插件默认不可信、无交互通道 ask 即拒、加密失败不落明文、无价格数据预算声明失效——五个不同子系统同一姿态。
3. **注释即缺陷档案**：S4/S5 编号钉历史 bug（importPromise 迟到拒绝、SIGKILL 升级）、ESM 不可取消、优先级饥饿、加密混淆级——**代码里的诚实比文档里的宣传可信**。
4. **竞态防御系统化**：cycleSeq 所有权令牌、确认代际计数、早到确认结果、微任务分支、realPathClosest 防 TOCTOU、O_EXCL 防符号链接——async 单进程 agent 的竞态面被逐个点名防御。
5. **需求编号治理**：R 编号贯穿 REQUIREMENTS/CHANGELOG/源码注释，代差自我诊断表主动暴露「沙箱只是 env 清理」——与 Polynoia「诚实能力标签」「技能驱动≠产品面」口径同源。
6. **反面教训同样有价值**：主/子路径治理不对称（子 agent 绕过统计与校验）、双执行路径一条净化一条裸奔、文档引用不存在的文件——**「统一咽喉点」原则一旦有第二条路径就会破功**，这是 Polynoia 审计时最该对照的镜子。

---

## 6. 对照 Polynoia：能力映射与路线差异

### 6.1 Polynoia 现状速写（feat/tool-approval-modes，锚点已抽查核实）

Python 3.12/FastAPI 单体 Runtime（SQLite WAL + SQLAlchemy async，幂等迁移 ADR-007）+ React18/Vite/zustand Web UI，Tauri 2 桌面壳。**agent 计算全部外包宿主已认证 Claude Code/Codex/OpenCode CLI**（PAP/ACP 适配），每 agent 每会话一个 git worktree。

| 子系统 | 状态 | 关键证据（本次抽查存在） |
| --- | --- | --- |
| 工具审批三模式 manual/auto/full_access | 已实现：确定性风险分类、**SHA256 参数绑定一次性授权**、fail-closed、全模式高危 shell 底线；非 OS 沙箱 | `apps/server/polynoia/approval_policy.py`、`api/tool_permissions.py`（一次性消费）、`mcp/approval.py` |
| 宿主子进程环境 | **白名单构造式 env_for_agent**：PATH/LANG/LC/TERM + 代理白名单 + HOME 重定向隔离凭据目录；settings.json env 注入带 ANTHROPIC_/CLAUDE_CODE_ 前缀白名单 | `sandbox/_core.py:2261-2301`、:103-119 |
| 预算台账 | token_cap/wall_clock/run_cap + tokens_used/cost_usd + record_turn；usage 不可得按轮计量诚实降级 | `runtime/budget.py`（260 行） |
| 治理 GateMem（U1） | Principal/Policy/记忆投影/删除_epoch/ReleaseGate | `governance/`（policy.py/principals.py/projection.py 等 10 模块） |
| 事务运行时 OpenRath（U2/U3） | Run/Branch/Attempt/Envelope/Event/Outbox/Lease/Wait/Checkpoint/Effect；**旁路 recorder 永不 gate 业务** | `runtime/recorder.py` |
| 人机中介 Jarvis（U4+） | 部分 shadow（只读观察），U4-c groundedness 离线评测五门禁 | `mediation/`（shadow.py/observe.py/eval.py 等 15 模块） |
| 多 agent 协作 | dispatch 并行 burst + **discuss 圆桌**（讨论结论收尾，禁讨论内再 dispatch）；**无表决聚合** | `context/orchestrator.py`、`mcp/tools.py:1-10,1468-1469,1582` |
| 技能体系 | 22 个 builtin_skills（实测目录计数）+ skills.py 安装（git clone 任意来源，180s 超时）；**无来源信任分级** | `builtin_skills/`、`skills.py:245-277` |
| 科研 integrity | 证据摘要+矛盾检测、DOI 核验、AI-DISCLOSURE、metric_contract 反 metric-shopping | `research/evidence.py`、`citations.py`、`ai_disclosure.py`、`metric_contract.py` |
| 基准复现 provenance（U8） | manifest + SHA-256 + canonical_json + 诚实边界 + secrets 脱敏 INV-20；GateMem/Jarvis 基准 | `benchmark/provenance.py`、`gatemem.py`、`jarvisbench.py` |
| 计算执行 | 宿主 subprocess（进程组+输出限额）；**Docker runner 已回滚否决** | `mcp/tools.py`、`docs/design/right-rail-roadmap.md:31-37` |
| 质量 | server 约 1758 测试函数、ruff+biome+mypy、make test/lint/types | `apps/server/tests/`、Makefile |

### 6.2 能力映射表

| CogitoAgent 能力 | Polynoia 现状 | 差距判定 |
| --- | --- | --- |
| 插件信任白名单 + 不可信降级（R5.4） | 审批强但技能来源无信任分级（git clone 任意源） | **空白**（来源治理） |
| resolveToolPermission 纯函数分层解析 | approval_policy 已是纯函数且更强（SHA256 绑定） | **已覆盖且更强**；借「来源维度」入解析 |
| 四路径统一权限门禁 | mcp/approval.py 有；dispatch 子 agent 路径需自查 | **部分**（审计项） |
| 危险确认串行链+代际+早到结果 | 审批一次性消费已有；WS 推送竞态防御需自查 | **部分** |
| voting 表决聚合 | discuss 圆桌无表决 | **空白** |
| panelDiscussion 并行观点收集 | discuss 已覆盖（且多轮语义更强） | **已覆盖** |
| token/cost 台账 | runtime/budget.py 已有（含诚实降级） | **已覆盖** |
| 价格表+env 覆盖+dailyHistory 归档 | budget.py 有 cost_usd 字段但无价格表/历史归档 | **部分** |
| 成本→mediation 软触发 | mediation shadow 观察面已有；成本偏离触发未实现（代码 grep 无「成本偏离」锚点，属设计口径） | **空白**（接线） |
| Python 子进程 env 净化 | env_for_agent 白名单构造式**更强**；PYTHON* 逐项加固可补 | **已覆盖**（细节可补） |
| isolated-vm JS 沙箱 | 无自研 JS 执行面（计算在宿主） | **路线差异**（不适用） |
| 自研 tool loop / 推测执行 / 会话压缩 | 宿主 CLI 自带 | **路线差异**（不搬） |
| 工具注解（readOnly/destructive）单一事实源 | approval_policy 风险分类已有；MCP 工具注解元数据可对齐 | **部分** |
| 富错误码分类法 | runtime/effects 有错误处理，无稳定 code/retriable 分类 | **部分**（与 Ergalics 方案 P0-5 合流） |
| 会话压缩 tool 边界对齐 | transcript 截断场景（mediation projector）需自查 | **部分**（审计项） |
| stats 增量合并+串行写+exit 刷盘 | SQLite WAL 事务天然覆盖大半 | **已覆盖**（JSON 文件场景才需要） |
| thought-trace 内存环观察面 | mediation inspector 只读观察已有 | **已覆盖** |
| 科学插件（RDKit/Biopython/PubMed 16 工具） | 宿主 agent 可 pip install 后写脚本；无现成技能素材 | **空白**（素材） |
| 科学工作流 JSON | builtin_skills 技能驱动（experiment-design/run 等） | **已覆盖**（形式不同）；5 条 JSON 可作技能内容素材 |
| 29 persona | builtin_role_presets 五角色 + 科研团队 | **部分**（素材可筛） |
| TODO.md 心跳主动派活 | 无长周期自主推进机制 | **空白**（P2 观望） |
| 微信通道/跨通道审批 | Web/移动壳审批；无 IM 通道 | **后置**（非参赛重点） |
| Electron 硬化 / WS token header-only | Tauri 默认更严；WS 鉴权需自查 query 泄露 | **部分**（审计项） |
| 凭据 AES-256-GCM（混淆级） | 沙箱凭据目录隔离 + 0600 | **不借鉴**（Polynoia 路线更诚实） |

### 6.3 路线差异与约束（借鉴的前提）

1. **loop 在宿主不在平台**：CogitoAgent 自研 thinkCycle/tool loop/压缩/推测执行，Polynoia 外包宿主 CLI。**凡属 loop 内机制一律不搬**，借鉴治理层（信任/权限/观测/共识）与素材层。
2. **审批 Polynoia 更强，不借鉴更弱的**：CogitoAgent 的 ask 批准不绑定参数（批准后可换参数执行）、COGITO_CONFIRM_DANGEROUS=false 可全局关确认；Polynoia SHA256 参数绑定一次性授权 + 全模式高危 shell 底线不可关。**只借竞态防御与 UX，绝不引入其审批语义**。
3. **Docker 已否决**（right-rail-roadmap.md:31-37：太重/环境杂/方向错配）；isolated-vm 是 Node 专属。本方案不含任何容器/VM 隔离实现，沙箱思想仅作 fail-closed 参考。
4. **OpenRath 旁路永不 gate 业务**：新增成本观察/投票台账一律走 recorder 旁路模式（kill switch + 吞异常），不得让观测失败阻断科研流程。
5. **Apache-2.0 可带署名提取，但 TS→Python 需重写**：本方案全部落点为**模式借鉴**（纯函数逻辑翻译），无整文件复制；resolveToolPermission/classifyTool 等百行内纯函数可参照重写并署名。
6. **技能=事实包同构**：CogitoAgent loadSkills 读 SKILL.md 注入提示，与 Polynoia skills.py 完全同构——信任治理借鉴可直接对位，无需架构改动。

---

## 7. 学习借鉴方案

优先级定义：**P0** = 直接落地、高价值、低成本、契合现有架构；**P1** = 增强与加固、中成本；**P2** = 观望选项、需产品决策。每项含：借鉴什么 / 为什么 / Polynoia 落点（路径已核实存在）/ 工作量 / 风险与诚实边界。

### 7.1 P0：直接落地（3 项）

#### P0-1 技能来源信任治理：fail-closed 白名单 + 不可信降级

- **借鉴什么**：R5.4 四件套——默认不可信（isPluginTrusted 白名单，`plugin.ts:497-508`）、全局放行对不可信来源自动收紧为 ask（:605-612）、全局 deny 恒生效、resolveToolPermission 纯函数分层解析（:534-553）；附带加载治理：15s 超时 + 迟到拒绝吞掉（:144-160）+ 卸载归属校验（:274-284）。
- **为什么**：Polynoia 审批是**行为级**强项，但 `skills.py:245-277` 可 git clone 任意来源技能包，装完即与官方 builtin_skills 平权注入提示——**来源级**治理空白。技能是提示注入的直接载体（SKILL.md 内容进系统提示），不可信来源技能应在其引导的工具调用上默认更严。与 ErgalicsStudio 方案 P0-4（签名⊥权限）互补：先做信任分级（低成本），签名后补。
- **Polynoia 落点**：`apps/server/polynoia/skills.py` 安装时记录 source/origin（builtin/local/git-url）与 trusted 标记（默认 git 来源不可信，配置白名单显式信任）；`apps/server/polynoia/approval_policy.py` 解析链加入来源维度（不可信技能引导的调用 full_access 也降为 manual——**只收紧不放宽**，不触碰 SHA256 绑定与高危底线）；`governance/policy.py` 承载信任策略。安装超时/归属校验对位补入 skills.py。
- **工作量**：小（~1 周，纯函数解析 + 安装元数据 + 回归测试）。
- **风险/边界**：信任分级影响面要克制——只对**不可信来源**收紧，官方/本地技能零打扰；「技能引导的调用」归因需保守（会话内装过不可信技能即收紧该会话，避免逐调用归因的复杂性）。**诚实标注**：信任标记只证来源不证内容安全，最后防线仍是审批与宿主边界。另注意 CogitoAgent 自身的 pluginDefaultProvider 提前 return 缝隙（§3.4）——Polynoia 实现时来源检查必须在**所有** return 路径之前。

#### P0-2 findings 评审共识：voting 骨架 + 结构化投票 + 台账留档

- **借鉴什么**：`orchestrator.ts:515-602` voting 三段式（并行委派→提取投票与理由→tally 多数结论）+ panelDiscussion 并行独立发言（:370-426）+ 中断不算成功/重复检测终止/收尾调用等终止语义（:290-299,:792-800,:945-982）。
- **为什么**：Polynoia discuss 是圆桌讨论（自由发言+讨论结论），适合发散；但科研 findings 评审（证据是否充分、矛盾如何裁决、指标是否达标）需要**收敛判定**——每个评审 agent 独立给「支持/反对/弃权 + 理由」，多数决 + 少数意见留档。这正是 metric_contract 反 metric-shopping 与 evidence 矛盾检测的下游裁决环节。CogitoAgent 证明了该骨架可真实现，也示范了 regex 提取的脆弱性（反面教材）。
- **Polynoia 落点**：`apps/server/polynoia/context/orchestrator.py` 新增 vote 编排（复用 dispatch 并行 burst 基础设施）；`mcp/tools.py` 暴露 vote 工具（与 discuss 并列，讨论后可发起表决）；投票输出用**结构化 JSON**（verdict/reason/confidence 字段，适配器层校验）而非 regex；票数/理由/少数意见经 `runtime/recorder.py` 旁路入台账；评审角色用 `builtin_role_presets/research/` 现有预设。
- **工作量**：中（~1.5-2 周，编排在既有 dispatch 上扩展）。
- **风险/边界**：LLM 投票非真值判定——**诚实标注为「多 agent 共识信号」而非「正确性证明」**，关键裁决（如 baseline waive）仍走人工审批；弃权与平票显式呈现不硬凑多数；成本控制：评审团 ≤3-5 agent，纳入 runtime/budget.py 既有上限。

#### P0-3 成本观察面：价格表 + 历史归档 + mediation 软触发接线

- **借鉴什么**：`router.ts` 13 模型价格表 + COGITO_MODEL_PRICE_IN/OUT env 覆盖；`stats.ts` dailyHistory 跨日归档（:260-286）+ recordTokenUsage estimateCost（:374-395）；`Agent.ts:647-655` 无价格数据显式告警的诚实姿态。
- **为什么**：Polynoia `runtime/budget.py` 已有 tokens_used/cost_usd 台账与诚实降级，但 cost_usd 缺**单价来源**（宿主 CLI 的 usage 有 token 数无美元数）；成本数据也未接 mediation 观察面。「成本显著偏离」软触发是设计口径（本次 grep 未在代码中找到实现锚点，如实标注），正缺这条接线：同一会话/同类任务成本突增时 shadow 观察面提示人，**永不自动阻断**。
- **Polynoia 落点**：`apps/server/polynoia/runtime/budget.py` 增价格表模块级常量 + 配置/env 覆盖（无价格时 cost_usd 标 unknown 并告警，不假算）；新增按日聚合查询（SQLite 既有表 GROUP BY 即可，无需 CogitoAgent 的 JSON 归档技巧）；`mediation/observe.py` 增成本偏离观察信号（当前会话 cost/同类任务分位数），经 `mediation/shadow.py` 只读呈现于前端 MediationPanel；信号入台账走 recorder 旁路。
- **工作量**：小（~1 周）。
- **风险/边界**：价格表会过时——env 覆盖 + unknown 诚实标注兜底；偏离阈值先保守（如 >3× 中位数）且只提示不干预；**严格 shadow**：不新增任何 gate，与 U4「只读观察」阶段口径一致，干预留待 U7。

### 7.2 P1：增强与加固（4 项）

#### P1-1 PYTHON* 注入面逐项加固（预期 P0 经核实降级）

- **借鉴**：`sandbox.ts:529-554` secureEnv 的逐项清单——PYTHONNOUSERSITE=1、删 PYTHONPATH/PYTHONHOME/PYTHONSTARTUP/PYTHONRC/VIRTUAL_ENV、PATH 截断、PYTHONHASHSEED=0 确定性；`code-exec-utils.ts:47-65` O_EXCL 临时脚本写入。
- **落点**：`apps/server/polynoia/sandbox/_core.py` env_for_agent（:2261 起）已是白名单构造式，**核查宿主 agent 跑科学脚本时 PYTHON\* 是否经 extra 或 settings 注入路径漏入**；对平台自身 spawn 的 Python 辅助子进程补 PYTHONNOUSERSITE 与启动变量剔除。
- **工作量**：小（~2 天审计+补丁）。**边界**：宿主 CLI 内部再 spawn 的进程平台管不到——诚实标注加固只覆盖平台直接 spawn 层；scientificMode 式放宽开关不引入（Polynoia 无此双路径）。

#### P1-2 工具注解元数据与风险分类同源派生

- **借鉴**：`tool-schema.ts:81-102` destructiveHint 从 DANGEROUS_OPERATIONS 唯一事实源派生；`registry.ts:316-330` 动态派生防清单分叉。
- **落点**：`mcp/tools.py` 工具定义补 readOnlyHint/destructiveHint 注解，**从 approval_policy 的风险分类派生**而非另写一份；MCP 对外暴露注解供宿主 CLI 参考。附带富错误码（ETIMEOUT/EDENIED/EINVALID…）接 `runtime/` effects 重试判定——与 ErgalicsStudio 方案 P0-5 错误分类法**合流为一项**，不重复建设。
- **工作量**：小-中（~1 周）。**边界**：注解是提示不是边界，审批判定仍走 approval_policy。

#### P1-3 治理一致性审计：子 agent 路径与净化咽喉点

- **借鉴**：CogitoAgent 的两个反面教训——orchestrator 子 agent 路径绕过统计/Schema 校验（§3.9）、插件 python-runner 绕过 env 净化（§3.3）。
- **落点**：审计 Polynoia 三条对称性：(1) dispatch 子 agent 的工具调用是否全过 `mcp/approval.py` 与 `runtime/budget.py` record_turn；(2) 所有 subprocess spawn 是否收敛到 env_for_agent 唯一咽喉点（grep create_subprocess 全量核查）；(3) transcript 截断/导出是否保持 tool 消息边界完整（`mediation/projector.py`，借鉴 session.ts:797-811 对齐思想）。产出审计报告 + 回归测试钉住。
- **工作量**：小（~3 天）。**边界**：这是审计不是新功能；发现缺口按严重度另立修复项。

#### P1-4 科学插件与工作流 JSON 转技能素材

- **借鉴**：rdkit-chem 5 工具（molInfo/molDraw/molFingerprint/molSubstruct/molSimilarity）、biopython-bio 7 工具、pubmed-research 4 工具的**领域操作分解**；`workflows/scientific-workflows.json` 5 条工作流（drug-discovery/literature-review/protein-analysis/molecular-docking-prep/research-panel）的步骤编排——注意后者**无运行时消费者**，只能当内容素材不能当代码提取。
- **落点**：`apps/server/polynoia/builtin_skills/` 新增 chem-informatics / bio-sequence 技能（SKILL.md 指导宿主 agent pip install rdkit/biopython 后写脚本，附 CogitoAgent 插件 prompt 中的领域约束与输出格式，Apache-2.0 署名）；literature-review/experiment-design 既有技能吸收 pubmed 检索策略与 docking-prep 步骤清单。
- **工作量**：小-中（每技能 ~2-3 天）。**边界**：技能是事实包不代跑计算；RDKit 等依赖由宿主环境决定，技能内写明检测与降级指引（诚实能力标签）。

### 7.3 P2：观望选项（3 项）

#### P2-1 TODO.md 心跳式主动推进

- **借鉴**：`heartbeat.ts` 60s 扫 TODO.md、maxTasksPerTick=1 的轻量主动性。**落点**：科研团队长周期任务（实验排程/文献增量追踪）可在 worktree 约定 TODO.md，平台侧低频扫描转成 agent 输入。**边界**：需产品决策（自主推进 vs 用户驱动），且必须过审批与预算；先观望参赛后再议。

#### P2-2 persona 素材筛选扩充

- **借鉴**：29 个 persona.md 中 Critic/Analyst/Programmer 等角色的提示词写法（`personas/`）。**落点**：`builtin_role_presets/` 对照补强评审/批判角色（服务 P0-2 评审团）。**边界**：素材筛选非机制借鉴，逐个评估与科研场景相关性，不整包导入。

#### P2-3 REQUIREMENTS.md 式需求编号治理

- **借鉴**：R 编号 + 状态追踪 + 诚实代差自我诊断表。**落点**：Polynoia UPDATE/系统总体设计.md 已有 U 系列与 §编号，可补「代差自我诊断」小节（如「worktree 非 OS 沙箱」「mediation 仅 shadow」集中列表）。**边界**：文档实践，随维护节奏做，不立专项。

### 7.4 跨切面工程实践清单（低成本高杠杆，随各项落地）

| 实践 | CogitoAgent 证据 | Polynoia 落点 |
| --- | --- | --- |
| **代际令牌防过期回调**（cycleSeq/确认代际） | Agent.ts:989-1026、state.ts:54-55 | 会话级异步任务（worktree 集成/shadow 投影）带 generation，finally 只清自己那代 |
| **流取消显式释放 reader** | Agent.ts:780-793、speculation.ts finally | PAP/ACP 适配器中断 agent 时显式关闭流，防连接泄漏 |
| **退避重排带上限+告警** | scheduleNextCycle 60 次 ~25s 后告警 | 平台侧重试/重排不无限自旋，耗尽显式告警 |
| **确认竞态三防**（串行链/代际/早到结果） | state.ts:47-100 | 审批 WS 推送：并发审批串行化、过期审批作废、先批后到竞态处理 |
| **token 只走 header 不走 query** | ws-server.ts（拒 URL query） | WS/SSE 鉴权自查，防 token 进访问日志 |
| **加密/写盘失败 fail-closed** | credentials.js 失败返回空串 | 任何凭据/敏感写路径失败不落明文 |
| **临时文件 O_EXCL + realpath 最深祖先** | code-exec-utils.ts:47-65、path.ts:66-75 | 平台临时脚本/导出文件写入防符号链接竞态；worktree 路径校验用 resolve+commonpath |
| **归档不删除 + 摘要失败回退 + 写失败告警** | session.ts:180-193,813-856 | transcript/台账写路径韧性自查 |
| **无数据不假算**（无价格预算声明失效） | Agent.ts:647-655 | cost_usd 无单价标 unknown；一切估算标注方法 |
| **双重防御**（工具表过滤+执行侧兜底） | orchestrator.ts:722-730,852-862 | 子 agent 禁递归 dispatch：清单过滤+执行侧再拦 |
| **注释即缺陷档案**（S4/S5 编号钉 bug） | plugin.ts:150-160、python-runner.js | 修复处加编号注释+回归测试（与 Ergalics EG 编号实践合流） |
| **旁路记录永不 gate 业务** | （Polynoia recorder 已有，同源） | P0-2 投票台账 / P0-3 成本信号一律旁路 |

### 7.5 明确不借鉴清单

| 不借鉴 | 原因 |
| --- | --- |
| allow/deny/ask 审批语义 + COGITO_CONFIRM_DANGEROUS 全局开关 | Polynoia SHA256 参数绑定一次性授权 + 不可关高危底线**更强**；其 ask 不绑定参数是弱化 |
| 自研 thinkCycle/tool loop/会话压缩/推测执行 | 计算外包宿主 CLI，loop 内机制无处安放；推测执行的权限前提思想已入 §3.7 判定 |
| isolated-vm / Node vm 沙箱实现 | Node 专属；Polynoia 无自研 JS 执行面；fail-closed 思想已吸收 |
| 凭据 AES-256-GCM 机器特征密钥 | 源码自认混淆级；Polynoia 凭据目录隔离更诚实；需静态加密时用 OS keychain |
| 插件 python-runner 的 env 全量继承 | 这是它的缺口不是特性（附录 B） |
| regex 投票提取 + 字符串 tally | 脆弱实现；P0-2 用结构化 JSON 重写骨架 |
| path.ts 双根边界（workspace+cwd） | Polynoia worktree 单根更严格 |
| 154 工具广度 / 微信/邮件/OCR 通道 | 个人助理定位，非科研 agent 平台重点；db/browser 等宿主 CLI 已覆盖 |
| Electron 壳与四窗口形态 | Polynoia 用 Tauri 2 + Web UI，默认硬化更严 |
| workflows JSON 当可执行代码 | 无运行时消费者，只作技能内容素材（P1-4） |
| Docker / 容器化任何变体 | Polynoia 已明确否决（right-rail-roadmap.md:31-37） |

### 7.6 落地顺序建议（与 U 系列对齐）

```
阶段一（~2-3 周，P0 主干）：
  P0-1 技能信任治理（U0/U1：policy 加来源维度，只收紧不放宽）
  P0-3 成本观察面（U2 台账价格化 + U4 shadow 软触发接线）
  P1-3 治理一致性审计（独立并行，产出缺口清单）
      ↓ 产出：来源可信⊥行为授权双层治理 + 成本可观察
阶段二（~2-3 周，共识与素材）：
  P0-2 findings 评审表决（依赖 P1-3 确认子 agent 路径治理对称）
  P1-2 注解同源派生 + 错误码（与 Ergalics 方案 P0-5 合流）
  P1-1 PYTHON* 加固（随 P1-3 审计结果）
  P1-4 科学技能素材（独立并行）
      ↓ 产出：findings 多 agent 收敛裁决可演示 + 化学/生物技能上架
阶段三（视决策，P2）：
  P2-2 persona 素材（随 P0-2）→ P2-3 需求治理文档 → P2-1 心跳主动性（观望）
跨切面（§7.4）随各阶段持续落地。
```

与现有规划对齐（U 系列实测于 `UPDATE/系统总体设计.md:1938-2083`）：P0-1 服务 U0 治理止血/U1 Policy；P0-3 服务 U2 Runtime Ledger 与 U4 Observe Shadow（**严格只读，干预留 U7**）；P0-2 服务 U8 规模化与写作蓝图评审轮次；P1-3 是 U0「治理止血」的审计方法论。**每项落地保持诚实口径：信任标记不证内容安全、投票是共识信号非正确性证明、成本偏离只提示不阻断。**

---

## 8. 源码学习路径（建议阅读顺序）

| 步 | 读什么 | 收获 |
| --- | --- | --- |
| 1 | `README.md` + `REQUIREMENTS.md` + `SECURITY.md` | 宣称口径与 R 编号治理、诚实代差自诊 |
| 2 | `src/agent/registry.ts`（439 行，逐行）+ `tool-schema.ts`（332 行，逐行） | 单一事实源、注解派生、Schema 校验、富错误码 |
| 3 | `src/agent/plugin.ts`（755 行，逐行） | 信任模型全貌：fail-closed/分层解析/加载超时/归属校验 |
| 4 | `src/agent/Agent.ts` executeTool（:169-296）+ `state.ts`（211 行） | 权限咽喉点 + 确认链竞态防御 |
| 5 | `src/agent/tools/sandbox.ts`（652 行）+ `code-exec-utils.ts` + `plugins/shared/python-runner.js` | 分层沙箱 + Python 净化 + **对照发现净化缺口** |
| 6 | `src/agent/Agent.ts` 主循环（:636-1068） | cycleSeq/退避重排/流回收/预算接线 |
| 7 | `src/agent/orchestrator.ts`（1052 行）+ `cluster.ts` | 子 agent 限额/防递归/voting/panel/pipeline + 观测缺口 |
| 8 | `src/agent/speculation.ts`（259 行）+ `budget.ts` + `src/api/router.ts` 价格表 | 推测执行安全前提 + 成本闭环 |
| 9 | `src/agent/session.ts`（压缩段 :590-920）+ `stats.ts`（514 行） | tool 边界对齐 + 持久化韧性 |
| 10 | `src/agent/tools/path.ts` + `electron/shared/credentials.js` + `electron/main.js` 硬化段 + `src/io/ws-server.ts` | 边界/凭据/桌面/WS 安全与各自诚实边界 |
| 11 | `workflows/scientific-workflows.json` + `plugins/*/index.js` + `personas/`（选读） | 技能素材层 |

---

## 附录 A：关键文件索引

| 主题 | 文件 |
| --- | --- |
| 注册表/Schema | `src/agent/registry.ts`、`src/agent/tool-schema.ts`、`src/agent/tool-utils.ts` |
| 沙箱/执行 | `src/agent/tools/sandbox.ts`、`src/agent/tools/code-exec-utils.ts`、`src/agent/tools/path.ts` |
| 插件/技能 | `src/agent/plugin.ts`、`plugins/shared/python-runner.js`、`plugins/{rdkit-chem,biopython-bio,pubmed-research}/` |
| 主循环/确认 | `src/agent/Agent.ts`、`src/agent/state.ts`、`src/agent/lane.ts`、`src/agent/heartbeat.ts` |
| 集群协作 | `src/agent/orchestrator.ts`、`src/agent/tools/cluster.ts` |
| 推测/预算 | `src/agent/speculation.ts`、`src/agent/budget.ts`、`src/api/router.ts`、`src/utils/token.ts` |
| 会话/观测 | `src/agent/session.ts`、`src/agent/stats.ts`、`src/agent/thought-trace.ts`（tracing.ts 不存在） |
| 安全/桌面 | `electron/main.js`、`electron/shared/credentials.js`、`src/io/ws-server.ts`、`src/io/logger.ts`、`SECURITY.md` |
| 素材/治理 | `workflows/scientific-workflows.json`、`personas/`、`REQUIREMENTS.md`、`CHANGELOG.md` |
| API/存储 | `src/api/client.ts`、`src/agent/tools/db.ts`、`src/agent/tools/memory.ts`、`src/agent/mcp.ts` |

## 附录 B：宣传 vs 实现核查表（诚实性审计）

| 宣称 | 实测 | 判定 |
| --- | --- | --- |
| README 架构图/文件表引用 `tracing.ts`（:171,:291,:370） | **全仓库不存在该文件**（find+grep 双重证实）；观测实为 stats.ts + thought-trace.ts（内存 200 步环，无持久化） | **文档不符** |
| 「npm audit + CodeQL enforced in CI」（README:394）+ CodeQL/Dependabot（:487-488） | workflows 仅 ci-cd（lint→tsc→eslint→test）/labeler/stale/welcome；无 audit/codeql 步骤、无 dependabot.yml | **文档不符** |
| SECURITY.md「API Key 存储在 .env 或**系统密钥链**」（:140-141） | credentials.js 为 AES-256-GCM + 机器特征密钥 + 硬编码 salt，注释自认「等同于混淆」；无任何 keychain 调用 | **文档不符**（源码注释反而诚实） |
| 「sanitized environment for Python subprocesses」（README:72,:386） | sandbox.ts 路径净化扎实；**科学插件 python-runner.js `env:{...process.env}` 全量继承绕过净化** | **部分成立**（主路径真，插件路径缺口） |
| 「masked when echoed back to the UI」（README:392） | CLI /status 掩码 ***尾 4 位（commands.ts:467）；Electron 设置向导**明文回显**（main.js:1210-1215，注释诚实声明理由） | **口径漂移**（部分成立） |
| 「never logged」（凭据，README:392） | logger.ts 228 行无脱敏实现，全 src 无 redact/mask 命中；是否入日志取决于调用侧 | **未核实**（无主动防线） |
| 「150 turns / 100k tokens 压缩」（README:284） | 150 轮成立；100k 实为**未知模型回退值**，已模型感知窗口表化（session.ts:227-242） | **口径漂移**（实现已进化优于宣称） |
| 「工作区边界」路径校验 | path.ts 双根：workspace + process.cwd() 均在界内 | **口径偏宽** |
| 「120+ 工具 / 23 类别」 | 138 静态 + 16 插件 = 154；TOOL_CATEGORIES 恰 23 类 | **真实现**（保守宣称） |
| 「870+ tests / 49 suites」 | 49 文件（45 .ts + 4 .js）/ 938 it·test 调用点 | **真实现**（保守宣称） |
| 「29 persona presets」 | 29 个 persona.md 实测 | **真实现** |
| 科学工作流 5 条（workflows/） | JSON 纯声明，**无运行时消费者**（全仓库 grep） | **演示级**（蓝图未接线） |
| 「panel discussion」多 agent 讨论 | 单轮并行观点收集后汇总，非多轮迭代讨论（orchestrator.ts:370-426） | **措辞偏强** |
| voting 投票 | 并行委派 + regex 提取 + tally 真实现；提取脆弱（措辞变化即漏计） | **真实现**（实现脆弱） |
| 子 agent 观测 | orchestrator 执行路径无 recordToolCall/recordTokenUsage/validateToolArgs——**绕过统计与 Schema 校验**（权限门有） | **治理缺口**（文档未声明） |
| isolated-vm 隔离 + 不可用拒绝 | 独立 V8 堆/128MB/数据注入真实现；getIvm 失败拒绝绝不降级（注释明示） | **真实现**（诚实口径） |
| Python 沙箱 | 仅 env 净化 + 超时，非 OS 隔离——REQUIREMENTS.md **主动自认** | **诚实简化** |
| 记忆检索 | 关键词 includes 打分（10/5/3）——REQUIREMENTS.md 主动自认非向量 | **诚实简化** |
| 插件 15s import 超时 | Promise.race 真实现；注释自认 ESM 求值不可取消，完全隔离需 Worker/子进程 | **诚实简化** |
| 预算 cost 管控 | 无价格数据时告警且恒不触发（不假算） | **诚实口径** |

> **审计结论**：CogitoAgent 呈**双层诚实结构**——源码注释与 REQUIREMENTS.md 的诚实度很高（主动自认沙箱深度、加密强度、检索代差、ESM 限制），但 **README/SECURITY.md 的宣传层显著跑偏**：引用不存在的文件、宣称不存在的 CI 扫描与密钥链、净化宣称覆盖不到插件路径。与 ErgalicsStudio「代码诚实度高于文档」相比，CogitoAgent 的文档层问题更重（三项硬性文档不符）。对 Polynoia 的镜鉴：**「统一咽喉点」原则一旦有第二条执行路径就会破功**（子 agent 绕过观测、插件绕过净化皆同此理），治理一致性需要定期审计（P1-3）而非一次性实现；宣传口径核查（本表）应成为发布前例行动作。

---

*本方案基于 commit `996b15d`（2026-08-13）源码蒸馏；CogitoAgent 处于积极开发（v2.3.2），落地前建议对目标模块复核最新源码。所有 Polynoia 落点均已对照 `feat/tool-approval-modes` 分支核实存在性（approval_policy.py / api/tool_permissions.py / sandbox/_core.py / skills.py / runtime/budget.py / runtime/recorder.py / mediation/ / governance/ / context/orchestrator.py / mcp/tools.py / builtin_skills/ / benchmark/ / UPDATE/系统总体设计.md），避免重复造轮子。本次调研中「Python 净化为 P0」的预期经实测 Polynoia env_for_agent 后降级为 P1 细节加固——独立核实可推翻预期，是本方案的方法承诺。*