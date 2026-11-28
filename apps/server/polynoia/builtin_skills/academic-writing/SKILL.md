---
name: academic-writing
description: 结构化学术写作流水线：澄清 brief → 多视角大纲（人工审批）→ 分节写作 → 句级归因与引用核验 → 评审-修改闭环 → 精修交付。捆绑理工/人文社科学科规范包（profiles/），支持论文、综述、学位论文、报告。适用于学术写作、论文流水线、大纲审批、分节写作、评审轮次、引用核验、润色精修。
---

# Academic Writing · 结构化写作流水线

写作质量 = 证据 grounding × 结构化流水线 × 评审闭环 × 人工关卡。本技能把这条公式编码为可执行流程；单人执行按同一顺序自查，团队执行由协调者按阶段派活。

## 学科规范包（先选学科再动笔）

动笔前确认**学科 + venue/论文类型**（brief 澄清的一问），然后读取本技能目录下对应 profile（渐进披露，只加载选中的一份）：

- 理工（CS/AI/工程/实验科学）→ `profiles/stem.md`
- 人文社科（文哲史法社传）→ `profiles/humanities.md`

每份 profile 含：章节骨架（含可选节）+ 分节写作约定 + 引用体系 + 评审 rubric 要点 + venue 变体。覆盖优先级：**内置 profile（base）→ 用户提供的刊物/学校模版规范（override）→ 用户当次指令（top）**。选定的骨架与引用规范写入冻结契约（超长则落盘 workspace 文件、契约引路径）。综述型写作另走 literature-review 技能，引用与核验约定相同。

## 七阶段流水线

1. **澄清 brief**：把模糊需求压成结构化 brief——主题、范围/时间窗、读者、篇幅、证据边界、交付格式、学科+venue。用 `ask_user`（≤4 问，可分轮）确认；确认后 `remember(kind=decision)` 冻结。**brief 未确认不进入检索。**
2. **证据**：`search_literature` 检索证据块（配置了证据模型时优先用高 relevance_score + evidence_summary 的块）；纳入/排除标准先冻结；证据矩阵落盘。每个论断只能引用达标证据块。
3. **多视角大纲**：不一次拍脑袋——从方法/证据/反方/应用多视角提问（团队用 `discuss` 圆桌），检索回答后汇总大纲；大纲落盘 workspace 文件。
4. **大纲审批（关卡①）**：`ask_user` 批准/否决/附修改意见；批准后大纲冻结为写作契约（`remember(kind=contract)`，引大纲文件路径+关键约束）。用户答复后继续推进流水线。
5. **分节写作**：按冻结大纲逐节起草；每节只加载本节证据包；分节契约 = 大纲路径 + 引用规范 + 证据包路径 + **冻结术语表** + 该节验收标准。产物写入 workspace 文件，保留版本史。短文档（≤5 节）单写手串行即可（一致性更好）；长文档用多写手 contact 真并行分节（协调者把不同章节 dispatch 给不同写手，各自 worktree）——并行必漂移，成稿后的一致性 pass 不可省。
6. **归因核验**：句级归因自查（见下）+ `verify_citations` 逐条核验参考文献；mismatch/not_found 必须修正或显式标注，manual_review 项提交用户。不合格退回重写。
7. **评审闭环 → 精修交付（关卡②③）**：见下两节；终稿 `ask_user` 审批后统一交付，附 AI 生成披露。

## 句级归因（sentence-plan）

写每节前先规划：每句要说什么论断、引用哪个证据块。生成时执行：

- 每个经验性论断绑定证据块：文献 = `search_literature` 命中的 chunk_id（论文+页码+块）；实验数字 = run_id；文科一手材料 = material_id。
- 引用格式按 profile（编号制/作者-年/脚注/GB/T 7714）；正文引用与参考文献表一一对应。
- 无证据支撑的句子：标 `[待补证据]`（文科 `[材料不足]`）或删除，**绝不编造文献**。
- 只引用学术来源；转述忠实原文，不夸大、不断章取义。
- 图表证据块（kind=figure/table）的 caption 是**模型生成解读，不是原文**：以 caption 为检索线索，引用前按 asset_path 回看原图核验数字与结论，不得仅凭 caption 转述；caption 标 [caption 失败]/[未生成解读] 时不得据此引用。

## 评审-修改闭环

- 结构化评审：Major/Minor/Nit + 位置 + 修改建议 + 总体裁决（接收/小修/大修/拒稿）。
- 写手**逐条回应**：采纳的修改、不采纳的理由，写进修改说明。
- 意见与落盘分离：圆桌（discuss）只出意见；修改走 dispatch 落盘 → report → 复审。
- 每轮评审报告落盘（如 `reviews/round-N.md`），`remember(kind=artifact)` 索引；收敛裁决 `remember(kind=decision)`。
- **收敛判定：无 Major 且总体裁决达标即停**；设最大轮数（默认 3 轮）防打转；撞轮次上限仍未收敛 → `ask_user` 升级给用户定夺，不无限精修。

## 精修清单（成稿后独立 pass）

**先跑确定性脚本**（不占上下文）：`python scripts/consistency_check.py <稿件> [--bib refs.bib] [--glossary terms.txt] --out consistency.json`。它机械比对引用键↔文献表（dangling/uncited）、编号引用 [n] 越界、LaTeX `\label`/`\ref`（未定义引用/重复标签）、冻结术语表的缺失与变体拼写，输出 JSON 报告（exit 1 = 有硬伤）。先修掉报告里的硬伤，再做下面的人工/LLM 判断项：

1. 术语/记号全文一致（并行分节必查漂移；脚本 glossary_variants 是线索，最终由人/LLM 裁定是否统一）；
2. 图表与正文数字一致（每个数字 ↔ run_id/证据块）；出版图的机器可判定投稿规范（dpi/字体嵌入/字号/版心/标签/溯源）另过 scientific-delivery 的 `check_figure` 预检，缺失字段标 unknown 不伪造通过；
3. 引用编号与参考文献表一致（脚本比对 + `verify_citations` 传 inline_keys 查真实性）；
4. 摘要与结论对齐，主张不超出冻结边界；
5. 语言润色：改善衔接与措辞，**不改技术含义**；中英混排遵循用户指定语言。

脚本只做机械比对；摘要↔结论对齐、转述忠实度、润色仍是 LLM 判断，不能以脚本通过代替这几项。

## 交付

终稿审批（`ask_user`）通过后统一提交：稿件 + 参考文献（BibTeX）+ 评审记录 + 关键决策回顾；按需 docx/PPT 走对应技能。外发类动作必须人工确认。

**AI 生成披露（行业共识，蓝图 §9，默认开·可关）**——两层互补，都要做：

1. **文件内标注**：稿件末尾加一段披露（LaTeX 用 `\section*{AI 生成披露}`，Markdown/docx 用同名小节），含：生成方式（AI 辅助起草，人类始终在环）、生成者、生成日期、人工评审状态（**已批准须引 G14/W9 关卡与决定**；否则如实写进行中/未标注）、数据不出本机。仅当用户显式要求才省略；绝不把 scope 夸大成"AI 独立产出"，未真批准不得写"已批准"。
2. **平台记录**：`present` 交付时平台默认给稿件类文件（.docx/.pdf/.tex/.md）附披露记录并落 `AI-DISCLOSURE.md` sidecar。终稿批准后传 `ai_disclosure={"human_review":{"status":"approved","ref":"<G14/W9 或决定 id>"}}`；用户显式退出才传 `ai_disclosure=false`。文件内块与平台记录口径一致。

## 阶段交接与持久产物

**持久产物**：brief decision、冻结大纲 + 写作契约（引文件路径）、分节稿件（workspace 版本史）、`reviews/round-N.md`、`consistency.json`、BibTeX、AI-DISCLOSURE sidecar。上游 = experiment-data 的报告/对齐表（理工）或 literature-review 的证据矩阵（综述）。

**下游交接（只建议，不自动跳）**：终稿经人审批后——①需要 LaTeX/PDF/出版图表/海报 → **scientific-delivery**（交接物 = 终稿路径 + 冻结契约（venue/引用体系）+ BibTeX + 图表与 run_id 索引 + 评审记录；排版不重新发明内容；出版图套 venue matplotlib 模板产真矢量 PDF 并过 `check_figure` 投稿预检）；②markdown/docx 即终态 → 直接交付归档。外发（投稿/上传）永远人工确认。

**阶段标记**：本技能进行中 `set_stage('writing')`；终稿批准、人确认走排版后设 `delivery`。写作/交付阶段记忆注入优先产物证据索引。

## 红线

- 不编造参考文献、数据、引文；[证据不足] 的主张不得写成结论。
- 大纲/终稿未经人批准不推进/不交付；主张边界以冻结契约为准，写作不得扩大。
- 评审意见不回避；不利证据如实呈现。
