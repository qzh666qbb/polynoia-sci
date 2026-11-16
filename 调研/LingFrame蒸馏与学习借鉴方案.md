# LingFrame 蒸馏与学习借鉴方案

| 项 | 内容 |
| --- | --- |
| 调研对象 | [LingFrame/LingFrame](https://github.com/LingFrame/LingFrame)（灵珑）—— JVM 进程内运行时治理微内核框架：让单体应用在不拆微服务的前提下获得多版本并存、灰度切流、统一治理与可证明卸载 |
| 版本 / 许可证 | 0.4.7（README 徽章与 `lingframe-dependencies/pom.xml` `<revision>0.4.7</revision>` 一致；README 自认 **Pre-1.0**）/ Apache 2.0（LICENSE 核实） |
| 蒸馏基准 commit | `f8df67f`（2026-09-28，Merge PR #35 fix-release-tag-normalization） |
| 调研日期 | 2026-11-16 |
| 蒸馏方法 | 源码级精读：类加载器 / 生命周期引擎 / 泄漏检测 / 双层状态机 / 权重路由 / 治理链 12 Filter / Web 动态端点 / Dashboard 安全层由本人逐行或关键段逐行读；JMH 结果文件数值逐项核对；README 宣称逐条进附录 B 核查；未读部分明确标注「未核实」 |
| 对照基准 | Polynoia `feat/tool-approval-modes` 分支（commit `2b43ee8`，2026-11-14；含 GateMem/OpenRath 与科研 integrity 机制） |
| 路径约定 | LingFrame 侧为仓库相对路径（浅克隆于 `/tmp/proj-research/repos/LingFrame`，临时）；为控制表宽，正文用缩写：`CORE` = `lingframe-core/src/main/java/com/lingframe/core`，`STARTER` = `lingframe-runtime/lingframe-spring-boot-starter/src/main/java/com/lingframe/starter`，`BOOT2` = `lingframe-runtime/lingframe-spring-boot2-starter/src/main/java/com/lingframe/starter`，`DASH` = `lingframe-dashboard/src/main/java/com/lingframe/dashboard`。Polynoia 侧相对本仓库根 |

---

## 0. 摘要（TL;DR）

LingFrame 的本质不是「又一个 Java 插件框架」，而是**把「长期运行的进程内演进」当成一等工程问题**：装得上（child-first 类加载 + 冻结契约边界）、切得动（N 元权重路由 + 迁移状态机）、管得住（12 Filter 单治理脊柱 + 双层状态机写权限收束）、**卸得下且卸得可证明**（WeakReference+PhantomReference 双引用判定 ClassLoader 真被 GC，而非「我清理过了」）。实测 812 个 Java 文件 / 13.1 万行（main 6.4 万 + test 6.6 万，测试行数超过主代码），330 个测试文件、约 2,656 个 `@Test`，JMH 宣称数值与结果文件逐项吻合。它的文档诚实度极高：README 自带「设计边界与当前限制」，源码注释即缺陷档案。

**最值得 Polynoia 借鉴的四件事**（详见 §7）：

1. **技能包版本化 + 权重灰度 + 排空退役**：LingFrame 的「多版本并存 → 权重放量 → drain → 精确退役」整条状态机，可模式重写为 Polynoia 技能包（事实上的插件系统，当前无版本/无灰度/无退役证明）的演进治理。
2. **Shared API 冻结 → MCP/payload kind 契约版本治理**：「先 preload、再 freeze、后装载；冻结后改边界硬失败」的契约纪律，正对 CONTEXT.md 已记录的 payload kind / part / card 三清单漂移冲突。
3. **双层状态写权限分离与 OpenRath 互证**：LingFrame「实例层陈述事实 → 协调器聚合 → 合法转换矩阵物理压制反向覆盖」与 Polynoia recorder（旁路事实）/coordinator（权威写入 + CAS head）同构，可互相校验并补齐「声明式转换表 + 转换历史环」两块。
4. **「可证退役」的验收语义**：不承诺「我执行了清理」，承诺「资源可被回收且可证明」。这一验收标准可迁移到技能退役、adapter/MCP 进程回收与实验资源清理。

**路线差异警示**：LingFrame 是 Java/JVM/Spring 栈，Polynoia 是 Python 3.12 FastAPI + 宿主 CLI agent + git worktree。**Java 代码一行都不可直移**；且 LingFrame 的「隔离」是类加载器级类型隔离，Polynoia 技能是 prompt 包（无类加载、无 Metaspace），「隔离/卸载」语义根本不同——本方案所有借鉴项均为**模式/契约/状态机重写**，并逐项写明类比边界（§6.3）。Polynoia 审批已强于 LingFrame 权限模型（fail-closed + SHA256 参数绑定 + L3 高危地板），**不借鉴其更弱的审批**；Docker 已否决，本方案不涉及。

---

## 1. 项目概览

### 1.1 定位与三个核心概念

「治理是运行时能力，不是部署姿态」（`docs/zh-CN/why.md:73`）。面向「还不能拆微服务、但要在进程内重建边界」的存量单体，提供渐进式绞杀路径：先并存、多观察、用证据说话、退路随时都在（README:95-97）。

| 概念 | 是什么 | 关键实现 |
| --- | --- | --- |
| 灵核 LingCore | 你的主应用进程（Spring Boot 底座），永远在线的保底实现 | 注册为 baseline provider，weight=100（`CORE/routing/ContractProviderRoutingFilter.java:37-38`） |
| 灵元 Ling | 可独立安装/启动/停止/卸载的业务单元，每实例独立 ClassLoader + 独立 Spring 子上下文 | `CORE/classloader/LingClassLoader.java`、`CORE/ling/LingInstance.java` |
| Shared API | 进程级公共契约层（接口/DTO），单例 ClassLoader，启动期冻结 | `CORE/classloader/SharedApiClassLoader.java`、`SharedApiManager.java` |

配套控制面 Dashboard（Vue3 静态资源 + 15 个 Controller + SQLite 持久化 + token 认证）。生态实证项目 LingFrame-RuoYi、LingFrame-Seatunnel-Agent 为**独立仓库，本次不调研**，README 引用的 SeaTunnel 数据标注「未核实」。

### 1.2 规模与交付事实（实测，不抄 README）

| 维度 | 实测值 | 方法 |
| --- | --- | --- |
| Maven 模块 | 8 个顶层模块（dependencies/bom/api/core/runtime/infrastructure/examples/dashboard），24 个 pom.xml；benchmark/release 为 profile | 根 `pom.xml` + find |
| Java 文件 / 总行 | 812 个 / 131,351 行 | find + wc |
| main / test 行 | 64,003 / 66,177（**测试行数 > 主代码**） | 按路径分拣 wc |
| 测试规模 | 330 个测试文件、约 2,656 个 `@Test`；分布：core 147 文件/1,357、dashboard 78/587、runtime 72/368、infrastructure 17/181、api 16/141 | grep 计数 |
| 质量门 | jacoco / spotbugs / checkstyle / surefire / failsafe 全挂 verify；双栈 CI（SB2+JDK8 / SB3+JDK17） | 根 pom + CHANGELOG:120-122 |
| 基准 | JMH 套件（`-Pbenchmark`），公开结果文件 1,147 行，数值核对见 §3.9 | `lingframe-benchmark/` |

### 1.3 技术栈：双 Spring 栈，类型化差异而非反射探测

- **主验证路径**：Spring Boot 2.7 + JDK 8（默认 profile）；**支持线**：Boot 3.5 + JDK 17（`-Pspring-boot3`）（CHANGELOG:50、`docs/zh-CN/production-hardening.md:108-113`）。
- 结构：公共 `lingframe-spring-boot-starter`（javax 基线主源码）+ 栈专属 boot2/boot3 薄壳；Dashboard 单 GAV + `java-javax`/`java-jakarta` 矩阵源码集，build-helper 按 profile 追加。**禁止反射探测 Servlet**（CHANGELOG:105-108）。
- JDK 16+ 反射清理需 `--add-opens java.base/java.lang=ALL-UNNAMED` 等；启动期实测 `setAccessible` 探测并 **WARN 提示（不强制失败）**（`CORE/config/LingFrameConfig.java:108-138`）。

### 1.4 版本与契约治理

- 0.4.7（2026-09-26，代号「含章」），CHANGELOG 220 行逐版本记录，每版有独立 release notes；README 明言 Pre-1.0、上线前对照生产硬化清单核验（README:245）。
- **Shared API 破坏性变更须重启进程**——不是缺陷而是架构取舍，README「设计边界与当前限制」与 CHANGELOG:127 双处明示。
- 版本演进主线清晰：0.1 验证可行性 → 0.2 弹性治理+双栈 → 0.3 Pipeline 收束+写权限收束 → 0.4 控制面+路由升维+正确性收口 → 0.4.6/0.4.7 原子路由发布+异步准入终态化。

---

## 2. 总体架构

### 2.1 分层

```mermaid
flowchart TB
    subgraph 灵核进程["灵核（主应用 JVM 进程）"]
        DASH["Dashboard 控制面<br/>token 认证 / SQLite / SSE 真实内核事件"]
        subgraph 接入层["runtime 适配层（starter）"]
            WEB["Web 动态端点<br/>WebInterfaceManager / LingGatewayHandlerMapping"]
            AOP["灵核 Bean 治理拦截器<br/>@LingReference 注入（JDK Proxy）"]
        end
        subgraph 治理内核["core 治理内核"]
            PIPE["InvocationPipelineEngine<br/>12 Filter 责任链（FilterPhase 语义阶段）"]
            FSM["双层状态机<br/>InstanceStatus(事实) / RuntimeStatus(聚合)<br/>写权限收束于两个 Coordinator"]
            ROUTE["N 元权重路由 + 迁移状态机<br/>ProviderWeightRouter / MigrationStateHolder"]
            LIFE["生命周期引擎<br/>部署/排空/卸载/泄漏检测"]
        end
        subgraph 类加载["三层 ClassLoader"]
            CL1["灵核 ClassLoader"] --> CL2["SharedApiClassLoader（单例，冻结）"] --> CL3["LingClassLoader × N（child-first）"]
        end
        LING["灵元实例 × N<br/>独立 Spring 子上下文 + 独立线程池"]
    end
    DASH --> PIPE
    WEB --> PIPE
    AOP --> PIPE
    PIPE --> FSM
    PIPE --> ROUTE
    LIFE --> FSM
    LIFE --> 类加载
    CL3 --> LING
```

### 2.2 四条贯穿性设计原则（源码可证）

1. **写权限收束**：状态只有唯一写入口（InstanceCoordinator / RuntimeCoordinator），承载体不暴露写接口（`CORE/ling/LingInstance.java:26-35,395-399`）。
2. **事实与意图分层**：微观状态陈述事实，宏观状态含意图（STOPPING），意图物理压制事实好转（`CORE/fsm/RuntimeStatus.java:90-108`）。
3. **卸载是正式运行时路径**：回收必走完整链（tearDown → 卸载钩子 → close ClassLoader → 泄漏检测），杜绝半回收（CHANGELOG:73、`CORE/ling/DefaultLingLifecycleEngine.java:917-925`）。
4. **诚实边界**：非绝对静态隔离、非 JVM 沙箱、DataSource 治理只覆盖 Bean 注入路径——全部在 README/production-hardening/源码注释三处一致声明。

---

## 3. 核心技术蒸馏（重点）

### 3.1 三层类加载与 Shared API 冻结 —— 契约边界的物理实现

**设计模型**：灵核 CL → SharedApiClassLoader（单例）→ LingClassLoader（每灵元实例一个）。灵元 child-first 加载自身依赖（防依赖地狱），但两类例外强制父委派：

| 委派类别 | 判定方式 | 证据 |
| --- | --- | --- |
| 强制父委派包（JDK/契约/slf4j/lombok/snakeyaml） | 前缀匹配，且**独占**——父加载失败直接抛错，绝不回落 child（防灵元自带 `com.lingframe.api.*` 伪造契约） | `CORE/classloader/LingClassLoader.java:52-58,216-239` |
| Shared API 共享类 | **按完整类名精确判定**（`isSharedClass`），非前缀——绑定引用实时读取，无前缀污染 | `LingClassLoader.java:350-373`（共享判定 358-362）、`SharedApiClassLoader.java:240-242` |
| 生态包（Spring/Jackson/Logback/Log4j2） | 由 runtime 层 `EcosystemParentPackages` 注入，**core 不替灵核决策共享什么** | `STARTER/classloader/EcosystemParentPackages.java:26-32` |

**冻结不变量**（时序即安全）：`preload → freeze → 才允许装载灵元`（`CORE/classloader/SharedApiManager.java:27-28` 注释明言顺序反了会出现「部分灵元看到旧边界、部分看到新边界」）。冻结是三处联动的硬失败：

- `SharedApiManager.freezeSharedBoundary`（95-103）同时冻结 SharedApiClassLoader 与 LingClassLoader 静态边界（AtomicBoolean，`LingClassLoader.java:68,178-182`）；
- 冻结后 `addApi`/`preload` 抛 `IllegalStateException`（`SharedApiManager.java:271-276`，注释：「边跑边改 ABI 必须硬失败」）；冻结后改委派规则同样硬失败（`LingClassLoader.java:193-199`）；
- 安装期 `ApiOverrideVerifier` 扫 JAR/目录，灵元包内含 `com/lingframe/api/*.class` 直接拒装（`CORE/security/ApiOverrideVerifier.java:23,36-39`）；`SharedApiClassLoader.addApiJar` 对同名类冲突检测、不覆盖（111-145）。

**诚实边界**：默认共享 `org.springframework.*`，进程级静态缓存写入是模型代价，**不是运行期绝对静态隔离**（production-hardening:78-79）。卸载 SLA 只承诺「LingClassLoader 可被 GC（可证明）」，不承诺「Spring 静态 Map 永不出现灵元类型键」。

> **借鉴判定**：「契约层单例 + 启动期冻结 + 冻结后改边界硬失败 + 安装期契约伪造检测」是**可模式重写的契约治理范式**，对 Polynoia 的 MCP 工具 schema / payload kind 共享契约直接适用（P0-2）。ClassLoader 本体不可移。

### 3.2 双层状态机与写权限收束 —— 并发下状态不乱改的结构性保证

**设计模型**：两张声明式转换表 + 一个 CAS 状态机原语 + 两个唯一写入口。

| 层 | 状态集 | 语义 | 唯一写入口 |
| --- | --- | --- | --- |
| 实例层 InstanceStatus | 8 态单向管道（CREATED→…→READY→STOPPING→DEAD，ERROR 分支） | **事实**：这个版本实例现在怎么样 | InstanceCoordinator（`LingInstance.transitionState` 为包内私有，395-399） |
| 运行时层 RuntimeStatus | FACT（ACTIVE/DEGRADED/INACTIVE）/ INTENT（STOPPING/RECOVERING）/ TERMINAL（REMOVED）三类（Kind，54-67） | **聚合 + 意图**：这个灵元整体还能不能接单 | RuntimeCoordinator |

关键机制（均逐行核实）：

- **CAS 转换 + 幂等 + 历史环**：`CORE/fsm/StateMachine.java:77-123` 返回 OK/IDEMPOTENT/ILLEGAL/CONFLICT 四态；TransitionRingBuffer(64) 留转换历史（64）。
- **写优先级锁死**：STOPPING 意图态只允许 → REMOVED（`RuntimeStatus.java:99-108`）；`suppressesEvaluation`（90-92）让微观事实好转（如熔断恢复）**无法覆盖**「正在卸载」的宏观意图（`RuntimeCoordinator.java:33-42` 注释明记这是写优先级设计）。
- **聚合策略**：任一 READY→ACTIVE；部分可用→DEGRADED（0.5 阈值）；无可用→INACTIVE；过渡态保持 current 不抖动（`CORE/fsm/DefaultRuntimeEvaluationPolicy.java:75-77`）。
- **快照按 instanceId 而非 version**（`RuntimeCoordinator.java:85-93`）：同版本并发部署代次不混淆；instanceId 格式 `{lingId}@{version}#{seqHex}`（`LingInstance.java:94`）。
- **消费端**：治理链 MacroStateGuardFilter 在路由前按宏观状态放行/拒绝——ACTIVE/DEGRADED 放行，STOPPING/RECOVERING 抛 STATE_REJECTED，INACTIVE/REMOVED 抛 ROUTE_FAILURE（`CORE/pipeline/MacroStateGuardFilter.java:46-98`）。
- **状态≠流量**：production-hardening:93-102 明确「切流只改路由权重，不要用 RuntimeStatus 假想停流」——状态是事实快照，流量是二维路由/权重，职责分离。

> **借鉴判定**：与 Polynoia OpenRath「recorder 旁路陈述事实 / coordinator 权威写入 + CAS head」**同构互证**（`runtime/coordinator.py:1-18`）。可补的两块：声明式合法转换表（当前 OpenRath 状态机是 §11.4/§11.5 骨架）与转换历史环（审计「状态怎么走到这的」）。见 P0-3。

### 3.3 生命周期编排与事件驱动 drain —— 卸载不打断在途请求

**部署**（`CORE/ling/DefaultLingLifecycleEngine.java:319-362`）：生命周期锁 + holdCount 防并发重入（194-245）；失败回滚已建资源（355-361）；**Error（OOM 等）一律透传不做副作用回滚**（350-354，全框架一致原则）。部署前置独占检查：迁移中禁止叠加部署（762-794）。

**排空 drain**（1085-1179）——不是 sleep 轮询：

- 准入与计数：`LingInstance.beginInvocation` 在 admissionLock 内登记快照 + 递增计数，登记后复查 isDying 反悔退出（`CORE/ling/LingInstance.java:213-238`）；无快照不入队不计数（防调用方拿到 -1 不回调导致计数永不归零，218-222 注释）。
- `exit()` 计数归零瞬间 `idleCondition.signalAll()`（240-257）；drain 线程 `awaitIdle(timeout)` 用 `Condition.awaitNanos` 精确预算等待（281-302）——消除轮询抖动、请求结束瞬间即推进卸载。
- **瞬时快照语义的安全前提**（271-275 javadoc）：awaitIdle 返回 true 仅代表瞬间 idle；卸载路径先把实例标 STOPPING，isDying 拒绝新准入，因此 idle 稳定。
- 超时策略可配：`forceDrainOnTimeout` **默认 true**（超时强制 tearDown，日志 [FORCE_DRAIN]）；false 则超时中止卸载并打印在途调用摘要（`CORE/ling/LingRuntimeConfig.java:59-60`、`DefaultLingLifecycleEngine.describeActiveInvocations:1226-1239`、production-hardening:62-64）。
- 接流许可独立于生命周期：`setAcceptNewRequests(false)` 只挡新请求、不打断在途、不随权重变化（`LingInstance.java:148-159`）——「停流」与「停命」分离。

**卸载**（438-479）：moveToDying → enterRuntimeStopping（意图先行）→ drain → doFullUndeploy；finalizeInstanceUnload 强制完整链 tearDown→onVersionUnload→closeClassLoader→detectLeak（917-925）。**被替换的默认实例立即完整回收**（692-725，防 Metaspace 无界增长）；InstancePool 死亡队列 + 成员锁内关停检查防 shutdown 快照遗漏（`CORE/ling/InstancePool.java:42,163-170`），协调器构造期强制注入防「静默无事件僵尸版本」（57-62）。

> **借鉴判定**：**事件驱动 drain + 准入/在途分离 + 超时双策略 + 在途摘要**是通用退役范式，可直接模式重写为技能版本退役与长跑任务回收（P0-1）。Python asyncio 下用 Event/Condition 等价实现，比 Java 更简单。

### 3.4 卸载可证 GC —— 核心卖点的逐行核实

**判定原语**（`CORE/resource/DefaultLeakDetector.java:400-429`）：对 LingClassLoader 同时持 WeakReference + PhantomReference，`isCollected()` 以 **`phantom.isEnqueued()`** 判定（422-424）——虚引用入队是「对象确已被 GC 回收」的 JVM 级信号，比 `weakRef.get()==null` 更强（后者可能只是尚未清理）。这是「可证」二字的实现基础。

**三模式策略**（32-34）：

| 模式 | 行为 | 适用 |
| --- | --- | --- |
| DEV_AGGRESSIVE | pre-GC cleaners（显式置 null 防 JIT 内联栈持有，333-354）→ 多轮 System.gc（默认 5 轮 × 500ms，`LingFrameConfig.java:327-331`）→ 判定 | 开发期积极证明 |
| DEV_BOUNDED | 同上但限流（并发槽默认 2，356-366） | 开发期批量卸载 |
| PROD_PASSIVE | 不主动 GC；被动窗口（默认 60s）+ ReferenceQueue 监听（293-318） | 生产零干扰 |

**清理钩子两阶段**（`CORE/ling/LingUnloadCoordinator.java:27-33,403-424`）：先生态钩子（Spring 缓存/方法句柄/Jackson ObjectMapper 缓存同步驱逐，136-146）再 JVM 级钩子；4 个线程池核心线程 allowCoreThreadTimeOut 防栈槽残留（89-102）；钩子超时 30s；**Error 收集后重抛不吞**（460-469）。最重的 `ThreadReferenceUnloadHook`（1,017 行，读 39-138 主干）：MySQL 清理线程 / H2 OnExitCloser / Timer / HttpClient SelectorManager TCCL / 遗留线程池 shutdownNow / 线程 contextClassLoader·ACC·target 反射清理 / ThreadLocal 条目 / TrackedShutdownHooks，每步独立 try-catch（单步失败不中断后续，注释明记历史 Error 被 Future 静默吞的教训）；末尾再扫一遍 TCCL 防中段清理后被置回（130-135）。

**事件语义**：`LingUninstalledEvent` **延迟到泄漏检测结论到齐才发布**（`DefaultLingLifecycleEngine.java:967-979`，30s 兜底，107）——控制面看到的「已卸载」自带回收证据，不是「我执行完了」。

**诚实缺口**：JDK16+ 缺 `--add-opens` 时反射清理会静默失败，启动期只 WARN 不拒启（`LingFrameConfig.java:131-133`）；确认泄漏时写 `ling-leak-*.hprof` 供 MAT 分析（production-hardening:81）。「可证」是**可观测可判定**，不是「任何 JDK 配置下都保证回收」。

> **借鉴判定**：借**验收语义**（退役 = 资源可回收且可证明，而非执行了清理）与**延迟发布终态事件**（结论到齐才通知）。Python 侧 weakref + gc.collect 可构造等价证明，但 prompt 包无 Metaspace 问题，真实对象是文件句柄/子进程/缓存条目——类比边界见 P1-1。

### 3.5 治理主链：12 Filter 责任链 + 三种执行模式

**单治理脊柱**：灵元调用、灵核 Bean AOP、Web 入口、Dashboard 模拟**共用同一条** `InvocationPipelineEngine` 路径（CHANGELOG:135-137）。Filter 按语义阶段排序而非魔法数字（`CORE/pipeline/FilterPhase.java`）：

```
-100 PROVIDER_ROUTING → 0 METRICS → 100 STATE_GUARD → 200 ROUTING
→ 240 POLICY_PREFILL → 250 TRANSACTION_PROPAGATION → 300 RESILIENCE
→ 400 RESOLUTION → 500 GOVERNANCE → 600 EXECUTION_ISOLATION → MAX TERMINAL
```

装配顺序集中在 `FilterRegistry.java:108-152`（12 内建 Filter），启动期 fail-fast 校验 phase 契约；filter 列表缓存失效后重装配（JMH 有专项基准）。

**三种执行模式**（同一链，不同语义）：

| 模式 | 语义 | 关键实现 |
| --- | --- | --- |
| NORMAL | 治理 + 真实执行 | TerminalInvokerFilter 反射终端 |
| SIMULATION | 干跑：走全契约 L0 路由但**不解析真实 Bean/MethodHandle、不消费限流、不污染熔断统计** | `ResilienceGovernanceFilter.java:105-110` 跳过；CHANGELOG:78 |
| GOVERN_ONLY | 穿刺：灵核 Web/AOP **只借道治理**，业务仍由原 AOP `invocation.proceed()` / Servlet chain 执行，结果经 reportOutcome 回灌熔断器 | `STARTER/interceptor/LingCoreBeanGovernanceInterceptor.java:80-99`；MacroStateGuard/ContextIsolation 对无真实灵元目标放行（`MacroStateGuardFilter.java:38-41`、`ContextIsolationFilter.java:33-36`） |

**值得记录的治理细节**（均读过源码）：

- 权限：生产 Deny-by-Default（`PermissionGovernanceFilter.java:46-56`）；灵核 caller 豁免在 deny 坎之后（77-88）；dev 旁路**必发告警事件**（`DefaultPermissionService.java:80-86,252-261`）。
- 弹性：令牌桶 + 滑动窗口熔断按 lingId 懒建、配置指纹变化原子重建；**治理拒绝（限流/权限）不喂熔断统计**（`ResilienceGovernanceFilter.java:178-186` 注释，防倒挂）；熔断打开→DEGRADED、恢复→ACTIVE，另有 30s 定时健康检查兜底（`RuntimeCoordinator.java:76,110-117`）。
- 线程隔离：每灵元线程池常驻线程钉 CORE_CLASSLOADER、单次调用临时切 TCCL（`ThreadIsolationGovernanceFilter.java:28-35`）；超时 cancel(true) + workerFinished latch 有界 join + poisoned 连接 close——注释**诚实标注残余风险非硬保证**；全局线程预算 CPU×4、单灵元上限 8（`LingFrameConfig.java:223-232`）。
- 解析隔离：路由只定「去哪个实例」，方法签名解析必须在 ContextIsolationFilter 切到目标 TCCL 后做（`ContextIsolationFilter.java:48-61`）。
- 影响性操作双保险：unload/update/canary 仅灵核可调；第二道 `LingCoreOnlyGuard` 在底层实现首行判 ThreadLocal 灵元栈标记，绕开入口直接持引用也命中（`CORE/security/LingCoreOnlyGuard.java:27-33`）。

> **借鉴判定**：Polynoia 的 approval_policy + GateMem PDP + effect guard 已是更强的决策层；可借的是**「语义阶段 + 启动期 fail-fast 顺序契约」的拦截链组织方式**与 **SIMULATION 干跑不消费预算**语义（P1-2 / P2-2）。不借其权限模型本体。

### 3.6 N 元权重路由与迁移状态机 —— 灰度的完整闭环

**权重路由**（`CORE/routing/ProviderWeightRouter.java`）：

- 不可变 WeightState 快照 + 写锁串行发布（47-61）；`epoch:sequence` 修订乐观并发——控制面批量发布带修订号，不匹配抛 ConcurrentModificationException **不自动重试**（136-147），把冲突交还操作者。
- 选择：N 元加权 ThreadLocalRandom，零分配快路径；全零权重兜底第一个候选防静默空转（344-423，兜底 407-410）。
- 退役按 `lingId:version` **精确前缀**清理，防 `user-ling` 误清 `user-ling-v2`（274-299）。
- 刻意不发权重变更事件（82-91 设计注释）：路由是热路径事实，控制面拉取快照，避免事件风暴。

**「永不 404」的组合机制**（不在单一 fallback 类）：灵核注册为 baseline provider weight=100、灵元注册期 weight=0（`ContractProviderRoutingFilter.java:37-38`）→ **方法级资格过滤**：灵元没实现的方法自动落回灵核（filterByMethod，358-383）→ 不可用 provider 剔除（391-423）→ Web 侧 buildReadyFallbackResolution（`STARTER/web/DefaultWebRouteResolver.java:245-259`）→ 弹性层 FallbackProvider。**语义边界**：这是「有灵核兜底的契约（模式 1/2）在灰度/卸载期间不因切换 404」；模式 3 自包含端点卸载即注销，访问就是普通 404（README 模式表自己写明）。

**迁移状态机**（`CORE/routing/MigrationStateHolder.java`）：CORE_EXCLUSIVE → MIGRATING → LING_EXCLUSIVE → ITERATING；**无自动推进**——confirmPhaseTransition 必须 drainOk（139-158），rollback 随时可退（160-186）；启动迁移/迭代前置独占检查禁止叠加；evict 先持久化后内存、重启 restorePhase 恢复。「先试再看后收」的每一步都是显式人工确认 + 机器可判定前置条件。

> **借鉴判定**：**权重快照 + 修订乐观并发 + 精确版本退役 + 显式迁移相位（drainOk 门禁）**整套可模式重写为技能灰度与「技能驱动→产品面」迁移治理（P0-1 / P2-1）。这是本次调研对 Polynoia 杠杆最大的一组机制。

### 3.7 加载期危险 API 扫描 —— 提醒信号，不是沙箱

ASM 字节码级扫描两级清单：FORBIDDEN（Runtime.exec/ProcessBuilder/Unsafe 等，恒拒）与 WARN（反射/类加载器操控等，strict 模式拒）（`CORE/security/AsmDangerousApiScanner.java:29-87`）；`DangerousApiVerifier` 按 CRITICAL 优先抛、违规清单 cap 20；豁免走**显式 trustedLingIds 白名单**（`LingFrameConfig.java:288-289` 注释明言弃用可伪造的 `-agent` 后缀判定）+ trustedLibPrefixes 解决胖包误杀（318-319）。strict 默认 true（297-298）。README 与 production-hardening:51 一致声明：**加载期提醒信号，非 JVM 级完整安全沙箱**。

> **借鉴判定**：Polynoia 技能是 markdown prompt 包，无字节码可扫；但「安装期静态检查 + 显式白名单豁免 + 诚实声明非沙箱」与 Ergalics 方案 P0-4 的技能包签名门禁同向，本方案不重复立项，仅在 P0-1 的 manifest 校验中吸收「豁免必须显式可审计」原则。

### 3.8 Dashboard 控制面 —— fail-closed token 与真实内核事件

- **token fail-closed**（`DASH/security/AccessTokenProperties.java`，全读）：enabled 默认 true；token 为空 `afterPropertiesSet` Assert **启动失败**；弱口令（<8 位或 123456/password/admin/token/changeme/lingframe）在 `allow-weak=false` 时拒启；`MessageDigest.isEqual` 恒时比较；secondaryTokens 支持轮换。验证器只认 Header `X-Access-Token`/Bearer，失败 401（`AccessTokenVerifier.java`，48 行全读）。**注意默认值**：`allow-weak` 默认 true（弱口令仅告警）——DX 优先，生产硬化清单明确要求改 false（production-hardening:20-24）；Live Demo token `lingframe` 本身就在弱口令清单里。
- **SQLite 持久化**（`DASH/storage/StorageInitializer.java`）：WAL + busy_timeout（29-35）；metrics_snapshot/governance_config/ling_status/audit_log 四表（46-118）；幂等 ALTER TABLE 迁移（124-139）；保留期过期清理（141-161）。治理配置重启恢复（GovernanceConfigRestorer）、定时备份（DatabaseBackupScheduler）。
- 15 个 Controller 覆盖生命周期/契约路由/治理/模拟/演练场/SSE 流/指标历史/迁移进度/包管理/审计；模拟走**真实治理链**（SIMULATION），事件来自内核 EventBus 而非控制面自造（CHANGELOG:137）。
- 只读模式、CORS 策略、限流、安全头、SSE ticket 独立成类（`DASH/security/` 目录核实）。

> **借鉴判定**：Polynoia **无全局用户认证**（`apps/server/polynoia/api/tool_permissions.py:1-7` docstring 明言）。Dashboard 的「启动期 Assert 缺 token 即拒启 + 恒时比较 + 双 token 轮换 + 弱口令显式开关」是未来加认证时的**最小正确参考**（P1-3），现在不实施认证本体。SQLite 存储不借（Polynoia 已有 SQLAlchemy + 幂等迁移 ADR-007）。

### 3.9 质量体系与基准 —— 宣称数值逐项核对

JMH 结果文件 `lingframe-benchmark/benchmark-results-20260709-044113.txt`（1,147 行）核对：

| README 宣称（README:329-332） | 结果文件实测 | 判定 |
| --- | --- | --- |
| 治理链+终端 ~19 µs/次 | `PipelineConcurrentBenchmark.normal_1Thread` 0.053 ops/µs → 18.9 µs | 吻合 |
| 1→8 线程吞吐 ~6.8× | normal_8Thread 0.362 / 0.053 = 6.83× | 吻合 |
| 仅治理 ~0.8 µs/次 | governOnly_1Thread 1.235 ops/µs → 0.81 µs | 吻合 |
| 1→8 线程 ~4.1× | governOnly_8Thread 5.023 / 1.235 = 4.07× | 吻合 |
| 热路径分配 ≪1 B/op / ~0 | gc.alloc.rate.norm：normal 0.294 B/op、governOnly 0.012 B/op | 吻合 |

口径诚实：README 明标「空业务体/反射终端，**不是**业务 SQL 或 RPC；上线请用自己的业务压测」。基准套件覆盖 Pipeline/EventBus/FilterRegistry/StateMachine/ClassLoader/端到端生命周期。测试行数（66,177）超过主代码（64,003），core 模块 1,357 个 @Test。

> **借鉴判定**：「宣称数值必须能对着仓库内结果文件复算」的披露纪律，与 Polynoia benchmark/provenance 的诚实边界路线同源，纳入 §7.4 跨切面清单。

---

## 4. 三大业务模式（README 宣称的实现核实）

### 4.1 模式 1：存量业务透明接管（灵核 Controller 零修改）

灵核 Bean 被 `LingCoreServiceRegistrarProcessor` 注册为契约 baseline provider；`LingCoreBeanGovernanceInterceptor` AOP 以 **GOVERN_ONLY 穿刺**借道治理链（限流/熔断/权限/审计），业务仍由原方法执行，结果 reportOutcome 回灌（同步 + bindAsync 异步终态，`STARTER/interceptor/LingCoreBeanGovernanceInterceptor.java:80-99`；0.4.7 修复准入探针误计业务结果，CHANGELOG:14-15）。灵核侧 `@LingReference` 注入 JDK 动态代理（仅接口，`STARTER/processor/LingReferenceInjector.java`，BPP 双扫幂等）；代理**只存字符串 ID 与参数类型 String[]**，不持灵元类型引用（`CORE/proxy/SmartServiceProxy.java`，109 行全读）——防代理本身成为泄漏根。前端零感知，灰度/回退全在进程内权重面完成。

### 4.2 模式 2：新业务契约门面（灵核薄门面 + 契约路由）

灵核提供统一鉴权/校验的薄 Controller，注入 `@LingReference` 契约代理；调用走 NORMAL 全链：L0 权重选 provider → 状态守卫 → 弹性 → TCCL 解析 → 权限 → 线程隔离 → 终端反射。契约 = Shared API 接口，FQSID `[lingId]:[interfaceName]`；隐式注册「implements UserService 即暴露」可关（`LingFrameConfig.java:375-376`）。熔断降级统一走 FallbackProvider SPI 落灵核默认实现。

### 4.3 模式 3：自包含独立端点（动态注册/注销 Spring MVC）

实现核实（`STARTER/web/WebInterfaceManager.java`，445 行全读）：

- 注册到 HandlerMapping 的是**灵核加载的 LingWebEntryHandler 代理**而非灵元 Method（141-149）——Spring 映射缓存永不持有灵元类型，这是「卸载后零内存残留」的关键设计。
- 单入口 `LingGatewayHandlerMapping`（BOOT2，58 行全读）order = HIGHEST+10，转发前缀白名单默认空。
- 注销时清 Adapter 缓存 + `CachedIntrospectionResults.clearClassLoader`（229-262）；路由索引重建用**原子整 Set 替换**而非 clear+addAll，修复 clear 窗口 404 竞态（409-436，注释即缺陷档案）；registryLock 死锁修复注释（44-55）。
- Web 入口同样 GOVERN_ONLY 借道治理（`BOOT2/filter/LingWebGovernanceFilter.java`）+ ServletInvocationAdmission 准入。

### 4.4 三模式与 Polynoia 的对应关系

| LingFrame 模式 | Polynoia 近似物 | 差异 |
| --- | --- | --- |
| 透明接管（存量零修改） | 技能包渐进替换既有工作流（技能驱动） | Polynoia 无 AOP 可穿刺；「接管」发生在 prompt 组装层（context/identity.py） |
| 契约门面 | MCP 工具契约（mcp/tools.py）| Polynoia 契约是 JSON schema 而非 Java 接口，冻结手段不同 |
| 自包含端点 | 技能包自带流程/命令 | Polynoia 技能不注册 HTTP 端点；「动态挂载」对应技能安装/卸载 |

---

## 5. 设计哲学与工程亮点（跨模块提炼）

1. **先试、再看、后收**：迁移相位无自动推进，confirmPhaseTransition 须 drainOk；权重随时可回退；「老路径是否下线不在发布当天决定」（README:97）。治理是给演进留退路，不是给上线加仪式。
2. **事实与意图分离，写权限即架构**：谁能写状态写进类型系统（包内私有 transitionState）与合法转换矩阵（STOPPING 只准→REMOVED），而不是靠 code review 约定。
3. **卸载可证，而非卸载已执行**：PhantomReference.isEnqueued + 三模式策略 + 终态事件延迟到证据到齐。验收标准从「动作完成」升级为「结果可证」。
4. **诚实边界三处一致**：README 限制节、production-hardening 清单、源码注释互相印证（非绝对静态隔离 / 非沙箱 / JDBC 边界 / 线程隔离残余风险 / --add-opens 前提）。注释即缺陷档案：404 竞态、死锁、Error 被 Future 吞、倒挂熔断、-agent 后缀可伪造——历史 bug 全部钉在修复点注释里。
5. **Error 透传**：OOM 等 JVM 级 Error 一律不做副作用回滚、不静默吞（部署 350-354、卸载钩子 460-469 重抛）——「进程都快死了，别再假装能优雅」。
6. **默认值偏 DX、生产靠清单**：灵核治理默认关、弱口令默认允许、forceDrain 默认 true——每项都在 production-hardening 给出生产值并解释取舍；启动期 WARN 提示生产姿态（`LingFrameConfig.java:90-103`）但不代运维做决定。

---

## 6. 对照 Polynoia：能力映射与路线差异

### 6.1 Polynoia 现状速写（feat/tool-approval-modes，锚点已逐一抽查核实）

| 能力 | 现状 | 锚点 |
| --- | --- | --- |
| 工具审批 | **强**：三模式（manual/auto/full_access）；未知工具/未知 shell 语法一律 ask（fail-closed）；SHA256 参数摘要绑定审批与消费；L3 高危 shell 地板在所有模式含 full_access 生效 | `apps/server/polynoia/approval_policy.py:1-6,43-48,89-124,127-161`；`mcp/approval.py:4-5,100-103` |
| 治理 GateMem（U1） | 统一 PDP：deletion tombstone > explicit deny > … > default deny；read≠disclose | `apps/server/polynoia/governance/policy.py:1-17` |
| 事务运行时 OpenRath（U2/U3） | recorder 旁路记事实（永不 gate 业务 + kill switch + restart-safe）；coordinator 权威写入 + CAS head + 事务 outbox；Run/Branch/Attempt/Envelope/Event/Outbox/Lease/WaitState/Checkpoint/Effect 十表 | `apps/server/polynoia/runtime/recorder.py:1-20`、`runtime/coordinator.py:1-18`、`storage/models.py:755-1123` |
| 技能包（事实插件） | SKILL.md 解析/安装/卸载/原生布局；**无版本字段、无权重灰度、无签名、无退役证明** | `apps/server/polynoia/skills.py:66,108,183,298`；消费点 `context/identity.py:191` |
| 共享契约 | MCP 工具 schema + payload kind；CONTEXT.md 已记录 kind/part/card 三清单数量漂移冲突 | `apps/server/polynoia/mcp/tools.py`、`domain/messages.py`、`CONTEXT.md:174-187,274` |
| 用户认证 | **无全局用户认证**（docstring 明言不是宿主安全边界） | `apps/server/polynoia/api/tool_permissions.py:1-7` |
| 复现 provenance（U8） | manifest + 逐文件 SHA-256 + 诚实边界 | `apps/server/polynoia/benchmark/provenance.py` |
| 隔离 | 每 agent 每会话 git worktree（**非安全沙箱**）；计算外包宿主 CLI；Docker 已否决 | `CONTEXT.md:101-103,242`、`docs/design/right-rail-roadmap.md` |

### 6.2 能力映射表

| LingFrame 能力 | Polynoia 对应 | 判定 |
| --- | --- | --- |
| 多版本并存 + 权重灰度 + drain 退役 | 技能包单版本、安装即全量、卸载即删目录 | **空白**（最大缺口，P0-1） |
| Shared API 冻结 + 契约伪造检测 | MCP/payload kind 契约存在但无冻结/版本纪律 | **空白**（P0-2） |
| 双层状态写权限分离 | recorder/coordinator 同构已有；缺声明式转换表 + 转换历史 | **部分**（P0-3 互证加固） |
| 卸载可证 GC | 技能 remove_skill 即删文件，无在途检查、无回收证明 | **空白但语义不同**（P1-1，类比边界见 §6.3） |
| 治理主链语义阶段 + fail-fast 顺序契约 | approval/PDP/effect guard 决策强，但拦截顺序散在调用点 | **部分**（P1-2） |
| SIMULATION 干跑不消费预算 | 无策略演练面 | **空白**（P2-2） |
| 迁移状态机（drainOk 门禁 + 可回退） | 「技能驱动→产品面」迁移无显式相位 | **空白**（P2-1，战略） |
| Dashboard token fail-closed | 无用户认证（已知缺口，非本期） | **后置参考**（P1-3 仅清单） |
| 权限 Deny-by-Default / 审计 | GateMem PDP 更强（tombstone/purpose/read≠disclose） | **已覆盖且更强** |
| 审批/危险操作拦截 | L3 高危地板 + fail-closed 强于 LingFrame 加载期扫描 | **已覆盖且更强，不借** |
| 线程隔离/熔断/限流 | 宿主 CLI 外包计算，进程级治理需求弱 | **路线差异**（不借本体） |
| SQLite 控制面存储 | SQLAlchemy + 幂等迁移已有 | **已覆盖**（不借） |

### 6.3 路线差异与约束（借鉴的前提）

1. **Java→Python 不可直移**：本方案所有项均为模式/契约/状态机重写，无任何「代码提取」。
2. **「隔离」语义根本不同**：LingFrame 隔离的是 JVM 类型空间（ClassLoader/Metaspace）；Polynoia 技能是 prompt 包，注入的是上下文文本。「卸载证明」在 Python 侧的对象是**在途 turn 引用、文件句柄、子进程、缓存条目**，不是类元数据。照搬 PhantomReference 话术会变成伪需求——P1-1 按真实资源重写验收。
3. **审批不降级**：LingFrame 权限是 dev 旁路 + 生产 deny-by-default 的 ACL；Polynoia 已有 fail-closed + 参数哈希绑定 + L3 地板。**只借组织方式，不借决策强度**。
4. **单进程 vs 多进程**：LingFrame 全部机制在单 JVM 内；Polynoia 计算在宿主 CLI 子进程，worktree 隔离分支不隔离权限（CONTEXT.md:103）。治理链借鉴以 server 进程内工具调用为限。
5. **Docker 已否决**、无全局认证是已知现状：本方案不含容器化，认证只留参考清单。
6. **与 ErgalicsStudio 方案的关系**：其 P0-4（技能 SDK 契约冻结+签名）与本方案 P0-2（共享契约冻结）**互补不重复**——P0-4 管技能包对外契约，P0-2 管平台内部 MCP/payload kind 共享契约；落地时共用同一 manifest/哈希基建。

---

## 7. 学习借鉴方案

### 7.1 P0：直接落地（3 项）

#### P0-1 技能包版本化 + 权重灰度 + 排空退役

- **借鉴什么**：§3.3 drain + §3.6 权重路由/精确版本退役的整套状态机：多版本并存 → 权重放量（默认新版本 weight=0）→ 停流（admission 独立于生命周期）→ 在途归零（事件驱动等待）→ 精确退役 `skillId:version`。
- **为什么**：技能是 Polynoia 事实上的插件系统，当前安装即全量、卸载即删目录——改坏一个技能影响所有会话且无退路；这是与「受治理、可审计」叙事最直接的缺口。
- **Polynoia 落点**（均已核实存在）：`apps/server/polynoia/skills.py` 增版本目录布局与 manifest（id/version/hash）；新增 `apps/server/polynoia/skill_routing.py`（不可变权重快照 + 修订号乐观并发，**模式重写** ProviderWeightRouter）；消费点 `context/identity.py:191` 按会话选版本（同会话粘性，避免 turn 间漂移）；退役用 asyncio.Event 等活跃 turn 归零（**模式重写** awaitIdle），超时双策略可配 + 在途 turn 摘要。
- **工作量**：中（~2 周；无类加载复杂度，比 LingFrame 简单一个量级）。
- **风险与诚实边界**：技能灰度是「哪个会话读到哪个版本的 prompt」，不是流量分流——不存在「永不 404」类比；同会话必须版本粘性否则上下文自相矛盾；退役证明只承诺「无在途引用 + 文件可删」，不承诺 GC 级证明（见 P1-1）。

#### P0-2 MCP / payload kind 共享契约冻结与版本治理

- **借鉴什么**：§3.1「preload → freeze → 装载；冻结后改边界硬失败；安装期契约伪造检测」+ §3.6 修订号乐观并发。
- **为什么**：CONTEXT.md:274 已记录 kind/part/card 三清单数量漂移；MCP 工具 schema 是 server↔adapter↔前端的 Shared API，当前无「谁能改、何时能改、改了怎么发现」的纪律。
- **Polynoia 落点**：新增 `apps/server/polynoia/contracts.py`——启动期从 `mcp/tools.py` 工具注册表与 `domain/messages.py` payload kind 汇聚**唯一契约快照**（canonical_json + SHA256，复用 `benchmark/provenance.py` 既有基建），冻结后运行期注册新 kind/改 schema 抛错（**模式重写** ensureMutable）；CI 契约快照 diff 门禁（破坏性变更须显式版本号 + 迁移说明，对齐「Shared API 破坏性变更须重启」的诚实取舍）；技能包不得声明平台保留 kind（**模式重写** ApiOverrideVerifier）。
- **工作量**：小-中（~1 周）。
- **风险与诚实边界**：冻结粒度要选对——冻结「已发布契约的形状」而非「禁止新增」；与 Ergalics 方案 P0-4 共用哈希基建，避免两套契约清单（那正是 LingFrame 用单例 SharedApiClassLoader 防的问题）。

#### P0-3 双层状态写权限互证：声明式转换表 + 转换历史环

- **借鉴什么**：§3.2 的三件套——声明式合法转换表、CAS 四态结果（OK/IDEMPOTENT/ILLEGAL/CONFLICT）、TransitionRingBuffer 历史；以及「意图态压制事实好转」的写优先级（STOPPING 只准→REMOVED）。
- **为什么**：OpenRath coordinator 已有 CAS head + 权威写入（同构成立），但状态机是 §11.4/§11.5 骨架：非法转换靠调用点自律，无转换历史可审计。U3 落地 Lease/WaitState/Effect 前补齐，成本最低。
- **Polynoia 落点**：`apps/server/polynoia/runtime/coordinator.py` 增每聚合类型的声明式转换表 + transition() 返回四态结果（**模式重写** StateMachine）；`runtime/events.py` 增 state_transition 事实事件（有界环形查询即可，不必新表）；恢复/取消路径显式声明意图态，防止「恢复成功」覆盖「正在取消」。
- **工作量**：小（~3-5 天）。
- **风险与诚实边界**：这是对既有设计的**加固与互证**，不是重构；recorder「永不 gate 业务」铁律不动——转换表校验只作用于 coordinator 权威写入侧。

### 7.2 P1：增强（3 项）

#### P1-1 资源退役的可证验收（技能 / adapter / MCP 子进程）

- **借鉴什么**：§3.4 的验收语义：退役终态事件**延迟到回收证据到齐才发布**；证据 = 可判定的资源回收信号，而非「清理函数跑完了」。
- **Polynoia 落点**：`skills.py` remove_skill 与 adapter 池回收路径改为两段式——先停准入、drain 在途（P0-1），再验资源清单（子进程 poll 退出码 / 文件句柄关闭 / weakref 可回收 + gc.collect），全过才发「已退役」事件；失败写诊断清单（**模式重写** LeakDetectionEvent + hprof 思路，Python 侧用 tracemalloc/引用链摘要）。
- **工作量**：中（~1-2 周，依赖 P0-1）。
- **风险与诚实边界**：**不照搬 GC 话术**——prompt 包无 Metaspace；Python 引用计数使多数回收即时可证，真正的难点是宿主 CLI 子进程与其后台任务，验收清单按此设计。LingFrame 的反射清理钩子（1,017 行）一行都不需要。

#### P1-2 工具调用拦截链的语义阶段契约

- **借鉴什么**：§3.5 FilterPhase 语义阶段 + 启动期 fail-fast 顺序校验 + 三模式共用一条链。
- **Polynoia 落点**：`mcp/tools.py` 调用路径把「角色门禁（tool_policy）→ 审批（approval_policy）→ L3 地板 → PDP → 执行 → 审计」显式建模为有序阶段表，启动期断言顺序不变量（如「L3 地板必须在 full_access 短路之前」——当前 classify_tool:131-139 已如此实现，但顺序是隐式的）；新增拦截点必须声明 phase。**决策逻辑一字不改**。
- **工作量**：小（~3 天）。
- **风险与诚实边界**：只组织顺序、不改强度；若未来拦截点少于 5 个，此项收益有限，可降级为一条启动期断言。

#### P1-3 未来用户认证的最小正确清单（仅文档化，不实施）

- **借鉴什么**：§3.8 AccessTokenProperties：缺 token 启动失败（fail-closed）、恒时比较、双 token 轮换、弱口令显式开关且生产默认拒。
- **Polynoia 落点**：写入 `docs/design/` 认证设计前置清单（对照 `api/tool_permissions.py:1-7` 已知缺口）；未来实施时落 `settings.py` + 新 auth 模块。
- **工作量**：极小（清单半天；实施不在本期）。
- **风险与诚实边界**：LingFrame 的 token 是单进程控制面门禁，不是多用户认证——只借 fail-closed 姿态与比较/轮换细节，不借其身份模型。

### 7.3 P2：战略选项（2 项）

#### P2-1 「技能驱动 → 产品面」迁移状态机

- **借鉴什么**：§3.6 MigrationPhase：CORE_EXCLUSIVE→MIGRATING→LING_EXCLUSIVE→ITERATING，无自动推进、confirm 须 drainOk、随时 rollback、重启恢复相位。
- **映射**：某能力从「技能约定」迁移到「结构化产品面」（如实验台账 CSV→DB，Ergalics 方案 P0-1）时，显式四相位：旧路径独占 → 双轨并存（新路径影子记录）→ 新路径独占（旧技能只读）→ 迭代；每次推进需机器可判定门禁（双轨数据一致性核对通过 + 无在途旧路径运行）。
- **落点**：新增 `apps/server/polynoia/research/migration.py`（相位持久化 + confirm/rollback API）；与 U8 血缘台账落地绑定。
- **工作量**：中；**触发条件**：至少一个真实迁移项目启动时才做，避免空转框架。

#### P2-2 治理策略 SIMULATION 演练面

- **借鉴什么**：§3.5 SIMULATION：走真实决策链但不执行、不消费预算、不污染统计，trace 全量输出。
- **映射**：给定 (tool, args, mode, principal)，跑 approval_policy.classify_tool + GateMem evaluate 的**纯决策干跑**，返回决策路径 trace（哪条规则命中、L3 是否触发），供调试策略与演示「受治理」；不产生审批单、不写台账。
- **落点**：`governance/policy.py` evaluate 已是纯函数（天然可干跑）；新增 `api/policy_simulate.py` 只读端点。
- **工作量**：小-中；风险：端点本身需门禁（策略探测信息敏感），复用现有 callback 能力域。

### 7.4 跨切面工程实践清单（低成本高杠杆）

| 实践 | LingFrame 证据 | Polynoia 落法 |
| --- | --- | --- |
| 事件驱动等待替代 sleep 轮询 | LingInstance.exit→signalAll / awaitIdle | 退役/回收路径统一 asyncio.Event；审查现有轮询点 |
| 不可变快照 + 修订号乐观并发，冲突不自动重试 | ProviderWeightRouter:136-147 | 所有控制面批量写（权重/治理配置）带 revision |
| Error/致命异常透传，不做副作用回滚 | 部署 350-354、钩子 460-469 | recorder 吞异常铁律**仅限旁路**；权威路径 KeyboardInterrupt/SystemExit 不吞 |
| 启动期 fail-fast 断言（配置/顺序/契约） | LingFrameConfig.init 二次调用抛错:73-83；phase 校验 | 契约冻结（P0-2）、拦截顺序（P1-2）、缺关键配置拒启 |
| 注释即缺陷档案（历史 bug 钉在修复点） | 404 竞态 409-436、死锁 44-55、倒挂 178-186 | 修复 PR 强制写「历史上这里为什么错」 |
| 宣称数值可对仓库内结果文件复算 | JMH 结果文件 + README 口径标注 | benchmark/provenance 已是同路线；对外宣称一律附可复算锚点 |
| 豁免必须显式可审计（弃隐式后缀判定） | trustedLingIds:288-289 | 技能信任/权限豁免走显式清单，禁命名约定豁免 |
| 幂等迁移 + 保留期清理 | StorageInitializer:124-161 | 已有 ADR-007，保持 |

### 7.5 明确不借鉴清单

| 不借 | 理由 |
| --- | --- |
| ClassLoader / ASM 扫描 / 反射清理钩子本体 | JVM 专属；Python 无对应问题域 |
| 权限 ACL / dev 旁路模型 | Polynoia fail-closed + L3 地板 + PDP 更强，借了是降级 |
| 线程隔离/舱壁/熔断限流本体 | 计算外包宿主 CLI，server 进程内无此热路径；审批等待有 TTL 已够 |
| SQLite 控制面存储 | SQLAlchemy + 十表台账已有 |
| 「永不 404」话术 | 依赖灵核 baseline 兜底，Polynoia 无同构物；技能灰度用会话粘性表达 |
| JMH 数值移植 | 空业务体微基准，与 Python/LLM 延迟量级无关 |
| Spring 生态卸载钩子清单 | 无 Spring；P1-1 按 Python 真实资源重写清单 |

### 7.6 落地顺序建议（与 U 系列 / 既有方案对齐）

```
阶段一（~3-4 周，P0 主干）：
  P0-3 转换表+历史环（最小，先行，加固 U2/U3 地基）
  P0-2 契约冻结（独立并行，接 Ergalics P0-4 共用哈希基建）
  P0-1 技能版本+灰度+排空退役（最大缺口）
      ↓ 产出：技能演进有退路、共享契约有纪律、状态写入有审计
阶段二（~2-3 周，P1）：
  P1-1 可证退役（依赖 P0-1）→ P1-2 拦截链阶段契约 → P1-3 认证清单（半天）
      ↓ 产出：退役有证据、拦截顺序有不变量
阶段三（视触发条件，P2）：
  P2-2 策略干跑（低成本可先做，演示价值高）
  P2-1 迁移状态机（等首个真实「技能→产品面」迁移项目启动）
跨切面（§7.4）随各阶段持续落地。
```

与现有规划对齐：P0-3 直接服务 U2/U3（OpenRath）；P0-1/P1-1 补 ADR-013 扩展点治理的演进面；P0-2 与 ErgalicsStudio 方案 P0-4 互补（内部契约 vs 对外 SDK）；P2-1 与 Ergalics P0-1 血缘台账落地绑定；P2-2 服务 U1 GateMem 的可解释性。**每项均为模式重写，无 Java 代码提取；每项保持「技能是 prompt 包」的诚实语义。**

---

## 8. 源码学习路径（建议阅读顺序）

| 步 | 读什么 | 收获 |
| --- | --- | --- |
| 1 | `README.md` + `docs/zh-CN/why.md` + `manifesto.md` | 定位与哲学：治理是运行时能力；先试再看后收 |
| 2 | `CORE/classloader/LingClassLoader.java`（380 行，逐行）+ `SharedApiClassLoader.java` + `SharedApiManager.java` | 契约边界物理实现：child-first/强制委派/冻结时序 |
| 3 | `CORE/fsm/`（StateMachine/InstanceStatus/RuntimeStatus/RuntimeCoordinator，逐行） | 双层状态机与写权限收束全貌 |
| 4 | `CORE/ling/LingInstance.java`（406 行，逐行）+ `InstancePool.java` | 准入/在途计数/事件驱动 drain 的并发细节 |
| 5 | `CORE/ling/DefaultLingLifecycleEngine.java`（1,240 行，关键段） | 部署回滚/排空/完整卸载/事件延迟发布 |
| 6 | `CORE/resource/DefaultLeakDetector.java`（430 行，逐行）+ `LingUnloadCoordinator.java` + `ThreadReferenceUnloadHook.java`（选读） | 可证 GC 判定原语与清理钩子工程 |
| 7 | `CORE/pipeline/FilterPhase.java` + `FilterRegistry.java` + 12 个 Filter（重点 Permission/Resilience/ThreadIsolation/ContextIsolation） | 单治理脊柱与三执行模式 |
| 8 | `CORE/routing/ProviderWeightRouter.java`（424 行，逐行）+ `ContractProviderRoutingFilter.java` + `MigrationStateHolder.java` | 灰度闭环：权重/资格过滤/迁移相位 |
| 9 | `STARTER/web/WebInterfaceManager.java`（445 行，逐行）+ `BOOT2/web/LingGatewayHandlerMapping.java` | 动态端点与防泄漏注册范式 |
| 10 | `CORE/security/`（AsmDangerousApiScanner/DangerousApiVerifier/ApiOverrideVerifier/LingCoreOnlyGuard） | 加载期信号与双保险守卫 |
| 11 | `DASH/security/AccessTokenProperties.java` + `DASH/storage/StorageInitializer.java` | fail-closed 与幂等迁移 |
| 12 | `docs/zh-CN/production-hardening.md` + `CHANGELOG.md` + `lingframe-benchmark/` 结果文件 | 生产口径、演进史、数值复算 |

---

## 附录 A：关键文件索引

| 主题 | 文件（LingFrame 仓库相对路径） |
| --- | --- |
| 类加载/契约 | `CORE/classloader/{LingClassLoader,SharedApiClassLoader,SharedApiManager}.java`、`CORE/security/ApiOverrideVerifier.java`、`STARTER/classloader/EcosystemParentPackages.java` |
| 双层状态机 | `CORE/fsm/{StateMachine,InstanceStatus,RuntimeStatus,RuntimeCoordinator,DefaultRuntimeEvaluationPolicy}.java`、`CORE/ling/InstanceCoordinator.java` |
| 生命周期/drain | `CORE/ling/{DefaultLingLifecycleEngine,LingInstance,InstancePool,LingRuntimeConfig}.java` |
| 可证卸载 | `CORE/resource/{DefaultLeakDetector,ThreadReferenceUnloadHook,JvmCleanupSupport}.java`、`CORE/ling/LingUnloadCoordinator.java` |
| 治理链 | `CORE/pipeline/{FilterPhase,FilterRegistry,InvocationPipelineEngine,MacroStateGuardFilter,PermissionGovernanceFilter,ResilienceGovernanceFilter,ThreadIsolationGovernanceFilter,ContextIsolationFilter,TerminalInvokerFilter}.java` |
| 路由/迁移 | `CORE/routing/{ProviderWeightRouter,ContractProviderRoutingFilter,MigrationPhase,MigrationStateHolder}.java` |
| 三大模式接入 | `STARTER/processor/{LingReferenceInjector,LingCoreServiceRegistrarProcessor}.java`、`STARTER/interceptor/LingCoreBeanGovernanceInterceptor.java`、`STARTER/web/{WebInterfaceManager,DefaultWebRouteResolver}.java`、`BOOT2/web/LingGatewayHandlerMapping.java`、`BOOT2/filter/LingWebGovernanceFilter.java`、`CORE/proxy/{SmartServiceProxy,GlobalServiceRoutingProxy}.java` |
| 安全 | `CORE/security/{AsmDangerousApiScanner,DangerousApiVerifier,DefaultPermissionService,LingCoreOnlyGuard}.java`、`CORE/config/LingFrameConfig.java` |
| Dashboard | `DASH/security/{AccessTokenProperties,AccessTokenVerifier}.java`、`DASH/storage/{StorageInitializer,GovernanceStorage,DashboardDataSource}.java`、`DASH/controller/`（15 个） |
| 基准/文档 | `lingframe-benchmark/benchmark-results-20260709-044113.txt`、`docs/zh-CN/{why,manifesto,architecture,production-hardening}.md`、`CHANGELOG.md` |

## 附录 B：宣传 vs 实现核查表（诚实性审计）

| 宣称 | 实测 | 判定 |
| --- | --- | --- |
| 版本 0.4.7 / Apache 2.0 / Pre-1.0 | pom `<revision>0.4.7</revision>`、LICENSE、README:245 三处一致 | 吻合 |
| JMH ~19µs / 6.8× / ~0.8µs / 4.1× / ≪1 B/op | 结果文件 0.053/0.362/1.235/5.023 ops/µs、0.294/0.012 B/op 逐项复算吻合；口径明标空业务体 | **吻合且口径诚实** |
| 「卸载后 classloader 可证 GC」 | Weak+Phantom.isEnqueued 判定 + 三模式 + 完整卸载链 + 事件延迟发布，真实现；但 JDK16+ 依赖 --add-opens（启动仅 WARN），泄漏时落 hprof 供人工分析 | **真实现，条件明示** |
| 「永不 404」（模式 1） | 组合机制真实（baseline weight=100 + 方法级资格过滤 + 不可用剔除 + fallback）；语义限「有灵核兜底的契约」；模式 3 端点卸载即注销、访问即普通 404（README 自己写明） | 真实现，范围限定 |
| 「非绝对静态隔离」 | Spring/Jackson/Logback 强制父委派共享（EcosystemParentPackages），源码/文档一致 | 诚实口径 |
| Shared API 不支持热更新，破坏性变更须重启 | freeze 后 ensureMutable 抛 IllegalStateException；README/CHANGELOG/代码三处一致 | 吻合 |
| 「零内存残留」（模式 3） | 注册灵核代理而非灵元 Method + 注销清 Spring 缓存 + 原子路由替换；验收依赖可证 GC 链 | 真实现（同 GC 条件） |
| 原生 JDBC / DriverManager 不拦截 | production-hardening §9 表格逐路径列明「否」 | 诚实口径 |
| 危险 API 扫描非 JVM 沙箱 | ASM 加载期两级清单 + 显式白名单；README/文档/代码一致 | 诚实口径 |
| Dashboard token 认证 | fail-closed 真实（空 token 拒启/恒时比较/轮换）；但 allow-weak **默认 true**，demo token `lingframe` 在弱口令清单内；生产清单明确要求 false | 真实现，默认偏 DX |
| 灵核治理 / 权限检查 | lingCoreGovernanceEnabled 与 lingCoreCheckPermissions **默认 false**，生产姿态仅 WARN；文档明示生产须显式打开 | 诚实但须注意默认值 |
| 「有序生命周期」 | forceDrainOnTimeout **默认 true**：超时强制 tearDown 可能打断在途（[FORCE_DRAIN]）；false 分支与文档均已提供 | 诚实口径（需读配置） |
| SIMULATION 不消费限流/熔断统计 | ResilienceGovernanceFilter:105-110 跳过 + CHANGELOG:78 | 吻合 |
| 双 Spring 栈（2.7+JDK8 默认 / 3.5+JDK17 支持线） | pom profile + 类型化薄壳 + 双栈 CI | 吻合 |
| SeaTunnel Agent：Metaspace +14.06MB / 残留 0 / 卸载率 96.3% | 数据在独立仓库 LingFrame-Seatunnel-Agent，本次不调研 | **未核实** |
| 测试规模 | README 未写死测试数（无虚标）；实测 330 文件 / ~2,656 @Test / test 行数 > main | 无宣称，实测备案 |
| docs/zh-CN 与源码口径 | architecture.md 章节（双层 FSM/写权限收束/单脊柱/冻结/诚实边界/双栈）与源码逐项对得上；production-hardening 默认值与 LingFrameConfig 一致 | 未发现漂移 |

> **审计结论**：LingFrame 是本次系列调研中**文档诚实度最高的仓库之一**——宣传页自带限制节、源码注释即缺陷档案、基准数值可复算、docs 与代码未发现口径漂移。真正需要警惕的不是夸大，而是**默认值偏开发体验**（灵核治理关、弱口令允许、强制 drain 开）：按 README 快速上手得到的是 DX 姿态，生产必须逐项对照 production-hardening 清单硬化。这一「默认 DX + 显式生产清单 + 启动姿态告警」的三段式，本身也值得 Polynoia 在 settings 治理上参考。

---

*基准：LingFrame `f8df67f`（2026-09-28）；Polynoia `feat/tool-approval-modes` `2b43ee8`（2026-11-14）。本文所有 `文件:行号` 均出自本人实际读过的行；未读部分已标「未核实」。落地前请对目标文件重新复核行号与现状——两个仓库都在活跃演进。*