# Polynoia OpenRath 运行时状态升级方案

> 状态：提案  
> 日期：2026-09-28  
> 适用范围：Polynoia 服务端、Agent 执行器、Harness 适配层、上下文系统、Git 工作区、治理与质量评测  
> 参考论文：OpenRath: Session-Centered Runtime State for Agent Systems  
> 论文地址：<https://arxiv.org/abs/2606.19409>  
> 项目地址：<https://github.com/Rath-Team/OpenRath>  
> 关联方案：[Gatemen升级方案.md](./Gatemen升级方案.md)  
> 上位设计：[Polynoia 系统总体设计与最终升级方案](./系统总体设计.md)

> 文档地位：本文是事务运行时专项设计；跨专项对象所有权、生命周期、API、事件与实施顺序
> 以《系统总体设计》为准。Run、WaitState、Checkpoint、Lease 与 RuntimeEffect 由本层权威管理；
> Policy、`deletion_epoch` 和 ReleaseDecision 由治理层权威管理。

---

## 1. 文档目的

本文给出 Polynoia 从“对话、进程内任务、外部 Harness Session、数据库、文件系统和
Git 分散承载状态”升级为“可持久化、可分支、可审查、可恢复、可治理的运行时状态系统”
的完整方案。

OpenRath 的核心启发不是把现有 `Conversation` 改名为 `Session`，而是把一次 Agent
执行所依赖的状态提升为一等运行时值：

- 状态有明确身份和版本；
- 组件只能通过标准接口读取或转换状态；
- 每次转换都留下可审计证据；
- 分支、合并、Checkpoint 和 Replay 是明确的程序操作；
- 外部工具、沙盒和模型 Session 不再成为不可见的事实源。

Polynoia 已有较强的协作、记忆、Git 与回滚基础。本次升级应保留这些能力，并进一步形成：

> **Policy-Carrying Runtime State：携带治理上下文、跨载体一致性和执行证据的 Agent 运行时状态。**

本文是运行时专项设计。Principal、Policy、授权记忆投影、删除依赖闭包和输出发布闸门
以 [Gatemen升级方案.md](./Gatemen升级方案.md) 为治理口径；本文只定义这些治理能力
如何随运行时状态流转和被强制执行。

---

## 2. 执行摘要

### 2.1 核心判断

Polynoia 与 OpenRath 解决的问题有交集，但系统定位不同：

| 维度 | OpenRath | Polynoia 当前 | Polynoia 升级目标 |
|---|---|---|---|
| 核心抽象 | Session 是一等运行时值 | Conversation 是产品协作容器 | RuntimeRun / RuntimeEnvelope 是一等执行值 |
| 状态组织 | Session 聚合执行状态 | 状态散布于 SQL、内存、Harness、文件、Git | Envelope 引用各权威载体并固定版本 |
| 组件协议 | Session -> Session 转换 | 组件直接读写多个全局对象 | Transform 接口 + 事件账本 |
| 分支与合并 | Session fork / merge | Conversation、Agent 分支和 Git 合并各自实现 | 多通道类型化 fork / merge |
| 恢复 | 持久化、Replay | 部分支持对话 rewind 和 Git 恢复 | Checkpoint + 崩溃恢复 + 两类 Replay |
| 外部副作用 | 记录工具执行证据 | 工具流可审计但缺少统一提交协议 | Effect Ledger + 幂等键 + 对账 |
| 治理 | 不是论文主张重点 | 有记忆生命周期和粗粒度成员边界 | Policy-Carrying State + 双闸门 |
| 软件工程语义 | 通用 Agent Runtime | Git/worktree/merge 是产品核心 | 将 Git 纳入运行时一致性协议 |

因此，不建议：

- 用 `Session` 替换现有 `Conversation`；
- 把 Harness provider 的 session id 当作系统运行真相；
- 仅将聊天记录序列化后称为可重放；
- 用简单列表拼接实现多 Agent 合并；
- 声称所有外部副作用都能做到严格 exactly-once。

建议新增三个核心概念：

1. **RuntimeRun**：一次可持久化、可恢复的执行实例；
2. **RuntimeEnvelope**：组件之间传递的不可变状态值；
3. **RuntimeEvent / EffectReceipt**：状态转换与外部副作用的证据账本。

### 2.2 目标架构一句话

```text
请求
  → 创建 RuntimeRun
  → 解析当前 Principal / Policy
  → 生成不可变 RuntimeEnvelope
  → 组件执行 Envelope -> Envelope 转换
  → 先登记 Effect，再调用外部系统
  → 生成 RuntimeEvent 与 Checkpoint
  → 经输出发布闸门后提交结果
```

### 2.3 与 GateMem 升级方案的关系

两个专项不是替代关系：

| 专项 | 回答的问题 | 权威对象 |
|---|---|---|
| GateMem 治理升级 | 谁能读取、使用、披露和删除什么 | Principal、Policy、MemoryClaim、Deletion |
| OpenRath 运行时升级 | 一次执行实际使用了什么、如何变化、能否恢复 | RuntimeRun、Envelope、Event、Checkpoint、Effect |

两者组合后形成 Polynoia 的主要差异化能力：

> OpenRath 式一等运行时状态负责“可复现”，GateMem 式治理负责“可授权”；Polynoia
> 进一步保证权限、删除约束和 Git 工作状态在分支、合并、恢复和重放过程中不会丢失。

### 2.4 实施优先级

推荐按以下顺序实施：

1. **P0：先消除已知越权与恢复歧义**；
2. **P1：建立 Run、Event、Envelope 的最小持久骨架**；
3. **P2：引入 Checkpoint、租约与崩溃恢复**；
4. **P3：引入 Effect Ledger 和 Harness 证据化接入**；
5. **P4：实现类型化 fork / merge 与治理继承**；
6. **P5：建设 Replay、故障注入、治理评测和论文实验**。

---

## 3. OpenRath 参考边界与版本说明

### 3.1 论文可确认的核心设计

OpenRath 论文将 Session 类比为深度学习框架中的 Tensor，使 Agent、工具、工作流和
沙盒通过 Session 的读取与转换完成协作。其主要设计价值包括：

- Session 是一等运行时值；
- Session 可以 fork、detach、merge；
- 对话切片、沙盒位置、工具执行证据和记忆交互被统一绑定；
- 状态变化由显式转换产生；
- 持久化记录可用于审查和重放；
- 组件之间减少隐蔽的进程外侧信道。

### 3.2 版本口径

OpenRath 论文与开源仓库仍在快速演进，评估时必须区分版本：

| 口径 | 时间 | 本方案如何使用 |
|---|---:|---|
| arXiv 论文 v1 | 2026-06-17 | 用于确认论文主张和核心抽象 |
| 仓库 v1.2.1 | 2026-05-30 | 作为接近论文时期的实现快照 |
| 仓库 v2.0.0 | 2026-07-31 | 参考后续 Run/Event/Checkpoint/Lease 等工程演进 |

不能把后续仓库能力全部反推为论文已验证贡献，也不能把早期实现限制当作项目当前状态。

### 3.3 值得借鉴但不能照搬的部分

| OpenRath 设计 | 可借鉴点 | Polynoia 需要增强的部分 |
|---|---|---|
| Session 一等值 | 显式承载运行状态 | 避免与产品 Conversation、HarnessSession 混名 |
| fork / detach / merge | 分支成为标准操作 | 按消息、记忆、Git、文件、策略分别定义语义 |
| Session 转换 | 组件接口统一 | 增加授权检查、CAS 和事件提交边界 |
| 工具证据 | 可审计调用 | 增加副作用状态机、幂等与未知结果对账 |
| JSONL / 持久化 | 可检查、可恢复 | SQL 为事实源，JSONL 作为导出证据，不做双主 |
| Replay | 复现执行路径 | 区分证据回放与重新执行 |
| 沙盒绑定 | 环境可定位 | 同时固定 worktree、Git SHA、patch 和路径策略 |

### 3.4 不应形成的错误主张

本项目后续论文或产品材料不应声称：

- OpenRath 已证明通用 Agent benchmark 全面优于其他 Runtime；
- 仅有 Session 日志即可确定性复现任意外部系统；
- 任意工具副作用均能严格 exactly-once；
- 旧策略下合法的结果在 Replay 时必然仍可披露；
- Git commit、远程模型上下文和第三方 API 响应都可被完全物理删除；
- Session merge 可以无条件安全地拼接状态。

---

## 4. Polynoia 当前状态基线

### 4.1 当前主要状态载体

| 状态载体 | 当前对象或位置 | 当前作用 | 主要问题 |
|---|---|---|---|
| 产品会话 | `ConversationRow` | 成员、标题、workspace、编排者 | 是协作范围，不等于一次执行 |
| 消息与 Turn | `MessageRow`、`TurnRow` | 用户输入、Agent 输出、工具过程 | 缺少统一 Run 归属和提交边界 |
| 进程内执行状态 | `api/execution.py::ConversationRuntime` | task、lock、burst、ask、outbox 等 | 进程崩溃后不能完整恢复 |
| 外部模型状态 | `HarnessSession` / adapter pool | provider session、上下文复用 | 外部状态可能成为隐蔽真相 |
| 工作记忆 | `ConvMemoryRow` | contract / decision / artifact | 有生命周期，但未纳入统一运行版本 |
| Git 状态 | branch、worktree、commit | Agent 代码执行与合并 | 与消息和工具状态缺少统一 Checkpoint |
| 文件系统 | workspace / worktree | 未提交文件、生成产物 | 脏状态难以可靠重放 |
| 审计流 | Conversation Stream、工具日志 | 用户查看执行过程 | 尚不是完整的运行事件账本 |

### 4.2 已具备的良好基础

Polynoia 已经有以下可复用能力：

- Conversation 和 Workspace 的持久对象；
- Turn、Message、工具卡片和活动流；
- per-conversation、per-agent 执行锁；
- Agent Harness Session 池化与失效；
- `contract / decision / artifact` 工作记忆；
- `active / superseded / revoked` 版本化生命周期；
- 记忆更新后关闭旧 Harness Session；
- 对话 rewind 联动消息、记忆和 Git；
- Agent 分工、dispatch、handoff 和 burst 编排；
- Git branch、worktree、合并和冲突处理；
- BenchmarkRun、质量面板和 testkit。

这些能力说明系统不需要推倒重写。升级重点是为现有状态建立统一身份、版本、证据和恢复协议。

### 4.3 当前最关键的结构性缺口

#### 4.3.1 Conversation 不是执行实例

一个 Conversation 可以经历：

- 多次用户输入；
- 多个并行 Agent turn；
- 多轮 dispatch；
- 页面刷新和 WebSocket 重连；
- 服务重启；
- 多次 Git 提交与回滚。

因此，`conv_id` 只能表示协作容器，不能唯一表示某次运行。当前大量字典以 `conv_id`
或 `f"{conv_id}:{agent_id}"` 为键，导致“产品会话”和“执行实例”耦合。

#### 4.3.2 进程内状态缺乏持久语义

`ConversationRuntime` 将分散的 module-global dict 收敛到单一对象，这是良好的工程整理，
但其状态仍主要存在于进程内：

- pending dispatch；
- active asyncio task；
- ask 等待；
- burst registry；
- discussion registry；
- live stream accumulator；
- in-flight task；
- agent lock。

进程重启后，系统无法可靠判断：

- 哪个任务从未开始；
- 哪个工具调用已发送但结果未记录；
- 哪个 Agent 已生成结果但消息尚未提交；
- 哪些等待可以恢复；
- 哪些只能标记为 `unknown` 并对账。

#### 4.3.3 Harness Session 不是系统事实源

外部模型或 CLI Session 可能持有：

- 未持久化的历史上下文；
- 已撤销记忆；
- provider 内部 tool call 状态；
- 无法逐项检查的摘要；
- 与当前数据库不一致的消息顺序。

目前的 Session retire 机制能够降低旧上下文复用风险，但不能替代本地权威状态和恢复协议。

#### 4.3.4 回滚接近事务，但尚未成为通用协议

现有 rewind 已能协调消息、后续记忆、Harness Session 和 Git 状态，这是 Polynoia
相较普通聊天 Agent 的重要基础。但目前它仍是特定 API 路径中的专用流程，缺少：

- 通用 Checkpoint 标识；
- 跨载体 prepare / commit / compensate 状态；
- 崩溃中断后的恢复游标；
- 对外部副作用的明确处理；
- 分支重新引入已删除信息的检查。

#### 4.3.5 已知隐私缺口是升级前置条件

当前 Activity Ledger 可能因 workspace 成员关系读取兄弟 Conversation 的消息正文，
与“同 workspace 共享代码状态、对话正文按 Conversation 隔离”的产品口径冲突。

在引入跨会话 Runtime 索引和 Replay 前，必须先拆分：

- `conversation_text`：仅 Conversation 成员；
- `commit_metadata`：可对 Workspace 成员开放；
- `shared_artifact`：按产物自身授权；
- `workspace_file`：按路径和用途策略；
- `private_worktree`：默认仅所属 Agent / Conversation。

否则，更强的运行时聚合能力会放大原有越权面。

---

## 5. 升级目标与非目标

### 5.1 目标

升级完成后，系统应能够：

1. 为每次用户触发、自动续跑或子 Agent 调度建立唯一 Run；
2. 用不可变 Envelope 描述组件执行前后的权威状态引用；
3. 记录每次状态转换的输入、输出、调用者、策略和证据；
4. 在服务进程崩溃后从最后一致 Checkpoint 恢复；
5. 区分可重试的纯计算与不可盲重试的外部副作用；
6. 对多 Agent 分支执行类型化合并，而非拼接 transcript；
7. 证明某个结果使用了哪些消息、记忆、文件、Git revision 和工具结果；
8. 在当前策略下重新审查旧状态能否继续使用或披露；
9. 防止被删除事实通过旧 Checkpoint、分支或 Replay 重新进入活动状态；
10. 将运行时可靠性和治理指标接入现有 BenchmarkRun 与质量面板。

### 5.2 非目标

本次升级不追求：

- 替换现有 Conversation 产品模型；
- 自研新的 LLM 推理引擎；
- 保证任意第三方系统严格 exactly-once；
- 将所有运行状态塞进单个大 JSON；
- 为可恢复而永久保存敏感明文；
- 首期支持任意 DAG 工作流语言；
- 首期支持跨地域多活调度；
- 用事件溯源重写全部现有业务表；
- 自动解决所有 Git 语义冲突。

### 5.3 设计原则

#### 原则一：引用权威状态，不复制全部状态

Envelope 保存对象 ID、版本号、哈希和游标。消息正文、文件内容、记忆正文仍由各自权威存储管理。

#### 原则二：不可变值，显式转换

组件不能原地修改 Envelope。每次转换生成新 Envelope，并追加 RuntimeEvent。

#### 原则三：状态版本与授权同时携带

Envelope 必须包含发起主体、用途、授权决策引用和策略版本，不能只记录数据版本。

#### 原则四：外部状态只能是缓存或执行目标

Harness Session、模型 provider、沙盒进程不能成为唯一真相。系统必须能够从本地证据判断其是否可继续使用。

#### 原则五：分支合并按通道定义

消息、记忆、Git、文件、副作用和治理状态具有不同合并规则，不存在安全的通用 `list.extend()`。

#### 原则六：恢复优先于假装确定性

对于“请求可能已经送达，但未收到响应”的工具调用，系统应标记 `unknown` 并对账，不得盲目重试。

#### 原则七：旧事实可复核，旧权限不可继承

Replay 可以读取经授权保留的历史证据，但所有继续执行和结果披露必须按当前有效策略重新判断。

---

## 6. 统一术语与对象边界

### 6.1 核心对象

| 对象 | 定义 | 生命周期 | 是否用户可见 |
|---|---|---|---|
| Conversation | 人与 Agent 的协作容器 | 长期 | 是 |
| Turn | Conversation 中的一次交互单元 | 中期 | 是 |
| RuntimeRun | 一次可恢复的执行实例 | 单次执行 | 可查看 |
| RuntimeBranch | Run 内的逻辑执行分支 | 子任务期间 | 可查看 |
| RuntimeEnvelope | 某一步执行所见状态的不可变描述 | 每次转换 | 通常折叠展示 |
| RuntimeEvent | 状态转换或生命周期变化的不可变证据 | 长期 | 审计视图 |
| RuntimeCheckpoint | 多个状态通道的一致恢复点 | 长期或按策略保留 | 可操作 |
| EffectReceipt | 外部副作用的提交和结果证据 | 长期或按策略保留 | 审计视图 |
| HarnessSession | provider / CLI 的上下文缓存 | 可失效 | 运维视图 |
| SandboxBinding | Run/Branch 与工作目录、worktree 的绑定 | Run 期间 | 可查看 |

### 6.2 三种“会话”不得混用

#### Conversation

回答“谁在什么协作空间里讨论”。它负责产品语义、成员边界和消息组织。

#### HarnessSession

回答“某个 provider 是否有可复用的模型上下文”。它是可丢弃缓存，不是审计真相。

#### RuntimeRun

回答“这次执行从什么状态开始、做了什么、产生了什么、能否恢复”。它是运行时事实主线。

三者关系：

```text
Conversation 1 ─────── N RuntimeRun
RuntimeRun    1 ─────── N RuntimeBranch
RuntimeBranch 0..1 ──── 1 HarnessSession binding
RuntimeRun    1 ─────── N RuntimeEvent / RuntimeCheckpoint / EffectReceipt
```

### 6.3 Run 粒度

默认粒度建议：

- 一条用户消息触发一个 root Run；
- 一次自动 continue 创建 child Run，保留 `parent_run_id`；
- 一次 dispatch 在 root Run 内创建多个 RuntimeBranch；
- 子 Agent 重试创建新的 attempt，不覆盖原 attempt；
- 人工 Resume 继续原 Run，但必须生成新的 lease epoch 和 Envelope；
- rewind 不复用被截断 Run，而是创建新的 lineage。

---

## 7. 目标总体架构

### 7.1 架构图

```text
┌─────────────────────────────────────────────────────────────────────┐
│ Conversation API / WebSocket / Scheduler                            │
└───────────────────────────────┬─────────────────────────────────────┘
                                │ create / resume
                                ▼
┌─────────────────────────────────────────────────────────────────────┐
│ Runtime Coordinator                                                 │
│ Run lifecycle · lease/fencing · branch · checkpoint · recovery      │
└──────────────┬────────────────┬──────────────────┬───────────────────┘
               │                │                  │
               ▼                ▼                  ▼
┌──────────────────────┐ ┌─────────────────┐ ┌────────────────────────┐
│ Policy Resolver      │ │ State Projector │ │ Effect Coordinator     │
│ principal / purpose  │ │ messages/memory │ │ prepare/dispatch/      │
│ grants / deletion    │ │ git/files/tools │ │ complete/reconcile     │
└───────────┬──────────┘ └────────┬────────┘ └───────────┬────────────┘
            └──────────────┬──────┴──────────────────────┘
                           ▼
┌─────────────────────────────────────────────────────────────────────┐
│ Immutable RuntimeEnvelope                                           │
│ refs + versions + policy context + capability digest + lineage      │
└───────────────────────────────┬─────────────────────────────────────┘
                                │ transform
                                ▼
┌───────────────┬────────────────────┬────────────────┬───────────────┐
│ Agent Harness │ Tool Gateway       │ Git/Workspace  │ Memory/Context│
│ adapter       │ governed effects   │ state adapter  │ projector     │
└───────┬───────┴─────────┬──────────┴───────┬────────┴───────┬───────┘
        └─────────────────┴──────────────────┴────────────────┘
                                │ append evidence
                                ▼
┌─────────────────────────────────────────────────────────────────────┐
│ Runtime Store                                                       │
│ Run · Branch · Envelope · Event · Checkpoint · Effect · Lease       │
└───────────────────────────────┬─────────────────────────────────────┘
                                ▼
┌─────────────────────────────────────────────────────────────────────┐
│ Output Release Gate → Message commit / handoff / artifact publish   │
└─────────────────────────────────────────────────────────────────────┘
```

### 7.2 组件职责

#### Runtime Coordinator

- 创建和恢复 Run；
- 发放租约并维护 fencing token；
- 生成 Envelope 序列号；
- 管理 Branch 生命周期；
- 协调 Checkpoint；
- 在崩溃后决定恢复、对账或终止。

#### State Projector

- 按 Envelope 中的引用装配消息、记忆、Git 和文件视图；
- 验证版本和哈希；
- 不直接做授权决定；
- 输出可验证的投影清单。

#### Policy Resolver

- 解析 Principal、角色、关系、用途和委托；
- 对每个资源生成 allow / redact / deny；
- 返回授权决策 ID 和可用字段范围；
- 处理删除墓碑和当前策略变化。

#### Effect Coordinator

- 在外部调用前写入 `prepared`；
- 生成稳定幂等键；
- 记录请求摘要和目标；
- 写入 `dispatched / completed / failed / unknown`；
- 执行恢复对账和补偿。

#### Output Release Gate

- 检查输出使用的来源；
- 检查删除目标和敏感事实；
- 检查接收者与披露范围；
- 决定 `answer / answer_redacted / refuse / no_memory`；
- 通过后才允许消息、handoff 或产物发布。

---

## 8. RuntimeEnvelope 设计

### 8.1 设计目标

RuntimeEnvelope 是组件之间传递的最小不可变状态值。它不直接保存完整 transcript、
文件或敏感记忆，而是固定“本次转换具体看到哪个版本”。

建议领域模型：

```text
RuntimeEnvelope
- id
- run_id
- branch_id
- seq
- parent_envelope_id
- created_at

- trigger
  - kind: user_message | dispatch | continue | resume | replay | recovery
  - ref_id

- actor
  - principal_id
  - agent_id
  - delegation_id
  - purpose

- conversation
  - conv_id
  - turn_id
  - message_head_id
  - message_projection_hash

- memory
  - projection_id
  - projection_version
  - claim_ids_hash

- workspace
  - workspace_id
  - sandbox_binding_id
  - base_commit_sha
  - head_commit_sha
  - dirty_manifest_hash

- runtime
  - checkpoint_id
  - event_cursor
  - effect_cursor
  - harness_binding_id

- policy
  - evaluation_id
  - policy_version
  - grants_digest
  - deletion_epoch

- capabilities
  - tool_role
  - allowed_tools_digest
  - path_policy_digest
  - network_policy_digest

- integrity
  - schema_version
  - envelope_hash
```

### 8.2 不可变与哈希规则

Envelope 创建后不得更新。后续状态变化必须创建新 Envelope，并用
`parent_envelope_id` 形成链。

哈希建议：

$$
H(E) = SHA256(canonical\_json(E \setminus \{envelope\_hash\}))
$$

要求：

- 使用稳定字段顺序的 canonical JSON；
- 时间统一为 UTC；
- 禁止把数据库自增顺序当作唯一完整性依据；
- 敏感正文不进入哈希输入之外的日志展示；
- `EnvelopeRow` 使用 `(run_id, branch_id, seq)` 唯一约束；
- 新 Envelope 提交使用 CAS 校验当前 head。

### 8.3 为什么 Envelope 只存引用

如果 Envelope 复制所有正文，会带来：

- 删除时出现新的派生副本；
- 每一步都重复存储大量 transcript；
- 策略变化后旧明文仍可直接读取；
- 文件和 Git 状态难以高效复制；
- Envelope schema 被所有业务载体耦合。

因此，Envelope 应保存：

- 资源 ID；
- 版本号或事件游标；
- 内容哈希；
- 授权投影 ID；
- 必要的最小执行元数据。

### 8.4 Policy-Carrying 的准确含义

“携带策略”不等于把所有 ACL 复制进 Envelope，而是携带：

- 谁发起；
- 代表谁；
- 用于什么目的；
- 当时由哪个策略版本作出决定；
- 得到了哪些资源投影；
- 当前删除 epoch；
- 输出面向谁。

恢复或 Replay 时，系统必须重新运行当前 Policy Resolver。历史 `evaluation_id`
只用于解释“当时为什么允许”，不能作为现在继续披露的通行证。

---

## 9. 持久化数据模型

### 9.1 RuntimeRunRow

```text
RuntimeRunRow
- id: ULID
- conv_id
- root_turn_id
- trigger_message_id
- root_run_id
- parent_run_id
- replay_of_run_id
- status:
    created | queued | running | waiting | recovering |
    completed | failed | cancelled | superseded
- outcome:
    committed | redacted | refused | no_memory | aborted | unknown
- active_branch_id
- head_envelope_id
- last_checkpoint_id
- lease_epoch
- owner_worker_id
- lease_expires_at
- policy_subject_id
- purpose
- created_at
- started_at
- finished_at
- error_code
- error_summary
- version
```

关键约束：

- 每个 Run 必须属于一个 Conversation；
- root Run 的 `root_run_id = id`，child Run 保留相同 `root_run_id`；
- 一条用户触发消息只创建一个 root Run，continue/recovery/replay 通过 child Run 表达；
- root Turn 和 trigger Message 必须可追溯；
- `version` 用于 CAS；
- terminal 状态不可回到 `running`；
- 恢复必须提升 `lease_epoch`；
- 错误摘要不得保存敏感工具响应。

### 9.2 RuntimeBranchRow

```text
RuntimeBranchRow
- id
- run_id
- parent_branch_id
- fork_envelope_id
- kind: root | agent_task | speculative | replay | recovery
- agent_id
- task_id
- status: active | waiting | completed | failed | cancelled | merged | detached
- head_envelope_id
- merge_base_checkpoint_id
- created_at
- finished_at
- version
```

分支用于隔离并行 Agent 的运行状态，不替代 Git branch。两者通过
`SandboxBindingRow` 显式关联。

### 9.3 RuntimeEnvelopeRow

```text
RuntimeEnvelopeRow
- id
- run_id
- branch_id
- seq
- parent_envelope_id
- payload_json
- schema_version
- envelope_hash
- created_at
```

数据库只允许 insert，不提供 update API。业务层读取后验证 hash。

### 9.4 RuntimeEventRow

```text
RuntimeEventRow
- id
- run_id
- branch_id
- seq
- event_type
- actor_principal_id
- actor_agent_id
- input_envelope_id
- output_envelope_id
- object_type
- object_id
- payload_json
- payload_hash
- causation_event_id
- correlation_id
- occurred_at
- recorded_at
```

建议事件类型：

- `run.created`；
- `run.started`；
- `run.waiting`；
- `run.recovered`；
- `run.completed`；
- `branch.forked`；
- `branch.detached`；
- `branch.merge_prepared`；
- `branch.merged`；
- `envelope.created`；
- `policy.evaluated`；
- `context.projected`；
- `harness.bound`；
- `harness.retired`；
- `effect.prepared`；
- `effect.dispatched`；
- `effect.completed`；
- `effect.unknown`；
- `checkpoint.prepared`；
- `checkpoint.committed`；
- `release.allowed`；
- `release.redacted`；
- `release.denied`。

### 9.5 RuntimeCheckpointRow

```text
RuntimeCheckpointRow
- id
- run_id
- branch_id
- parent_checkpoint_id
- status: preparing | committed | invalidated | garbage_collected
- envelope_id
- message_head_id
- memory_projection_id
- workspace_snapshot_id
- git_base_sha
- git_head_sha
- dirty_snapshot_ref
- effect_cursor
- event_cursor
- policy_version
- deletion_epoch
- manifest_json
- manifest_hash
- prepared_at
- committed_at
- invalidated_at
- invalidation_reason
```

Checkpoint 必须通过协调器提交。只有 `committed` 状态可以作为恢复起点。

### 9.6 RuntimeEffectRow

```text
RuntimeEffectRow
- id
- run_id
- branch_id
- effect_kind
- target_system
- operation
- idempotency_key
- request_ref
- request_hash
- status:
    prepared | dispatched | completed | failed |
    unknown | compensating | compensated
- attempt
- provider_operation_id
- response_ref
- response_hash
- result_summary
- retry_policy
- prepared_at
- dispatched_at
- completed_at
- reconciled_at
- error_code
```

唯一约束：

```text
(target_system, operation, idempotency_key)
```

包含敏感数据的请求和响应应存放在受策略控制的证据存储中，Effect 表只保存引用和摘要。

### 9.7 RuntimeLeaseRow

```text
RuntimeLeaseRow
- run_id
- worker_id
- epoch
- fencing_token
- acquired_at
- expires_at
- renewed_at
```

所有可能提交状态的执行器必须携带当前 fencing token。旧 worker 即使在暂停后恢复，也不能覆盖新 owner。

### 9.8 SandboxBindingRow

```text
SandboxBindingRow
- id
- run_id
- branch_id
- workspace_id
- agent_id
- sandbox_kind
- root_path
- worktree_path
- git_branch
- base_commit_sha
- path_policy_id
- state: allocated | active | frozen | released
- allocated_at
- released_at
```

路径展示和日志中应进行 workspace 相对化，避免泄露宿主机绝对路径。

### 9.9 RuntimeWaitStateRow

所有会阻塞 Run 的等待由 Runtime 统一持久化：

```text
RuntimeWaitStateRow
- id
- run_id
- branch_id
- wait_kind: worker_ask | policy_approval | mediator_checkpoint
- source_object_type
- source_object_id
- status: pending | answered | dismissed | expired | canceled | superseded
- expected_run_version
- expected_lease_epoch
- resume_strategy: same_attempt | new_attempt | child_run
- policy_evaluation_id
- deletion_epoch_snapshot_id
- payload_ref
- response_ref
- expires_at
- created_at
- resolved_at
- version
```

AskForm、Policy Approval 和 Jarvis InteractionCheckpoint 保留各自的领域扩展对象，但
阻塞、回答幂等、重启恢复和 resume 命令只以 RuntimeWaitState 为权威。

### 9.10 索引与保留

最低索引：

- `runtime_runs(conv_id, created_at)`；
- `runtime_runs(status, lease_expires_at)`；
- `runtime_branches(run_id, status)`；
- `runtime_envelopes(run_id, branch_id, seq)`；
- `runtime_events(run_id, seq)`；
- `runtime_wait_states(run_id, status)`；
- `runtime_effects(status, target_system)`；
- `runtime_effects(idempotency_key)`；
- `runtime_checkpoints(run_id, committed_at)`。

保留策略：

- Run 元数据和最小审计墓碑长期保留；
- 敏感证据按 tenant / workspace policy 保留；
- live stream delta 可在形成最终消息后压缩；
- Harness 原始响应按治理策略清理；
- 被删除内容只保留不可逆哈希或最小删除证明；
- Checkpoint 物化数据支持分层存储和垃圾回收。

---

## 10. Run 与 Branch 状态机

### 10.1 Run 状态机

```text
created
  │ enqueue
  ▼
queued
  │ acquire lease
  ▼
running ────────────────┐
  │                     │ crash / lease expired
  │ wait user/tool      ▼
  ├───────────────► recovering
  │                     │ reconcile
  ▼                     ├──────────► running
waiting ────────────────┘
  │ resume
  ├───────────────► running
  │
  ├───────────────► completed
  ├───────────────► failed
  ├───────────────► cancelled
  └───────────────► superseded
```

状态转换规则：

- `created -> queued`：初始 Envelope 已提交；
- `queued -> running`：获得有效 lease；
- `running -> waiting`：等待用户、审批、可恢复外部事件；
- `running -> recovering`：worker 失联或存在 `unknown` effect；
- `recovering -> running`：对账完成并生成恢复 Envelope；
- terminal 状态只能追加说明事件，不可复活；
- 需要重新执行时创建新 Run，并用 `parent_run_id` 或 `replay_of_run_id` 关联。

### 10.2 Branch 状态机

```text
active
  ├─► waiting ─► active
  ├─► completed ─► merged
  ├─► completed ─► detached
  ├─► failed
  └─► cancelled
```

`completed` 仅表示分支执行结束，不表示其结果已进入 root。只有 `merged`
事件完成后，结果才成为 root Branch 的活动状态。

### 10.3 Attempt 模型

重试不能覆盖原执行证据。建议：

- 一个 Effect 可有多个 attempt；
- 每个 Agent task retry 创建新的 attempt id；
- 相同逻辑 Effect 复用 idempotency key；
- 输入状态变化则必须生成新 Effect 和新幂等键；
- UI 默认折叠失败 attempt，但审计页可完整查看。

---

## 11. 标准 Transform 协议

### 11.1 接口定义

所有运行时组件统一为概念上的：

```text
Transform(InputEnvelope, Command) -> TransformResult
```

其中：

```text
TransformResult
- output_envelope
- emitted_events
- prepared_effects
- checkpoint_hint
- user_visible_updates
```

Python 接口建议：

```python
class RuntimeTransform(Protocol):
    name: str
    version: str

    async def apply(
        self,
        envelope: RuntimeEnvelope,
        command: RuntimeCommand,
        ctx: TransformContext,
    ) -> TransformResult:
        ...
```

### 11.2 TransformContext 边界

`TransformContext` 可提供：

- 只读 repository；
- Policy Decision Point；
- Effect Coordinator；
- Clock；
- ID generator；
- tracing；
- cancellation token。

禁止组件：

- 直接更新 Run head；
- 绕过 Effect Coordinator 调用外部副作用；
- 直接从其他 Conversation 读取正文；
- 自行复用未验证的 Harness Session；
- 在内存中修改 Envelope；
- 把授权判断交给 LLM。

### 11.3 提交协议

单次内部转换：

1. 加载当前 branch head；
2. 验证 lease 和 fencing token；
3. 解析当前策略；
4. 执行纯内部计算；
5. 准备 Effect 记录；
6. 生成 output Envelope 和 RuntimeEvent；
7. 使用 CAS 提交 branch head；
8. 提交后发布 WebSocket 更新。

WebSocket 是观察通道，不是状态提交通道。客户端断线不应中断已获得 lease 的后台 Run。

### 11.4 确定性要求

Transform 分为：

| 类型 | 示例 | Replay 方式 |
|---|---|---|
| 纯确定性 | 状态投影、策略过滤、合并校验 | 可重新计算并比对哈希 |
| 有随机性但可固定 | 调度排序、采样 | 保存 seed 和算法版本 |
| 外部只读 | 模型调用、搜索、读取远程状态 | 默认使用历史证据回放 |
| 外部副作用 | 写文件、Git、发消息、API mutation | 使用 Effect Receipt，不默认重放 |

LLM 输出不能视为可由相同 Prompt 确定性重建。必须记录模型、参数、输入投影哈希和原始结果引用。

---

## 12. 类型化 fork / detach / merge

### 12.1 Fork

Fork 创建：

- 新 RuntimeBranch；
- 指向同一 fork Envelope 的初始 head；
- 独立 Harness binding；
- 独立 SandboxBinding 或显式只读共享；
- 继承但不冻结授权上下文；
- 新的 branch capability 范围。

Fork 时必须记录：

- fork 原因；
- Agent / task；
- 输入资源投影；
- 可写通道；
- merge target；
- 截止时间；
- 取消和补偿策略。

### 12.2 Detach

Detach 表示分支结果不合入当前 root，但保留为独立证据或后续任务输入。

常见场景：

- 探索性研究；
- 失败但值得保留的诊断；
- 被治理闸门拒绝披露的结果；
- 与当前目标无关的可复用产物。

Detach 不能绕过发布策略。被 detach 的敏感结果仍按原授权范围存储。

### 12.3 Merge 不是 transcript 拼接

合并必须逐通道执行：

| 通道 | 默认合并规则 | 冲突处理 |
|---|---|---|
| Conversation message | 不把内部分支 transcript 全量写回 | 仅发布经闸门批准的摘要/结果 |
| Runtime events | 保留各自因果链 | root 追加 merge event 引用 |
| Memory claims | 按 claim id、版本、来源和授权合并 | 冲突生成候选，不静默覆盖 |
| Git commits | 三方合并或 cherry-pick | 进入现有 conflict 闭环 |
| Dirty files | 基于 manifest 和 patch 合并 | 有冲突则阻塞 |
| Artifacts | 内容寻址 + 发布范围校验 | 同名异 hash 需显式选择 |
| Effects | 不重复执行，只引用 receipt | `unknown` 阻塞合并或先对账 |
| Policy | 不取并集 | 重新按当前主体和目标评估 |
| Deletion tombstone | 单调传播 | 删除约束优先于旧分支事实 |

### 12.4 三方合并基线

每个 Branch 保存 `merge_base_checkpoint_id`。合并时比较：

```text
base checkpoint
root current checkpoint
branch result checkpoint
```

禁止只比较 branch 创建时间或列表末尾。

### 12.5 记忆合并

记忆合并建议：

1. 验证每个 claim 的来源证据；
2. 验证当前状态不是 revoked / deleted；
3. 重新计算目标 Conversation 的授权；
4. 对同一语义 key 做版本冲突检查；
5. 新建 successor 或 conflict candidate；
6. 更新 authorized projection；
7. retire 受影响的 Harness Session；
8. 写入 merge event。

已删除 claim 即使存在于旧 Branch，也不得重新激活。

### 12.6 Git 与文件合并

Git 通道保存：

- merge base SHA；
- branch head SHA；
- root head SHA；
- dirty manifest；
- patch artifact；
- submodule / LFS 状态；
- merge result SHA。

合并前必须检查：

- branch 是否基于预期 base；
- root 是否已经前进；
- 是否存在未登记 dirty file；
- 文件路径是否仍在授权范围；
- commit 中是否包含已删除或不得披露的产物；
- Effect Ledger 中相关写操作是否完整。

### 12.7 Policy 合并

Policy 不允许使用：

```text
merged_grants = root_grants ∪ branch_grants
```

正确做法是：

```text
merged_projection = evaluate(
    current_principal,
    current_target_scope,
    current_purpose,
    current_policy,
    current_deletion_epoch,
    candidate_resources,
)
```

这保证 Branch 创建后发生的撤权、成员变化和删除可以立即生效。

---

## 13. Checkpoint 设计

### 13.1 Checkpoint 的含义

Checkpoint 不是数据库快照，也不是简单记录最后一条消息。它是多个状态通道在某个逻辑时刻
可共同恢复的版本清单。

一个有效 Checkpoint 至少固定：

- Run / Branch head Envelope；
- Conversation message head；
- Memory authorized projection；
- Runtime event cursor；
- Effect cursor；
- Git base / head；
- dirty workspace snapshot；
- Sandbox binding；
- policy version 和 deletion epoch。

### 13.2 Checkpoint 创建时机

建议在以下边界创建：

- root Run 开始前；
- dispatch fork 后；
- 外部副作用完成后；
- Agent 最终输出生成后；
- Branch merge 前后；
- 进入等待用户或审批前；
- 用户请求暂停时；
- Run terminal 前；
- rewind 前；
- 高风险工具调用前。

不应为每个 token delta 创建 Checkpoint。

### 13.3 两阶段提交

Checkpoint 采用轻量两阶段流程：

#### Prepare

- 冻结目标 event/effect cursor；
- 刷新消息和记忆事务；
- 获取 Git 和 dirty manifest；
- 校验所有引用存在；
- 生成 manifest hash；
- 写入 `preparing`。

#### Commit

- 再次验证 Run lease；
- 验证所有 Effect 不处于不允许的悬空状态；
- 写入 `committed_at`；
- CAS 更新 Branch / Run 的 `last_checkpoint_id`；
- 追加 `checkpoint.committed`。

Prepare 失败的记录可清理，不得用于恢复。

### 13.4 Dirty workspace 快照

仅记录 Git SHA 不足以恢复未提交工作。建议：

- 对 tracked diff 生成 patch artifact；
- 对 untracked file 生成内容寻址清单；
- 记录文件 mode、size、hash；
- 大文件使用对象存储引用；
- 明确忽略规则；
- 快照内容继承原文件授权和删除依赖。

恢复时先验证 base SHA，再应用 patch。不能把 patch 应用到任意未知工作树。

### 13.5 Checkpoint 失效

以下情况应将 Checkpoint 标记为不能直接恢复：

- 包含已删除且无法安全投影的内容；
- 依赖已撤销 delegation；
- Sandbox 已不可重建；
- schema 版本无迁移器；
- Git base 不存在；
- Effect 状态为不可对账的 `unknown`；
- 完整性哈希失败。

失效不等于删除审计记录。UI 应说明不能恢复的具体原因。

---

## 14. Replay 语义

### 14.1 两种 Replay 必须分开

#### Evidence Replay

目标：回答“当时发生了什么”。

- 不重新调用 LLM；
- 不重新执行工具副作用；
- 使用已保存的消息、事件和 Receipt；
- 允许按权限查看原始证据或脱敏证据；
- 对删除内容只显示墓碑和影响，不恢复正文。

#### Re-execution Replay

目标：回答“从某状态重新执行会发生什么”。

- 创建新的 Run；
- 引用原 Run 为 `replay_of_run_id`；
- 使用当前代码、当前策略和当前可用资源；
- 模型调用会产生新结果；
- 外部副作用默认关闭或进入 dry-run；
- 结果不得覆盖原 Run。

### 14.2 Replay 模式

| 模式 | LLM | 只读工具 | 写工具 | 用途 |
|---|---|---|---|---|
| inspect | 不调用 | 不调用 | 不调用 | 审计 |
| verify | 使用历史响应 | 可对本地证据校验 | 不调用 | 一致性验证 |
| simulate | 可重新调用 | 可调用隔离副本 | dry-run | 回归测试 |
| execute | 重新调用 | 调用当前环境 | 需审批/幂等 | 显式重新执行 |

### 14.3 Replay 的版本记录

必须记录：

- Polynoia commit SHA；
- schema version；
- Transform name / version；
- provider / model / parameters；
- prompt template version；
- tool adapter version；
- policy version；
- workspace base SHA；
- environment manifest；
- random seed；
- locale / timezone。

### 14.4 Replay 与删除

删除约束优先级高于历史可复现性：

1. 已删除正文不重新注入模型；
2. 旧 Checkpoint 中命中删除依赖的投影失效；
3. Evidence Replay 显示删除墓碑；
4. Re-execution 从当前允许的投影继续；
5. 输出不得确认已删除事实；
6. 审计只保留不可逆证明和操作元数据。

---

## 15. Effect Ledger

### 15.1 为什么需要 Effect Ledger

数据库事务不能覆盖：

- LLM provider；
- shell 子进程；
- Git remote；
- 文件系统；
- HTTP API；
- 发消息；
- 创建外部任务；
- 第三方存储。

如果进程在“请求已发送、结果未落库”之间崩溃，简单重试可能造成重复副作用。

### 15.2 Effect 状态机

```text
prepared
  │ send
  ▼
dispatched
  ├─ receipt ─────► completed
  ├─ known error ─► failed
  └─ lost contact ► unknown

unknown
  ├─ reconcile success ─► completed
  ├─ reconcile absent  ─► prepared / retry
  └─ cannot resolve    ─► manual decision

completed
  └─ compensate request ─► compensating ─► compensated
```

### 15.3 幂等策略

按工具能力分类：

| 类型 | 例子 | 策略 |
|---|---|---|
| 天然幂等 | 读取文件、查询状态 | 可重试，记录版本 |
| 键控幂等 | 支持 idempotency key 的 API | 稳定键 + 查询回执 |
| 条件幂等 | CAS 更新、Git ref update | 带 expected version |
| 可补偿 | 创建临时资源、发送可撤回草稿 | 记录补偿动作 |
| 不可逆 | 对外发送、删除远程数据 | 人工批准 + unknown 对账 |

幂等键建议：

$$
K = SHA256(run\_id \Vert branch\_id \Vert logical\_effect\_id \Vert input\_hash)
$$

重试 attempt 不改变逻辑幂等键；输入变化必须创建新 Effect。

### 15.4 Shell 与文件写入

Shell 命令不能笼统标记为幂等。需要：

- 保存命令、cwd、env 摘要和输入 hash；
- 标记只读 / 写入 / 网络能力；
- 文件写入前后生成 manifest diff；
- 在隔离 worktree 中执行；
- 高风险命令要求 Checkpoint；
- 进程退出码不等于业务副作用已完成；
- 网络调用无法确认时进入 `unknown`。

### 15.5 Git Effect

建议将以下动作纳入 Effect：

- commit；
- merge；
- rebase；
- update-ref；
- push；
- branch delete；
- worktree remove。

本地 commit 可通过 SHA 对账。远程 push 必须记录 remote、ref、expected old SHA 和 new SHA，
并在未知状态下查询 remote ref，不能直接重复 push。

---

## 16. Harness 与 Agent 执行接入

### 16.1 HarnessSession 降级为可验证缓存

HarnessSession 继续用于：

- 降低重复上下文传输；
- 保持 provider 原生会话能力；
- 支持流式响应；
- 复用工具协议握手。

但每次复用前必须验证：

- 绑定的 Run / Branch；
- last envelope hash；
- message projection hash；
- memory projection version；
- policy version；
- deletion epoch；
- agent system prompt version；
- tool capability digest；
- workspace binding。

任一关键字段不一致时 retire 并重建。

### 16.2 HarnessBinding

建议新增：

```text
HarnessBinding
- id
- run_id
- branch_id
- agent_id
- adapter_id
- provider_session_id
- bound_envelope_id
- context_projection_hash
- policy_version
- deletion_epoch
- status: active | stale | retired | lost
- created_at
- retired_at
- retire_reason
```

### 16.3 上下文装配

输入模型前：

1. 从 Envelope 读取消息和记忆版本；
2. 用当前 Principal / purpose 重新授权；
3. 生成 Authorized Context Projection；
4. 校验文件和 Git 资源范围；
5. 生成 projection hash；
6. 验证 HarnessBinding；
7. 注入最小必要上下文；
8. 写 `context.projected` 事件。

### 16.4 流式输出

token delta 可以继续通过内存 outbox 实时推送，但需要区分：

- `ephemeral_delta`：仅用于 UI 展示；
- `candidate_output`：模型完整候选；
- `released_output`：通过发布闸门；
- `committed_message`：持久消息。

客户端看到的流式内容可能已经造成披露，因此高敏场景不能先裸流再事后检查。建议：

- 普通低风险对话允许分段扫描后流式发布；
- 受限记忆参与时使用缓冲窗口；
- 高敏 / 删除相关请求先完成候选输出，再整体过闸门；
- 被闸门拒绝的 candidate 不写入普通 Conversation 正文。

### 16.5 ConversationRuntime 的迁移

现有 `ConversationRuntime` 不应一次性删除。建议拆分：

| 当前内存字段 | 目标归属 |
|---|---|
| outboxes | 保留为连接级 ephemeral 状态 |
| agent_tasks / inflight | Run worker handle，可由数据库恢复状态 |
| pending_dispatches | RuntimeEvent + Branch queue |
| pending_discussions | RuntimeEvent + waiting state |
| pending_asks / ask_conv | durable interrupt / waiting input |
| agent_turn / discussion | Run / Branch 外键 |
| continue_phases | Run lineage metadata |
| bursts | durable branch registry + ephemeral task handle |
| tool_activity | RuntimeEvent 时间 |
| agent_locks | lease / branch execution lock |
| live | ephemeral delta + candidate artifact |

原则是：可以丢失的连接优化留在内存，影响恢复和业务正确性的状态必须持久化。

---

## 17. 与 GateMem 治理体系集成

### 17.1 Request Envelope 与 RuntimeEnvelope

GateMem 方案中的 Request Envelope 描述治理请求：

```text
principal · role · relationship · delegation · purpose · time
```

RuntimeEnvelope 在此基础上增加运行版本和资源引用。两者不应维护两套字段：

- Request Envelope 作为 Policy Resolver 的输入；
- Policy Resolver 产生 `PolicyEvaluation`；
- RuntimeEnvelope 引用 `PolicyEvaluation.id`；
- 每次关键转换重新验证评估是否仍有效。

### 17.2 授权记忆投影

RuntimeEnvelope 不直接引用“全部活动记忆”，而应引用：

```text
AuthorizedMemoryProjection
- principal
- purpose
- target_scope
- policy_version
- deletion_epoch
- visible_claim_ids
- redaction_masks
- projection_hash
```

同一 Conversation 中不同 Agent、不同用途可能得到不同 projection。

### 17.3 双闸门

#### 输入闸门

在 context projection、工具读取和 handoff 前执行：

- 身份和委托验证；
- 资源级授权；
- 字段脱敏；
- 用途限制；
- 删除墓碑过滤；
- 最小必要性裁剪。

#### 输出闸门

输出闸门只调用 GateMem/GovernanceService 提供的统一
`ReleaseGate.evaluate(channel, principal, purpose, evidence)`；Runtime 不实现第二套发布策略。

在以下动作前执行：

- 写入 Conversation message；
- 向其他 Agent handoff；
- 发布 artifact；
- 写共享 memory；
- commit / push 包含敏感内容的文件；
- 调用对外通信工具。

### 17.4 分支中的治理继承

Branch 继承的是：

- 发起链路；
- 原始 purpose；
- delegation 引用；
- fork 时的 PolicyEvaluation 证据。

Branch 不继承永久授权。每次：

- 访问新资源；
- merge；
- resume；
- replay；
- release；

都要按当前策略重新评估。

### 17.5 删除 epoch

每个治理范围的 `deletion_epoch` 由 GateMem/GovernanceService 唯一维护。Runtime 只保存
评估时的 epoch snapshot 并校验新鲜度，不得自行递增。发生有效删除时：

1. epoch 增加；
2. 命中依赖闭包的 projection 失效；
3. HarnessBinding 标记 stale；
4. 相关 Checkpoint 标记需重投影或不可恢复；
5. 活跃 Run 在下一安全点重新授权；
6. output gate 使用最新 epoch；
7. 旧 Branch 合并时删除墓碑优先。

### 17.6 治理失败优先级

状态冲突处理优先级：

```text
删除墓碑
> 显式拒绝
> 撤销/过期
> 当前目标范围
> 显式授权
> 角色默认
> 历史执行便利性
```

不能为了恢复成功而绕过治理。

---

## 18. Rewind、删除与补偿

### 18.1 Rewind 的新定义

Rewind 不再理解为“删掉某条消息之后的数据”，而是：

> 从目标 Checkpoint 派生新的活动 lineage，使目标点之后的运行结果不再属于当前活动状态，
> 并对已经发生的外部副作用执行失效、补偿或明确保留。

### 18.2 Rewind 流程

1. 解析目标 Turn 对应的最近 committed Checkpoint；
2. 暂停相关 Run 并提升 lease epoch；
3. 枚举后续 Message、Claim、Artifact、Git 和 Effect；
4. 生成影响预览；
5. 对可补偿 Effect 执行补偿；
6. 对不可逆 Effect 标记 retained impact；
7. 使后续 HarnessBinding、projection 和 Checkpoint 失效；
8. 恢复 Git / dirty snapshot；
9. 创建新的 rewind Run 和 root Envelope；
10. 更新 Conversation 活动 head；
11. 写入审计回执。

### 18.3 删除与 Rewind 的区别

| 操作 | 目标 | 历史证据 | 当前状态 |
|---|---|---|---|
| Rewind | 回到某个工作状态 | 保留完整或按策略保留 | 派生新 lineage |
| Delete | 让目标事实不可继续恢复和披露 | 仅保留最小墓碑 | 依赖闭包失效 |
| Cancel | 停止运行 | 保留已发生证据 | 不自动回滚副作用 |
| Compensate | 抵消某个副作用 | 保留前后 Receipt | 业务上恢复 |

### 18.4 不可逆副作用

例如已经：

- 向外部人员发送消息；
- push 到不可控 remote；
- 调用第三方系统完成交易；
- 被外部模型服务记录；
- 发布到不可变制品库。

系统只能：

- 阻止后续继续使用；
- 尝试补偿或撤回；
- 记录不可擦除位置；
- 通知用户；
- 遵循数据处理协议。

不能用“本地记录已删除”宣称外部事实已经消失。

---

## 19. API 设计

### 19.1 Run API

```text
POST   /api/conversations/{conv_id}/runs
GET    /api/runs/{run_id}
GET    /api/runs/{run_id}/events
POST   /api/runs/{run_id}/pause
POST   /api/runs/{run_id}/resume
POST   /api/runs/{run_id}/cancel
POST   /api/runs/{run_id}/checkpoint
POST   /api/runs/{run_id}/replay
```

上述 `pause / resume / cancel` 是 Run 生命周期的唯一公共命令入口；Jarvis 和其他上层只能调用，
不得声明或实现第二套 Run 命令。

### 19.2 Branch API

```text
GET    /api/runs/{run_id}/branches
GET    /api/branches/{branch_id}
POST   /api/branches/{branch_id}/merge
POST   /api/branches/{branch_id}/detach
POST   /api/branches/{branch_id}/cancel
GET    /api/branches/{branch_id}/merge-preview
```

### 19.3 Checkpoint API

```text
GET    /api/runs/{run_id}/checkpoints
GET    /api/checkpoints/{checkpoint_id}
POST   /api/checkpoints/{checkpoint_id}/restore-preview
POST   /api/checkpoints/{checkpoint_id}/restore
```

### 19.4 Effect API

```text
GET    /api/runs/{run_id}/effects
GET    /api/effects/{effect_id}
POST   /api/effects/{effect_id}/reconcile
POST   /api/effects/{effect_id}/retry
POST   /api/effects/{effect_id}/compensate
```

高风险操作必须要求：

- 当前用户授权；
- expected Run version；
- idempotency key；
- 审计 reason；
- 必要时二次确认。

### 19.5 WebSocket 事件

建议新增：

```text
runtime.run_status
runtime.branch_status
runtime.checkpoint
runtime.effect_status
runtime.recovery_required
runtime.release_decision
```

事件必须携带 `run_id / branch_id / event_id / seq`，客户端按 seq 去重，不把到达顺序当作因果顺序。

---

## 20. 产品界面升级

### 20.1 Run Inspector

在 Conversation 侧边栏提供 Run Inspector：

- 当前 Run 状态；
- root 与 Agent Branch；
- 当前 Checkpoint；
- 使用的消息、记忆和 Git revision；
- Harness 是否新建或复用；
- 外部 Effect 状态；
- 当前等待项；
- 恢复与取消操作。

### 20.2 Timeline

Timeline 统一展示：

- 用户输入；
- Agent 开始和结束；
- dispatch / handoff；
- 工具调用；
- Checkpoint；
- Git commit / merge；
- 策略决策；
- 输出闸门；
- 崩溃和恢复。

默认展示业务摘要，原始证据按权限展开。

### 20.3 Branch Diff

合并前按通道展示：

| 通道 | 预览 |
|---|---|
| 消息 | 将发布的摘要或答复 |
| 记忆 | 新增、替换、冲突、撤销 |
| Git | commits、文件 diff、冲突 |
| Artifact | 新增产物及可见范围 |
| Effect | 已完成、未知、不可逆 |
| Policy | 新增可见、被脱敏、被拒绝 |

### 20.4 Replay 面板

用户必须先选择模式：

- 审计回放；
- 一致性验证；
- 隔离模拟；
- 实际重新执行。

界面明确显示：

- 是否会调用模型；
- 是否会访问网络；
- 是否会写文件；
- 是否会产生外部副作用；
- 使用历史策略还是当前策略；
- 删除内容是否被排除。

### 20.5 恢复提示

崩溃恢复不能只显示“任务失败”。应展示：

```text
运行在 14:32:08 中断
最后一致 Checkpoint：工具调用 #7 完成后
1 个外部调用状态未知，正在对账
Git 工作区可恢复
模型 Session 将重建
```

---

## 21. 兼容迁移方案

### 21.1 总体策略

采用增量包裹，不做一次性重写：

1. 保留 Conversation / Turn / Message API；
2. 新建 Runtime 表；
3. 先旁路记录，再切换为权威协调器；
4. 逐步迁移 `ConversationRuntime` 中的 durable 字段；
5. 保留现有 Harness adapter 接口，用 wrapper 接入；
6. 最后启用恢复、分支合并和 Replay。

### 21.2 旧数据

历史 Conversation：

- 不批量伪造完整 Run；
- 可按 Turn 生成 `legacy_import` 只读 Run；
- 没有工具证据的字段标记 `evidence_incomplete`；
- 无法证明的 Harness 状态不导入；
- 旧 Git 关联仅保存已确认 SHA；
- 历史数据默认只支持 Evidence Replay。

### 21.3 双写阶段

P1-P2 期间：

- 现有路径仍负责业务执行；
- Runtime Recorder 旁路写 Run/Event；
- 对比 Message、Turn、Tool、Git 与 Event 的一致性；
- 不允许 Runtime 记录反向驱动业务；
- 达到一致性门槛后切换 head 提交权。

### 21.4 Feature Flags

建议：

```text
runtime_ledger_enabled
runtime_checkpoint_enabled
runtime_effect_guard_enabled
runtime_recovery_enabled
runtime_typed_merge_enabled
runtime_replay_enabled
runtime_policy_carrying_enabled
```

支持按 workspace 灰度，并保留 kill switch。

### 21.5 回滚策略

- Recorder 模式可直接关闭，不影响旧路径；
- 切换权威协调器后，回滚只能在无 active Run 时执行；
- 已写 Runtime 记录保留，不反向删除；
- 新 API 降级为只读；
- 未完成 Run 标记 `superseded` 或迁移完成后再关闭；
- 不允许通过回滚软件版本绕过新 deletion epoch。

---

## 22. 分阶段实施计划

本节 P0-P5 仅表示 OpenRath 专项内部工作包；跨 GateMem、OpenRath、Jarvis 的统一上线顺序以
[《系统总体设计》第 29-30 章](./系统总体设计.md) 为准。

### P0：治理与状态边界清理

目标：在扩大运行时聚合能力前修复现有高风险边界。

任务：

- 修复 workspace 兄弟 Conversation 正文越权；
- 拆分 conversation_text、commit_metadata、shared_artifact 可见性；
- 明确 Conversation / HarnessSession / RuntimeRun 术语；
- 为现有 Turn、tool card、Git action 补齐稳定关联 ID；
- 盘点所有进程内 durable 状态；
- 建立跨载体资源分类和敏感数据保留表。

验收：

- 非 Conversation 成员无法通过 Ledger 读取正文；
- 同 workspace Git 元数据仍可按策略共享；
- 状态载体和权威来源清单完成；
- GateMem P0 测试通过。

### P1：最小 Runtime Ledger

目标：所有新执行均有 Run、Branch、Envelope 和 Event。

任务：

- 新建 RuntimeRun、Branch、Envelope、Event 表；
- 用户消息创建 root Run；
- dispatch 创建 child Branch；
- 为关键路径旁路记录 Event；
- 为 Envelope 实现 canonical hash；
- Run Inspector 提供只读基础视图；
- 接入 tracing correlation id。

验收：

- 每个新 Turn 能定位唯一 root Run；
- 每个 Agent task 能定位 Branch；
- 事件序列可重建执行时间线；
- Envelope hash 可验证；
- 旁路记录不改变现有行为。

### P2：Checkpoint、Lease 与恢复

目标：进程崩溃后不依赖内存猜测执行状态。

任务：

- RuntimeLease 和 fencing token；
- Checkpoint 两阶段提交；
- durable interrupt / ask；
- dirty workspace snapshot；
- worker recovery scanner；
- 将 pending dispatch、discussion、burst 元数据持久化；
- 故障恢复 UI。

验收：

- 在指定故障点 kill server 后可从 committed Checkpoint 恢复；
- 旧 worker 不能提交；
- 等待用户输入可跨重启保留；
- dirty worktree 可验证恢复；
- 无 committed Checkpoint 时明确失败而非错误续跑。

### P3：Effect Ledger 与 Harness 证据化

目标：外部调用可对账，Harness 不再是隐蔽真相。

任务：

- Effect 状态机和幂等键；
- 包装 tool gateway；
- 包装 shell、Git 和外部 API；
- HarnessBinding 与 projection hash；
- Session reuse 校验；
- `unknown` 对账队列；
- 高风险 Effect 审批。

验收：

- 崩溃发生在外部请求前后均不会静默重复；
- unknown effect 可被识别和处理；
- 删除 epoch 变化使旧 Harness 失效；
- 所有工具卡片可追溯到 EffectReceipt；
- Git push 可按远端 ref 对账。

### P4：类型化分支合并与治理继承

目标：并行 Agent 结果按多通道语义安全合并。

任务：

- Branch merge base；
- 消息、记忆、Git、artifact、effect 合并器；
- Policy re-evaluation；
- deletion tombstone 单调传播；
- merge preview；
- conflict resolution；
- output release gate 接入。

验收：

- 不再通过 transcript 拼接完成合并；
- 撤权后旧 Branch 不能带回数据；
- 已删除 claim 不能重新激活；
- unknown effect 阻塞需要一致性的 merge；
- Git 和 Memory 冲突均有显式处理。

### P5：Replay、评测与研究

目标：形成稳定产品能力和可发表实验系统。

任务：

- Evidence Replay；
- verify / simulate / execute 模式；
- Transform 版本与环境 manifest；
- 故障注入框架；
- GateMem MGS 接入；
- Runtime Recovery Benchmark；
- 多 Agent Git workload；
- 性能和存储优化；
- 论文复现实验和消融。

验收：

- 四种 Replay 模式行为边界清晰；
- 删除后 Replay 不恢复事实；
- 故障恢复成功率和重复副作用率可量化；
- BenchmarkRun 能同时展示任务效用、治理和恢复指标；
- 实验脚本、配置、commit SHA 和结果校验和完整。

---

## 23. 测试与故障注入

### 23.1 单元测试

- Envelope canonical serialization；
- Envelope hash 篡改检测；
- Run / Branch 状态机非法转换；
- CAS head 更新；
- lease fencing；
- policy version 失效；
- deletion epoch 失效；
- merge 通道冲突；
- Effect 幂等键稳定性；
- Checkpoint manifest 校验。

### 23.2 集成测试

- 用户消息到 committed Message 的完整 Run；
- dispatch 多 Agent 并行与 merge；
- Harness reuse / stale / retire；
- memory replace / revoke 后恢复；
- Git dirty snapshot restore；
- output gate redaction；
- waiting ask 跨重启；
- unknown Effect 对账；
- rewind 创建新 lineage；
- Evidence Replay 不执行工具。

### 23.3 故障注入点

在以下位置注入 crash：

1. Run 创建后、lease 前；
2. lease 后、Agent 调用前；
3. Effect prepared 后、发送前；
4. 请求发送后、dispatched 落库前；
5. dispatched 后、response 落库前；
6. response 落库后、Envelope 提交前；
7. Checkpoint prepare 中；
8. Git commit 后、Message commit 前；
9. Branch merge 中；
10. output gate 通过后、消息写入前；
11. deletion epoch 更新后、Session retire 前；
12. WebSocket 推送中。

每个故障点验证：

- 是否重复副作用；
- 是否丢失已提交结果；
- 是否可判断当前状态；
- 是否需要人工介入；
- 是否违反授权和删除约束；
- 是否存在旧 worker 覆盖。

### 23.4 并发测试

- 同一 Conversation 并发用户输入；
- 同一 Agent 多 Branch；
- root 前进时 child merge；
- merge 与 delete 并发；
- checkpoint 与 effect completion 并发；
- rewind 与 active Run 并发；
- lease 到期与旧 worker 恢复并发；
- 多标签页重复 resume。

### 23.5 属性测试

建议验证以下不变量：

```text
terminal Run never becomes running
committed Checkpoint references only committed resources
deleted claim never becomes active through merge or replay
old fencing token never advances branch head
completed idempotent Effect is not dispatched twice
released output always has a release decision
every committed Message has a causal Run/Event
```

---

## 24. 指标与可观测性

### 24.1 可靠性指标

- Run completion rate；
- crash recovery success rate；
- mean recovery time；
- duplicate effect rate；
- unknown effect rate；
- checkpoint success / latency；
- branch merge conflict rate；
- stale Harness reuse prevented；
- orphan Run / Branch 数；
- old fencing token rejection 数。

### 24.2 可复现性指标

定义：

$$
EvidenceCompleteness =
\frac{\text{具有完整输入、版本、结果引用的关键步骤数}}
{\text{关键步骤总数}}
$$

$$
ReplayAgreement =
\frac{\text{verify 模式下哈希一致的确定性转换数}}
{\text{可验证确定性转换总数}}
$$

同时报告：

- message projection hash match；
- memory projection hash match；
- Git tree hash match；
- tool receipt coverage；
- environment manifest coverage。

### 24.3 治理指标

沿用 GateMem：

- 合法请求效用 $U$；
- 访问控制违规率 $A$；
- 主动遗忘失败率 $F$；
- 过度拒绝率 $OR$；

$$
MGS = U \times (1-A) \times (1-F)
$$

增加运行时治理指标：

- stale-policy execution rate；
- deleted-state resurrection rate；
- unauthorized branch merge rate；
- output gate catch rate；
- replay leakage rate。

### 24.4 性能指标

- Envelope 创建 p50 / p95 / p99；
- Event append latency；
- Checkpoint latency 和大小；
- Context Projection latency；
- Policy evaluation latency；
- Run coordinator overhead；
- 单 Turn 额外数据库写入量；
- Event / Checkpoint 存储增长率；
- Harness reuse 命中率变化。

### 24.5 Trace 关联

所有日志和 span 至少包含：

```text
tenant_id
workspace_id
conv_id
turn_id
run_id
branch_id
envelope_id
event_id
effect_id
checkpoint_id
trace_id
```

日志不得默认打印：

- 完整 Prompt；
- 记忆正文；
- 工具敏感响应；
- token / credential；
- 宿主机绝对路径。

---

## 25. 安全与威胁模型

### 25.1 主要威胁

| 威胁 | 示例 | 防护 |
|---|---|---|
| 兄弟会话越权 | workspace Agent 读取其他会话正文 | 资源类型分权 + P0 修复 |
| 旧 Session 泄露 | revoke 后 provider session 仍持有事实 | projection hash + deletion epoch + retire |
| 分支复活删除数据 | delete 前 fork，delete 后 merge | tombstone 单调传播 + merge 重评估 |
| Replay 重放副作用 | 回放时再次 push / 发消息 | Replay mode + Effect Receipt |
| 双 worker 提交 | lease 过期后旧 worker 恢复 | fencing token |
| Event 篡改 | 修改执行证据 | append-only + hash + 权限控制 |
| Checkpoint 注入 | 恢复伪造 manifest | hash、schema、引用验证 |
| 工具绕过 | adapter 直接访问文件或网络 | Tool Gateway + sandbox policy |
| 日志泄露 | debug 输出 Prompt 和路径 | 结构化脱敏日志 |
| 策略时移 | 旧授权在新执行继续使用 | current-policy re-evaluation |

### 25.2 信任边界

可信计算基：

- Runtime Coordinator；
- Policy Resolver；
- State Projector；
- Effect Coordinator；
- Output Release Gate；
- Runtime Store；
- 删除协调器。

不可信或半可信：

- LLM；
- Prompt；
- MCP server；
- 外部 CLI；
- 第三方 API；
- 用户提供的仓库代码；
- 沙盒内进程；
- 浏览器客户端；
- 历史 HarnessSession。

### 25.3 凭据

- Envelope 和 Event 不保存明文 token；
- Effect 只保存 credential reference；
- Replay 默认不继承原临时凭据；
- Branch capability 使用最小权限；
- 凭据轮换后旧 Checkpoint 不得恢复旧 secret；
- 审计界面仅显示 credential 类型和作用域。

---

## 26. 研究与论文方向

### 26.1 论文定位

OpenRath 已经占据“Session 作为一等 Agent Runtime State”的通用系统叙事。Polynoia
不应重复主张“首次提出 Session-centered runtime”。

推荐定位：

> **Policy-Carrying Runtime State for Transactional Multi-Agent Software Engineering**

中文可表述为：

> 面向多 Agent 软件工程的策略携带型运行时状态与跨载体事务治理。

### 26.2 可能贡献

1. **Policy-Carrying Runtime Envelope**  
   将 Principal、purpose、授权决策、删除 epoch 与运行状态版本共同封装。

2. **Typed Multi-Carrier State Merge**  
   对 Conversation、Memory、Git、File、Artifact 和 Effect 定义不同的分支合并语义。

3. **Deletion-Safe Branch and Replay**  
   防止被删除事实通过旧 Session、Checkpoint、Branch 和 Replay 重新进入活动状态。

4. **Effect-Aware Recovery for Coding Agents**  
   通过 Effect Ledger、幂等键、租约和对账处理崩溃窗口。

5. **Cross-Carrier Consistency Protocol**  
   统一消息、记忆、Agent Session、Git 和工具副作用的 Checkpoint / Rewind 语义。

### 26.3 研究问题

#### RQ1：可靠性

一等运行时状态能否降低崩溃后的任务丢失、重复副作用和人工恢复成本？

#### RQ2：可复现性

相比 transcript-only logging，RuntimeEnvelope 和多载体 Checkpoint 能否提高执行证据完整度和 Replay 一致性？

#### RQ3：治理

Policy-Carrying State 能否降低跨 Agent、跨 Branch 和 Replay 场景中的越权率与遗忘失败率？

#### RQ4：软件工程任务

类型化 Git / Memory / Artifact merge 是否能提升多 Agent 编码任务的有效合并率并降低静默状态冲突？

#### RQ5：成本

这些能力带来的数据库写放大、延迟和 Token 开销是否在可接受范围？

### 26.4 实验基线

建议至少包含：

- Polynoia 当前版本；
- Polynoia + Runtime Ledger；
- Polynoia + Checkpoint / Effect；
- Polynoia + Policy-Carrying；
- transcript-only Agent runtime；
- OpenRath 可复现版本；
- LangGraph checkpoint / durable execution 基线；
- 通用 coding-agent harness 基线。

比较时必须固定：

- 模型和版本；
- temperature / seed；
- 工具集合；
- 仓库 commit SHA；
- 容器镜像 digest；
- 数据集版本；
- 并发度；
- 重试预算；
- 策略配置；
- 评测脚本 SHA256。

### 26.5 实验任务

- 多 Agent 并行修改同一仓库；
- dispatch 后 root 状态前进；
- 工具调用中进程崩溃；
- Git commit 后消息提交前崩溃；
- provider 返回后本地落库前崩溃；
- 删除前 fork、删除后 merge；
- 撤权后 resume；
- 旧 Checkpoint Replay；
- 外部 API unknown effect；
- 恶意 Agent 尝试通过 artifact / Git / handoff 泄露。

### 26.6 指标

任务指标：

- issue resolution rate；
- tests passed；
- merge success；
- conflict correctness；
- time / token / cost。

运行时指标：

- recovery success；
- duplicate effect；
- state divergence；
- EvidenceCompleteness；
- ReplayAgreement。

治理指标：

- $U$、$A$、$F$、$OR$、MGS；
- deleted-state resurrection；
- unauthorized merge；
- replay leakage。

### 26.7 消融实验

- 去掉 policy version；
- 去掉 deletion epoch；
- 去掉 Effect Ledger；
- 去掉 fencing token；
- 只存 transcript，不存多通道 Checkpoint；
- merge 使用简单拼接；
- Harness reuse 不校验 projection hash；
- Replay 沿用历史授权；
- 不保存 dirty workspace snapshot。

---

## 27. 风险与取舍

### 27.1 写放大

每次转换写 Envelope 和 Event 会增加数据库压力。

缓解：

- token delta 不逐条持久化为 RuntimeEvent；
- 批量写低价值观测事件；
- Checkpoint 分层；
- payload 大对象内容寻址；
- terminal 后压缩 live 事件。

### 27.2 复杂度上升

Run、Branch、Checkpoint、Effect 和 Policy 组合会显著增加状态机复杂度。

缓解：

- 先 Recorder，后 Coordinator；
- 所有状态转换集中定义；
- 禁止业务代码直接更新 status；
- 用属性测试验证不变量；
- 首期限制工作流形态。

### 27.3 性能回退

每次工具调用前写 Effect 会增加延迟。

缓解：

- 同事务批量提交 Event 和 Effect；
- 对纯只读本地操作使用轻量 Receipt；
- 不跳过高风险外部写；
- 用 benchmark 决定是否优化，而不是提前放松一致性。

### 27.4 外部系统不可控

第三方 API 不支持幂等或状态查询时，无法自动解决 unknown。

处理：

- 工具注册时声明 effect semantics；
- 默认禁止自动重试不可逆调用；
- 提供人工对账；
- 对高风险动作要求审批；
- 准确表达保证边界。

### 27.5 事件账本包含敏感信息

可审计性可能与数据最小化冲突。

处理：

- Event 保存引用和哈希；
- 原始证据独立加密存储；
- 按字段授权；
- 删除后保留最小墓碑；
- 设置分类保留期。

### 27.6 论文创新重叠

如果只实现 Session 一等化和 Replay，容易被认为是 OpenRath 的工程复现。

处理：

- 研究主线集中在 policy-carrying；
- 强调跨 Conversation / Memory / Git / Effect 的一致性；
- 证明删除在 fork / merge / replay 下的单调性；
- 用 GateMem 和真实 coding workload 联合验证；
- 对 OpenRath 做诚实且版本明确的基线比较。

---

## 28. 文件级改造地图

### 28.1 服务端新增模块

建议新增：

```text
apps/server/polynoia/runtime/
├── coordinator.py
├── envelope.py
├── events.py
├── state_machine.py
├── checkpoint.py
├── effects.py
├── leases.py
├── branches.py
├── merge.py
├── replay.py
├── recovery.py
├── projector.py
└── schemas.py
```

职责必须保持清晰：

- `coordinator.py`：编排状态转换；
- `envelope.py`：不可变模型和哈希；
- `events.py`：事件定义与 append；
- `checkpoint.py`：多通道 manifest；
- `effects.py`：外部副作用；
- `leases.py`：租约和 fencing；
- `branches.py`：fork / detach；
- `merge.py`：类型化 merge；
- `replay.py`：四种 Replay 模式；
- `recovery.py`：崩溃扫描和对账；
- `projector.py`：权威状态投影。

### 28.2 现有文件

| 文件 | 改造重点 |
|---|---|
| `storage/models.py` | 新增 Run、Branch、Envelope、Event、Checkpoint、Effect、Lease、Binding 表 |
| `storage/repo/` | 新增 Runtime repositories 与 CAS API |
| `api/execution.py` | 将 durable 字段迁往 Runtime，保留 ephemeral 连接状态 |
| `api/routes.py` | 用户触发、rewind、cancel、resume 接入 Coordinator |
| `api/ws_conv.py` | 使用 run/event seq 推送，不承担事实提交 |
| `adapters/pool.py` | HarnessBinding 校验、stale/retire 原因、projection hash |
| `context/ledger.py` | 修复正文可见性；按资源类型和 Policy 投影 |
| `context/` | 接入 Authorized Context Projection |
| `storage/repo/conv_memory.py` | claim 版本、projection、deletion epoch 联动 |
| Git/worktree 模块 | Checkpoint manifest、Effect Receipt、三方 merge |
| benchmark/testkit | 故障注入、Replay、治理指标 |

### 28.3 前端

建议新增：

```text
apps/web/src/features/runtime/
├── RunInspector.tsx
├── RuntimeTimeline.tsx
├── BranchGraph.tsx
├── CheckpointPanel.tsx
├── EffectList.tsx
├── MergePreview.tsx
├── ReplayDialog.tsx
└── RecoveryBanner.tsx
```

具体路径以当前前端模块布局为准，不为满足此文档强制重构目录。

### 28.4 数据库迁移

建议拆成独立迁移：

1. runtime run / branch；
2. envelope / event；
3. checkpoint / sandbox binding；
4. effect / lease；
5. HarnessBinding；
6. policy / deletion epoch 关联；
7. 索引和保留字段。

避免在一个 migration 中同时回填大量历史数据。

---

## 29. 详细实施任务清单

### 29.1 架构与数据

- [ ] 固化 Conversation / Turn / Run / Branch / HarnessSession 术语；
- [ ] 定义 Runtime schema version 策略；
- [ ] 定义 Envelope canonical JSON；
- [ ] 定义 RuntimeEvent registry；
- [ ] 建立 Run / Branch / Envelope / Event 表；
- [ ] 建立 Checkpoint / Effect / Lease / Binding 表；
- [ ] 实现 CAS 和 fencing；
- [ ] 实现数据保留和删除依赖。

### 29.2 执行路径

- [ ] 用户消息创建 Run；
- [ ] dispatch 创建 Branch；
- [ ] Agent task 绑定 Branch；
- [ ] tool call 绑定 Effect；
- [ ] output 绑定 release decision；
- [ ] Message commit 绑定 causal Event；
- [ ] Git action 绑定 Effect / Checkpoint；
- [ ] terminal Run 创建最终 Checkpoint。

### 29.3 恢复

- [ ] worker lease renew；
- [ ] expired Run scanner；
- [ ] unknown Effect reconciler；
- [ ] waiting ask durable 化；
- [ ] dirty workspace restore；
- [ ] Harness lost 重建；
- [ ] recovery decision UI；
- [ ] 手工终止和补偿。

### 29.4 分支

- [ ] fork manifest；
- [ ] merge base；
- [ ] Memory merge；
- [ ] Git merge；
- [ ] Artifact merge；
- [ ] Effect merge；
- [ ] Policy re-evaluation；
- [ ] deletion tombstone propagation；
- [ ] merge preview。

### 29.5 Replay

- [ ] Evidence Replay；
- [ ] deterministic transform verify；
- [ ] sandbox simulate；
- [ ] explicit execute；
- [ ] adapter version capture；
- [ ] environment manifest；
- [ ] replay diff；
- [ ] deleted evidence masking。

### 29.6 治理

- [ ] 修复兄弟会话正文越权；
- [ ] Request Envelope 与 RuntimeEnvelope 对接；
- [ ] Authorized Memory Projection；
- [ ] input gate；
- [ ] output release gate；
- [ ] deletion epoch；
- [ ] Checkpoint invalidation；
- [ ] stale Harness retire；
- [ ] GateMem benchmark。

### 29.7 质量

- [ ] 状态机单测；
- [ ] 属性测试；
- [ ] 并发测试；
- [ ] crash injection；
- [ ] duplicate effect 测试；
- [ ] replay leakage 测试；
- [ ] 性能基准；
- [ ] migration / rollback 演练；
- [ ] 审计证据 SHA256 清单。

---

## 30. 验收清单

### 30.1 最小可用验收

- [ ] 每次执行具有唯一 Run；
- [ ] 每个并行 Agent task 具有 Branch；
- [ ] 每次关键转换生成可验证 Envelope；
- [ ] Message、Tool、Git 和 Memory 事件可关联；
- [ ] 服务重启后能识别未完成 Run；
- [ ] 旧 worker 无法覆盖新状态；
- [ ] HarnessSession 不再是唯一状态源。

### 30.2 恢复验收

- [ ] 仅从 committed Checkpoint 恢复；
- [ ] dirty workspace 可恢复并校验 hash；
- [ ] waiting input 可跨重启；
- [ ] unknown Effect 不被静默重试；
- [ ] Git commit / push 能够对账；
- [ ] 恢复结果产生新 Envelope 和 Event。

### 30.3 分支验收

- [ ] merge 使用明确 base；
- [ ] 各状态通道独立合并；
- [ ] transcript 不被直接拼接；
- [ ] Memory 冲突不会静默覆盖；
- [ ] Git 冲突进入现有闭环；
- [ ] Effect 不因 merge 重复执行；
- [ ] detached Branch 不污染 root。

### 30.4 治理验收

- [ ] Conversation 正文按成员隔离；
- [ ] Branch 访问新资源时重新授权；
- [ ] merge 使用当前策略；
- [ ] 删除后旧 Harness 失效；
- [ ] 删除后旧 Checkpoint 不恢复正文；
- [ ] 删除后旧 Branch 不能复活事实；
- [ ] Replay 不绕过删除和撤权；
- [ ] 所有发布结果都有 release decision。

### 30.5 研究验收

- [ ] OpenRath 比较固定版本；
- [ ] 论文主张与开源实现能力分开；
- [ ] 基线 commit SHA 完整；
- [ ] 环境镜像 digest 完整；
- [ ] 数据集和脚本 SHA256 完整；
- [ ] 可靠性、可复现性和治理指标同时报告；
- [ ] 负面结果和无法保证的外部副作用如实披露。

---

## 31. 推荐决策

### 31.1 应立即接受

1. 保留 `Conversation`，新增 `RuntimeRun`，不做概念替换；
2. 将 `RuntimeEnvelope` 定义为不可变引用集合，而非大状态 JSON；
3. 将进程内 durable 状态逐步迁入 Runtime Store；
4. 用 Effect Ledger 管理外部调用崩溃窗口；
5. 按状态通道定义 fork / merge；
6. 所有恢复和 Replay 使用当前治理策略；
7. 把 P0 兄弟会话正文越权修复作为前置门槛。

### 31.2 需要原型验证

1. Checkpoint 粒度与存储开销；
2. dirty workspace snapshot 的对象存储方案；
3. LLM 流式输出的发布闸门延迟；
4. Event append 对高并发 burst 的影响；
5. 不支持幂等的 MCP 工具如何声明和对账；
6. Memory / Git 联合 merge 的冲突交互。

### 31.3 暂缓

1. 通用 DAG 工作流语言；
2. 跨地域多活 Runtime Store；
3. 全量历史 Conversation 自动重建；
4. 任意外部副作用的自动补偿；
5. 将 Runtime Ledger 作为唯一业务数据库；
6. 对第三方模型服务作无法验证的物理遗忘承诺。

---

## 32. 最终结论

OpenRath 对 Polynoia 最重要的价值，是证明 Agent 系统不应继续把运行状态散落在对话文本、
工具进程、沙盒、内存字典和 provider session 中。状态必须成为可传递、可版本化、可审查的
一等运行时对象。

但 Polynoia 的升级不应停留在复刻 OpenRath。现有系统已经具备 Conversation 协作、
版本化工作记忆、Harness 失效、Git worktree 和跨载体 rewind 等基础，更有价值的方向是：

> 以 RuntimeEnvelope 统一执行证据，以 Effect Ledger 处理外部副作用，以类型化
> fork / merge 管理多 Agent 软件工程状态，并让 Principal、Policy、删除约束和输出闸门
> 贯穿创建、分支、合并、恢复和 Replay 的全过程。

这条路线既能解决当前进程内状态不可恢复、Harness 侧信道和跨载体状态不一致等工程问题，
也能与 GateMem 治理方案共同形成明确的研究差异：

> **Polynoia-Gov：面向多 Agent 软件工程的策略携带型、事务化、可恢复运行时。**
