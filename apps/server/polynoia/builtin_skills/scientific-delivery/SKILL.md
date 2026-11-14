---
name: scientific-delivery
description: 学术交付物排版与出版级图表：LaTeX 论文/PDF（venue 模板+BibTeX+可复现编译）、出版级科研图表（多面板/显著性/色盲安全/矢量）、学术海报。每个数字与图绑 run_id/证据，引用经核验。适用于 LaTeX 排版、论文 PDF、出版图表、科研海报、会议模板、BibTeX、图表配色与误差条。
---

# Scientific Delivery · LaTeX / 出版级图表 / 海报

把已冻结、已核验的稿件与实验结果做成**可投稿、可复现、可审查**的交付物。借鉴 K-Dense scientific-writer（MIT）与 scientific-visualization 元技能的规范（审读后吸收其方法，不抄代码）。**前提**：内容已过 academic-writing 流水线（大纲冻结、句级归因、引用核验、评审收敛）；本技能只管"最后一公里"的排版与图表，不重新发明内容，不扩大主张边界。

## 一、LaTeX 论文 / PDF

1. **选 venue 模板**：按冻结契约里的 venue 取官方模板（IEEEtran / acmart / NeurIPS / Nature 等），不自造版式。模板与引用体系（编号制/作者-年）以契约为准；理工见 academic-writing `profiles/stem.md`。
2. **引用**：用 BibTeX/BibLaTeX 管理 `.bib`；正文 `\cite{key}` 与 `.bib` 一一对应。**每条参考文献必须真实**——交付前跑 `verify_citations`，mismatch/not_found 修正或显式标注；绝不编造文献。
3. **数学/图表/表格**：公式用 `equation`/`align` 并 `\label`，正文 `\ref`/`\eqref` 引用；图用 `figure`+`\caption`+`\label`，表用 `table`（booktabs 三线表，避免竖线）。每个图/表在正文必须被引用。
4. **可复现编译**：用 `latexmk -pdf`（或 venue 指定工具链）编译，确保零 undefined reference/citation 警告；保留 `.tex`/`.bib`/图源码与编译命令，使 PDF 可一键重生成。
5. **机械一致性检查**：编译后跑 academic-writing 的 `scripts/consistency_check.py <主.tex> --bib refs.bib --out consistency.json`，修掉 dangling 引用、未定义 `\ref`、重复 `\label`、编号越界等硬伤（exit 1 必须修到 0）。

## 二、出版级科研图表

图表由 experiment-data 技能从**真实 run 数据**生成（matplotlib/plotly 等），本技能规定出版规范：

- **数据可溯源**：每张图绑 run_id + 生成脚本 + 源数据路径；图里的每个数字都能在台账/证据块找到出处。**禁止手绘/编造数据点**。
- **色盲安全**：用 Okabe-Ito 等色盲安全调色板，不靠红绿对比区分关键系列；多系列辅以线型/标记区分。
- **误差条含义明确**：标注是 SD / SEM / 95% CI 哪一种、n 是多少；不画无定义的误差条。
- **显著性注释**：统计比较标注检验方法与 p 值（或 *//**/*** 约定 + 图例说明），不裸标星号。
- **多面板布局**：相关子图用 (a)(b)(c) 面板对齐坐标轴/量纲；共享图例去重。
- **出版格式**：矢量优先（PDF/SVG/EPS）；位图 ≥300 DPI（Nature 常要求更高）；字号/线宽符合 venue（坐标轴标签、单位、刻度齐全）；去 chartjunk（无多余网格/3D/装饰）。
- **自包含**：坐标轴有标签+单位，图例清晰，caption 说明图在证明什么（对应哪条主张/假设）。

## 三、学术海报

- 网格布局（常见 3–4 栏），视觉层级：标题→问题→方法→关键结果图→结论→参考文献/QR。
- 少文字、多图：远距离可读（标题/正文字号分级），关键结果用出版级图表。
- 底部留联系方式/QR/项目链接；引用精简但真实。
- 输出 PDF（矢量）+ 可编辑源文件；尺寸按会议 requirements（A0/36×48in 等）。

## 验证与交付

1. LaTeX 编译通过、零 undefined 引用；`consistency_check.py` exit 0；`verify_citations` 通过。
2. 每张图 ↔ run_id/脚本/源数据可核对；图表数字与正文一致（精修清单第 2 项）。
3. 交付物清单：PDF/LaTeX 源 + `.bib` + 图（矢量+脚本+源数据）+ 海报（如适用）+ 评审记录。
4. 协调者验收后统一 `present`；外发（投稿/上传/分享）类动作必须人工确认。
5. **AI 生成披露（蓝图 §9，默认开·可关）**：稿件内加披露小节（LaTeX `\section*{AI 生成披露}`：生成方式=AI 辅助起草·人类始终在环、生成者、日期、人工评审状态、数据不出本机）；`present` 时平台默认附披露记录 + `AI-DISCLOSURE.md` sidecar，终稿批准后传 `ai_disclosure={"human_review":{"status":"approved","ref":"<G14 或决定 id>"}}`，用户显式退出才传 `false`。**未真批准不得写"已批准"**；传播/投稿按目标刊物与行业共识（Sakana 条款）显著声明 AI 辅助。

## 红线

- 不编造数据、数据点、参考文献；图表必须来自真实 run，数字可溯源。
- 不扩大冻结契约的主张边界；排版美化不改技术含义。
- 色盲安全与误差条/显著性定义不可省；未定义的不画。
- 模板/引用体系以冻结契约与 venue 官方为准，不自造版式。