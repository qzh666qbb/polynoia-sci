---
name: literature-review
description: 系统化文献综述流水线：入库核对、DOI 去重、按纳入排除标准筛选、证据提取矩阵、按主题综合成综述并导出 BibTeX。基于本机文献库 API 与 search_literature 语义检索，每条引用可落到具体文献与页码。适用于综述写作、研究现状调研、开题文献梳理。
---

# 文献综述流水线（Literature Review）

把一批零散 PDF 变成一篇可归因、可复现的系统综述。本技能是操作手册：规定阶段、产物与验收标准；具体执行由科研团队角色分工完成（见文末）。

## 核心原则

- **标准先行**：纳入/排除标准在筛选开始前确定，用 `remember`（kind=contract）固化；中途变更必须用 `remember`（kind=decision）记录原因，并对已筛文献回溯复核。
- **引用可归因**：综述中每个论断都能落到具体证据块——`search_literature` 命中的 chunk_id（文献+页码+块）。配置了证据模型时优先采用高 relevance_score 且 evidence_summary 支持论断的块；用 `GET /api/literature/{id}/text` 读全文核对（全文含 `<!-- page: N -->` 页码标记）。发现证据互相矛盾（可用 detect_contradictions pass）时如实呈现分歧，不静默取舍。
- **原文与推断分离**：文献说了什么、你的推断是什么，分开表述；不确定的字段留空并标注，不凭猜测补全。
- **图表 caption 是线索不是原文**：`search_literature` 命中 kind=figure/table 的块时，其 caption 为模型生成解读，引用前须按 asset_path 回看原图（`GET /api/literature/{id}/assets/{name}`）核验数字与结论；caption 标 [caption 失败]/[未生成解读] 时不得据此引用。

## 阶段流水线

### 阶段 0 · 定题与定标准
与用户确认：研究问题、纳入/排除标准（主题、年份范围、语言、研究类型）、综述结构偏好。确认后 `remember`（kind=contract）记录完整标准。
**产物**：标准契约。**验收**：标准可机械执行（给定一篇文献能判断纳入与否）。

### 阶段 1 · 入库与题录核对
PDF 通过文献库上传入库（自动抽取题录、切块并建向量索引）：

```
curl -X POST "http://127.0.0.1:7780/api/literature/upload?workspace_id=<ws>&name=<文件名>.pdf" \
  --data-binary @<文件>.pdf -H "Content-Type: application/pdf"
```

逐篇核对标题/作者/年份/venue/DOI，缺失或错误用 `PATCH /api/literature/{id}` 修正（先读原文再改）。
**产物**：题录完整的文献清单。**验收**：每篇关键字段（标题、年份）无空缺或有标注说明。

### 阶段 2 · 去重
按 DOI 优先、标题+年份次之识别重复；合并标签与笔记，保留最完整题录，删除冗余条目（`DELETE /api/literature/{id}`）。
**产物**：去重记录（合并了哪些、为什么）。

### 阶段 3 · 按标准筛选
对每篇执行阶段 0 的标准，`PATCH` 写入 status=included/excluded，笔记写明理由（对照哪条标准）。边界案例集中列出，一次性请用户拍板，不逐篇打扰。
**产物**：纳入清单 + 排除清单（含理由）。**验收**：每篇都有明确状态与理由，无「待定」遗留。

### 阶段 4 · 证据提取矩阵
对每篇纳入文献提取结构化信息，汇总成矩阵（markdown 表格或 CSV）：

| 文献 | 研究问题 | 方法/模型 | 数据集/样本 | 关键结果 | 局限 | 与本综述的关联 |

提取时用 `search_literature` 定位相关段落，再读全文上下文核对，避免断章取义。
**产物**：证据矩阵文件。**验收**：矩阵每格可回溯到原文页码。

### 阶段 5 · 按主题综合
**先出大纲、经用户审批再动笔**：从矩阵归纳主题线索形成大纲（多视角检查：方法/证据/反方/应用），落盘后用 `ask_user` 请用户批准/修改；批准后 `remember`（kind=contract）冻结，用户答复后继续推进。

**按主题/问题组织综述，不按文献逐篇罗列。** 每个主题下比较不同文献的方法与结论异同，指出共识、分歧与研究空白。写作规范：
- 每个论断后附引用（作者, 年份 + 页码），并绑定证据块 chunk_id；
- 比较性结论（「A 优于 B」）必须给出比较条件与出处；
- 分歧与空白单独成节，这是综述的价值所在；
- 无证据支撑的论断标 [待补证据] 或删除，绝不编造。

**产物**：冻结大纲 + 综述稿（markdown）。

### 阶段 6 · 核验与交付
1. **引用核验**：`verify_citations` 逐条核对参考文献真实存在（DOI/书目匹配），并传 inline_keys 检查正文引用与文献表一致；mismatch/not_found 修正或显式标注，无法自动核验的标「待人工核验」提交用户。
2. 导出参考文献表：`GET /api/literature/export/bibtex?workspace_id=<ws>`；
3. 终稿经用户审批（`ask_user`）后，用 `present` 提交：综述稿 + 证据矩阵 + 纳入/排除清单 + BibTeX + 核验结果，附关键决策回顾（标准、变更、边界案例裁决）与 AI 生成披露。

## 文献库 API 速查（本机后端 `http://127.0.0.1:7780`）

- `GET /api/literature?workspace_id=<ws>&q=<关键词>&tag=<标签>&status=<状态>` 列表
- `GET /api/literature/{id}` 详情 · `PATCH /api/literature/{id}` 更新（JSON body）
- `POST /api/literature` 手动建条目 · `DELETE /api/literature/{id}` 删除
- `GET /api/literature/{id}/text` 全文（含页码标记） · `GET /api/literature/{id}/pdf` 原文 PDF
- `GET /api/literature/export/bibtex?workspace_id=<ws>` BibTeX 导出

语义检索优先用 `search_literature` 工具（返回带文献标题与页码的片段）；索引未构建或过期时工具会明确报错，此时先在文献库页面重建索引，不要退化为凭记忆引用。

**外部发现（可选）**：本地库覆盖不足时，用 `search_papers` 工具检索外部学术源（arXiv / 多源论文检索 / 用户 Zotero 库，取决于用户在科研设置里启用了哪些）。它返回候选题录（标题/作者/年份/DOI/摘要 + source），是**发现线索而非已核验证据**：候选须先入库（阶段 1）、引用前过 `verify_citations`，不得仅凭外部摘要直接引用。没有启用任何外部源时工具会说明，回退到本地库即可，不要假装检索过外部源。

## 外部检索策略（PubMed / 多源）

> 检索策略借鉴 CogitoAgent `pubmed-research` 插件（Apache-2.0）的领域操作分解，重写为本平台的检索 SOP，非代码提取。

外部发现不是「随手搜一下」，而是可复现的检索方案。把检索式当契约固化（`remember(kind=contract)`），命中走「检索 → 筛选 → 入库 → 核验」流水线，不跳步。

- **检索式结构化**：PubMed 用字段标签 + 布尔 + MeSH 组合，而非裸关键词——
  - 字段标签：`[tiab]`（标题/摘要）、`[mh]`（MeSH 主题词）、`[au]`（作者）、`[ta]`（期刊）、`[dp]`（出版日期）；
  - 布尔：`AND/OR/NOT` 大写，括号分组，如 `(neoplasms[mh] OR cancer[tiab]) AND (immunotherapy[mh] OR "checkpoint inhibitor"[tiab])`；
  - 主题词扩展：MeSH 含下位词自动扩展（explode），写明是否限定主要主题词 `[majr]`；
  - 过滤器：日期范围 `[dp]`、语种、研究类型（如 `randomized controlled trial[pt]`）。
- **多源互补**：PubMed 偏生物医学；arXiv/会议偏理工预印本；用户 Zotero 库偏已收集文献。按学科选源，**记录每个源的检索式与命中数**，便于复现与查全率评估。
- **查全与查准权衡**：宽检索（OR 多、MeSH 扩展）保查全，窄检索（AND 多、字段限定）保查准；先宽后窄，记录每轮命中数与剔除理由，不静默缩检。
- **网络礼仪与降级**：直连 NCBI E-utilities 时带 `tool`/`email`、无 API key ≤3 请求/秒、批量走 esummary/efetch 批处理。本平台优先用 `search_papers` 工具（已封装源与缓存）；离线或未启用源时工具会说明，**回退本地库并如实标注「未检索外部源」**，不编造命中。
- **线索 ≠ 证据**：外部命中（含 PubMed 摘要）一律先入库（阶段 1）、按标准筛选（阶段 3）、引用前 `verify_citations` 核验（阶段 6）。摘要不足以支撑论断时读全文核对，**不得仅凭外部摘要直接引用**。

**产物**：检索方案契约（每源检索式 + 命中数 + 筛选轮次记录）。**验收**：给定检索式可复现命中；每条外部引用可落到已核验文献。

## 阶段交接与持久产物

**持久产物**（跨会话重入先读这些 + `recall`，不靠上下文记忆）：标准契约（memory）、纳入/排除清单、证据矩阵文件、冻结大纲 + 综述稿、BibTeX、`verify_citations` 核验结果。

**下游交接（只建议，不自动跳）**：交付时向人列出可选去向——①研究空白/分歧 → **experiment-design**（把空白转成假设与实验方案）；②综述成稿需期刊排版 → **scientific-delivery**；③就到此为止（归档）。由人确认后协调者才 dispatch 下一技能；综述写作本身的规范与 **academic-writing** 通用约定一致。可复用的领域结论用 `remember(kind=finding)` 留卡（附证据路径与适用边界）。

**阶段标记**：本技能进行中 `set_stage('literature')`；人确认交接后按去向设 `design` / `delivery`——记忆注入随之偏置（实验阶段优先发现/经验，写作阶段优先产物索引）。

## 团队分工建议

- **科研协调者**：持有阶段 0 契约，派活与验收，裁决边界案例，最终 `present`。
- **文献管家**：阶段 1–4（入库、去重、筛选、矩阵）。
- **论文写手**：阶段 5 综合成稿。
- **审稿人**：核查引用可归因性、标准执行一致性、结论是否超出证据。

单人执行时按同一顺序自查即可，阶段产物与验收标准不变。