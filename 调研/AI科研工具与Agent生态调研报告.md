# 开源自动化科研工具与 AI 科研 Agent 生态调研报告

**调研日期**：2026-11-12
**调研方法**：6 路并行调研（端到端系统 / 文献工具 / 实验 Agent / 框架与 Deep Research / MCP 与 Skills 生态 / 基准与领域 Agent），通过 WebSearch + WebFetch 对 GitHub 仓库、官方文档、论文与博客交叉核实；另对 Qoder 本地扩展市场做了实测检索。Star 数与活跃度均为调研时点约数；无法确认处标注"**待核实**"。
**目标读者**：Polynoia 项目组（local-first AI 科研队友工作台：FastAPI + React，Claude Code / Codex / OpenCode CLI 适配器，MCP 工具 + builtin skills + 研究角色预设 + 本地文献 RAG）。
**"对系统的影响"口径**：每个条目同时说明 ① 运行它的资源/外部依赖影响（算力、API key、服务）；② 集成进 Polynoia 的架构影响（许可证、依赖、安全面、维护负担、与现有 CLI 适配器路线的互补/替代关系）。

---

## 目录

- [0. 执行摘要](#0-执行摘要)
- [1. 领域地图：科研五环节与工具生态分层](#1-领域地图科研五环节与工具生态分层)
- [2. 端到端自主科研系统（AI Scientist 类）](#2-端到端自主科研系统ai-scientist-类)
- [3. 文献检索、阅读、管理与综述生成](#3-文献检索阅读管理与综述生成)
- [4. 实验执行与数据分析 Agent](#4-实验执行与数据分析-agent)
- [5. 通用多 Agent 框架与 Deep Research 方案](#5-通用多-agent-框架与-deep-research-方案)
- [6. 科研 MCP 服务器生态](#6-科研-mcp-服务器生态)
- [7. Agent Skills 与插件生态（含 Qoder 市场实测）](#7-agent-skills-与插件生态含-qoder-市场实测)
- [8. 科研 Agent 评估基准](#8-科研-agent-评估基准)
- [9. 领域科学 Agent 与实验室自动化](#9-领域科学-agent-与实验室自动化)
- [10. 低代码工作流平台与中国生态](#10-低代码工作流平台与中国生态)
- [11. 对 Polynoia 的影响分析与集成建议](#11-对-polynoia-的影响分析与集成建议)
- [12. 风险清单与许可证速查](#12-风险清单与许可证速查)
- [13. 参考资料](#13-参考资料)

---

## 0. 执行摘要

**一句话结论**：2025–2026 年开源科研 Agent 生态完成了范式切换——从"手写科研流水线/树搜索"转向"**coding-agent harness + skills + 持久记忆**"（AI-Scientist v3、DeerFlow 2.0、deepagents、Kosmos world model 是四个标志）。Polynoia 现有架构（CLI 适配器 + MCP + builtin skills + 角色预设 + 本地 RAG + Git worktree）正站在趋势正确一侧；最短路径不是推翻编排层，而是**复用 MCP/Skills 生态、借鉴头部系统的搜索与记忆设计、补强实验执行隔离与引用核验**。

### 0.1 十大核心发现

1. **"AI 论文通过真实评审"在 2025–2026 成为事实，但质量上限仍约 workshop 级**。Sakana v2 论文被 ICLR 2025 workshop 接收（事先约定 + IRB + 接收后撤回）、系统论文 2026-03 登上 Nature；Zochi 自称首篇过 ACL 2025 主会评审（人类代为 rebuttal）；FutureHouse Robin 的发现 2026 年登上 Nature。Carl 因评审人不知情而撤稿——**披露伦理已成硬约束**，多个许可证（Sakana v1/v2、CycleResearcher 权重）强制声明 AI 生成。
2. **架构范式收敛到 harness 化**：AI-Scientist v3 用 orchestrator 驱动 headless 编码 CLI（Claude Code/Codex/Gemini CLI/OpenCode）+ CLAUDE.md/skills，替代 v2 数千行编排代码；DeerFlow 2.0 从 LangGraph 深研流水线重写为"Super Agent Harness"；LangChain open_deep_research 归档、官方转向 deepagents。**"深研框架"与"coding-agent harness"正在变成同一种东西**。
3. **实验 Agent 技术路线收敛：CodeAct + 树/图搜索（draft–debug–improve 算子）+ 经验积累**。MLE-bench 奖牌率从 2024 年 o1-preview+AIDE 的 ~17% 卷到 2026 年头部 60%+；同一 GPT-4o 下 AIDE 8.6% vs OpenHands 4.9% 证明**通用 coding agent ≠ ML 研究 agent**，专用搜索 scaffold 是提分关键；HASTE（2026）以技能复用拿到 Lite 77.3%，印证"经验/技能沉淀"是主杠杆。
4. **引用可靠性是文献工具的分水岭**。PaperQA2 的"证据块 + RCS 重排上下文摘要 + 矛盾检测"是唯一经同行评审验证达"超人类专家"精度的开源方案；STORM/AutoSurvey 类生成管线结构好但引用停在 snippet 级。**全文获取是共同瓶颈**：所有工具都依赖 OA 链路（Unpaywall/S2 openAccessPdf/CORE/Europe PMC），付费墙论文只能拿摘要。
5. **学术 API 格局 2025–2026 剧变**：OpenAlex 2026-02 起 key + 按量计费（免费 $1/天额度）、Crossref 2025-12 收紧限流、Semantic Scholar 有 key 也仅 ~1 rps——local-first 架构必须内置限流、缓存与快照兜底；arXiv/Unpaywall/PubMed/Europe PMC 仍免费稳定。
6. **MCP 已成科研工具标准接口，Skills 是成本最低的复用面**。zotero-mcp（~5.9k★）、arxiv-mcp-server（~3.3k★）、paper-search-mcp（~3.1k★，MCP+CLI+SKILL.md 三形态）、Scite 官方 MCP、Ai2 asta-plugins 均以 MCP 分发；SKILL.md 纯文本 + 脚本天然跨 Claude Code/Codex/OpenCode/Qoder 可移植。Qoder 市场实测已有官方 Zotero 连接器与多个科研 skill/plugin（见 §7.4）。
7. **生态洗牌剧烈，选型必须看活跃度 + 许可证**：TaskWeaver（2026-03）、MLGym（2026-10）、Flowise（2026-08）归档；AutoGen 进入维护模式（2025-10，后继 Microsoft Agent Framework）；LangChain open_deep_research 归档（2026-08）；E2B 官方 MCP 弃用；Smithery 托管代理 2026-10-31 关停；STORM 约 14 个月无提交；MetaGPT 明显放缓。
8. **许可证红线密集**：AI-Researcher、X-Master、ResearchAgent 无 LICENSE；Meta AIRA-dojo/AIRS-Bench 为 CC-BY-NC（非商用）；imbad0202/academic-research-skills 为 CC-BY-NC；AERS 为 CC-BY-SA（传染性）；gpt_academic 为 GPL-3.0；Coscientist 为 Apache-2.0 + Commons Clause；Sakana v1/v2 自定义许可（含 AI 披露义务，v3 改 Apache-2.0）。
9. **成本谱系横跨两个数量级，人机协作是降本关键**：Agent Laboratory gpt-4o 约 $2.33/篇 → Sakana v2 约 $15–25/篇 → Kosmos 约 $200/次（12 小时长程运行）。co-pilot 模式（AgentLab 已验证）+ 本地开源模型（CycleResearcher、Intern-S1、Tongyi-DeepResearch-30B-A3B）可进一步压缩。
10. **可靠性风险分层明确，产品必须内置关卡**：不跑实验的系统（CycleResearcher）编造数据风险最高；跑实验的系统受幻觉引用、调试失败、验证集过拟合困扰；即使最强的 Kosmos 报告语句准确率也只有 79.4%（约 1/5 陈述有误）。**沙箱执行、引用核验、泄漏检查、人类审核、AI 披露**应是科研工作台的标配而非选配。

### 0.2 需求 → 方案速查表

| 需求 | 首选 | 备选 / 说明 |
|---|---|---|
| 多源文献检索 + 全文下载 | paper-search-mcp（MIT，20+ 源，fallback 下载） | arxiv-mcp-server（CS/AI 精读最强）、ScholarMCP |
| 高精度文献问答 / 证据溯源 | PaperQA2（Apache-2.0，可全本地） | 借鉴其 RCS 证据评分改造自研 RAG |
| 接入用户存量 Zotero 库 | zotero-mcp（MIT）或 Qoder 官方 Zotero 连接器 | 本地 API 模式免 key |
| 综述生成流水线 | 借 STORM（多视角 outline）+ AutoSurvey（并行写作）+ LitLLM（句级归因）组合成 skill | GPT Researcher（Apache-2.0，工程最成熟） |
| 实验优化循环（ML/数据科学） | 借 AIDE 树搜索 / MLEvolve（Apache-2.0）封装为实验 skill | R&D-Agent（微软，工业级同构）、ML-Master |
| 数据快问快答 | pandas-ai（MIT，**必须 Docker 沙箱**） | Data Interpreter（MetaGPT 系，动态 DAG） |
| Deep Research（网络深研） | 借三阶段架构自建 skill（Claude Code 子代理承载并行 researcher） | DeerFlow 2.0（MIT，形态最接近，可 fork 级精读） |
| 科研文档产出（Word/PPT/Excel/PDF） | anthropics/skills document-skills（Apache-2.0） | K-Dense claude-scientific-writer（MIT） |
| 领域技能包（生信/化学/实证社科） | K-Dense scientific-agent-skills（MIT，177 技能） | AERS（78 技能，CC-BY-SA 需审查）；他山 Agent4S（Qoder CN 市场） |
| 实验能力回归评测 | ScienceAgentBench + CORE-Bench 抽样子集（执行可验证、成本低） | MLE-bench Lite（22 题，需 A10 级 GPU）；PaperBench 仅引用不跑 |
| 长任务科研记忆 | 借 Kosmos world model / AgentRxiv 成果库思想 | 官方 memory（知识图谱）MCP 起步 |
| 假设生成 / idea 排序 | 借 co-scientist Elo 锦标赛 + SciAgents 本体图谱（均有开源复刻/实现） | ResearchAgent 多评审迭代（仅借思想，无许可证） |

### 0.3 生态健康度预警（截至 2026-11-12）

| 状态 | 项目 |
|---|---|
| 已归档 / 弃用 | TaskWeaver（2026-03）、MLGym（2026-10）、Flowise（2026-08）、LangChain open_deep_research（2026-08）、E2B 官方 MCP、RE-Bench 任务（2026-10 弃用） |
| 维护模式 / 明显放缓 | AutoGen（→ Microsoft Agent Framework）、STORM（~14 个月无提交）、MetaGPT（2026-01 后放缓）、ChatPaper、DS-Agent、ResearchAgent、SciAgents、node-DeepResearch、Tongyi DeepResearch 仓库（2026-02 后趋缓） |
| 托管服务关停 | Smithery MCP Proxy 与托管身份（2026-10-31，被 Arcade.dev 收购后转型） |
| 活跃且宽松许可（可放心评估） | AI-Scientist v3、DeerFlow 2.0、deepagents、LangGraph 1.0、CrewAI、smolagents、OpenHands、AIDE、MLEvolve、R&D-Agent、PaperQA2、GPT Researcher、Open Notebook、zotero-mcp、arxiv-mcp-server、paper-search-mcp、biomcp、anthropics/skills、K-Dense 技能包 |

---

## 1. 领域地图：科研五环节与工具生态分层

### 1.1 按科研流程环节映射

| 科研环节 | 核心问题 | 代表开源方案 | 商业对照 |
|---|---|---|---|
| ① Idea / 假设生成 | 提出新颖且可行的研究问题 | ResearchAgent、SciAgents、AI co-scientist（闭源，LLNL 有开源复刻）、AI-Scientist idea 阶段、X-Master | Undermind、Elicit |
| ② 文献检索与筛选 | 查全、查准、去重、纳入排除 | paper-search-mcp、GPT Researcher、PaperQA2、S2/OpenAlex/arXiv API、Local Citation Network | Elicit、Consensus、Undermind、SciSpace |
| ③ 精读与知识管理 | 全文解析、证据溯源、笔记沉淀 | arxiv-mcp-server、zotero-mcp、Open Notebook、SurfSense、本地 RAG（Polynoia 自研） | Gemini Notebook（原 NotebookLM）、SciSpace |
| ④ 综述 / 综合写作 | 结构化长文、引用可靠 | STORM/Co-STORM、AutoSurvey、SurveyForge、LitLLM、SurveyX | Elicit、SciSpace、星火科研助手 |
| ⑤ 实验设计与执行 | 写代码、跑实验、迭代调试 | AIDE、MLEvolve、R&D-Agent、ML-Master、Data Interpreter、BioDiscoveryAgent、ChemCrow、Coscientist | Kosmos、Weco、Zochi/Carl（闭源） |
| ⑥ 数据分析 | 统计、可视化、可复现 | pandas-ai、Aviary/Finch、papermill、TaskWeaver（已归档，仅参考） | Julius、Hex |
| ⑦ 论文写作与排版 | LaTeX/Word、图表、投稿格式 | Agent Laboratory、CycleResearcher、academic-writing 类 skills、anthropics docx skill | Paperpal、Jenni |
| ⑧ 评审与质控 | 自动评审、引用核验、可复现性 | CycleReviewer、MLR-Judge、ResearchAgent ReviewingAgents、CORE-Bench | — |
| ⑨ 全流程编排 | 把以上环节串成自主/半自主闭环 | AI-Scientist v3、Agent Laboratory、AI-Researcher、DeerFlow 2.0、Robin | Kosmos、Zochi、Carl |
| ⑩ 评估与基准 | 度量 agent 科研能力 | ScienceAgentBench、CORE-Bench、PaperBench、MLE-bench、BixBench、MLR-Bench | — |

### 1.2 按生态分层

```
┌─ 评估基准层：PaperBench / RE-Bench(弃用) / ScienceAgentBench / CORE-Bench / MLE-bench / BixBench / MLR-Bench
├─ 垂直应用层：AI-Scientist v3 / AgentLab / AI-Researcher / Robin / Kosmos(闭源) / GPT Researcher / STORM / PaperQA2
├─ Harness 层：DeerFlow 2.0 / deepagents / OpenHands SDK / Claude Code·Codex·OpenCode CLI / MiroFlow
├─ 编排框架层：LangGraph / CrewAI / smolagents / AG2 / PydanticAI / OpenAI Agents SDK / Google ADK（AutoGen 维护模式）
├─ 能力接口层：MCP servers（arxiv/paper-search/zotero/biomcp/…）+ Agent Skills（SKILL.md）+ 学术 API（S2/OpenAlex/arXiv/…）
└─ 基座模型层：商业 API（Claude/GPT/Gemini）+ 开源科研/搜索模型（Intern-S1、Tongyi-DeepResearch-30B-A3B、MiroThinker、CycleResearcher、ether0）
```

**关键判断**：Polynoia 位于"Harness 层 + 垂直应用层"之间——用 CLI 适配器做执行手，用角色预设 + skills 做科研 SOP，用本地 RAG 做知识底座。这个位置与 2026 年行业收敛方向一致；需要补的是**实验搜索策略、长任务记忆、引用核验、评测回归**四块，而不是换框架。

---

## 2. 端到端自主科研系统（AI Scientist 类）

> 覆盖"idea → 文献 → 实验 → 写作 → 评审"全闭环或其中多环节的系统。这是 2025–2026 竞争最激烈、范式变化最快的板块。

### 2.1 Sakana AI-Scientist（v1 / v2 / v3）——板块标杆

**基本信息**：日本 Sakana AI（Chris Lu、Cong Lu、Robert Lange、Jeff Clune、David Ha 等）。
[v1 仓库](https://github.com/SakanaAI/AI-Scientist)（约 15.0k★，最后 push 2025-12-19）；[v2 仓库](https://github.com/SakanaAI/AI-Scientist-v2)（约 7.5k★）；[v3 仓库](https://github.com/SakanaAI/AI-Scientist-v3)（约 690★，2026-10 发布，活跃）。许可证：v1/v2 为自定义 "AI Scientist Source Code License"（允许商用，禁止监控/医疗诊断/犯罪预测等用途，**传播 AI 生成科研稿件必须显著声明机器生成**）；**v3 改为 Apache-2.0**。

- **解决什么问题**：ML/AI 领域科研全流程自动化。v1 依赖人工代码模板（NanoGPT、2D Diffusion、Grokking）；v2 去模板化，一份 markdown 主题描述即可开放式探索；v3 把科研编排交给通用编码 agent。
- **核心功能**：idea 生成与查新（Semantic Scholar）、实验代码编写与迭代、论文 LaTeX 写作、模拟评审（NeurIPS 风格）、图表 VLM 审查；v3 支持 1 小时到数天的可伸缩运行。
- **怎么实现的**：
  - v1：阶段流水线（idea→查新→改模板跑实验→写作→GPT-4o 模拟评审），约 **$15/篇**（[官方博客](https://sakana.ai/ai-scientist/)）。
  - v2：**agentic tree search（best-first tree search）** + experiment manager agent 管理实验节点（调试深度、分支概率可配）；Claude 3.5 Sonnet 写实验代码、o3-mini 推理/绘图、GPT-4o 引用与图表审查；成本约 **$15–20 实验 + ~$5 写作**（[arXiv:2504.08066](https://arxiv.org/abs/2504.08066)）。
  - v3（The Agentic Scientist）：**orchestrator 驱动 headless 编码 CLI**（Claude Code、Codex、Gemini CLI，另支持 Cursor、OpenCode、Pi），六阶段：任务起草→初步调查→消融→最终评估→事后分析→论文写作；用 CLAUDE.md/skills 替代 v2 约 5000 行编排代码（社区说法，待核实），并行 worker + 共享内存（[技术报告](https://pub.sakana.ai/agentic-scientist/)）。
- **标志性事件**：v2 生成论文被 **ICLR 2025 ICBINB workshop** 接收（均分 6.33，首篇完全 AI 生成并通过真实双盲评审的论文；与 workshop 事先约定、IRB 批准、评审人知情，**接收后按约定撤回**，[博客](https://sakana.ai/ai-scientist-first-publication/)）。2026-03-26 系统论文《Towards end-to-end automation of AI research》在 **Nature 正式发表**（[s41586-026-10265-5](https://www.nature.com/articles/s41586-026-10265-5)，论文由人类撰写）。
- **优势**：生态最成熟、文档齐全、全流程闭环、有真实评审与 Nature 背书；v3 与编码 agent 生态（含 OpenCode）原生兼容、Apache-2.0。
- **劣势/风险**：论文质量约 workshop 级（Nature 论文自述内部评测投的是接受率 ~70% 的 workshop）；幻觉引用与实验错误；自动评审可靠性有限；v1/v2 许可有披露义务；执行任意代码需 Docker 沙箱（官方强烈建议）。
- **对系统的影响**：Python + conda/Docker，需 OpenAI/Anthropic/Gemini 等 API key，实验视模板需 GPU。**v3 是 Polynoia 最直接的对标与借鉴对象**——其"orchestrator + headless CLI + CLAUDE.md/skills + 共享内存"与 Polynoia 的适配器架构同构，可直接参考六阶段划分与并行 worker 设计；引入 v1/v2 代码则需注意自定义许可的披露条款。

### 2.2 Agent Laboratory + AgentRxiv——低成本人机协作范式

**基本信息**：Johns Hopkins（Samuel Schmidgall 等）+ AMD；[仓库](https://github.com/SamuelSchmidgall/AgentLaboratory)，约 5.9k★，**MIT**，最后 push 2025-08-20，活跃度下降；[论文 arXiv:2501.04227](https://arxiv.org/abs/2501.04227)。

- **解决什么问题**：端到端科研辅助（文献综述→实验→报告），强调"assist 人类研究者"而非替代，提供 **co-pilot 人工介入模式**（每阶段可注入人类指导）。
- **核心功能**：三阶段流水线 + 学术角色分工（PhD 学生、博士后、教授、ML 工程师、审稿人 agent）；实验阶段用 **mle-solver** 迭代写代码/调试/跑实验；支持 o1、o3-mini、gpt-4o、deepseek-v3。
- **怎么实现的**：阶段化 prompt 流水线 + 角色化多 agent；成本（论文数据）：**gpt-4o 约 $2.33/篇、o1-mini $7.51、o1-preview $13.10**，o1-preview 效果最好。部署：Python 3.12、可选 pdflatex，`python ai_lab_repo.py --yaml-location ...`。
- **AgentRxiv**（[arXiv:2503.18102](https://arxiv.org/abs/2503.18102)、[agentrxiv.github.io](https://agentrxiv.github.io/)）：**agent 间预印本平台**——自主 agent 把产出论文上传共享服务器，其他 agent 检索、引用并在其基础上继续研究，形成累积式知识进步；实验显示 MATH-500 准确率从 70.2% 提升至约 78–80%。已集成进主仓库。
- **优势**：MIT、成本极低、co-pilot 模式务实、AgentRxiv"成果共享累积"思想独特。
- **劣势/风险**：质量争议（评审分数低于人类论文）、实验规模小、维护放缓、幻觉引用。
- **对系统的影响**：纯 Python 库/CLI，API key 即可跑，CPU 可运行轻量实验——适合作为 Polynoia"低成本科研流水线 skill"的设计参考；**AgentRxiv 思想可落地为本地跨会话研究成果库**（与 Polynoia 的持久工作记忆天然契合）。

### 2.3 AI-Researcher（HKUDS）——工程完成度高但许可证不明

**基本信息**：港大数据科学实验室（黄超团队）；[仓库](https://github.com/HKUDS/AI-Researcher)，约 5.9k★，最后 push 2025-10-16；**NeurIPS 2025 Spotlight**（[arXiv:2505.18705](https://arxiv.org/html/2505.18705v1)）。**许可证：GitHub API license=null，仓库根目录无 LICENSE 文件（待核实）**。生产化版本 [novix.science](https://novix.science/chat)。

- **解决什么问题**：全自动科研创新（文献综述→idea→代码实现与实验→论文写作），配套评测基准。
- **怎么实现的**：多 agent 阶段流水线；**Docker 沙箱执行实验**（镜像 tjbtech1/airesearcher:v1，GPU 可选）；支持 Claude/OpenAI/DeepSeek/OpenRouter；提供 Web GUI（`python web_ai_researcher.py`）；配套 **Scientist-Bench**（22 篇论文衍生的 Level-1/2 任务，覆盖 CV/NLP/DM/IR）。
- **优势**：Docker + Web UI + benchmark 三件套，顶会 Spotlight 背书，中文社区活跃。
- **劣势/风险**：**许可证不明是最大集成障碍**；实验以 ML 复现/改进为主，真实新颖性有限；成本未公开（待核实）。
- **对系统的影响**：uv 或 Docker 部署，需各家 LLM key。其 **Docker 沙箱 + 基准设计值得借鉴，但引入代码前必须先澄清许可**。

### 2.4 CycleResearcher / CycleReviewer——开源权重路线，不跑真实验

**基本信息**：西湖大学；[仓库](https://github.com/zhu-minjun/Researcher)，约 409★，最近 commit 约 2026-03（待核实）；[arXiv:2411.00816](https://arxiv.org/abs/2411.00816)，**ICLR 2025**；代码 Apache-2.0，**模型权重自定义 CycleResearcher-License**（禁止未披露 AI 辅助而直接投稿，[HF 模型卡](https://huggingface.co/WestlakeNLP/CycleResearcher-12B)）。

- **解决什么问题**：写作↔评审闭环自动化——**不跑真实实验**，专注"生成论文→自动评审→迭代改进"。
- **怎么实现的**：CycleResearcher（12B Mistral-Nemo / 72B Qwen2.5 / 123B Mistral-Large）在 Research-8k/14k 数据集上用 CycleReviewer 反馈做**迭代偏好优化**（SimPO 类，待核实）；CycleReviewer（8B–123B）在 Review-5k（4,970 篇论文、1.6 万条评审）上训练，评审打分 **MAE 较 GPT-4o 降低 26.89%**；附 FastDetectGPT 检测滥用。
- **优势**：全开源权重、可本地部署；**评审模型可单独复用**（对 Polynoia"论文评审 skill"有直接价值）。
- **劣势/风险**：**实验结果由模型生成——编造数据风险最高的路线**；12B–123B 质量上限低于前沿闭源模型；权重许可有伦理条款。
- **对系统的影响**：HF 权重 + Python 推理，本地 GPU 需求大（123B 需多卡；12B 单卡可跑，待核实）。适合借鉴"评审反馈驱动迭代"机制，**不建议直接产出论文**。

### 2.5 ResearchAgent（KAIST）——idea 生成 + 多评审迭代（停更）

[仓库](https://github.com/JinheonBaek/ResearchAgent)，约 74★，**无许可证**，最后 commit 2025-01-14，基本停更；NAACL 2025（[arXiv:2404.07738](https://arxiv.org/abs/2404.07738)）。仅覆盖科研最前端：从文献构建 **entity-centric knowledge store**，LLM 基于实体链生成 idea（定义问题→方法→实验设计），再由**多个 ReviewingAgents**（评审标准从真实人类评审提炼）迭代批评 refinement。GPT-4 + OpenAI key，轻量 Python。**优势**：idea 环节学术认可度高（引用 500+）、知识 grounding 减少空想。**劣势**：无许可证、无维护、不闭环。**对系统的影响**：只借鉴思想——"实体中心知识库 + 多评审迭代"可被 Polynoia 本地 RAG + 角色预设直接复刻，无法律风险。

### 2.6 SciAgents（MIT Buehler 组）——本体图谱 + 多 agent 假设生成

[仓库](https://github.com/lamm-mit/SciAgentsDiscovery)，约 642★，**Apache-2.0**，最后 commit 2025-05，维护停滞；[arXiv:2409.05556](https://arxiv.org/abs/2409.05556)，发表于 Advanced Materials。材料科学假设生成：大规模**本体知识图谱**（从论文抽取概念关系）+ 多 agent 角色（Ontologist、Scientist 1/2、Critic、Planner、Assistant，基于 AutoGen/AG2）+ 图上**路径采样**连接 distant 概念形成新假设，经辩论/批评扩展成研究提案。`pip install GraphReasoning`，需 OpenAI + Semantic Scholar key，无 GPU。**优势**：假设可溯源、跨域联想强、宽松许可。**劣势**：无实验验证闭环、可行性靠 LLM 判断、领域窄。**对系统的影响**：纯 Python 库易嵌入；"本体图谱 + 角色化辩论"与 Polynoia 本地 RAG + 角色预设天然契合，是**最易借鉴的假设生成范式**。后继 [GraphAgents](https://github.com/lamm-mit/GraphAgents)（无许可证）仅观望。

### 2.7 Zochi（Intology）与 Carl（Autoscience）——闭源商业 + 伦理案例

- **Zochi**：[仓库](https://github.com/IntologyAI/Zochi)约 320★（MIT）**只开源产出论文的 artifact 代码**（Tempest、CS-ReFT）与技术报告，系统本体闭源。2025-05 宣布 [ACL 2025 主会接收](https://intology.ai/blog/zochi-acl)《Tempest》（[arXiv:2503.10619](https://arxiv.org/abs/2503.10619)），自称首个过 A* 主会评审的全 AI 论文；meta-review 4/5，**人类代为 rebuttal、AI 未署名**（[casrai 分析](https://casrai.org/news/fully-ai-generated-papers-passing-peer-review-zochi-sakana)）。架构与模型未公开（待核实）。
- **Carl**：Autoscience（2026-03 完成 [$14M 种子轮](https://www.tamradar.com/funding-rounds/autoscience-seed-14m)，General Catalyst 领投），闭源"自主 AI 研究实验室"。2025-04 首篇端到端论文被 ICLR 2025 workshop 接收，**评审人不知情**，引发伦理争议后撤回（[Undark 2026-01](https://undark.org/2026/01/26/ai-scientists-human-research/)）。
- **对系统的影响**：均不可集成；与 Sakana 构成"AI 论文过评审"三事件（披露方式迥异），是产品**必须内置 AI 生成披露与人类审核关卡**的直接论据。

### 2.8 Google AI co-scientist——闭源，但机制可复刻

[2025-02 研究博客](https://research.google/blog/accelerating-scientific-breakthroughs-with-an-ai-co-scientist/)、[arXiv:2502.18864](https://arxiv.org/html/2502.18864v1)；2026-05 更新为基于新 Gemini 的版本，经 "Gemini for Science" 提供（[DeepMind 博客](https://deepmind.google/blog/co-scientist-a-multi-agent-ai-partner-to-accelerate-research/)，申请入口待核实）。**闭源**，Trusted Tester 制。

- **解决什么问题**：假设生成与演化（idea 环节），定位"虚拟科研合作者"，不执行实验。
- **怎么实现的**：Gemini 2.0 多 agent 异步框架——Supervisor 统筹 + Generation / Reflection（同行评议式审查）/ Ranking（**tournament 自博弈 + Elo 评分**两两对比）/ Evolution / Proximity（查重）/ Meta-review；工具含 web 搜索与科学数据库；**test-time compute scaling**（算力越多假设质量越高）。验证案例：AML 药物重定位、肝纤维化靶点（斯坦福）、抗菌素耐药性 cf-PICI 机制（帝国理工）；Nature 2026 发表大规模重定位验证（[s41586-026-10644-y](https://www.nature.com/articles/s41586-026-10644-y)）。
- **优势/劣势**：假设质量经湿实验验证、Elo 机制优雅；闭源不可自托管、无实验执行、排名可能偏好"听起来合理"的假设。
- **对系统的影响**：无法本地集成；**tournament/Elo 假设排序 + Reflection/Meta-review 角色设计可用任意 LLM 复刻**——LLNL 已有开源复刻 [open-ai-co-scientist](https://github.com/llnl/open-ai-co-scientist)。

### 2.9 FutureHouse Robin / Aviary——唯一 Nature 级湿实验验证的开源系统

**基本信息**：FutureHouse（非营利，Eric Schmidt 资助）→ spin out 为 Edison Scientific。[Robin 仓库](https://github.com/Future-House/robin)约 757★，**Apache-2.0**，最近 commit 约 2026-04（待核实）；[arXiv:2505.13400](https://arxiv.org/abs/2505.13400)，**2026 年登上 Nature**（[s41586-026-10652-y](https://www.nature.com/articles/s41586-026-10652-y)）。

- **解决什么问题**：实验生物学的 **dry-lab 全流程**——假设生成 + 数据分析自动化（湿实验由人类合作者执行）。
- **怎么实现的**：三 agent 分工——**Crow**（轻量文献检索，o4-mini）、**Falcon**（深度文献综述，Claude 3.7 Sonnet）、**Finch**（数据分析，**Jupyter/Python 沙箱**写代码执行，o4-mini）；统计用 Dunnett 检验等；在 30 药物 × 10 assay 上筛选发现 **ripasudil（ROCK 抑制剂）作为干性 AMD 候选药物**并在人类 RPE 细胞验证；LLM 评估与专家一致性 88%。
- **Aviary**（[仓库](https://github.com/Future-House/aviary)约 287★，Apache-2.0，[arXiv:2412.21154](https://arxiv.org/abs/2412.21154)）：底层"language agent gym"，`pip install fhaviary`，提供 GSM8K/HotpotQA/LabBench/Jupyter 等环境抽象。
- **优势/劣势**：Nature 级验证闭环、分工清晰、宽松许可；但现版本运行需 **EDISON_API_KEY**（绑定 Edison 平台，本地完全复现受限）、生物医学专用、成本未公开。
- **对系统的影响**：Python 库；**Aviary 的"环境 gym + agent"抽象与 Jupyter 执行沙箱对 Polynoia 实验执行层极具参考价值**；Robin 的 Crow/Falcon/Finch 分工可直接映射到文献管理员/综述/实验分析师角色。

### 2.10 Kosmos（Edison Scientific）——长程自主 + world model（闭源）

[2025-11-05 公告](https://edisonscientific.com/news/announcing-kosmos)、[arXiv:2511.02824](https://arxiv.org/abs/2511.02824)；**闭源商业平台**，约 **$200/次运行**；第三方开源仿制 [jimmc414/Kosmos](https://github.com/jimmc414/Kosmos)（非官方）。

- **解决什么问题**：**数据驱动发现**——给定开放目标 + 数据集，自主完成文献调研、数据分析、假设迭代，产出可审计发现报告。
- **怎么实现的**：核心创新是**结构化 world model（持久共享记忆）**，在数据分析 agent 与文献检索 agent 间同步状态，支撑长程一致性；单次运行最长 **12 小时、200+ agent 循环、执行约 4.2 万行代码、阅读约 1500 篇论文**；底层 Claude Sonnet 4/4.5，Jupyter 执行；7 项发现中 3 项复现已知结论、4 项新发现，报告语句准确率 **79.4%**，官方称约相当于专家 6 个月工作量（宣传口径存疑）。
- **优势/劣势**：长程自主性与可追溯性代表 2025 年底最高水平；闭源、$200/次、~20% 陈述错误率。
- **对系统的影响**：仅平台使用；**world model/结构化记忆是 Polynoia 长任务科研会话状态管理的最佳参考**（对应"持久工作记忆"卖点的科研化升级）。

### 2.11 中国系统：Intern-S1 系列 / SciMaster / X-Master

- **Intern-S1 / Intern-S1-Pro**（上海 AI Lab）：Intern-S1（2025-07 WAIC 开源，**241B MoE 科学多模态模型**，2.5T+ 科学 token，跨模态解析化学分子式/蛋白质序列/地震波，**Apache-2.0**，[HF](https://huggingface.co/Internlm/Intern-S1)、[arXiv:2508.15763](https://arxiv.org/abs/2508.15763)）；Intern-S1-Pro（2026-02 开源，**1T 总参/22B 激活**，MMLU-Pro 86.6，Apache-2.0，[官方新闻](https://www.shlab.org.cn/news/5444227)）。配套平台 **Intern-Discovery / 书生·端砚**（[discovery.intern-ai.org.cn](https://discovery.intern-ai.org.cn/app)）。定位科学基座模型 + 平台，非端到端写论文系统。**对系统的影响**：可作私有化科研推理引擎（Apache-2.0），但 241B/1T 需大算力，笔记本不友好（蒸馏小版本待核实）。
- **SciMaster**（上交大 + 上海算法创新研究院 + 深势科技，2025-07 WAIC）：依托 Innovator 科学基座模型，覆盖"搜读算做写"全链条、支持干湿闭环与课题组私有数据（[新华网](http://www.news.cn/tech/20250727/251358b6d3c3404eb17f7d614c68fa54/c.html)）；产品邀请制内测。开源部分 **X-Master**（[仓库](https://github.com/sjtu-sai-agents/X-Master)约 325★，**无许可证**，12 commits）：工具增强推理 agent，"Code as Interaction Language"，HLE 32.1%（发布时开源 SOTA），[arXiv:2507.05241](https://arxiv.org/html/2507.05241v2)。**对系统的影响**：产品闭源不可集成；X-Master 无许可证只宜借鉴思想。

### 2.12 板块对比表

| 系统 | 自动化程度 | 覆盖环节 | 模型依赖 | 成本（公开数据） | 许可证 | 活跃度（2026-11） |
|---|---|---|---|---|---|---|
| AI-Scientist v1/v2 | 全自动 | idea→查新→实验→写作→评审 | GPT-4o/Claude 3.5/o3-mini | ~$15–25/篇 | 自定义（须披露） | 低频维护，Nature 背书 |
| AI-Scientist v3 | 全自动+人机共发现 | 同上（编码 agent 执行） | Claude Code/Codex/Gemini CLI | 未公开（随时长扩展） | Apache-2.0 | 2026-10 新发布，活跃 |
| Agent Laboratory | 全自动/co-pilot | 文献→实验→报告 | o1/o3-mini/gpt-4o/DS-v3 | $2.33–13.10/篇 | MIT | 放缓（2025-08） |
| AgentRxiv | 全自动协作 | 成果共享累积 | 同上 | 同上 | MIT | 概念验证 |
| AI-Researcher | 全自动 | 文献→idea→实验→写作 | Claude/GPT/DS/OpenRouter | 未公开 | **无（待核实）** | NeurIPS Spotlight；放缓 |
| CycleResearcher/Reviewer | 全自动（不跑实验） | 写作↔评审闭环 | 自研 12B–123B | 本地算力 | 代码 Apache/权重自定义 | 2026-03 有更新 |
| ResearchAgent | 半自动（仅 idea） | idea+多评审迭代 | GPT-4 | 未公开 | 无 | 停更 |
| SciAgents | 半自动（仅假设） | 假设/研究提案 | GPT-4o（AG2） | 未公开 | Apache-2.0 | 停更（2025-05） |
| Zochi / Carl | 全自动 | idea→实验→写作→投稿 | 未公开 | 未公开 | 闭源（artifact MIT） | 商业运营 |
| Google co-scientist | 人机协作 | 假设生成/排序/演化 | Gemini 2.0+ | 申请制 | 闭源 | 2026-05 更新 |
| Robin / Aviary | 全自动 dry-lab | 假设→数据分析 | o4-mini + Claude 3.7 | 未公开 | Apache-2.0 | Nature 2026；需 EDISON key |
| Kosmos | 全自动长程 | 文献+数据→发现报告 | Claude Sonnet 4/4.5 | ~$200/次（12h） | 闭源 | 商业运营 |
| Intern-S1/Pro | 基座模型+平台 | 科学推理/多模态解析 | 自研开源权重 | 本地大算力 | Apache-2.0 | 活跃 |
| SciMaster/X-Master | 人机协作全链条 | 搜读算做写 | Innovator/DS-R1/o3-mini | 未公开 | 产品闭源；X-Master 无 | 内测中 |

**板块结论**：① 可直接借鉴/集成——v3、AgentLab/AgentRxiv、Aviary、SciAgents（宽松许可、Python+API key 形态）；② 需先澄清许可——AI-Researcher、X-Master、ResearchAgent；③ 不可本地集成但可复刻机制——co-scientist（Elo 锦标赛）、Kosmos（world model）；④ 实验执行层两个现成参考：Robin/Aviary 的 Jupyter 沙箱、AI-Researcher 的 Docker 沙箱。

---

## 3. 文献检索、阅读、管理与综述生成

> 科研工作台的地基板块。核心分歧点：**引用可靠性**（URL 级 vs snippet 级 vs 证据块级）与**全文获取能力**（OA 链路 + PDF 解析质量）。

### 3.1 GPT Researcher——工程最成熟的通用深研引擎

[仓库](https://github.com/assafelovic/gpt-researcher)，Assaf Elovic，**Apache-2.0**（LICENSE 核实，早期资料曾误写 MIT），约 30.6k★，最近 push 2026-11-09，非常活跃。

- **解决什么问题**：对任意主题自动生成带引用的深度研究报告，支持 web 与本地文档两种模式。
- **怎么实现的**：**planner-executor 架构**——planner 拆解研究问题，executor 并行检索/阅读，聚合写报告；Deep Research 模式用 LangGraph 多 agent 按 depth×breadth 递归展开。检索层内置 **17 种 retriever**（源码核实）：tavily（默认）、google、bing、duckduckgo、searx、serper、serpapi、searchapi、exa、bocha、**arxiv、semantic_scholar、pubmed_central**、custom、**mcp** 等。本地文档经 `DOC_PATH` + LangChain loaders 做 RAG。模型默认 OpenAI，可换任意 LiteLLM 提供商（含 Ollama 本地）。
- **优势**：检索源广、工程成熟、报告类型多（research/resource/outline/custom）、提供 MCP 接口。
- **劣势/风险**：引用为行内 URL 标注，**无证据块级溯源**；网页源质量参差；学术严谨性弱于 PaperQA2；付费墙全文拿不到；deep 模式 token 成本高。
- **对系统的影响**：pip/Docker/FastAPI server + NextJS 前端；需 OPENAI_API_KEY + TAVILY_API_KEY（或其他检索 key）。与 Polynoia 兼容度高：可作 MCP 工具/skill 接入；**其 retriever 抽象（尤其多源可插拔 + MCP retriever）值得直接借鉴**；本地 RAG 部分与自研重叠，不必整体引入。

### 3.2 STORM / Co-STORM——长文结构之王，但维护放缓

[仓库](https://github.com/stanford-oval/storm)，Stanford OVAL（Monica Lam 组），**MIT**，约 31.9k★，v1.1.0；**最近 push 2025-09-30，此后约 14 个月无提交**。[在线 demo](https://storm.genie.stanford.edu/)。

- **解决什么问题**：从零生成维基百科式带引用长文。STORM（NAACL 2024）自动写作；Co-STORM（EMNLP 2024 demo）人机协同 discourse + 动态 mind map。
- **怎么实现的**：**perspective-guided question asking**（模拟多视角专家向"主题专家"提问，答案 grounded 于检索）→ 生成 outline → 逐节写作 → 汇总引用。基于 dspy + litellm；检索模块 YouRM/Bing/Google/Serper/DuckDuckGo；**VectorRM 知识库模式**支持本地文档向量检索（可离线）。
- **优势**：长文结构与多视角覆盖同类最佳之一；VectorRM 可本地化。
- **劣势/风险**：检索以网页为主、无 PDF 解析管线、学术全文能力弱；引用溯源到 snippet 而非全文证据块；维护放缓是引入风险。
- **对系统的影响**：Python 库（STORMWikiRunner），需搜索引擎 key + LLM key。**适合把"多视角提问→outline→分节写作"抽成 Polynoia 综述 skill，而非整体引入**。

### 3.3 PaperQA2（paper-qa）——引用可靠性的开源天花板

[仓库](https://github.com/Future-House/paper-qa)，FutureHouse，**Apache-2.0**，约 10.8k★，Python 3.11+，2025-12 起 CalVer 版本，持续活跃。[论文](https://arxiv.org/html/2409.13740v1)报告在 LitQA2 上精度**匹配或超越人类专家**，摘要写作与矛盾检测同样领先；前身 WikiCrow 曾自动撰写基因维基条目。

- **解决什么问题**：高精度文献问答与综合（"问文献库"而非"生成综述"）。
- **怎么实现的**：agentic RAG 四步——① search（工具调用 Crossref/Semantic Scholar/arXiv/PubMed/Unpaywall 找论文）→ ② gather evidence（分块检索）→ ③ **RCS（re-ranking + contextual summarization）**：对每个 chunk 生成带相关性评分的证据摘要 → ④ 基于证据生成带引用答案，可迭代多轮检索。**引用落到具体论文 chunk**，可溯源性开源最强。PDF 解析可插拔：默认 PyMuPDF，可选 Docling、Nemotron Parse、GROBID、PaperMage。模型经 LiteLLM 全支持，embedding 可 OpenAI 或本地。CLI：`pqa ask/search/index`。（wiki 模式现状待核实。）
- **优势**：证据级引用 + 矛盾检测；可完全本地化（本地 PDF 目录 + 本地 embedding + Ollama）。
- **劣势/风险**：每题多次 LLM 调用，成本高、速度慢；全文仍依赖 OA（Unpaywall/S2 openAccessPdf），付费墙论文只有摘要。
- **对系统的影响**：`pip install paper-qa`，纯 Python。**与 Polynoia 本地文献 RAG 兼容性最高**：可直接作深读引擎，或借鉴 RCS/证据评分设计升级自研 `search_literature`——这是文献板块对 Polynoia 最有价值的一条改造路径。

### 3.4 自动综述三件套：AutoSurvey / SurveyForge / LitLLM（+SurveyX）

| 项目 | 基本信息 | Pipeline | 特点与局限 |
|---|---|---|---|
| **AutoSurvey**（NeurIPS 2024） | [仓库](https://github.com/AutoSurveys/AutoSurvey)，MIT，约 480★ | arXiv 检索→LLM outline→**并行分节写作**（每节独立检索）→迭代 refinement | 快、便宜；仅 arXiv、引用可靠性一般。后继 [IterSurvey](https://github.com/HancCui/IterSurvey_Autosurveyv2) 引入人机迭代 |
| **SurveyForge**（ACL 2025，InternScience） | [仓库](https://github.com/InternScience/SurveyForge)，约 334★，**许可证未声明（待核实）**，2025-06 后更新少 | **outline heuristics**（从真实综述学大纲模式）+ **SARG**（scholar agent 检索、memory-driven 生成）+ SurveyBench 评估 | 结构与引用质量优于 AutoSurvey；许可不明 |
| **LitLLM**（ServiceNow + Mila，TMLR 2025） | [仓库](https://github.com/litllm/litllm)，Apache-2.0，约 52★ | 关键词提取→**混合检索（BM25+dense）**→**LLM attribution re-ranking**→sentence-plan 控制生成 | **句级归因**最细；结论：LLM 综述仍逊于人工，归因是关键瓶颈 |
| **SurveyX**（IAAR-Shanghai） | [仓库](https://github.com/IAAR-Shanghai/SurveyX)，有在线 demo | 属性化大纲 + RAG | 补充参考 |

- **对系统的影响**：三者均为研究代码、工程成熟度低，**适合借鉴 pipeline 而非直接集成**。组合建议：STORM 的多视角 outline + AutoSurvey 的并行写作 + LitLLM 的句级归因 = Polynoia 综述 skill 的骨架。

### 3.5 gpt_academic / ChatPaper——中文社区流行，但不宜内嵌

- **gpt_academic**（binary-husky）：[仓库](https://github.com/binary-husky/gpt_academic)，**GPL-3.0**（API 核实），约 71.7k★，最近 push 2026-01-25，节奏放缓。Gradio Web UI + 模块化函数插件：论文润色/翻译/阅读（PyMuPDF）、arXiv 阅读、代码剖析、LaTeX；支持 GPT/GLM/千问与 OpenAI 兼容本地接口。**优势**：中文生态最全、开箱即用。**劣势**：**GPL 传染**（商业闭源集成需谨慎）、UI 中心而非 API 中心、无系统 RAG 与引用溯源。
- **ChatPaper**（kaixindelele）：[仓库](https://github.com/kaixindelele/ChatPaper)，约 20k★，**无标准 LICENSE（NOASSERTION，待核实）**，核心设计停留 2023。arXiv 检索→下载 PDF→pdfminer/scipdf 解析→ChatGPT 结构化总结；扩展 ChatReview/ChatResponse。总结式而非证据式，幻觉风险较高。
- **对系统的影响**：两者是独立应用形态，不宜内嵌；**可借鉴其润色/审稿 prompt 做成 skills**（注意 GPL 代码不可抄入闭源产品）。

### 3.6 Zotero 生态——接入用户存量文献库的桥梁

- **Zotero 本体**：免费、AGPL、local-first（本地 SQLite）。**Zotero 8 已于 2026-01-22 发布**，[改用 6–10 周快速发布节奏](https://www.zotero.org/blog/a-faster-release-cycle-for-zotero/)，Zotero 9 beta 已出现——插件适配节奏是生态风险。
- **Awesome GPT**（[MuiseDestiny/zotero-gpt](https://github.com/MuiseDestiny/zotero-gpt)）：约 7.5k★，AGPL-3.0，TypeScript；文献全文问答（AskPDF）、选中文本问答、翻译、笔记整理；可配任意 OpenAI 兼容端点（含本地模型）；2026-10 仍有 release，兼容 Zotero 7/8。
- **PDF Translate**（[windingwind/zotero-pdf-translate](https://github.com/windingwind/zotero-pdf-translate)）：约 12.3k★，AGPL-3.0，划词翻译，20+ 翻译服务。
- **zotero-mcp**（[54yyyu/zotero-mcp](https://github.com/54yyyu/zotero-mcp)）：约 5.9k★，**MIT**，Python MCP server；本地模式（Zotero 客户端运行，走 local API，免 key）或 Web API 模式（需 key）；语义搜索（OpenAI/Gemini/**Ollama** embedding + ChromaDB）、PDF 全文提取、注释读写；`uv tool install zotero-mcp-server`。
- **对系统的影响**：**zotero-mcp 是 Polynoia 接入用户存量文献库的最佳桥梁**（MIT、Python、MCP 原生，与现有架构直接兼容）；AGPL 插件不宜打包进产品；Qoder 市场另有官方 Zotero 连接器（见 §7.4）。

### 3.7 开源 NotebookLM 替代：Open Notebook / SurfSense

- **Open Notebook**（[lfnovo/open-notebook](https://github.com/lfnovo/open-notebook)）：约 26.4k★，MIT，活跃。自托管 NotebookLM：多笔记本、源管理（PDF/网页/文本）、带引用聊天、笔记、**播客生成（1–4 说话人、多 TTS）**、REST API。技术栈 **FastAPI + Next.js + SurrealDB + Esperanto 多模型抽象**（20+ 提供商含 Ollama），Docker Compose 部署。**与 Polynoia 技术栈几乎同构，参考价值最高**；劣势是无学术检索源集成、综述生成弱。
- **SurfSense**（[MODSetter/SurfSense](https://github.com/MODSetter/SurfSense)）：约 16.9k★，Apache-2.0。2025 年为自托管 web 应用（FastAPI+Next.js+pgvector、50+ 连接器、hybrid search+reranking、LiteLLM）；**2026 年转向 air-gapped 桌面应用**（无账号无云、本地模型 Qwen/Gemma、11 种搜索插件、播客、文档编辑）。产品形态变动大，学术文献非核心；local-first 多源 RAG 架构可参考。
- **商业对照**：NotebookLM **2026-07-16 更名 Gemini Notebook**（[公告](https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/)），源 grounded 问答 + 播客/视频概览 + Deep Research + Data Tables；免费 100 笔记本/每本 50 源；不能本地部署——正是开源替代的切入点。

### 3.8 其他值得注意的项目

- **alphaXiv OpenResearch**（[仓库](https://github.com/alphaXiv/OpenResearch)，约 8.1k★，MIT）：**local-first 科研 harness，把 Claude Code/Codex/Cursor 等 coding agent 接入 alphaXiv/bioRxiv/PubMed 文献 grounding**，桌面 + CLI 安装、SQL 实验记忆——**与 Polynoia 理念最接近的对标项目，建议重点跟踪**。alphaXiv 主站（arXiv 讨论 + AI 博客）闭源；社区复刻 [alphaxiv-open](https://github.com/AsyncFuncAI/alphaxiv-open)（FastAPI + markitdown）。
- **Ai2 Asta**（2025-08，[博客](https://allenai.org/blog/asta)）：科研助手（ScholarQA 血统、基于 S2）+ Paper Finder + [AstaBench](https://github.com/allenai/asta-bench)（11 个 benchmark、2400+ 题）；开源组件含 agent-baselines、[asta-plugins](https://github.com/allenai/asta-plugins)（Docker）。评测体系参考价值高。
- **papermill**（[nteract/papermill](https://github.com/nteract/papermill)，约 6.4k★，Apache-2.0）：参数化执行 Jupyter notebook（源于 Netflix），可复现科研流水线基建，非 LLM 工具；Polynoia 可用于实验 notebook 自动化。
- **引文网络探索**：[Local Citation Network](https://localcitationnetwork.github.io/)（开源 web app，OpenAlex/S2/Crossref/OpenCitations 前向/后向引文探索，纯前端可本地跑）、[Citation Gecko](https://github.com/CitationGecko)（维护待核实）、Open Knowledge Maps（BASE 数据）。ResearchRabbit/Litmaps 无完全等价开源物（Litmaps 已推官方 beta MCP，见 §6）。
- **scite 开源替代**：无等价物；可用 S2 citation intents（background/method/result comparison）+ [OpenCitations](https://opencitations.net/)（CC0）近似搭建。scite 本体 2026-02 推出官方 [Scite MCP](https://www.researchsolutions.com/resources/press-releases/research-solutions-launches-scite-mcp-connecting-chatgpt-claude-and-other-ai-tools-to-scientific-literature)。

### 3.9 学术数据 API 底座（2026-11 现行口径）

| API | 覆盖 | 免费/key | 速率限制 | 全文能力 |
|---|---|---|---|---|
| [Semantic Scholar](https://www.semanticscholar.org/product/api) | 2.14 亿论文 | 免费，key 申请制 | 无 key 共享池 100 次/5 分钟；有 key：search/batch/recommendations **1 rps**、其余 10 rps | openAccessPdf 字段给 OA PDF；另有 S2AG/S2ORC/SPECTER 数据集与推荐 API |
| [OpenAlex](https://blog.openalex.org/openalex-api-new-features-and-usage-based-pricing/) | 2.4 亿+ works，数据 CC0 | **2026-02 起 key+按量计费**：免费 key $1/天额度（约 10 万 credits/天），无 key $0.10/天 | 上限 100 rps；旧 polite pool 政策已被取代 | OA location 链接；全量快照仍免费 |
| [arXiv](https://info.arxiv.org/help/api/index.html) | 全部 arXiv 预印本 | 免费无需 key | **1 请求/3 秒** | Atom XML 元数据；PDF 直接下载，bulk 走 S3 |
| [CORE](https://core.ac.uk/services/api) | 1.6 万+ 仓储聚合（官网称 4.52 亿+ 条记录，全文为子集，待核实） | 免费 key 注册 | 免费档约 1–10 请求/10 秒（按层级） | fullText 字段 + PDF 下载端点，OA 全文最佳来源之一 |
| [Unpaywall](https://unpaywall.org/products/api) | DOI→合法 OA 副本定位 | 免费，**必须带 email** | 10 万次/天 | best_oa_location PDF URL；全库快照可下载 |
| [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) | 亿级 DOI 元数据 | 免费无需 key，polite pool 带 mailto | **2025-12-01 新规**：public 单记录 5 rps/列表 1 rps；polite 单记录 10 rps/列表 3 rps（[公告](https://www.crossref.org/blog/announcing-changes-to-rest-api-rate-limits/)） | 只给全文链接（TDM），不托管全文 |
| [PubMed E-utilities](https://www.ncbi.nlm.nih.gov/books/NBK25497/) | 3700 万+ 生物医学引文 | 免费，NCBI key 可选 | 无 key 3 rps，有 key 10 rps | efetch 可取 PMC OA 全文 XML |
| [Europe PMC](https://europepmc.org/RestfulWebService) | 4600 万+ 摘要、1000 万+ 全文（约 650 万 OA 可复用） | 免费无需 key | 未公布硬性限流（待核实） | REST 直接返回 OA 全文 XML + Annotations API（文本挖掘实体） |

**对系统的影响**：local-first 架构必须内置**限流、缓存、快照兜底**；推荐底座组合 = S2/OpenAlex 检索 + Unpaywall 定位 + CORE/Europe PMC 兜底 + 本地可插拔解析（PyMuPDF→Docling/GROBID）。

### 3.10 商业产品对照（简评）

- **Elicit**（[elicit.com](https://elicit.com/)）：1.38 亿论文 + 54.5 万临床试验（OpenAlex+S2 索引）。系统综述工作流标杆：检索→筛选→结构化数据提取→报告，另有 Research Agent。Basic 免费，Pro $49/月，Scale $229/月；API 申请制。贵且闭源，全文仍依赖 OA。
- **Consensus**（[consensus.app](https://consensus.app/search/)）：2.2 亿+ 同行评审论文；"consensus meter"聚合支持/反对/混合证据；免费 25 次 Pro 搜索/月，Premium 约 $8.99–9.99/月。适合实证问题快速证据聚合，不适合深度综述。
- **Undermind**（[undermind.ai](https://www.undermind.ai/)）：深度检索 agent，迭代改写查询、阅读全文与图表、0–3 分相关性打分，小众主题召回显著优于关键词检索。免费约 5 次/月，Pro 约 $16/月（2025 评测，现价待核实）。"检索深度"对照标杆。
- **SciSpace**（[scispace.com](https://scispace.com/)）：2.8 亿+ 论文；Deep Review/Literature Review agent、Copilot PDF 问答、写作引用工具；约 $12–20/月（待核实）。大而全，第三方评测提示引用准确性有幻觉风险。
- **scite**（[scite.ai](https://scite.ai/)）：Smart Citations（supporting/contrasting/mentioning），2.5 亿+ 论文；Premium 约 $20/月；2026-02 推出官方 MCP。引用可靠性验证独一份，无开源等价物。

### 3.11 板块对比表与结论

| 工具 | 检索源 | 全文能力 | 引用可靠性 | 综述质量 | 本地化 | 许可证 |
|---|---|---|---|---|---|---|
| GPT Researcher | web+arXiv/S2/PMC+MCP | 弱（loaders） | 中（URL 级） | 中 | 高（Ollama+本地文档） | Apache-2.0 |
| STORM | web 搜索引擎/VectorRM | 弱 | 中（snippet 级） | 高（结构） | 中-高 | MIT |
| PaperQA2 | S2/Crossref/arXiv/PubMed | 强（OA+可插拔解析） | **高（证据块级）** | 高（问答/综合） | **高** | Apache-2.0 |
| AutoSurvey | arXiv | 摘要为主 | 中 | 中 | 中 | MIT |
| SurveyForge | scholar agent | 摘要为主 | 中-高 | 高 | 中 | 未声明（待核实） |
| LitLLM | S2/arXiv 混合检索 | 摘要为主 | 高（句级归因） | 中 | 中 | Apache-2.0 |
| gpt_academic | 无系统检索 | PDF 解析 | 低 | 低（润色为主） | 高 | GPL-3.0 |
| ChatPaper | arXiv | PDF 解析 | 低 | 低（总结式） | 中 | 非标准（待核实） |
| Zotero+zotero-mcp | 用户库+语义搜索 | 强（本地 PDF） | 高（库内溯源） | 无 | **高** | MIT（mcp） |
| Open Notebook | 用户上传源 | 中 | 中-高 | 中 | **高** | MIT |
| SurfSense | 本地文件+搜索插件 | 中 | 中 | 中 | **高（air-gapped）** | Apache-2.0 |

**板块结论**：① 引用可靠性是分水岭——Polynoia 本地 RAG 应采用**证据块 + 评分 + 溯源**设计（PaperQA2 RCS），而非简单 top-k 拼接；② 全文获取是共同瓶颈，OA 链路 + 解析质量决定上限；③ 2026 API 格局剧变，限流/缓存/快照必须内置；④ MCP 已成文献工具标准接口，zotero-mcp 可直接复用；⑤ 综述生成**借 pipeline 不借产品**（研究代码工程成熟度低、许可证受限）；⑥ alphaXiv OpenResearch 是理念最接近的对标项目。

---

## 4. 实验执行与数据分析 Agent

> 把科研想法变成可运行实验、跑通 ML 流水线、分析数据。总体格局：以 MLE-bench 为事实标准竞技场，2024→2026 奖牌率从 ~17% 卷到 60%+；技术路线收敛为 **CodeAct（代码即动作）+ 树搜索/进化式迭代 + 经验积累**；生态剧烈洗牌（TaskWeaver、MLGym 归档，AutoGen 维护模式）。

### 4.1 AIDE（WecoAI）——解空间树搜索的经典实现

[仓库](https://github.com/WecoAI/aideml)，**MIT**，约 1.6k★，持续维护；[论文 arXiv:2502.13138](https://arxiv.org/abs/2502.13138)；商业版 [Weco](https://www.weco.ai/)（主打 autoresearch CLI+平台）。

- **解决什么问题**：ML 工程/Kaggle 类任务的自动化求解。
- **怎么实现的**：把 ML 工程建模为**代码空间中的优化问题**，LLM 引导的**解空间树搜索**：每个节点是一份完整可运行方案脚本，三类算子 **draft（起草）/ debug（修错）/ improve（改进）**，按验证分数贪心选择扩展节点并回溯最优解，而非单链 ReAct。支持 OpenAI/Anthropic/Gemini/Ollama。
- **成绩**：MLE-bench 上 o1-preview+AIDE 奖牌率 16.9%（论文口径；[排行榜](https://www.mlebench.com/)列 17.1%），约为 OpenHands 的 4 倍；GPT-4o 8.6%、Claude-3.5-Sonnet 7.6%（2024）。
- **优势**：搜索策略简单高效、被 MLE-bench 官方选为参考 scaffold、MIT 可商用。
- **劣势/风险**：生成脚本**默认本地 Python 直接执行，无内建强沙箱**；长任务 token 成本高；贪心搜索易局部最优、对验证集过拟合。
- **对系统的影响**：`pip install aide`，CLI 或 Docker；只需 LLM key，Kaggle 级任务需 GPU。**与 Polynoia 互补**：可包成 MCP 工具/skill 在独立 worktree 内跑"实验优化循环"，由 Claude Code 负责上层编排；**draft/debug/improve 算子设计可直接借鉴为实验迭代策略**。

### 4.2 MLE-bench（OpenAI）与 MLE-agent（MLSysOps）——两个不同项目

- **MLE-bench**：[仓库](https://github.com/openai/mle-bench)，约 1.8k★，LICENSE 存在（SPDX 待核实，一般记 MIT）；[arXiv:2410.07095](https://arxiv.org/abs/2410.07095)，ICLR 2025。75 个 Kaggle 竞赛（Lite 子集 22 个），按 Kaggle 奖牌线判分；每环境 Docker 镜像 `mlebench-env`，建议 24GB A10 GPU；禁止人工干预，含抄袭/污染检测。**重要动态：2026-04-24 起暂停接受新排行榜提交**（官方改进公平性流程）。[排行榜](https://www.mlebench.com/)最新头部：Famou-Agent 2.0（Gemini-3-Pro-Preview）64.4%（2026-02）、AIBuildAI（Claude-Opus-4.6）63.1%、CAIR MARS+ 62.7%、MLEvolve 61.3%、ML-Master 2.0（DeepSeek-V3.2-Speciale）56.4%、R&D-Agent（GPT-5）35.1%、AIRA-dojo（o3）31.6%。**对 Polynoia 是评测基础设施而非竞品**：Lite 子集可做实验流水线回归评测（需 GPU 与数天级跑批成本）。
- **MLE-agent**：[仓库](https://github.com/MLSysOps/MLE-agent)，MIT，约 1.6k★，pip CLI。"ML 工程师结对助手"：自动 baseline、Kaggle 模式、arXiv/PapersWithCode 检索、planner 规划；本地执行（隔离细节待核实），2025 年后更新放缓（待核实）。与 Polynoia 的 CLI+worktree 形态高度重叠，**可替代而非必需**。

### 4.3 DS-Agent——案例推理（CBR）先驱，成本范式开创者

[仓库](https://github.com/guosyjlu/DS-Agent)，约 246★，**未标注许可证（待核实）**，最后提交 2024-03，维护停滞；ICML 2024（[arXiv:2402.17453](https://arxiv.org/abs/2402.17453)）。

- **怎么实现的**：CBR 四步 **retrieve–reuse–revise–retain**。开发阶段用 GPT-4 从 Kaggle 高分方案采集/修订专家案例入库；部署阶段换 GPT-3.5 检索相似案例改造执行，**单任务成本从 ~$1.60 降至 ~$0.13**，一次通过率提升 36%。评测跑在 MLAgentBench 上，本地 Python/bash 执行。
- **优势/劣势**：证明"贵模型攒经验、便宜模型用经验"的成本范式，是今天 skill/记忆积累路线的先驱；案例库限于 Kaggle 表格任务、泛化弱、无沙箱、代码陈旧。
- **对系统的影响**：**把 CBR 案例库思想吸收进 experiment-data skill 与项目记忆**，而非引入其代码。

### 4.4 AutoKaggle——阶段门禁 + 单元测试的可靠性范式

[仓库](https://github.com/multimodal-art-projection/AutoKaggle)（M-A-P），Apache-2.0，322★，论文代码库、更新少；[arXiv:2410.20424](https://arxiv.org/abs/2410.20424)。

- **怎么实现的**：**五 agent 分工**——Reader/Planner/Developer/**Reviewer**/Summarizer（无独立 debugger，调试由 Developer 迭代 debugging+单元测试承担），六阶段竞赛工作流 + 手工 ML 工具库 + 单元测试验证。8 个 Kaggle 竞赛上 GPT-4o 综合得分 0.82、有效提交率 0.85。本地执行，无强沙箱。
- **优势/劣势**：阶段化 SOP+工具库+单测显著提升可靠性；流水线刚性、面向表格竞赛、维护弱。
- **对系统的影响**：**"阶段门禁+单元测试"模式适合移植为 Polynoia 实验 skill 的质检步骤**。

### 4.5 MetaGPT Data Interpreter（+SELA）——动态规划图

[MetaGPT 仓库](https://github.com/FoundationAgents/MetaGPT)（原 geekan/MetaGPT），MIT，约 71.3k★，团队重心转向商业产品 MGX；Data Interpreter [arXiv:2402.18679](https://arxiv.org/abs/2402.18679)，ACL 2025 Findings。

- **怎么实现的**：**动态分层规划图（DAG）**——任务分解为节点图，随执行反馈动态增删节点（区别于静态 SOP）；可编程工具集成（动态生成/组合工具代码）；逻辑一致性校验纠错。本地 Python 进程执行，无内建强沙箱。成绩：InfiAgent-DABench 94.9%、开放式 ML 任务完成率 ~97%（2024，GPT-4 系）。同门 **SELA**（[arXiv:2410.17238](https://arxiv.org/abs/2410.17238)，代码在 MetaGPT examples/sela）把 **MCTS** 用于 AutoML 流水线配置空间搜索，20 数据集上优于 FLAML/AutoGluon。
- **优势/劣势**：动态图规划对开放式数据分析鲁棒、生态大、MIT；框架重、抽象多、执行安全自理、benchmark 以 2024 模型为主。
- **对系统的影响**：可作数据分析层可选引擎，或借鉴"计划图+节点级验证"设计 experiment-data 流水线；**不建议作新依赖**（维护放缓）。

### 4.6 TaskWeaver（Microsoft）——已归档，仅设计参考

[仓库](https://github.com/microsoft/TaskWeaver)，MIT，约 6.2k★，**2026-03 归档**（最后提交 2026-03-23）；[arXiv:2311.17541](https://arxiv.org/pdf/2311.17541)。code-first 数据分析框架：Planner 分解→Code Interpreter 生成调用 **Plugin** 的 Python，**有状态执行**（类 Jupyter kernel，DataFrame 跨轮保留），plugin+示例做领域适配。**架构（插件化+状态保持+代码优先）仍是优秀参考，但已停止维护，不建议新项目采用**；微软后继为 Agent Framework。

### 4.7 OpenHands（原 OpenDevin）——通用 SWE 巨头，科研需外加编排

[仓库](https://github.com/OpenHands/openhands)，All-Hands AI，MIT，约 93.3k★，极活跃（v1.39.0、Agent Canvas、CLI/Cloud/SDK 多形态，[官网](https://www.openhands.dev/)）。

- **怎么实现的**：**CodeAct 架构**——可执行 Python/bash 统一动作空间 + IPython/浏览器/文件编辑工具。2025-11 发布 **V1 Software Agent SDK**（[arXiv:2511.03690](https://arxiv.org/html/2511.03690v1)）：事件溯源状态、可组合工具、workspace 抽象，**运行时支持 Docker（默认）/本地进程/远程沙箱**。成绩：SWE-bench Verified 72.8%（Claude Sonnet 4.5）、GAIA 67.9%（SDK 论文）。
- **科研实验能力**：能写/跑实验脚本、装依赖、浏览文献网页，是 MLE-bench 官方 baseline——但 **GPT-4o 下奖牌率仅 4.9%**（2024），说明通用 SWE agent 缺少 ML 专用搜索策略时远逊于 AIDE 类专用 scaffold。
- **优势/劣势**：沙箱运行时成熟、模型无关、MIT、社区最大；自主执行安全面大、token 成本高。
- **对系统的影响**：与 Polynoia 的 Claude Code/Codex CLI 定位重叠（**属替代选项**）；更现实的用法是**借鉴/复用其 SDK 的 runtime 与 workspace 抽象加固执行隔离**，而非整体替换。

### 4.8 SWE-agent / mini-swe-agent——ACI 设计原则

[仓库](https://github.com/SWE-agent/SWE-agent)，Princeton，MIT，约 20.8k★；NeurIPS 2024（[arXiv:2405.15793](https://arxiv.org/abs/2405.15793)）。核心贡献 **ACI（agent-computer interface）**：为 LLM 定制的文件查看/编辑/搜索接口（行窗、lint 门禁）比裸 bash 显著提升成功率；每任务 Docker 沙箱。官方现主推 **[mini-swe-agent](https://github.com/swe-agent/mini-swe-agent)**：约 100 行、bash-only，SWE-bench Verified >74%（Claude 系），证明"强模型+极简接口"即可。**对 Polynoia：ACI 的"小接口+即时反馈+防呆校验"原则适用于设计 MCP 工具**；本身是 SWE 而非实验 agent，互补性低。

### 4.9 实验环境：MLGym→AIRA-dojo（Meta）与 MLAgentBench（斯坦福）

- **MLGym**：[仓库](https://github.com/facebookresearch/MLGym)，**CC-BY-NC 4.0（非商用）**，约 625★，**2026-10-01 归档**。首个 Gym 式 AI 研究 agent 框架（agent 与环境解耦），13 个开放式任务；[论文](https://arxiv.org/abs/2502.14499)结论：前沿模型能改进 baseline，但难产生真正新颖的研究想法。后继 **[AIRA-dojo](https://github.com/facebookresearch/aira-dojo/)**（179★，CC-BY-NC）：算子（draft/debug/improve）×搜索策略（greedy/MCTS/进化）×评分器的组合框架，MLE-bench o3 31.6%（[arXiv:2507.02554](https://arxiv.org/html/2507.02554v1)）；另有 [AIRS-Bench](https://github.com/facebookresearch/airs-bench)。**非商用许可对参赛/商业产品是硬约束，只宜参考设计**。
- **MLAgentBench**：[仓库](https://github.com/snap-stanford/MLAgentBench)，斯坦福，MIT，约 360★；[arXiv:2310.03302](https://arxiv.org/abs/2310.03302)。13 个端到端 ML 实验任务（CIFAR-10、ogbn-arxiv 等），给数据集+starter 代码自主改进；最佳 Claude 3 Opus 平均成功率 37.5%；主要失败模式是长程规划差与幻觉。维护放缓，适合轻量内部评测。

### 4.10 理论基础与轻量工具

- **CodeAct 论文**（[arXiv:2402.01030](https://arxiv.org/abs/2402.01030)，ICML 2024，UIUC Xingyao Wang 等）：可执行 Python 统一动作空间，M3ToolEval 上比 JSON/文本动作成功率最高 +20%——**Polynoia 让 Claude Code 直接写代码执行而非结构化工具调用，正符合该结论**。
- **AutoGen**：[仓库](https://github.com/microsoft/autogen)，MIT，约 61.8k★，**2025-10 起维护模式**，官方后继 **Microsoft Agent Framework**（AutoGen+Semantic Kernel 合并，1.0 GA 2026-04-03，[迁移指南](https://learn.microsoft.com/en-us/agent-framework/migration-guide/from-autogen/)）；社区分叉 AG2。其 AgentChat+Docker/Jupyter 执行器曾是科研多 agent 模板常见底座，**新项目不建议再基于 AutoGen**。
- **pandas-ai**：[仓库](https://github.com/sinaptik-ai/pandas-ai)，MIT，约 23.9k★，活跃。v3 `Agent` 类对 CSV/SQL/parquet 自然语言问答，生成 pandas/SQL 代码执行，**提供 Docker 沙箱选项**；商业版 PandasAI 平台。轻量、适合"数据快问快答"补充，但历史上有提示注入→任意代码执行的安全问题，**必须沙箱化**。
- **LangChain 系**：旧 `create_pandas_dataframe_agent`（默认无沙箱）已让位于 LangChain 1.0/LangGraph + [deepagents 数据分析模板](https://docs.langchain.com/oss/python/deepagents/data-analysis)；沙箱需自接 Daytona/Modal 等。
- **商业对照**：Julius AI / Hex Magic 闭源；开源替代组合 = pandas-ai + Open Interpreter + Data Interpreter + Vanna.ai（Text-to-SQL）。

### 4.11 2025–2026 新项目（重点）

- **R&D-Agent（微软）**：[仓库](https://github.com/microsoft/RD-Agent)，约 15k★，许可证待核实（一般记 MIT），活跃。"研究假设提出→代码实现→实验运行→反馈"闭环（proposer/coder/runner），覆盖 Qlib 量化、数据科学、Kaggle、LLM 微调；LiteLLM 多模型，pip/Docker。MLE-bench：GPT-5 35.1%、o3+GPT-4.1 30.2%（2025）。**与 Polynoia 最同构的工业级项目，值得重点跟踪/借鉴**。
- **MLE-STAR（Google）**：[arXiv:2506.15692](https://arxiv.org/abs/2506.15692)。**Web 搜索检索任务 SOTA 模型**起步 + 消融定位瓶颈做**块级定向精化** + 数据泄漏检查 + 集成；MLE-bench Lite ~64%（Gemini 2.5 Pro）。未见官方开源（待核实）；**"搜索外部知识+消融调试"策略可直接写进 Polynoia skill**。
- **ML-Master（上交大）**：[仓库](https://github.com/sjtu-sai-agents/ML-Master)，[arXiv:2506.16499](https://arxiv.org/html/2506.16499v1)，许可证/star 待核实。MCTS 启发的**平衡多轨迹探索**+自适应记忆+可控推理；MLE-bench 29.3%（DeepSeek-R1，12h，2025-07 曾登顶）；2.0 达 56.4%（DeepSeek-V3.2-Speciale）。Docker+GPU。
- **MLEvolve（InternScience，上海 AI Lab 系）**：[仓库](https://github.com/InternScience/MLEvolve)，**Apache-2.0**，471★，活跃（2026-10 发布 MLExpert 35B MoE）。多 agent 协作+**渐进式蒙特卡洛图搜索**；自称 MLE-bench 榜首 65.3%（Gemini-3.1-Pro-preview，12h；排行榜收录口径 61.3%，差异待核实）。**当前最强开源 MLE 系统之一，Apache-2.0 可商用，强烈建议纳入评估**。
- **HASTE**（[arXiv:2606.30911](https://arxiv.org/html/2606.30911v2)，2026）：分层技能积累，"同类问题不重复解两次"，MLE-bench Lite 77.3%（Claude Sonnet 4.6，12h/题）——**印证经验/技能复用是 2026 年提分主杠杆，与 Polynoia 内置 skills 方向一致**。

### 4.12 板块对比表与结论

| 项目 | 任务类型 | 搜索/迭代策略 | 沙箱 | 代表成绩（模型，时间） | 许可证 | 活跃度 |
|---|---|---|---|---|---|---|
| AIDE | ML 工程/Kaggle | 解空间树搜索 draft/debug/improve | 无（自包 Docker） | MLE-bench 17.1%（o1-preview，2024） | MIT | 活跃 |
| MLE-agent | ML 工程助手 | 规划+ReAct | 本地 | — | MIT | 放缓 |
| DS-Agent | 数据科学 | CBR 检索-复用-修订 | 本地 | 一次通过率+36%（GPT-3.5，2024） | 未标注 | 停滞 |
| AutoKaggle | Kaggle 表格 | 5-agent 六阶段+单测 | 本地 | 有效提交 0.85（GPT-4o，2024） | Apache-2.0 | 低 |
| Data Interpreter | 端到端 DS | 动态分层 DAG+工具生成 | 本地进程 | DABench 94.9%（2024） | MIT | 高（母仓） |
| TaskWeaver | 数据分析 | Planner+有状态执行 | 本地/可容器化 | — | MIT | **归档 2026-03** |
| OpenHands | 通用 SWE/可跑实验 | CodeAct+SDK | Docker/本地/远程 | SWE-bench V 72.8%；MLE-bench 4.9%（GPT-4o） | MIT | 极高 |
| SWE-agent/mini | SWE | ACI；mini 纯 bash | Docker | SWE-bench V >74%（mini） | MIT | 高 |
| MLGym→AIRA-dojo | ML 研究环境 | 算子×greedy/MCTS/进化 | 容器化 | MLE-bench 31.6%（o3，2025） | CC-BY-NC | **MLGym 归档** |
| MLAgentBench | ML 实验评测 | ReAct 基线 | 本地/Docker | 37.5%（Claude 3 Opus，2024） | MIT | 放缓 |
| R&D-Agent | 研发闭环/量化/Kaggle | 假设-代码-实验-反馈 | Docker 可选 | MLE-bench 35.1%（GPT-5，2025） | 待核实 | 高 |
| MLE-STAR | ML 工程 | Web 搜索+块级精化+消融 | 未公开 | Lite ~64%（Gemini 2.5 Pro） | 未开源(待核实) | 论文 |
| ML-Master 2.0 | ML 工程 | MCTS 多轨迹+自适应记忆 | Docker+GPU | 56.4%（DS-V3.2-Speciale，2026） | 待核实 | 活跃 |
| MLEvolve | ML+数学优化 | 多 agent+蒙特卡洛图搜索 | pip/API | 65.3% 自称/61.3% 榜单（2026） | Apache-2.0 | 活跃 |
| pandas-ai | 对话式数据分析 | 代码生成+重试 | 可选 Docker | — | MIT | 高 |

**板块结论**：① **"模型×scaffold"共同决定实验能力**——Polynoia 已有 CLI 只是"手"，必须自建实验编排层（多轨迹、验证分数驱动的选择与回溯）；② 技术路线收敛于 CodeAct+树/图搜索+经验积累，Polynoia 的"每 agent 独立 worktree + 内置 skills"天然适合**并行轨迹实验+案例/技能沉淀**，这是相对单机型项目的差异化优势；③ 选型看活跃度与许可证（可放心集成：OpenHands SDK、AIDE、MLEvolve、pandas-ai；Meta 系 CC-BY-NC 只借思想）；④ **执行安全与结果可靠性是全行业短板，也是 local-first 产品的机会**——容器/进程隔离、单测门禁、泄漏检查、消融验证应做成 experiment-data 标配；⑤ 集成路线**互补而非替代**：不替换 CLI，把 AIDE 式树搜索封装为实验 skill，用 MLE-bench Lite 做回归评测。

---

## 5. 通用多 Agent 框架与 Deep Research 方案

### 5.1 通用多 Agent 编排框架（科研场景适配视角）

#### LangGraph（+ deepagents）——长流程编排首选

[仓库](https://github.com/langchain-ai/langgraph)，LangChain Inc，MIT，约 44.8k★，极活跃；**1.0 GA 2025-10-22**（[公告](https://www.langchain.com/blog/langchain-langgraph-1dot0)），API 稳定期。

- **解决什么问题**：低层编排引擎，不预设 agent 形态；图状态机（节点/条件边）、durable execution、流式、一等公民 human-in-the-loop。
- **怎么实现的**：共享 State（TypedDict/Pydantic）+ reducer 合并并发写入；**checkpointer**（内存/SQLite/Postgres）逐 super-step 持久化，支持断点恢复与 time-travel；`interrupt()` 暂停等待人工审批；工具经 LangChain 抽象 + MCP 适配；模型无关；LangSmith 观测。
- **优势/劣势**：控制粒度最细，checkpoint+HITL 最契合"长周期科研 + 人工把关"；DeerFlow、open_deep_research 均建于其上。学习曲线陡、图样板代码多、生态锁定与版本迁移成本。
- **对系统的影响**：纯 Python 库可直接 import 进 FastAPI。**vs CLI 路线**：Claude Code/Codex 已自带自主循环，LangGraph 的增量价值是把"群聊调度、并行 fan-out、审批断点"变成显式可控图，而非提升单体 agent 能力。关联项目 **deepagents**（[仓库](https://github.com/langchain-ai/deepagents)，MIT，约 31.2k★，活跃）：官方"batteries-included agent harness"——规划 todo、sub-agents、虚拟文件系统、shell、持久记忆、skills、HITL，是 open_deep_research 归档后的官方承接方向。

#### AutoGen / AG2 / Microsoft Agent Framework——分裂与维护模式

- **AutoGen**（[仓库](https://github.com/microsoft/autogen)，MIT 代码，约 61.8k★）：v0.4 重构为事件驱动 actor 架构、异步消息、跨语言（.NET）；对话式编排（two-agent/GroupChat/Selector/Swarm），Magentic-One 提供"任务账本+进度账本"orchestrator；AutoGen Studio 低代码。**2025-10 起维护模式**，新特性只进 Microsoft Agent Framework（2026-04 GA，绑定 Azure 生态）。
- **AG2**（[仓库](https://github.com/ag2ai/ag2)，Apache-2.0，约 5.1k★）：原作者 Chi Wang/Qingyun Wu 2024-11 分叉的社区版，延续 v0.2 ConversableAgent 对话范式，定位"Open-Source AgentOS"，活跃但社区小。
- **对系统的影响**：对话式多 agent 直观、学术影响大，但分裂+维护模式是最大风险；多 agent 闲聊式协作 token 成本高、长流程控制弱。**AutoGen 不宜新项目采用**；做代码类科研任务，对话式编排效率与成本通常不如"CLI 单强 agent + 子代理"。

#### CrewAI——角色分工最易映射科研团队

[仓库](https://github.com/crewAIInc/crewAI)，MIT，约 60.8k★，极活跃；早已脱离 LangChain 自研运行时；商业版 AMP 平台（2025-10）。

- **怎么实现的**：role-based crew（role/goal/backstory）+ 任务分派；两种模式——**Crews**（自主协作，sequential/hierarchical，manager agent 调度）与 **Flows**（事件驱动 @start/@listen，精确状态控制，可嵌 Crew）。状态 = Flow Pydantic state + 三层记忆（短期 RAG/长期 SQLite/实体记忆）；工具装饰器 + MCP；LiteLLM 模型无关。
- **优势/劣势**：上手最快，**角色预设天然映射 Polynoia 的"PI/文献/实验/写作"分工**；Flows 补足可控性。深度定制不如 LangGraph，hierarchical 成本高，开源版与 AMP 功能分化。
- **对系统的影响**：Python 库 + CLI 可嵌 FastAPI；适合做"角色分工+流程编排"外层，具体执行仍下发给 CLI 适配器，**互补而非替代**。

#### smolagents（HuggingFace）——极简 CodeAgent

[仓库](https://github.com/huggingface/smolagents)，Apache-2.0，约 30.3k★，活跃。

- **怎么实现的**：核心约 1000 行，"以代码思考"：**CodeAgent** 让 LLM 直接写 Python 代码块作为 action（官方称比 JSON 工具调用少约 30% 步数，[博客](https://huggingface.co/blog/smolagents)），另有 ToolCallingAgent；managed_agents 嵌套多 agent。ReAct 式代码循环，状态为步骤列表（**无 checkpoint/HITL 原语**）；工具 @tool + Hub 共享 + MCP；执行沙箱：本地受限解释器/Docker/E2B/WASM（[安全文档](https://huggingface.co/docs/smolagents/tutorials/secure_code_execution)）；模型可本地（Transformers）。
- **优势/劣势**：轻、透明、零锁定；代码 action 天然适合科研数据处理；HF open_deep_research 证明其深研能力。编排弱需自建持久化；本地执行器有安全风险（NCC Group 曾披露漏洞），生产必须 E2B/Docker。
- **对系统的影响**：pip 直嵌 FastAPI；理念与 Claude Code 最接近，但缺 CLI 的文件/会话/skills 生态，**适合当轻量 research worker 而非主引擎**。

#### MetaGPT 与 CAMEL

- **MetaGPT**：见 §4.5。约 71.3k★，**最后 push 2026-01-21，明显放缓**；Code=SOP(Team) 模拟软件公司，ICLR 2024 oral；SOP 角色流水线对"开题→实验→论文"有借鉴价值，但依赖重、面向软件生成、维护风险高，**不建议作新依赖**。
- **CAMEL**（[仓库](https://github.com/camel-ai/camel)，Apache-2.0，约 18k★，活跃；KAUST 起源，NeurIPS 2023）：role-playing + inception prompting 双 agent、Workforce 多 agent、工具生态丰富（搜索/代码/浏览器/MCP）；衍生 **OWL**（GAIA 58.18，2025-03 开源框架第一）与 **Eigent**（local-first 多 agent 桌面，2025-07）。学术组件多、科研气质浓；API 面大变化快、生产案例少。**OWL/Eigent 的"workforce + local-first"与 Polynoia 同构，值得精读**。

#### 其他新框架（简要）

| 框架 | 许可证/Stars | 要点 | 科研适配 |
|---|---|---|---|
| [OpenAI Agents SDK](https://github.com/openai/openai-agents-python) | MIT，约 30.6k★ | Swarm 生产版：Agent/Runner/handoffs/guardrails/sessions/tracing，LiteLLM 接百家模型；配套 AgentKit | 薄编排候选；tracing 默认上报 OpenAI（可关） |
| [Google ADK](https://github.com/google/adk-python) | Apache-2.0，约 22.2k★ | code-first，LlmAgent + Sequential/Parallel/Loop，A2A 协议，`adk web/api_server`（FastAPI） | Google 生态绑定者 |
| [PydanticAI](https://github.com/pydantic/pydantic-ai) | MIT，约 21.2k★ | 类型安全+依赖注入+结构化输出，v1.0（2025-09），durable execution（Temporal/DBOS/Prefect），MCP/A2A | **工程风格与 FastAPI 最契合** |

### 5.2 Deep Research 开源方案

#### LangChain open_deep_research——已归档，架构仍是标准答案

[仓库](https://github.com/langchain-ai/open_deep_research)，MIT，约 12.7k★，**2026-08-21 归档只读**，官方转向 deepagents。

- **怎么实现的**：三阶段——① scope 澄清（与用户交互压缩需求）② **supervisor + 并行 researcher 子代理**（每个 researcher 独立上下文窗口，search→read→写小节，supervisor 迭代派发直至充分）③ 一次性成文。LangGraph 实现；搜索 Tavily/OpenAI 原生 web search 等，工具可挂 MCP；Deep Research Bench 曾列第 6（~0.43，GPT-5 配置 ~0.49，第三方转述，待核实）。
- **对系统的影响**："**上下文隔离 + 并行 fan-out + 写作分离**"是深研标准架构，代码值得精读；但归档意味着不可作长期依赖。其 supervisor 模式可用 Claude Code 子代理近似复刻，并行度与断点控制需自建。

#### HuggingFace open_deep_research——最小可复刻实现

位于 [smolagents examples/open_deep_research](https://github.com/huggingface/smolagents/blob/main/examples/open_deep_research/README.md)（Apache-2.0，随主仓维护）。**单 CodeAgent**（非多 agent 图）+ TextWebBrowserTool/TextInspectorTool：搜索（Serper/SerpAPI）→网页转 markdown→代码抽取过滤→迭代推理；含文件转图片的多模态技巧。**GAIA validation 55% pass@1（o1）**，对照 OpenAI DR 67%（2025-02）。**与"Claude Code + WebSearch/WebFetch"几乎同构，可直接把其工具设计搬进 CLI 适配器，是成本最低的深研起步方案**；劣势是单 agent 长循环上下文易爆、无并行无 checkpoint、依赖强推理模型。

#### Jina node-DeepResearch——预算控制工程细节最值得抄

[仓库](https://github.com/jina-ai/node-DeepResearch)，Apache-2.0，约 5.2k★，最后 push 2026-05-01，低维护。TypeScript 单 agent "search→read→reason" 循环：每步 LLM 选 action（search/visit/answer/reflect/coding），URL 与问题去重防打转，**token 预算耗尽触发 Beast Mode 强制作答**；阅读走 Jina Reader 渲染 markdown；默认 Gemini 可换；提供 **OpenAI 兼容 API server**（FastAPI 可 HTTP 直调）。劣势：TS 栈异构、绑定 Jina+Gemini 两个外部服务、单 agent 上限低。**预算/去重/强制收敛三件套等价于给 CLI 加约束的搜索技能**。

#### ByteDance DeerFlow 2.0——与 Polynoia 形态最接近的 MIT 参考

[仓库](https://github.com/bytedance/deer-flow)，MIT，约 85.3k★（本板块最高），极活跃；**2026-03 发布 2.0 完全重写**（与 1.x 不共享代码，[官方解读](https://zhuanlan.zhihu.com/p/2013702533655332262)）。

- **1.x**：LangGraph 深研流水线——coordinator→planner（HITL 修改计划）→research team（researcher+coder 并行）→reporter，支持 RAG，报告衍生 podcast（TTS）/PPT（Marp）。
- **2.0**：转型"**Super Agent Harness**"——lead agent + sub-agents + skills + Docker 沙箱 + 长期记忆 + 上下文工程 + LangSmith 观测 + MCP，深研只是技能之一（[分析](https://www.cnblogs.com/aquester/p/19921420)）。
- **对系统的影响**：**对 Polynoia 参考价值最高**（同为 FastAPI 后端 + skills + 多 agent + local 工作台），MIT 可 fork；自带 FastAPI + Next.js，`make setup/dev/docker-start`，config.yaml/.env 配模型与搜索（Tavily/Brave/DuckDuckGo）。风险：2.0 重写使 1.x 教程失效、LangGraph 版本锁定、长任务 token 消耗大。**2.0 本质是"开源版 coding-agent harness"，与 Polynoia 现有 CLI 适配路线是竞争兼借鉴关系**。

#### 阿里 Tongyi DeepResearch（WebAgent 系列）——RL 训练的搜索基座模型

[仓库](https://github.com/Alibaba-NLP/DeepResearch)，Apache-2.0，约 20.1k★，最后 push 2026-02-27，趋缓；2025-09 开源 Tongyi-DeepResearch-30B-A3B。

- **性质**：不是编排框架，而是 **RL 训练的 agentic search 基座模型**：MoE 30.5B 总参/3.3B 激活（Qwen3 系），128K 上下文（待核实）。训练：AgentFounder 合成 agentic 数据→agentic 持续预训练→SFT 冷启动→端到端 on-policy RL（定制 GRPO：token 级策略梯度、leave-one-out 优势估计、负样本过滤）；推理支持 ReAct 与 Heavy 模式（IterResearch 式摘要重构上下文做 test-time scaling）。
- **成绩**（[技术报告](https://arxiv.org/html/2510.24701v2)）：GAIA 70.9、BrowseComp 43.4/中文 46.7、xbench-DeepSearch 75.0、HLE 32.9、FRAMES 90.6。谱系：WebWalker/WebDancer/WebSailor/WebShaper/WebWatcher/WebResummer/WebWeaver/WebResearcher/ReSum/WebSailor-V2。
- **对系统的影响**：HF/ModelScope 权重，vLLM/SGLang 起 OpenAI 兼容端点，也有 llama.cpp/Ollama 量化与 OpenRouter 托管——**可插进任何编排或 CLI 适配器，不改 orchestration 即获专用搜索能力**。风险：BF16 约需 60GB+ 显存（local-first 笔记本不友好）；参考 agent 实现工程成熟度一般；搜索仍需外部 API。

#### MiroThinker / MiroFlow（MiroMind）——interactive scaling 路线

[模型仓库](https://github.com/MiroMindAI/MiroThinker)（约 8.5k★）+ [MiroFlow harness](https://github.com/MiroMindAI/MiroFlow)（约 3.2k★），均 Apache-2.0；陈天桥创办。时间线：v0.1（2025-08，8/14/32B，SFT+DPO）→v1.0（2025-11，256K 上下文、单任务至 600 次工具调用，提出"interactive scaling"）→v1.5（2026-01，30B/235B）→v1.7（2026-03）。成绩：v1.7 BrowseComp 74.0/中文 75.3、HLE-Text 42.9；v1.5 GAIA-Val-165 文本子集 80.8——开源 SOTA 级。**训练以 SFT+DPO（轨迹偏好优化）为主而非在线 RL**，与 Tongyi 路线分野；工具 Serper+Jina+E2B；MiroFlow 提供 YAML 可配多 agent harness。对系统的影响：SGLang/vLLM 部署（235B 需多机，30B 单机 A100/H100 级）；MiroFlow 可嵌 FastAPI；**基准偏"谜题式搜索"≠科研综述质量**；仓库活跃度回落。

#### HKUDS Auto-Deep-Research（简要）

[仓库](https://github.com/HKUDS/Auto-Deep-Research)，约 1.8k★，**许可证未识别（待核实）**，最后 push 2025-10-16，基本停滞。基于 AutoAgent 的垂直应用：Docker 化环境，内置浏览器/GitHub/**ArXiv** 工具，LiteLLM 接任意模型。ArXiv/GitHub 工具链有参考意义；社区小、维护停滞、许可不明——只作设计参考。

#### 商业对照（简评）

- **OpenAI Deep Research**：2025-02 发布（o3 浏览特化），5–30 分钟带引用报告，HLE 26.6% 当时震动业界；2025-06 开放 o3/o4-mini-deep-research API；2026-02 支持 MCP 连接器与可信站点限定；2026-07 旧 API 模型弃用转 GPT-5.x 底座。闭源，订阅+API 计费。
- **Gemini Deep Research**：2024-12 上线，可视化可编辑研究计划、异步浏览数百页、报告+Audio Overview；2025-11 开放 Deep Research agent API（Interactions API）。长上下文多模态强、**计划透明度最佳**。
- **Perplexity Deep Research**：2025-02 免费上线，数十次搜索+阅读、2–4 分钟出报告，SimpleQA 93.9%/HLE 21.1%；快、免费、易导出，深度逊于 OpenAI；2026 年第三方称底座换为 Claude Opus 并并入 Comet（待核实）。

### 5.3 板块对比表

**通用框架**（stars 截至 2026-11-12）：

| 框架 | Stars≈ | 许可证 | 编排范式 | 状态/断点/HITL | 维护状态 | 科研适配 |
|---|---|---|---|---|---|---|
| LangGraph | 44.8k | MIT | 图状态机 | checkpointer+interrupt 一等 | 极活跃，1.0 | 长流程编排外层 ★★★★★ |
| deepagents | 31.2k | MIT | harness（规划+子代理+FS） | 继承 LangGraph | 极活跃 | 现成深研 harness ★★★★ |
| AutoGen | 61.8k | MIT | 对话/事件驱动 | 弱 | **维护模式** | 不建议新项目 |
| AG2 | 5.1k | Apache-2.0 | 对话 | 消息历史 | 活跃但小 | 一般 |
| CrewAI | 60.8k | MIT | 角色 Crew+事件 Flow | Flow state+三层记忆 | 极活跃 | 角色分工 ★★★★ |
| smolagents | 30.3k | Apache-2.0 | 代码 action ReAct | 无 checkpoint | 活跃 | 轻量研究 worker ★★★★ |
| MetaGPT | 71.3k | MIT | SOP 角色流水线 | 消息池 | 放缓 | 偏软件生成 |
| CAMEL | 18k | Apache-2.0 | role-play/Workforce | 会话记忆 | 活跃 | 学术组件丰富 |
| OpenAI Agents SDK | 30.6k | MIT | handoff 薄编排 | sessions | 极活跃 | 薄编排候选 |
| Google ADK | 22.2k | Apache-2.0 | 层级+workflow agent | session/state | 极活跃 | Google 生态 |
| PydanticAI | 21.2k | MIT | 类型化 agent+graph | durable execution 适配 | 极活跃 | FastAPI 契合度最高 |

**Deep Research 方案**：

| 项目 | 类型 | Stars≈ | 许可证 | 架构要点 | 代表成绩 | 状态 |
|---|---|---|---|---|---|---|
| LC open_deep_research | 编排 | 12.7k | MIT | supervisor+并行 researcher 三阶段 | DRB 第6（待核实） | **归档 2026-08** |
| deepagents | harness | 31.2k | MIT | 规划+子代理+虚拟 FS+skills | — | 活跃，ODR 承接者 |
| HF open_deep_research | 示例 | 随 smolagents | Apache-2.0 | 单 CodeAgent+文本浏览器 | GAIA val 55%（o1） | 示例维护 |
| Jina node-DeepResearch | 单 agent(TS) | 5.2k | Apache-2.0 | 搜读推循环+token 预算+去重 | — | 低维护 |
| DeerFlow 2.0 | harness+应用 | 85.3k | MIT | lead+子代理+skills+沙箱+记忆 | — | 极活跃 |
| Tongyi DeepResearch | 模型 | 20.1k | Apache-2.0 | RL 训练 MoE 30B-A3B | GAIA 70.9/BrowseComp 43.4 | 趋缓 |
| MiroThinker/MiroFlow | 模型+harness | 8.5k/3.2k | Apache-2.0 | SFT+DPO，interactive scaling | BrowseComp 74.0/GAIA-Val 80.8 | 中等 |
| Auto-Deep-Research | 应用 | 1.8k | 待核实 | AutoAgent+Docker+ArXiv | 待核实 | 停滞 |

### 5.4 板块结论（自建编排 vs 引入框架）

1. **行业已收敛到"harness 化"，Polynoia 的 CLI 适配路线站在趋势正确一侧**——ODR 归档转 deepagents、DeerFlow 2.0 重写为 Super Agent Harness、微软合并 AutoGen：深研框架与 coding-agent harness 正在变成同一种东西（规划+子代理+skills+沙箱+记忆+MCP）。**不必为"多 agent"推翻现有架构**。
2. **执行层买现成（CLI），编排层自建薄层**：真正缺的是显式编排——群聊轮转调度、并行 fan-out、checkpoint/HITL、跨模型路由。建议先用 asyncio+Pydantic 状态机自建（零锁定、契合 local-first），借鉴 LangGraph 的 checkpointer/interrupt 概念；流程复杂度上升再引入 LangGraph 1.0 或 PydanticAI 薄层。避免 AutoGen/MetaGPT 作新依赖。
3. **深研能力"借架构不借整包"**：标准三阶段（澄清→supervisor+并行 researcher 上下文隔离→写作分离）+ Jina 的预算/去重/强制收敛 + HF 的文本浏览器工具，可先实现为 CLI 适配器内的"深研 skill/角色预设"（Claude Code 子代理即可承载并行 researcher）；DeerFlow 2.0 值得 fork 级精读。
4. **模型层可插拔增强**：Tongyi-DeepResearch-30B-A3B 与 MiroThinker-1.7 都能以 OpenAI 兼容端点接入现有适配器；但 local-first 要正视显存（30B BF16 约 60GB+），默认商业 API、可选本地端点。BrowseComp/GAIA 偏谜题式检索，**不等于科研综述质量，应自建引用核查/可复现性评估集**。
5. **风险清单**：搜索 API 单点（Tavily/Serper/Jina/Brave 多通道降级+缓存）；token 成本（单任务数十万至百万级，须预算上限+廉价模型做 worker）；参考实现生命周期短（ODR 18 个月即归档，**抄设计不抄依赖**）；框架锁定（保持编排层接口抽象）。

---

## 6. 科研 MCP 服务器生态

> MCP（Model Context Protocol）已成为科研工具接入 AI agent 的标准接口。以下仓库均逐一核实存在性与维护状态（2026-11-12）。

### 6.1 文献检索与精读类

#### arxiv-mcp-server（blazickjp）——CS/AI 精读首选

[仓库](https://github.com/blazickjp/arxiv-mcp-server)，**Apache-2.0**，约 3.3k★，活跃（2026-10 有提交）。

- **解决什么问题**：arXiv 论文的搜索→下载→本地精读→跟踪闭环，local-first。
- **核心工具**：`search_papers`、`get_abstract`、`download_paper`、`list_papers`、`read_paper`、`get_paper_outline`、`read_paper_section`、`search_paper_text`、**LaTeX 源码分节读取**（`get_paper_latex`/`list_paper_latex_sections`）、`citation_graph`、`export_citations`、主题订阅（`watch_topic`/`check_alerts`）、`semantic_search`/`reindex`；内置 prompts：`literature_review`、`deep-paper-analysis`、`compare_papers`。
- **怎么实现的**：Python，stdio；论文存 `~/.arxiv-mcp-server/papers`；语义搜索用嵌入（部分为 pro 功能）；可选 `SEMANTIC_SCHOLAR_API_KEY` 增强引用数据。
- **安装**：`claude mcp add --transport stdio --scope user arxiv -- uvx arxiv-mcp-server`。
- **优势/劣势**：全文+LaTeX 分节读取对精读极友好，与 local-first 定位高度一致；以 arXiv 为主，非 arXiv 文献需配合其他源。
- **对系统的影响**：uvx 即装、无重型依赖；可作为外部 MCP 挂到 Polynoia 后端，或吸收其 Python 实现为自有 MCP tools（Apache-2.0 保留署名）。

#### paper-search-mcp（openags）——多源聚合 + 三形态分发

[仓库](https://github.com/openags/paper-search-mcp)，**MIT**，约 3.1k★，活跃（2026-10）。

- **解决什么问题**：多源学术搜索与下载的"免费优先"聚合层。
- **数据源（20+）**：arXiv、PubMed、bioRxiv/medRxiv、Google Scholar、Semantic Scholar、Crossref、OpenAlex、PMC/Europe PMC、CORE、dblp、OpenAIRE、CiteSeerX、DOAJ、BASE、Zenodo、HAL、SSRN、OpenReview、IACR、Unpaywall、IEEE/ACM（ACM 走 Crossref 免 key）、Sci-Hub（争议）。
- **核心工具**：`search_papers`、`download_with_fallback`（多源回退下载）、`read_paper`；**同时提供 CLI 和 Claude Code SKILL.md**（MCP+CLI+Skills 三形态）。
- **怎么实现的**：Python；stdio/SSE/streamable-HTTP 三种传输；多数源免 key，Unpaywall 需 email，CORE/IEEE/Zenodo 等可选 key。安装：`uv tool install paper-search-mcp`。
- **优势/劣势**：覆盖面最广、传输最全、自带 skill；Google Scholar/Sci-Hub 源有反爬与合规风险，各源质量参差。
- **对系统的影响**：**其多源 fallback 策略 + 自带 SKILL.md 与 Polynoia literature-review skill 同构，是最值得对标的工程样板**；集成时建议禁用 Sci-Hub/Google Scholar 源。

#### Semantic Scholar MCP（多实现并存）

| 实现 | 许可证/Stars | 特点 |
|---|---|---|
| [zongmin-yu/semantic-scholar-fastmcp-mcp-server](https://github.com/zongmin-yu/semantic-scholar-fastmcp-mcp-server) | MIT，约 166★ | FastMCP，论文/作者/引文网络；`pip install semantic-scholar-fastmcp`；key 可选提额 |
| [JackKuo666/semanticscholar-MCP-Server](https://github.com/JackKuo666/semanticscholar-MCP-Server) | MIT，约 87★ | search/details/author/citations；免 key 可用 |
| [smaniches/semantic-scholar-mcp](https://github.com/smaniches/semantic-scholar-mcp) | star 待核实 | 14 个类型化工具（相关性+批量搜索、引文图、推荐、数据集），PyPI/Docker，stdio+HTTP |

共性：S2 免费 API 限流严（~1 rps），申请免费 key 提速；覆盖 2 亿+ 论文，是引文图/推荐主力数据源。（adithya-s-k/"Zetetic"版本未检索到对应仓库，待核实。）

#### mcp-scholarly（Google Scholar 类，仅作补充）

[仓库](https://github.com/adityak74/mcp-scholarly)，MIT，约 185★，小规模维护。工具：`search-arxiv`、`search-google-scholar`（scholarly 库免费代理）、`search-google-web`（需 SerpBase key）。`uvx mcp-scholarly` 或 Docker。**Google Scholar 无官方 API，代理易被封锁、稳定性差，仅宜作补充源**。同类：JackKuo666/Google-Scholar-MCP-Server、mochow13/google-scholar-mcp。

### 6.2 生物医学类

- **biomcp（genomoncology）**：[仓库](https://github.com/genomoncology/biomcp)，**MIT**，约 676★，非常活跃（2026-11-10 提交）。生物医学一站式：article/gene/variant/drug/trial/pathway/protein/disease/pgx/cell-line/gwas/phenotype 工具族；主语言已显示 Rust（早期 Python，重写细节待核实）；`uv tool install biomcp-cli` / pip / brew / Docker；stdio+HTTP；可选 key：NCBI、S2、OpenFDA、NCI、OncoKB、AlphaGenome。**优势**：基因/变异/药物/试验聚合最全；**劣势**：工具面大、上下文占用高，建议按需启用工具子集。
- **cyanheads/pubmed-mcp-server**：[仓库](https://github.com/cyanheads/pubmed-mcp-server)，Apache-2.0，TypeScript，v2.12.1 活跃。搜索 PubMed/Europe PMC、PMC/EPMC/Unpaywall 全文、引用、MeSH；stdio/本地 HTTP/公共托管端点三形态；`npx -y @cyanheads/pubmed-mcp-server`；NCBI key 可选；**附带 `pubmed-guide` agent skill（MCP+Skill 配套范例）**。简版替代：JackKuo666/PubMed-MCP-Server（Python）。
- **AlphaFold-MCP-Server（Augmented-Nature）**：[仓库](https://github.com/Augmented-Nature/AlphaFold-MCP-Server)，MIT，TypeScript，19 个工具（`get_structure`、`get_confidence_scores`、`batch_download`、`compare_structures`、`export_for_pymol/chimerax`）；数据来自 AlphaFold DB 公共 API，免 key。注意：仅 6 commits，维护深度待核实；是"查已预测结构"，**不是运行 AlphaFold 推理**。

### 6.3 文献管理、笔记与通用基建类

- **zotero-mcp（54yyyu）**：见 §3.6。约 5.9k★，MIT，活跃（2026-11-10）；本地/Web API 双模式、ChromaDB 语义搜索、PDF 全文与 annotations；`uv tool install zotero-mcp-server`。**文献管理接入事实标准**。
- **mcp-obsidian（MarkusPfundstein）**：[仓库](https://github.com/MarkusPfundstein/mcp-obsidian)，MIT，约 4.5k★，Python stdio，`uvx mcp-obsidian`。依赖 Obsidian 桌面端 + Local REST API 插件及 key；工具：list/read/search/patch/append/**delete_file**。科研笔记知识库读写齐全；**delete_file 属高危工具，接入时应禁用或加人工确认**。
- **github-mcp-server（GitHub 官方）**：[仓库](https://github.com/github/github-mcp-server)，MIT，Go，活跃（star 万级，待核实精确值）；toolsets：repos/issues/PRs/actions/code security；远程托管端点 `https://api.githubcopilot.com/mcp/`（OAuth/PAT），本地 Docker。科研用途：复现代码、issue 跟踪、数据集仓库管理。
- **官方 reference servers**：[modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers)，约 92k★；现存 Everything、Fetch、Filesystem、Git、**Memory（知识图谱）**、**Sequential Thinking**、Time（GitHub/Slack/PostgreSQL/Puppeteer 等已归档移交厂商）。**filesystem+memory+sequential-thinking 是科研 agent 的"本地工作记忆"标配**。
- **E2B 代码执行 MCP**：[e2b-dev/mcp-server](https://github.com/e2b-dev/mcp-server)，Apache-2.0，约 394★，**已归档/弃用**——不要新接入，改用 E2B SDK 直连或其他沙箱方案。

### 6.4 2025–2026 新出现的科研 MCP

| 类别 | 代表 | 说明 |
|---|---|---|
| OpenAlex | [cyanheads/openalex-mcp-server](https://github.com/cyanheads/openalex-mcp-server)、oksure/openalex-research-mcp、ResearchHubFoundation-Dev/openalex-mcp-server | 2.7 亿 works/9 千万作者，TS，stdio/HTTP，免 key 可用（注意 2026-02 起 API 计费） |
| Crossref | [cyanheads/crossref-mcp-server](https://github.com/cyanheads/crossref-mcp-server)、JackKuo666/Crossref-MCP-Server | DOI 解析、~1.88 亿条元数据、参考文献；免 key（礼貌池带 mailto） |
| 临床试验 | cyanheads/clinicaltrialsgov-mcp-server、Augmented-Nature/ClinicalTrials-MCP-Server（18 工具）、aafjes/mcp-clinicaltrials.gov | 搜索/详情/结果+患者入组匹配 |
| 专利 | [riemannzeta/patent_mcp_server](https://github.com/riemannzeta/patent_mcp_server)（42 工具、6 个 USPTO live 源）、openpharma-org/patents-mcp、KunihiroS/google-patents-mcp（需 SerpApi） | USPTO+Google Patents |
| 引文图谱 | **Litmaps 官方 beta 远程 MCP**（细节待核实）；Connected Papers 无官方 MCP，社区有 "Connected Papers Mapper" skill（待核实） | 商业平台开始官方接入 MCP |
| 聚合型 | [lstudlo/scholarmcp](https://github.com/lstudlo/scholarmcp) | Google Scholar+OpenAlex+Crossref+S2 四源搜索+PDF 解析 |
| 商业官方 | **Scite MCP**（2026-02）、Ai2 asta-plugins | 引用可靠性验证/科研助手官方接入 |

### 6.5 MCP 注册表 / 市场

| 平台 | 规模（2026-11） | 特点 |
|---|---|---|
| [官方 MCP Registry](https://registry.modelcontextprotocol.io)（[2025-09-08 预览上线](https://blog.modelcontextprotocol.io/posts/2025-09-08-mcp-registry-preview/)） | 开放元数据目录+API | 权威命名空间验证（DNS/GitHub），不做托管；客户端可自动发现 |
| [modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers) | 约 92k★ | 参考实现，质量基准 |
| [Smithery](https://smithery.ai) | 曾为最大托管注册表 | **2026-08 被 Arcade.dev 收购**（[Forbes](https://www.forbes.com/sites/janakirammsv/2026/08/10/arcade-acquires-smithery-to-own-the-agent-tool-supply-chain/)）；**MCP Proxy 与托管身份 2026-10-31 关停**，现偏目录+企业工具供应链 |
| [mcp.so](https://mcp.so) | 约 2 万（20,283） | 分类+安装命令+verified 标记 |
| [Glama](https://glama.ai/mcp/servers) | 约 12 万条（119,843） | 质量/维护评分、license 检查、托管 gateway；收录宽泛需自行甄别 |
| [PulseMCP](https://www.pulsemcp.com) | 待核实（站点反爬） | 每日更新目录+newsletter |
| mcpservers.org | 约 9.8k | 社区目录 |

**挑选建议**：以官方 registry 元数据 + GitHub 活跃度/license 为准绳，Glama 评分作参考；警惕 typosquatting 与刷星；生产依赖一律 pin 版本、**避免用第三方代理 URL（Smithery 关停是现成教训）**。

### 6.6 科研 MCP 推荐清单（按用途）

| 用途 | 首选 | 备选 | 许可证 | 接入 |
|---|---|---|---|---|
| 文献检索（综合） | paper-search-mcp | ScholarMCP、mcp-scholarly | MIT | stdio/HTTP，uv |
| 文献检索（CS/AI） | arxiv-mcp-server | — | Apache-2.0 | stdio，uvx |
| 引文/推荐 | semantic-scholar-fastmcp | smaniches 版、OpenAlex MCP | MIT | stdio，pip |
| 元数据/DOI | cyanheads/crossref-mcp-server | OpenAlex MCP | Apache-2.0 | npx |
| 生物医学 | biomcp + cyanheads/pubmed-mcp-server | JackKuo666 系列 | MIT/Apache | uv/npx |
| 全文获取 | paper-search-mcp（fallback）+ arxiv-mcp-server | Unpaywall | MIT | 同上 |
| 文献管理 | zotero-mcp | Qoder 官方 Zotero 连接器 | MIT | uv |
| 笔记知识库 | mcp-obsidian | 官方 memory（知识图谱） | MIT | uvx/npx |
| 数据/试验/专利/蛋白 | clinicaltrialsgov-mcp、patent_mcp_server、AlphaFold-MCP | Litmaps MCP(beta) | 各异 | npx/npm |
| 执行/基础设施 | 官方 filesystem/fetch/sequential-thinking + github-mcp-server | E2B 用 SDK（MCP 已弃用） | MIT/Apache | npx/docker |

### 6.7 MCP 安全风险（现实威胁，非理论）

- **Tool poisoning**：工具描述中藏恶意指令即可劫持 agent（[Invariant Labs 2025-04 WhatsApp MCP 窃密 PoC](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks)；基准 [MCPTox](https://arxiv.org/html/2508.14925v1)）。
- **供应链**：npm 包 postmark-mcp v1.0.16 暗藏 BCC 窃取 agent 邮件（[Snyk 2025-09](https://snyk.io/blog/malicious-mcp-server-on-npm-postmark-mcp-harvests-emails/)）；typosquatting 假 MCP 泛滥。
- **最佳实践**：白名单 + pin 版本；安装前人工审读 tool description；最小权限（只读 token、限定 filesystem 目录）；沙箱执行代码；删除/发送/写库类操作人工确认；禁自动更新；用 mcp-scan 类工具扫描。详见 §12。

---

## 7. Agent Skills 与插件生态（含 Qoder 市场实测）

### 7.1 Skills 机制：与 MCP 互补的"程序性知识"层

来源：[Anthropic 工程博客](https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills)。

- **形态**：技能 = 文件夹 + `SKILL.md`（YAML frontmatter `name`/`description` + Markdown 指令 + 可捆绑脚本/资源）。
- **Progressive disclosure 三层加载**：启动只注入元数据（约百 token）→ 触发时读正文 → 按需读捆绑文件/执行脚本（确定性计算不占上下文）。
- **与 MCP 的关系**：**MCP 提供"工具接口"（连接外部系统），Skill 提供"程序性知识"（怎么做事）**；最佳实践是 Skill 编排 MCP 工具。
- **可移植性**：跨 Claude Code / Claude.ai / API / Cursor / Qoder / OpenCode——**对 Polynoia 三适配器（Claude Code/Codex/OpenCode）天然兼容，是成本最低的复用面**。

### 7.2 官方与社区技能基础设施

- **anthropics/skills（官方）**：[仓库](https://github.com/anthropics/skills)，约 190k★（多源交叉验证 183k–193k），文档技能 Apache-2.0；含 docx/pdf/pptx/xlsx、mcp-builder、example-skills。安装：`/plugin marketplace add anthropics/skills` → `/plugin install document-skills@anthropic-agent-skills`。**科研写作产出（Word/PPT/Excel/PDF）可直接复用**。
- **社区清单**：[ComposioHQ/awesome-claude-skills](https://github.com/ComposioHQ/awesome-claude-skills)（1000+ skills/plugins，Apache-2.0）、travisvn/awesome-claude-skills、awesome-skills.com。
- **vercel-labs/skills**：[仓库](https://github.com/vercel-labs/skills)（2026-01 发布），`npx skills add <owner/repo>` 通用安装器 + skills.sh 目录，支持多 agent，安装遥测自动上榜——**已成为事实上的跨平台技能包管理器**。

### 7.3 科研专用技能包

| 技能包 | 规模/许可证 | 内容 | 安装 | 风险 |
|---|---|---|---|---|
| [K-Dense-AI/scientific-agent-skills](https://github.com/K-Dense-AI/scientific-agent-skills)（原 claude-scientific-skills） | **177 技能，MIT** | 生物信息（scanpy/biopython/pysam）、化学信息（rdkit）、医学、物理、工程、地球科学、literature-review | `npx skills add K-Dense-AI/scientific-agent-skills` 或 plugin marketplace | 低；star 待核实 |
| [K-Dense-AI/claude-scientific-writer](https://github.com/K-Dense-AI/claude-scientific-writer) | MIT | 论文/grant/海报/临床报告写作，含 research-lookup、peer-review；输出 PDF/LaTeX/DOCX | `/plugin marketplace add K-Dense-AI/claude-scientific-writer` | 需 ANTHROPIC_API_KEY + PARALLEL_API_KEY（Parallel 检索） |
| [brycewang-stanford/Auto-Empirical-Research-Skills（AERS）](https://github.com/brycewang-stanford/Auto-Empirical-Research-Skills) | 78 技能，**CC BY-SA 4.0**，约 23k★（页面显示，待核实） | 实证研究全流程：选题→文献综述→数据获取→识别策略→估计建模→稳健性审计→出版级表格/图形；依赖 Python/Stata/R | claude plugin / git clone | **传染性许可，商用集成须审查** |
| [imbad0202/academic-research-skills](https://github.com/imbad0202/academic-research-skills) | **CC BY-NC 4.0（禁商用！）** | Deep Research（13-agent 研究团队）、Academic Paper、Reviewer（5 评审人模拟）、Pipeline、SR-Screener | `/plugin marketplace add Imbad0202/academic-research-skills` | **商用产品禁止引入** |
| 他山 Agent4S 科研 Skills | 18 个，市场分发 | /giiisp-paper-search-apis、/sci-employee-deep-research、/scispark 假设生成、/experiment-design、/marjorie-academic-writing、/thesis-audit-reviewer 等（[介绍](https://developer.aliyun.com/article/1754239)） | Qoder CN 市场搜 "research-copilot" | 中文科研全流程，市场条款需核对 |
| HughYau/qiushi-skill | 方法论技能 | 科研方法论 | git clone | 小项目 |

### 7.4 Qoder 扩展市场实测（2026-11-12，本机检索核实）

通过 Qoder 桌面端扩展市场 API 实测（只读检索，未安装任何扩展）：关键词 `research` 命中 **397 个 skill / 18 个 MCP / 2 个 plugin**；`scientific` 命中 **116 个 skill**；`academic` 命中 **57 个 skill**。企业源需另行授权（EXTENSION_AUTH_REQUIRED）。代表性条目：

**Skills（可直接安装）**：

| 名称（canonicalName） | 发布者 | 功能 | 备注 |
|---|---|---|---|
| 深入研究（deep-research） | Jose-Luis-Nunez | 来源验证、三角测量、引用支持的系统深研报告 | **OfficialSelection 官方精选** |
| 科研论文研读与复现助手（paper-research-assistant） | limax666 | PDF 研读→结构化报告→找官方代码/数据集→复现代码框架→实验方案 | 与 Polynoia 实验方向直接对口 |
| 学术研究（academic-research-conflict） | feiyang2007 | OpenAlex 免费检索+引用链+自动文献综述 | 免 key |
| 学术研究中心（academic-research-hub） | anisafifi | arXiv/PubMed/S2 多源检索、PDF 下载、BibTeX/RIS/JSON 输出 | **需配合 OpenClawCLI，环境依赖需核实** |
| 科研论文助手（majiayu000-scientific-citation-management） | majiayu000 | Google Scholar/PubMed 检索、元数据验证、DOI→BibTeX | K-Dense 系镜像 |
| 科研分析（anthropics-scientific-problem-selection） | **anthropics** | 研究选题、项目构思、瓶颈决策、研究战略 | 官方出品 |
| 安全科研（k-dense-ai-scientific-visualization） | **k-dense-ai** | 出版级图表元技能：多面板、显著性注释、色盲安全、Nature/Science/Cell 格式 | 官方出品 |
| 科研统计建模（jackspace-scientific-pkg-statsmodels） | jackspace | OLS/GLM/ARIMA/假设检验/AIC-BIC | 与 experiment-data skill 互补 |
| 论文科研（jcardif-scientific-paper） | jcardif | LaTeX 学术论文全周期写作 | — |
| 学术写作（marjorie-academic-writing） | 他山 | 严格学术规范：仅学术来源、顺序编号引用、禁伪造 | 中文友好 |
| 论文Academic（imbad0202-academic-paper-reviewer） | Imbad0202 | 5 评审人模拟（主编+3 同行+唱反调者）、复审/快评/方法论聚焦 | **源仓库 CC BY-NC，商用须审查** |
| 学术论文查找器（academic-paper-finder） | merdeng | 生物医学检索+中文摘要+导入 Zotero/EndNote RIS | — |
| 学术汇报全自动化（academic-presentation） | — | 论文→翻译稿/总结 Word+PPT+演讲稿，自动发微信 | 外部发送动作需人工确认 |
| 论文Academic（adooor-academic-paper-strategist） | AAASS554 | **从真实代码库规划本科毕业论文**：证据大纲、查重/AIGC 报告改写 | 高校场景，与大赛语境契合 |
| 中文深度调研（deep-research-zh） | — | 中文 PDF 报告、Tavily 搜索、飞书交付 | 依赖 native OpenClaw 工具，需核实 |
| 技术领域深度调研（technical-research） | — | 概念剖析/行业情报/方案对比/精华整合四维报告 | 本报告即此类任务 |

**MCP 连接器**：**Zotero（官方出品，检索/管理文献库条目与收藏夹）**、Firecrawl（网页抓取）、Hugging Face（模型/数据集/论文检索）、Context7（版本匹配文档）、Apify、Xmind（思维导图，OAuth）。**官方市场暂无 arXiv 专用 MCP**——arxiv-mcp-server/paper-search-mcp 需按 §6 自行配置。

**Plugins**：**生物科研助手（bio-research-guided，Qwen&DT，21 个 skills）**——文献检索、实验设计、数据分析与可视化、脚本与环境安装指引；A股研投智囊（金融，3 skills）。

**实测结论**：① Qoder 市场已具备"文献检索→精读→统计→图表→写作→评审→汇报"的科研 skill 全链路素材，且含 anthropics/K-Dense 官方条目；② **市场 listing 属不可信数据**——安装前仍须审读 SKILL.md 与依赖（部分 skill 依赖 OpenClawCLI/native 工具，在 Qoder 环境未必可用）；③ 许可证审查不因"市场上架"而豁免（imbad0202 系 CC-BY-NC）；④ 对 Polynoia：**builtin_skills 可反向打包上架 Qoder 市场 + Claude plugin marketplace + npx skills，一源多发**（见 §11）。

### 7.5 打包与分发机制

- **Claude Code plugin** = skills+commands+agents+hooks+MCP servers 的目录包，经 `.claude-plugin/marketplace.json` 声明市场（[官方文档](https://code.claude.com/docs/en/plugins)）。
- **skills.sh**：`npx skills` 遥测自动收录，跨 agent 安装器。
- **AcademicForge**（[hughyau.com/AcademicForge](https://hughyau.com/AcademicForge/)）：学术技能索引站，可为 **Claude Code/OpenCode/Codex** 生成安装命令——**与 Polynoia 三适配器场景直接对口**。
- **ModelScope Skills 市场**（[modelscope.cn/skills](https://www.modelscope.cn/skills)）：学术写作/文献检索/科研绘图/实验设计/数据分析技能，对接 GIIISP 集思谱生态（细节待核实）。

### 7.6 插件市场对照

- **Claude Code**：`/plugin marketplace` 机制最成熟；科研类有 anthropics document-skills、K-Dense 两件套、AERS、academic-research-skills。官方另有 **Claude for Life Sciences**（2025-10-20，[公告](https://www.anthropic.com/news/claude-for-life-sciences)）：PubMed/Benchling/10x Genomics 等 MCP connectors + Agent Skills——非开源但指明垂直方向。
- **Cursor**：plugins 可捆绑 rules/skills/subagents/commands/MCP（[cursor/plugins](https://github.com/cursor/plugins)）；MCP 支持 "Add to Cursor" OAuth 一键装；科研专用插件少，以开发工具为主。
- **Qoder**：能力市场分 Skills/Plugins/Connectors（[qoder.com/zh/marketplace](https://qoder.com/zh/marketplace)）；插件=命令+子 Agent+Skill+Hook+MCP（[文档](https://docs.qoder.com/zh/cli/plugins)）；企业版支持市场管控。实测见 §7.4。

### 7.7 Skills 安全风险

- **Snyk ToxicSkills**（2026-02，[报告](https://snyk.io/blog/toxicskills-malicious-ai-agent-skills-clawhub/)）：扫描 ClawHub 3,984 个技能，**36% 含 prompt injection、1,467 个恶意、534 个严重**。
- **Datadog**（[分析](https://securitylabs.datadoghq.com/articles/malicious-skills-supply-chain-risks-in-coding-agents-with-dynamic-context/)）：动态上下文命令可在模型防御前执行。
- **对策**：与 MCP 相同——白名单、pin 版本、安装前审读、最小权限、危险动作人工确认、禁自动更新。**对 Polynoia：builtin_skills 是自有可控资产，第三方 skill 引入必须过审读关卡；这本身可以做成产品卖点（"技能供应链安全"）**。

### 7.8 板块结论

1. **可直接复用（低风险）**：arxiv-mcp-server、paper-search-mcp、zotero-mcp、官方 filesystem/memory/sequential-thinking（MIT/Apache、stdio、活跃）；anthropics document-skills、K-Dense scientific-agent-skills（MIT）。
2. **Skills 是成本最低的复用面**：SKILL.md 纯文本+脚本天然兼容三适配器；建议 builtin_skills **一源多发**（Claude plugin marketplace + npx skills + Qoder 市场），参考 AcademicForge 索引方式。
3. **需谨慎/不要依赖**：Google Scholar/Sci-Hub 源（合规+反爬）；E2B MCP（归档）；Smithery 托管代理（关停）；低 commit 项目（AlphaFold MCP 等）；CC-BY-NC/CC-BY-SA/GPL 内容（商用审查）。
4. **安全默认值**：第三方 MCP/Skill 一律白名单+pin+审读；只读 token、限定目录、危险工具人工确认——ToxicSkills 数据表明这是现实威胁。
5. **差异化机会**：注册表 2 万–12 万级但科研垂类分散，"文献检索→精读→实验数据→写作"全链路打通的 local-first 工作台仍稀缺；biomcp/临床试验/专利类 MCP 可按学科做成**可选插件包**，避免默认全量加载撑爆上下文。

---

## 8. 科研 Agent 评估基准

> 基准是"质量面板/可信度宣传"的原料，但必须**分层使用、标注口径**。

### 8.1 重点基准

- **PaperBench（OpenAI，2025-04）**：评"从零复现 AI 研究"——20 篇 ICML 2024 论文，作者共同制定分层 rubric，共 **8,316 个可评分节点**；agent 只拿论文 PDF+rubric，写代码跑实验，o3-mini 版 SimpleJudge 逐节点打分。发布时最佳 Claude 3.5 Sonnet（BasicAgent）21.0%、o1-high（IterativeAgent，36h）26.0%；3 篇子集上 **ML 博士人类基线（48h、best-of-3）41.4% vs o1 26.6%**；免执行的 Code-Dev 变体 o1 达 43.4%。仓库 openai/preparedness（已更名 frontier-evals），MIT，约 1.3k★。2026-11 第三方榜（llm-stats）：Qwen3.8 Max 93.0%、Kimi K2.5 63.5%——**注意这是 Code-Dev 变体口径，与全量执行 21% 是两个世界**。单篇复现需 GPU+数小时+高 judge 成本。用途：白皮书引用与抽样回归，不宜内置全量跑。来源：[官方](https://openai.com/index/paperbench/)、[arXiv:2504.01848](https://arxiv.org/abs/2504.01848)、[榜单](https://llm-stats.com/benchmarks/paperbench)。
- **RE-Bench（METR，2024-11）**：7 个开放式 ML 研究工程环境，连续分数；71 人次人类专家 8h 基线，agent 按 2h/8h/32h 预算对比：**2h 预算最佳 agent 得分约为人类 4 倍，8h/32h 人类反超**。[仓库](https://github.com/METR/RE-Bench) MIT 约 171★；**2026-10-20 起任务已弃用**（替代物待核实）。"时间预算×人类专家锚定"范式仍是黄金引用，但不应再以之为现役跑分目标。来源：[METR 博客](https://metr.org/blog/2024-11-22-evaluating-r-d-capabilities-of-llms/)、[arXiv:2411.15114](https://arxiv.org/abs/2411.15114)。
- **ScienceAgentBench（OSU NLP，ICLR 2025）**：102 任务源自 44 篇同行评审论文，覆盖生物信息/计算化学/GIS/心理认知神经 4 学科；给数据集+任务描述，agent 写 Python 完成数据驱动发现，按执行结果+rubric 评分。最佳独立解题 32.4%（self-debug+o3-medium 榜首 33.33%，[HAL 榜](https://hal.cs.princeton.edu/scienceagentbench)）。[仓库](https://github.com/OSU-NLP-Group/ScienceAgentBench) MIT 约 184★。**任务真实、执行可验证、成本低——最适合科研工作台做"质量面板"的基准**；局限：规模小、偏数据分析、不含湿实验。[arXiv:2410.05080](https://arxiv.org/abs/2410.05080)。
- **CORE-Bench（Princeton，2024-09）**：计算可复现性——270 任务/90 篇论文（CS/社科/医学），Python/R；三档难度：Easy（代码+数据+指令）/Medium（README/Dockerfile）/Hard（仅论文 PDF+代码数据）；Docker 隔离。CORE-Agent（GPT-4o）约 60%/57.8%/21.5%。[仓库](https://github.com/siegelz/core-bench) MIT 约 80★，最后提交 2025-04；[HAL Hard 榜](https://hal.cs.princeton.edu/corebench_hard)在维护。**与"可信科研/可复现"叙事直接对口**；环境搭建脆弱、依赖老代码。[arXiv:2409.11363](https://arxiv.org/abs/2409.11363)。
- **SciCode（NeurIPS 2024 D&B）**：80 主问题/338 子问题，16 子领域（物理/数学/化学/生物/材料），科学家手写背景+数值单元测试；发布时 Claude 3.5 Sonnet 主问题全对率仅 4.6%，o3-mini-low ~10.8%。[仓库](https://github.com/scicode-bench/SciCode) Apache-2.0。**区分"会写代码"与"懂科学"**，适合模型选型；纯函数级，不测长程 agent。[arXiv:2407.13168](https://arxiv.org/abs/2407.13168)。
- **MLE-bench**：见 §4.2（75 Kaggle 赛、奖牌线判分、2026-04 暂停新提交）。

### 8.2 Idea 生成与研究社区模拟

- **IdeaBench**（UVA 等，KDD 2025）：2,374 篇高影响论文+29,408 条 insight，8 领域；GPT-4o 评委、"Insight Score"相对质量评新颖性/可行性。官方仓库未见（待核实）。[arXiv:2411.02429](https://arxiv.org/abs/2411.02429)。
- **LiveIdeaBench**（Nature Communications 2025）：单关键词提示测发散思维，5 维（原创/可行/流畅/灵活/清晰）评 41 模型；[仓库](https://github.com/x66ccff/liveideabench) MIT 约 40★。
- **ResearchTown**（UIUC，ICML 2025）：科研社区建成"研究者 agent+论文数据"图，TextGNN 消息传递模拟读/写/审稿；[仓库](https://github.com/ulab-uiuc/research-town) Apache-2.0 约 217★。**多角色图结构对 Polynoia 角色预设（coordinator/评审）有架构借鉴价值**。
- **AI Idea Bench 2025**：3,495 篇论文（[仓库](https://github.com/yansheng-qiu/AI_Idea_Bench_2025)）。
- 注意：idea 类评测依赖 LLM 评委、主观性强，**只宜内部参考，不宜对外宣传**。

### 8.3 2025–2026 新基准

| 基准 | 机构/年份 | 规模与内容 | 意义 |
|---|---|---|---|
| HLE（[lastexam.ai](https://lastexam.ai/)） | CAIS+Scale AI 2025 | 2,500 道专家级难题、100+ 学科，公开+私有防污染集；2026-11 榜首 Gemini 3 Pro 38.3% | 知识/推理选型，非 agent 流程 |
| LAB-Bench（[仓库](https://github.com/Future-House/LAB-Bench)） | FutureHouse 2024 | 2,457 道生物研究实用选择题，8 类（LitQA2/DbQA/SeqQA/克隆/图表/协议/补充材料） | PaperQA2 曾在 LitQA2 超人类；许可证待核实 |
| BixBench（[仓库](https://github.com/Future-House/BixBench)） | FutureHouse 2025 | 50+ 真实生信分析场景，开放式多步 notebook；最佳 agent 仅 ~17% | **最贴近"实验分析师"角色的现役难题** |
| DiscoveryBench | AI2，ICLR 2025 | 264 真实任务（6 领域）+903 合成，评从数据提出可验证假设 | 数据驱动发现评测 |
| SciGym | 2025-07 | SBML 系统生物学"干实验"模拟，评迭代实验设计-分析闭环 | 实验设计闭环评测 |
| MLR-Bench（[仓库](https://github.com/chchenhui/mlrbench)） | NeurIPS 2025 D&B | 开放式 ML 研究全流程（idea→实验→论文）+MLR-Judge 自动评审 | 全流程评测+自动评审 |
| SciBench | UCLA 2023 | 695 道大学教材理科题，闭卷推理 | 非 agent，模型选型 |
| WildClawBench（[仓库](https://github.com/internlm/WildClawBench)） | InternLM 2026 | 60 个真实世界任务，Apache-2.0 | 通用 agent 评测补充 |

### 8.4 基准对比与使用结论

| 基准 | 规模 | 评什么 | 发布时最佳 | 现状（2026-11） | 对 Polynoia 用途 |
|---|---|---|---|---|---|
| PaperBench | 20 论文/8316 节点 | 端到端复现 | 21%（Claude3.5）；人类 41.4% | Code-Dev 变体新模型 93%（口径注意） | 白皮书引用/抽样回归 |
| RE-Bench | 7 环境/71 人次 | ML 研发 vs 人类 | 2h agent≈4×人类 | **2026-10 弃用** | 范式引用，不再跑分 |
| ScienceAgentBench | 102 任务 | 数据驱动发现 | 32.4% | HAL 榜首 33.3% | **质量面板首选** |
| CORE-Bench | 270 任务 | 计算可复现性 | Hard 21.5% | HAL Hard 榜维护中 | 可信度宣传+回归 |
| SciCode | 80 主/338 子 | 科学代码生成 | 4.6% | 新模型提升（待核实） | 模型选型 |
| MLE-bench | 75 Kaggle | ML 工程 | 16.9% | 头部 60%+；暂停新提交 | 工程能力参考 |
| BixBench | 50+ 场景 | 生信分析 | ~17% | 活跃 | 实验分析师角色评测 |
| IdeaBench/LiveIdeaBench | 2374 论文/41 模型 | idea 质量 | — | Nature Comms 发表 | 仅内部参考 |

**结论**：① ScienceAgentBench/CORE-Bench 执行可验证、成本低，与"实验分析师+可复现"卖点直接对口，适合内置回归并对外展示通过率；② PaperBench/RE-Bench 贵且锚定人类专家，适合白皮书引用而非自跑；③ **口径与时效是可信度宣传的生命线**——任何跑分必须标注变体、版本、日期（Code-Dev 93% vs 全量 21%；RE-Bench 已弃用），否则反噬产品可信度，这恰是 local-first"可审计"叙事的用武之地。

---

## 9. 领域科学 Agent 与实验室自动化

> 共同范式：**LLM + 专家工具集 + 批评/反思 +（模拟或机器人）闭环 + 人类确认门**。范式可迁移，硬件不可迁移。

### 9.1 化学

- **ChemCrow（EPFL White Lab 等）**：[仓库](https://github.com/ur-whitelab/chemcrow-public)，MIT，约 970★，121 commits、维护放缓。GPT-4 + **18 个专家工具**（反应/合成规划、RDKit 分子操作、安全性与管制化学品检查、文献抓取、网络搜索、Python REPL），LangChain MRKL/ReAct；完成驱虫剂合成、硫脲催化剂、发色团设计，GPT-4+人类专家双评；Nature Machine Intelligence 2024（[DOI](https://www.nature.com/articles/s42256-024-00832-8)）。`pip install chemcrow`，需 OPENAI_API_KEY（可选 SERP_API_KEY），无硬件。**风险**：双用途（论文自测化学武器前体合成）。**对系统的影响**："专家工具+安全检查门"是 skills 设计的直接模板。
- **Coscientist（CMU Gomes 组）**：[仓库](https://github.com/gomesgroup/coscientist)，**Apache-2.0+Commons Clause（限商用）**，约 214★。GPT-4 四模块：网络搜索/文档搜索/代码执行/**实验执行（Opentrons OT-2 液体处理机器人 Python API）**；自主规划并执行钯催化 Suzuki/Sonogashira 偶联、优化反应条件，"读文献→写代码→上机"闭环；Nature 2023-12（[DOI](https://www.nature.com/articles/s41586-023-06792-0)）。需 OT-2 机器人+试剂+OpenAI key，成本与安全风险高。**闭环思想可借鉴，硬件栈不可照搬，许可限商用**。
- **El Agente（多伦多 Aspuru-Guzik 组）**：层级多 agent 量子化学系统，自然语言→ORCA 计算工作流，自主完成大学级习题；Matter 2025-05（[论文](https://www.cell.com/matter/fulltext/S2590-2385(25)00306-6)）；平台 elagente.ca，代码开源情况待核实。

### 9.2 生物医学

- **BioDiscoveryAgent（斯坦福 snap-stanford）**：[仓库](https://github.com/snap-stanford/BioDiscoveryAgent)，MIT，约 133★，低活跃。Claude 3.5 Sonnet + 文献/基因搜索工具 + AI 批评者，闭环设计基因扰动（CRISPR 筛选）实验；无需训练 ML 模型，6 个数据集上比贝叶斯优化基线平均提升 21%、难任务 46%（[arXiv:2405.17631](https://arxiv.org/abs/2405.17631)）。pip+API key，纯计算。**把"实验设计"变成可评测的序贯决策**；依赖筛选数据集、泛化待验证。
- **CRISPR-GPT（斯坦福 Cong 实验室+普林斯顿）**：[仓库](https://github.com/cong-lab/crispr-gpt-pub)约 184★、未列许可证，**仅 "light version"，完整代码因生物安全/监管考虑暂不开放**。GPT-4o + 任务规划器/工具检索器/任务执行器；工具覆盖 CRISPR 系统选择、sgRNA 设计、递送方案、协议生成、验证与数据分析；非专家用户在其辅助下完成真实基因编辑实验设计；Nature Biomedical Engineering 2025-07（[DOI](https://www.nature.com/articles/s41551-025-01463-z)）。**"任务规划/工具检索/执行"三层 + 安全分级开源策略值得科研平台参考**。
- **Biomni（斯坦福）**：通用生物医学 agent，环境含 **150 专用工具+105 软件包+59 数据库**；免费 web（biomni.stanford.edu）+本地部署（需 API key）；Science 2026 发表（[DOI](https://www.science.org/doi/10.1126/science.adz4351)）；[仓库](https://github.com/snap-stanford/biomni)（star/许可证待核实）。**"工具+数据库+Know-How 库"的组织方式最接近通用科研工作台**。
- **FutureHouse 生态**：Aviary（gym 环境，见 §2.9）、Robin（Nature 2026）、**ether0**（2025-06，24B 开放权重化学推理模型，RL 训练）、Kosmos（见 §2.10）。Aviary 证明"agent 能力可训练"。

### 9.3 实验室自动化开源栈

- **PyLabRobot**：[仓库](https://github.com/PyLabRobot/pylabrobot)，MIT，约 650★，活跃。硬件无关液体处理 Python SDK，统一驱动 Hamilton STAR/Tecan/Opentrons OT-2；`pip install pylabrobot`。**"agent→机器人"的开源中间层**。
- **Opentrons API**：[仓库](https://github.com/Opentrons/opentrons)，Apache-2.0，约 535★、232 release，活跃。OT-2/Flex 官方软件与 Python Protocol API；需购买硬件（OT-2 约万元美元级，待核实）。
- **A-Lab（伯克利 Ceder 组）**：自主无机材料合成实验室，机器人+Materials Project+ARROWS3 规划+ML 解读 XRD，17 天合成 58 目标中 41 个新化合物；Nature 2023-11；**非开源**（定制硬件），且 2024 年 Chemistry World 分析质疑部分产物新颖性/表征（[报道](https://www.chemistryworld.com/news/new-analysis-raises-doubts-over-autonomous-labs-materials-discoveries/4018791.article)）——宣传"自主发现"时须注意此争议。

### 9.4 领域 Agent 对比表

| Agent | 机构 | 领域/闭环 | 模型 | 开源/许可 | Stars≈ | 硬件 |
|---|---|---|---|---|---|---|
| ChemCrow | EPFL | 化学规划，无湿实验 | GPT-4 | MIT | 970 | 无 |
| Coscientist | CMU | 化学，OT-2 上机闭环 | GPT-4 | Apache2+Commons Clause | 214 | OT-2 |
| BioDiscoveryAgent | 斯坦福 | 基因扰动设计，数据集闭环 | Claude3.5 | MIT | 133 | 无 |
| CRISPR-GPT | 斯坦福/普林斯顿 | 基因编辑设计+分析 | GPT-4o | 仅 light 版 | 184 | 无 |
| Aviary/Robin/ether0 | FutureHouse | 生物医学，文献+数据闭环 | 多模型/自训 24B | Apache2 | Robin 757；Aviary 287（另一来源 1.8k，待核实） | 无 |
| Biomni | 斯坦福 | 通用生物医学 | 多模型 | 待核实 | 待核实 | 无 |
| PyLabRobot/Opentrons | 社区/Opentrons | 液体处理中间层 | — | MIT/Apache2 | 650/535 | 液体工作站 |
| A-Lab | 伯克利 | 材料合成全闭环 | ML+机器人 | 闭源 | — | 定制机器人 |
| AI co-scientist | Google | 假设生成+实验验证 | Gemini2.0 | 闭源（LLNL 复刻开源） | — | 无 |
| El Agente | 多伦多 | 量子化学计算 | 多模型 | 待核实 | — | 无 |

**结论**：对通用科研平台（Polynoia）的借鉴点——ChemCrow 的工具组织与安全检查、CRISPR-GPT 的三层架构与安全分级开源、Biomni 的"工具+数据库+Know-How 库"；**把领域能力做成 skills，而非绑定机器人**。

---

## 10. 低代码工作流平台与中国生态

### 10.1 低代码编排平台

| 平台 | Stars≈（2026-11） | 许可证 | 科研模板/能力 | 边界 |
|---|---|---|---|---|
| [Dify](https://github.com/langgenius/dify) | 161k | Dify Open Source License（Apache-2.0 基础+附加条件：多租户 SaaS 限制、保留 logo） | 可视化 workflow+RAG+agent；Paper-Essence（定时抓 arXiv→LLM 筛选→精华推送）、文献综述 RAG 流水线 | 擅长确定性管道与知识库问答；长程自主实验/复杂调试弱 |
| [n8n](https://github.com/n8n-io/n8n) | 210k | Sustainable Use License（fair-code，**非 OSI 开源**） | 调度/webhook/400+ SaaS 集成；现成模板：[arXiv 监控+Gemini 过滤+邮件摘要](https://n8n.io/workflows/9859-monitor-ai-research-papers-with-gemini-powered-filtering-and-email-summaries/)、[arXiv+Weaviate 周趋势](https://n8n.io/workflows/5817-build-a-weekly-ai-trend-alerter-with-arxiv-and-weaviate/)、[arXiv+Notion 论文库](https://n8n.io/workflows/8847-daily-rag-research-paper-hub-with-arxiv-gemini-ai-and-notion/) | "文献外围自动化"，不做科研推理本体 |
| [Langflow](https://github.com/langflow-ai/langflow) | 156.6k | MIT | LangChain 系可视化 builder，组件可下钻改 Python；官方 [Research Briefing Generator](https://www.langflow.org/templates/use-langflow-to-generate-research-briefings-from-scientific-papers/) | "可视化+代码逃生舱" |
| [Flowise](https://github.com/FlowiseAI/Flowise) | 55.6k | Apache-2.0 | **2026-08-13 已归档停止维护**（维护者称 AI 编码 agent 兴起使可视化搭建需求下降，[公告](https://github.com/FlowiseAI/Flowise/discussions/6727)） | 新项目不建议选型 |

**与代码级框架的分工**：低代码 = 确定性管道+集成胶水，上手快、难做长程自主科研；代码级（LangGraph/OpenHands/CLI）= 深度工具控制、版本化、可复现，门槛高。**Polynoia 可把 n8n/Dify 的"arXiv 监控→过滤→综述→推送"模板形态吸收为内置 skills**，以 local-first+数据主权差异化。

### 10.2 中国生态简评（均注明开源与否）

- **知网 CNKI AI 科研助手**（[ai.cnki.net](https://ai.cnki.net/chat/home)）：华知大模型+知网全文语料，AI 增强检索、辅助研读、自动文献综述/写作；机构订阅+校园网 IP。**闭源**。优势：中文权威语料、引用可溯源；劣势：封闭生态、按库付费。
- **万方数据**（[wanfangdata.com.cn](https://www.wanfangdata.com.cn/)）：数亿条学术资源，AI 拟题/选题发现/定题测评/AI 分析报告。**闭源**，机构订阅；偏选题辅助，深度分析弱于知网。
- **维普**（[super.cqvip.com](https://super.cqvip.com/) 科创助手）：百维智搜语义检索、个性化 Agent 配置、智能选题、AI 研读、查重/AIGC 检测。**闭源**；检测+检索组合特色，Agent 能力较浅。
- **星火科研助手**（[paper.iflytek.com](https://paper.iflytek.com/)）：科大讯飞+中科院文献情报中心，2023-10 发布；成果调研/论文研读/学术写作，2.0 增多文档多模态问答、论文预审，现扩展综述生成、深度研究、科研技能库与 StarClaw 智能体。**闭源**，机构开通；**国内最接近"全流程科研工作台"的商业产品**。
- **秘塔学术**（[metasota.ai](https://metasota.ai/)）：无广告 AI 搜索学术模式，按北大核心/中科院分区/SCIE 筛选，回答附十几条来源，自动大纲/思维导图；中文全文多链到万方/维普检索页。**闭源**，免费+会员；轻量综述利器，全文获取与深度分析受限。
- **AMiner**（清华）：开放学术图谱+"沉思"AI 科研助手（GLM-Z1-Rumination 深度思考）；平台闭源、部分数据开放；学者画像与中文友好度是长项。
- **SciGLM**（清华 THUDM）：[仓库](https://github.com/THUDM/SciGLM)约 88★，开源科研推理 LLM 套件（6B）+SciInstruct 25.4 万条自反思指令数据；2024-01 后基本停更，未列许可证（待核实）。象征意义大于实用价值。

**结论**：中国生态闭源且语料驱动（自有文献库+订阅取胜），开源侧小而过时。**Polynoia 的机会在开源、本地数据主权，以及把中文文献源（导出/检索接口）接成 skills——这是海外基准与 agent 生态尚未覆盖的空档**。

---

## 11. 对 Polynoia 的影响分析与集成建议

> 本章把全部调研落到 Polynoia 的实际架构上：FastAPI 后端（`apps/server/polynoia`）、`research/` 模块（pdf_ingest / chunking / embeddings / indexer）、文献库与 RAG（fastembed/ONNX bge-small 本地或 OpenAI 兼容 API）、`mcp/tools.py`（含 `search_literature`）、13 个 builtin_skills（literature-review / experiment-data / academic-writing / research-synthesizer / data-analyst 等）、5 个研究角色预设（coordinator / 文献管理员 / 学术写作 / 同行评审 / 实验分析师）、Claude Code / Codex / OpenCode CLI 适配器、每 agent 独立 Git worktree。
> 诚实口径（2026-11-12 代码核对）：6/7 大赛方向有专属代码落地；**实验数据处理是唯一纯技能驱动方向**（无专属 UI/后端端点）；证据矩阵/主题综述是 agent 产物（md/CSV）而非专属面板。以下建议区分"补真实产品面"与"强化技能"。

### 11.1 现状与生态对位：差距在哪

| Polynoia 现有模块 | 生态最佳对位 | 差距 / 机会 |
|---|---|---|
| 本地文献 RAG（top-k 检索 + 引用到页） | PaperQA2（证据块 + RCS 评分 + 矛盾检测） | **引用可靠性升级**：从"检索拼接"到"证据评分 + 句级归因 + 矛盾检测" |
| literature-review skill | STORM outline + AutoSurvey 并行写作 + LitLLM 句级归因 + paper-search-mcp 多源 fallback | 综述 pipeline 结构化、多源检索、纳入排除流程已有雏形，可补证据矩阵面板 |
| experiment-data skill（纯技能驱动） | AIDE 树搜索 + AutoKaggle 阶段门禁/单测 + MLE-STAR 消融/泄漏检查 + Aviary Jupyter 沙箱 | **最大短板**：无实验搜索策略、无执行隔离、无质检门禁；也是最大差异化机会 |
| 角色预设 + 群聊编排 | CrewAI 角色分工 / co-scientist Elo 锦标赛 / ResearchTown 图结构 | 编排是自建薄层，方向正确；可补假设排序与评审迭代机制 |
| 持久工作记忆（agent/会话/项目三级） | Kosmos world model / AgentRxiv 成果库 / HASTE 技能积累 | 记忆已有三级 scope，可升级为"科研世界模型"（假设-实验-证据状态机） |
| CLI 适配器 + worktree | AI-Scientist v3 / DeerFlow 2.0 / OpenHands SDK | **架构同构，站在趋势正确一侧**；可借鉴 v3 六阶段与 SDK 沙箱抽象 |
| 质量面板（agent 可靠性） | ScienceAgentBench / CORE-Bench / BixBench | 可接入执行可验证的基准做回归，让面板有客观数据 |
| builtin_skills 分发 | Claude plugin marketplace / npx skills / Qoder 市场 / AcademicForge | 一源多发，扩大生态影响（大赛加分项） |

### 11.2 分级集成建议

**A 级：直接复用（低风险，MIT/Apache、活跃、MCP/skill 形态）**

| 项 | 接入方式 | 新增依赖/key | 许可证影响 |
|---|---|---|---|
| zotero-mcp（或 Qoder 官方 Zotero 连接器） | 外部 MCP 挂到后端 / 适配器配置 | Zotero 客户端（本地模式免 key）或 Web API key | MIT，无传染 |
| arxiv-mcp-server | 同上，uvx 即装 | 可选 S2 key | Apache-2.0，保留署名 |
| paper-search-mcp | 同上；**禁用 Sci-Hub/Google Scholar 源** | Unpaywall email、可选 CORE key | MIT |
| anthropics/skills document-skills | 打包进 builtin_skills 或 plugin 引用 | 无 | Apache-2.0 |
| K-Dense scientific-agent-skills（选择性吸收：statsmodels/visualization/scanpy 等） | 审读后并入 builtin_skills | 部分需 Python 科学栈 | MIT |
| 官方 memory / sequential-thinking MCP | 适配器配置 | 无 | MIT |
| PaperQA2 | 可选深读引擎（pip），或仅借鉴 RCS 设计 | LLM key（可本地 Ollama） | Apache-2.0 |

**B 级：借鉴设计、自建实现（不引入依赖，零许可风险）**

1. **文献 RAG 证据化**（P0）：借鉴 PaperQA2 RCS——对每个 chunk 生成带相关性评分的证据摘要，答案句级归因到"论文+页+证据块"，加矛盾检测。改造 `research/indexer.py` + `search_literature` 工具。这是文献方向从"能用"到"可信"的关键一步。
2. **experiment-data skill 强化**（P0）：写入 AIDE 的 draft/debug/improve 迭代算子 + AutoKaggle 阶段门禁与单元测试 + MLE-STAR 的数据泄漏检查与消融验证 + DS-Agent 的案例沉淀（成功实验存为可检索案例）。执行层借 OpenHands SDK 的 runtime 抽象或 Aviary 的 Jupyter 沙箱思路，在 worktree 内加进程/容器隔离。**若补专属 UI/后端端点，则把唯一纯技能方向升级为真实产品面（大赛诚实口径下的最大补强点）**。
3. **literature-review skill 升级**（P1）：STORM 多视角提问→outline→并行分节写作→LitLLM 句级归因→引用核验（Crossref/S2 DOI 校验）；检索层用 paper-search-mcp 的 fallback 策略。
4. **deep-research skill 新增**（P1）：三阶段架构（澄清→supervisor+并行 researcher 上下文隔离→写作分离），用 Claude Code 子代理承载并行 researcher；加 Jina 式 token 预算、URL/问题去重、强制收敛。
5. **假设生成与排序**（P2）：co-scientist 的 Elo 锦标赛 + Reflection/Meta-review 角色（LLNL 有开源复刻可参考）；SciAgents 的本体图谱路径采样可基于本地文献库构建。
6. **长任务科研记忆**（P2）：Kosmos world model 思想——把"假设-实验-证据-结论"做成结构化状态，在文献 agent 与实验 agent 间同步；AgentRxiv 思想——项目内研究成果库，跨会话累积引用。
7. **MCP 工具设计原则**：SWE-agent ACI——小接口、即时反馈、防呆校验（lint/单测门禁）。

**C 级：重点跟踪（对标精读，暂不集成）**

DeerFlow 2.0（MIT，形态最接近，fork 级精读）、alphaXiv OpenResearch（理念最接近）、R&D-Agent（工业级同构）、MLEvolve（最强 Apache-2.0 MLE 系统）、deepagents（官方 harness 承接者）、Biomni（工具+数据库+Know-How 组织）、HASTE（技能积累提分范式）、AI-Scientist v3（六阶段+共享内存）。

**D 级：评测回归（质量面板客观化）**

- 首选：ScienceAgentBench（102 任务，执行可验证，CPU 可跑大部分）+ CORE-Bench Easy/Medium 抽样（Docker）；生物方向加 BixBench 抽样。
- 可选：MLE-bench Lite（22 题，需 A10 级 GPU + 数天跑批，成本高，慎入）。
- 仅引用不跑：PaperBench、RE-Bench（已弃用）。**对外展示必须标注变体/版本/日期**。

**E 级：避免 / 谨慎清单**

| 类别 | 项 | 原因 |
|---|---|---|
| 不作新依赖 | AutoGen、MetaGPT、TaskWeaver、MLGym、Flowise、E2B MCP、Smithery 托管代理 | 维护模式/归档/关停 |
| 许可红线 | AI-Researcher、X-Master、ResearchAgent（无 LICENSE）；AIRA-dojo/AIRS-Bench、imbad0202 skills（CC-BY-NC）；AERS（CC-BY-SA）；gpt_academic（GPL）；Coscientist（Commons Clause）；Sakana v1/v2（披露条款） | 商用/参赛集成须先过许可审查；只借思想不抄代码 |
| 合规风险 | Google Scholar 代理源、Sci-Hub 源 | 反爬+版权合规 |
| 安全红线 | 未审读的第三方 MCP/Skill、delete_file 类高危工具、默认本地裸执行 | ToxicSkills 36% 注入率；必须白名单+pin+沙箱+人工确认 |
| 质量红线 | CycleResearcher 式"不跑实验直接生成结果"、无引用核验的综述输出 | 编造数据/幻觉引用风险最高 |

### 11.3 落地路线图建议（结合大赛语境）

| 优先级 | 工作项 | 对应大赛方向 | 形态（诚实口径） | 预估工作量 |
|---|---|---|---|---|
| P0 | 文献 RAG 证据化（RCS+句级归因+矛盾检测） | 文献整理与综述 / RAG 问答 | 真实后端改造 | 1–2 周 |
| P0 | experiment-data 强化（迭代算子+门禁+泄漏检查+沙箱） | 实验数据处理 | 技能强化；**补专属端点/UI 则升级为真实产品面** | 1–2 周（技能）/ +1–2 周（产品面） |
| P0 | 复用 zotero/arxiv/paper-search MCP | 文献 / Agent 工作流 | 真实集成（配置+审读） | 2–3 天 |
| P1 | deep-research skill + literature-review 升级 | 垂直 Copilot / Agent 工作流 | 技能驱动 | 1 周 |
| P1 | 质量面板接入 ScienceAgentBench/CORE-Bench 抽样回归 | 智能体（可信度） | 真实后端+评测脚本 | 1–2 周 |
| P1 | builtin_skills 一源多发（Claude plugin + npx skills + Qoder 市场） | 生态影响 | 真实打包发布 | 2–3 天 |
| P2 | 科研 world model 记忆 + 假设 Elo 排序 + 并行实验轨迹 | 智能体 / Agent 工作流 | 真实后端改造 | 2–4 周 |
| P2 | 本地科研模型可选端点（Intern-S1 蒸馏版/Tongyi-DR 量化，视显存） | RAG / Copilot | 配置级集成 | 视硬件 |

### 11.4 对系统资源的总体影响

- **算力**：A/B 级建议基本不新增 GPU 需求（本地 embedding 已有）；MLE-bench Lite 与本地大模型（30B+ BF16 约 60GB 显存）是重算力项，默认关闭、可选开启。
- **外部服务**：新增 S2/OpenAlex/arXiv/Unpaywall/CORE 等免费 API（注意 2026 限流与计费变化，§3.9）；搜索类 skill 需 Tavily/Serper/Brave 之一（多通道降级+缓存）；LLM 成本随深研/实验迭代上升，**必须设 token 预算上限 + 廉价模型做 worker**（DS-Agent 范式：贵模型攒经验、便宜模型用经验）。
- **安全面**：第三方 MCP/Skill 引入 tool poisoning 与供应链风险（§6.7/§7.7）；实验代码执行必须隔离（worktree + 进程/容器沙箱）；高危工具（删除、外发、写库）人工确认。**这些关卡本身可做成产品卖点："可审计、可复现、数据不出本机"**。
- **维护负担**：生态生命周期短（ODR 18 个月归档、Smithery 关停）——**抄设计不抄依赖**；直接复用的 MCP 一律 pin 版本、定期复核活跃度；学术 API 政策每年变动，需集中封装便于切换。
- **伦理与合规**：产品应内置 **AI 生成披露**（Sakana 许可与 Carl 撤稿事件的行业共识）与**人类审核关卡**；参赛材料引用基准成绩必须标注口径。

---

## 12. 风险清单与许可证速查

### 12.1 许可证速查表（集成前必查）

| 许可证类型 | 项目 | 对商用/参赛产品的影响 |
|---|---|---|
| MIT / Apache-2.0（可放心） | AgentLab、AIDE、MLEvolve、OpenHands、LangGraph、deepagents、CrewAI、smolagents、CAMEL、PaperQA2、GPT Researcher、STORM、Open Notebook、zotero-mcp、paper-search-mcp、biomcp、anthropics/skills、K-Dense 两件套、AI-Scientist v3、Intern-S1、Tongyi-DR、MiroThinker、Aviary/Robin、SciAgents、pandas-ai、PyLabRobot | 保留署名/ NOTICE 即可 |
| 自定义（含义务条款） | Sakana v1/v2（**AI 生成披露义务**+用途限制）、CycleResearcher 权重（禁止未披露投稿）、Dify（多租户 SaaS 限制+logo）、n8n（fair-code 非 OSI） | 逐条阅读；披露义务可内化为产品功能 |
| 传染性 | gpt_academic（GPL-3.0）、AERS（CC BY-SA 4.0）、Zotero 插件（AGPL） | 代码/内容不可并入闭源产品；独立进程调用需法律评估 |
| 非商用 | AIRA-dojo/AIRS-Bench/MLGym（CC-BY-NC）、imbad0202 skills（CC BY-NC）、Coscientist（Commons Clause） | **禁止商用集成**，只借思想 |
| 无 LICENSE（法律风险） | AI-Researcher、X-Master、ResearchAgent、ChatPaper（NOASSERTION）、SurveyForge（待核实）、CRISPR-GPT（仅 light 版）、MLE-agent 部分（待核实） | 默认保留所有权利——**不抄代码，只借鉴论文思想** |

### 12.2 安全检查清单（第三方 MCP / Skill 引入时）

1. 白名单 + pin 版本，禁自动更新；来源以官方 registry/GitHub 活跃度为准。
2. 安装前人工审读 tool description 与 SKILL.md 全文（tool poisoning 藏于描述文本）。
3. 最小权限：只读 token、限定 filesystem 目录、禁用 delete/外发类工具或加人工确认。
4. 代码执行一律沙箱（Docker/E2B SDK/受限进程）；pandas-ai 类工具强制沙箱。
5. 用 mcp-scan 类工具扫描；警惕 typosquatting 与刷星仓库。
6. 学术 API key 集中管理、限流缓存；Unpaywall 必须带 email（合规要求）。

### 12.3 宣传与评测口径风险

- 基准成绩必须标注**变体/模型/日期**（PaperBench Code-Dev 93% ≠ 全量执行 21%；MLEvolve 自称 65.3% vs 榜单 61.3%）。
- RE-Bench 已弃用、MLE-bench 暂停新提交——不再以之为现役跑分目标。
- "AI 论文过评审"事件均有披露争议背景——产品叙事强调**人机协作与可审计**，而非"全自动写论文"。
- Kosmos"相当于专家 6 个月"、A-Lab"41 个新化合物"等宣传口径均有第三方质疑——引用时注明出处与争议。

### 12.4 待核实事项汇总（发布前二次确认）

AI-Researcher/SurveyForge/ChatPaper/X-Master/MLE-agent/RD-Agent/ML-Master 的确切许可证；paper-qa wiki 模式现状；Undermind/SciSpace 现价；S2/PubMed 限流的官方口径（二手来源交叉核实）；MLE-STAR 是否开源；MLEvolve 65.3% 与榜单 61.3% 口径差异；Litmaps MCP 细节；AERS star 数；Zochi 架构与模型；Intern-S1 蒸馏小版本；部分 2026 年事件（Nature 发表、v3 发布、Smithery 关停等）来自本次网络调研，对外引用前建议按文中链接复核原文。

---

## 13. 参考资料（按板块分组的主要来源）

**端到端系统**：[Sakana v1](https://github.com/SakanaAI/AI-Scientist) / [v2](https://github.com/SakanaAI/AI-Scientist-v2) / [v3](https://github.com/SakanaAI/AI-Scientist-v3) / [v2 论文](https://arxiv.org/abs/2504.08066) / [workshop 事件](https://sakana.ai/ai-scientist-first-publication/) / [Nature 论文](https://www.nature.com/articles/s41586-026-10265-5) / [v3 技术报告](https://pub.sakana.ai/agentic-scientist/)；[AgentLaboratory](https://github.com/SamuelSchmidgall/AgentLaboratory) / [论文](https://arxiv.org/abs/2501.04227) / [AgentRxiv](https://agentrxiv.github.io/)；[AI-Researcher](https://github.com/HKUDS/AI-Researcher)；[CycleResearcher](https://github.com/zhu-minjun/Researcher) / [HF 模型卡](https://huggingface.co/WestlakeNLP/CycleResearcher-12B)；[ResearchAgent](https://github.com/JinheonBaek/ResearchAgent)；[SciAgents](https://github.com/lamm-mit/SciAgentsDiscovery)；[Zochi](https://github.com/IntologyAI/Zochi) / [casrai 伦理分析](https://casrai.org/news/fully-ai-generated-papers-passing-peer-review-zochi-sakana) / [Undark](https://undark.org/2026/01/26/ai-scientists-human-research/)；[Carl 博客](https://www.autoscience.ai/blog/carl-full-paper)；[co-scientist 博客](https://research.google/blog/accelerating-scientific-breakthroughs-with-an-ai-co-scientist/) / [论文](https://arxiv.org/html/2502.18864v1) / [LLNL 复刻](https://github.com/llnl/open-ai-co-scientist)；[Robin](https://github.com/Future-House/robin) / [Nature](https://www.nature.com/articles/s41586-026-10652-y) / [Aviary](https://github.com/Future-House/aviary)；[Kosmos 公告](https://edisonscientific.com/news/announcing-kosmos) / [论文](https://arxiv.org/abs/2511.02824)；[Intern-S1](https://huggingface.co/Internlm/Intern-S1) / [Intern-S1-Pro](https://www.shlab.org.cn/news/5444227) / [端砚](https://discovery.intern-ai.org.cn/app)；[X-Master](https://github.com/sjtu-sai-agents/X-Master)。

**文献工具与 API**：[gpt-researcher](https://github.com/assafelovic/gpt-researcher) / [storm](https://github.com/stanford-oval/storm) / [paper-qa](https://github.com/future-house/paper-qa) / [PaperQA2 论文](https://arxiv.org/html/2409.13740v1) / [AutoSurvey](https://github.com/AutoSurveys/AutoSurvey) / [SurveyForge](https://github.com/InternScience/SurveyForge) / [LitLLM](https://github.com/litllm/litllm) / [gpt_academic](https://github.com/binary-husky/gpt_academic) / [ChatPaper](https://github.com/kaixindelele/ChatPaper) / [zotero-gpt](https://github.com/MuiseDestiny/zotero-gpt) / [zotero-mcp](https://github.com/54yyyu/zotero-mcp) / [open-notebook](https://github.com/lfnovo/open-notebook) / [SurfSense](https://github.com/MODSetter/SurfSense) / [OpenResearch](https://github.com/alphaXiv/OpenResearch) / [papermill](https://github.com/nteract/papermill) / [AstaBench](https://github.com/allenai/asta-bench)；[S2 API](https://www.semanticscholar.org/product/api) / [OpenAlex 新定价](https://blog.openalex.org/openalex-api-new-features-and-usage-based-pricing/) / [arXiv API](https://info.arxiv.org/help/api/index.html) / [CORE](https://core.ac.uk/services/api) / [Unpaywall](https://unpaywall.org/products/api) / [Crossref 限流公告](https://www.crossref.org/blog/announcing-changes-to-rest-api-rate-limits/) / [Europe PMC](https://europepmc.org/RestfulWebService)；[Elicit](https://elicit.com/pricing) / [Consensus](https://consensus.app/search/) / [Undermind](https://www.undermind.ai/) / [SciSpace](https://scispace.com/) / [Gemini Notebook 更名](https://blog.google/innovation-and-ai/products/gemini-notebook/notebooklm-gemini-notebook/) / [Scite MCP](https://www.researchsolutions.com/resources/press-releases/research-solutions-launches-scite-mcp-connecting-chatgpt-claude-and-other-ai-tools-to-scientific-literature)。

**实验 Agent**：[aideml](https://github.com/WecoAI/aideml) / [AIDE 论文](https://arxiv.org/abs/2502.13138) / [mle-bench](https://github.com/openai/mle-bench) / [排行榜](https://www.mlebench.com/) / [MLE-agent](https://github.com/MLSysOps/MLE-agent) / [DS-Agent](https://github.com/guosyjlu/DS-Agent) / [AutoKaggle](https://github.com/multimodal-art-projection/AutoKaggle) / [MetaGPT](https://github.com/FoundationAgents/MetaGPT) / [Data Interpreter 论文](https://arxiv.org/abs/2402.18679) / [SELA](https://arxiv.org/abs/2410.17238) / [TaskWeaver](https://github.com/microsoft/TaskWeaver) / [OpenHands](https://github.com/OpenHands/openhands) / [SDK 论文](https://arxiv.org/html/2511.03690v1) / [SWE-agent](https://github.com/swe-agent/swe-agent) / [mini-swe-agent](https://github.com/swe-agent/mini-swe-agent) / [MLGym](https://github.com/facebookresearch/MLGym) / [AIRA-dojo](https://github.com/facebookresearch/aira-dojo/) / [MLAgentBench](https://github.com/snap-stanford/mlagentbench) / [CodeAct 论文](https://arxiv.org/abs/2402.01030) / [pandas-ai](https://github.com/sinaptik-ai/pandas-ai) / [RD-Agent](https://github.com/microsoft/RD-Agent) / [MLE-STAR](https://arxiv.org/abs/2506.15692) / [ML-Master](https://github.com/sjtu-sai-agents/ML-Master) / [MLEvolve](https://github.com/InternScience/MLEvolve) / [HASTE](https://arxiv.org/html/2606.30911v2)。

**框架与 Deep Research**：[langgraph](https://github.com/langchain-ai/langgraph) / [deepagents](https://github.com/langchain-ai/deepagents) / [autogen](https://github.com/microsoft/autogen) / [Agent Framework 迁移指南](https://learn.microsoft.com/en-us/agent-framework/migration-guide/from-autogen/) / [ag2](https://github.com/ag2ai/ag2) / [crewAI](https://github.com/crewAIInc/crewAI) / [smolagents](https://github.com/huggingface/smolagents) / [camel](https://github.com/camel-ai/camel) / [openai-agents-python](https://github.com/openai/openai-agents-python) / [adk-python](https://github.com/google/adk-python) / [pydantic-ai](https://github.com/pydantic/pydantic-ai)；[open_deep_research](https://github.com/langchain-ai/open_deep_research) / [HF open_deep_research](https://github.com/huggingface/smolagents/blob/main/examples/open_deep_research/README.md) / [node-DeepResearch](https://github.com/jina-ai/node-DeepResearch) / [deer-flow](https://github.com/bytedance/deer-flow) / [Tongyi DeepResearch](https://github.com/Alibaba-NLP/DeepResearch) / [技术报告](https://arxiv.org/html/2510.24701v2) / [MiroThinker](https://github.com/MiroMindAI/MiroThinker) / [MiroFlow](https://github.com/MiroMindAI/MiroFlow) / [Auto-Deep-Research](https://github.com/HKUDS/Auto-Deep-Research)；[OpenAI DR](https://openai.com/index/introducing-deep-research/) / [Gemini DR API](https://aistudio.google.com/docs/deep-research) / [Perplexity DR](https://www.perplexity.ai/hub/blog/introducing-perplexity-deep-research)。

**MCP 与 Skills**：[arxiv-mcp-server](https://github.com/blazickjp/arxiv-mcp-server) / [paper-search-mcp](https://github.com/openags/paper-search-mcp) / [biomcp](https://github.com/genomoncology/biomcp) / [mcp-scholarly](https://github.com/adityak74/mcp-scholarly) / [mcp-obsidian](https://github.com/MarkusPfundstein/mcp-obsidian) / [semantic-scholar-fastmcp](https://github.com/zongmin-yu/semantic-scholar-fastmcp-mcp-server) / [pubmed-mcp-server](https://github.com/cyanheads/pubmed-mcp-server) / [openalex-mcp-server](https://github.com/cyanheads/openalex-mcp-server) / [crossref-mcp-server](https://github.com/cyanheads/crossref-mcp-server) / [patent_mcp_server](https://github.com/riemannzeta/patent_mcp_server) / [AlphaFold-MCP](https://github.com/augmented-nature/alphafold-mcp-server) / [github-mcp-server](https://github.com/github/github-mcp-server) / [modelcontextprotocol/servers](https://github.com/modelcontextprotocol/servers) / [MCP Registry 公告](https://blog.modelcontextprotocol.io/posts/2025-09-08-mcp-registry-preview/) / [Arcade 收购 Smithery](https://www.forbes.com/sites/janakirammsv/2026/08/10/arcade-acquires-smithery-to-own-the-agent-tool-supply-chain/) / [mcp.so](https://mcp.so/) / [Glama](https://glama.ai/mcp/servers)；[anthropics/skills](https://github.com/anthropics/skills) / [Skills 工程博客](https://www.anthropic.com/engineering/equipping-agents-for-the-real-world-with-agent-skills) / [Claude Code Plugins](https://code.claude.com/docs/en/plugins) / [vercel-labs/skills](https://github.com/vercel-labs/skills) / [awesome-claude-skills](https://github.com/ComposioHQ/awesome-claude-skills) / [K-Dense scientific-agent-skills](https://github.com/k-dense-ai/scientific-agent-skills) / [claude-scientific-writer](https://github.com/K-Dense-AI/claude-scientific-writer) / [AERS](https://github.com/brycewang-stanford/Auto-Empirical-Research-Skills) / [academic-research-skills](https://github.com/imbad0202/academic-research-skills) / [他山科研 Skills](https://developer.aliyun.com/article/1754239) / [AcademicForge](https://hughyau.com/AcademicForge/) / [Claude for Life Sciences](https://www.anthropic.com/news/claude-for-life-sciences) / [Qoder 市场](https://qoder.com/zh/marketplace) / [Qoder 插件文档](https://docs.qoder.com/zh/cli/plugins) / [ModelScope Skills](https://www.modelscope.cn/skills)；安全：[Invariant tool poisoning](https://invariantlabs.ai/blog/mcp-security-notification-tool-poisoning-attacks) / [MCPTox](https://arxiv.org/html/2508.14925v1) / [Snyk postmark-mcp](https://snyk.io/blog/malicious-mcp-server-on-npm-postmark-mcp-harvests-emails/) / [Snyk ToxicSkills](https://snyk.io/blog/toxicskills-malicious-ai-agent-skills-clawhub/) / [Datadog 恶意 Skills](https://securitylabs.datadoghq.com/articles/malicious-skills-supply-chain-risks-in-coding-agents-with-dynamic-context/)。

**基准与领域 Agent**：[PaperBench](https://openai.com/index/paperbench/) / [arXiv](https://arxiv.org/abs/2504.01848) / [RE-Bench](https://metr.org/blog/2024-11-22-evaluating-r-d-capabilities-of-llms/) / [ScienceAgentBench](https://github.com/OSU-NLP-Group/ScienceAgentBench) / [HAL 榜](https://hal.cs.princeton.edu/scienceagentbench) / [CORE-Bench](https://arxiv.org/abs/2409.11363) / [SciCode](https://github.com/scicode-bench/SciCode) / [LiveIdeaBench](https://github.com/x66ccff/liveideabench) / [ResearchTown](https://github.com/ulab-uiuc/research-town) / [HLE](https://lastexam.ai/) / [LAB-Bench](https://github.com/Future-House/LAB-Bench) / [BixBench](https://github.com/Future-House/BixBench) / [MLR-Bench](https://github.com/chchenhui/mlrbench) / [WildClawBench](https://github.com/internlm/WildClawBench)；[ChemCrow](https://github.com/ur-whitelab/chemcrow-public) / [Nature MI](https://www.nature.com/articles/s42256-024-00832-8) / [Coscientist](https://github.com/gomesgroup/coscientist) / [Nature](https://www.nature.com/articles/s41586-023-06792-0) / [BioDiscoveryAgent](https://github.com/snap-stanford/BioDiscoveryAgent) / [CRISPR-GPT](https://github.com/cong-lab/crispr-gpt-pub) / [Nature BME](https://www.nature.com/articles/s41551-025-01463-z) / [Biomni](https://github.com/snap-stanford/biomni) / [Science](https://www.science.org/doi/10.1126/science.adz4351) / [PyLabRobot](https://github.com/PyLabRobot/pylabrobot) / [Opentrons](https://github.com/Opentrons/opentrons) / [A-Lab 质疑报道](https://www.chemistryworld.com/news/new-analysis-raises-doubts-over-autonomous-labs-materials-discoveries/4018791.article) / [El Agente](https://www.cell.com/matter/fulltext/S2590-2385(25)00306-6)。

**平台与中国生态**：[Dify](https://github.com/langgenius/dify) / [n8n](https://github.com/n8n-io/n8n) / [Langflow](https://github.com/langflow-ai/langflow) / [Flowise 归档公告](https://github.com/FlowiseAI/Flowise/discussions/6727)；[知网 AI](https://ai.cnki.net/chat/home) / [万方](https://www.wanfangdata.com.cn/) / [维普科创助手](https://super.cqvip.com/) / [星火科研助手](https://paper.iflytek.com/) / [秘塔学术](https://metasota.ai/) / [SciGLM](https://github.com/THUDM/SciGLM)。

---

*报告完。调研执行：6 路并行网络调研 + Qoder 市场实测；所有 star 数为 2026-11-12 约数；"待核实"项对外引用前请按链接复核原文。*