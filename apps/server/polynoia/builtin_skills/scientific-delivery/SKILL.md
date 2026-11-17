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
- **选型按研究问题**：趋势→折线；少量类别对比→柱状（共同零基线）；置信区间重要的对比→点图+区间线；分布→箱线/小提琴；矩阵结构本身是结果才用热力图。一条主张不堆仪表盘式多面板。
- **色盲安全 + 全项目固定调色板**：默认 Okabe-Ito 等色盲安全调色板，开工定一套、全套图不换；同一含义跨图同色（主方法/基线/消融各占固定色）。有序量用单向柔和渐变、带符号差值用中性中点发散色、类别用离散色；**禁 rainbow/jet/HSV**。不靠红绿对比区分关键系列；多系列辅以线型/标记区分。
- **误差条含义明确**：标注是 SD / SEM / 95% CI 哪一种、n 是多少；不画无定义的误差条。
- **显著性注释**：统计比较标注检验方法与 p 值（或 *//**/*** 约定 + 图例说明），不裸标星号。
- **多面板布局**：相关子图用 (a)(b)(c) 面板对齐坐标轴/量纲；共享图例去重。
- **出版格式**：矢量优先（PDF/SVG/EPS），线条与文字不栅格化；位图 ≥300 DPI（Nature 常要求更高）；按版心设计（单栏约 89mm、双栏约 183mm），字号/线宽符合 venue 且**按真实缩放后仍可读**；白底浅网格，去 chartjunk（无多余网格/3D/装饰）。
- **强制审图循环**：渲染 → **实际查看导出的图**（不能只看编译/脚本退出码）→ 修间距/标签/图例位置/视觉层次/配色 → 重新导出终版。"已渲染并目检"是图完成的最低条件。
- **自包含**：坐标轴有标签+单位，图例清晰不遮数据，caption 说明图在证明什么（对应哪条主张/假设）；一眼可读出主信息。
- **完成前核查**：图型匹配研究问题；跨图颜色语义一致；源数据路径与生成脚本路径已知；能从落盘文件一键重生成。

### 机器可判定投稿预检（check_figure，只读）

上面的出版规范里，**能机器判定的部分交给 `check_figure`**，不靠 eyeball；不能机器判定的（图型是否匹配研究问题、视觉层次、转述忠实度）仍是人/LLM 判断，脚本通过不代替这些。

- **套 venue 模板产图**：调 `check_figure` 传 `template`（`ieee`/`elsevier`/`nature`/`generic`，或自定义 config 对象）+ `columns`（1 单栏 / 2 双栏），返回 `rcparams` 与 `template_code`——一段可直接粘贴的**宿主 matplotlib** 片段：mm 版心换算的 figsize、最小字号 pt、`pdf.fonttype=42`/`ps.fonttype=42`（嵌真字体、可编辑非 Type-3 栅格）、`svg.fonttype="none"`（文字保持文字）、Okabe-Ito 色盲安全色环。**宿主 matplotlib 产真矢量 PDF——不借鉴 Ergalics「PDF 内嵌同 dpi 栅格」的妥协**。模板是忠实起点：真实 run 数据 / run_id / 源数据与脚本路径由 agent 填，不手绘/编造数据点。
- **sidecar 元数据**：模板片段同时落一个 `<图名>.json` sidecar（format/width_mm/min_font_pt/fonts_embedded/color_mode/axis_labels_present/units_present/run_id/source_data/script…）。`check_figure` 传 `figure_path` 时**自动发现同名 `.json`**（或显式传 `sidecar_path`）；PNG 的 dpi/像素尺寸/色模式在边界从文件头解析，无需 sidecar。inline `meta` 优先级最高，但**真实文件扩展名是 format 的权威**（sidecar 不能把磁盘上的 .png 谎报成 pdf）。
- **四组规则**：image（格式白名单、位图 dpi 下限〔线稿 600 / 半色调 300〕、色模式、版心宽度）、annotation（面板数钳 20、a/b/c 标签序列、误差条含义 sd/sem/ci95 + n、显著性检验名）、text（最小字号 pt、PDF/EPS 字体嵌入、坐标轴标签 + 单位）、metadata（run_id / source_data / script 溯源、caption）。**每个不合格项带 `fix_key` + `locator`**（元数据字段 / 控件 id），UI 可据此跳到修复点。多面板用 `compose_grid`/`panel_labels`（**钳 20 防恶意 spec**）、`escape_tag`（标签转义防注入）。
- **诚实边界（绝不夸大）**：预检**只对给到的元数据机器可判定**——缺失字段报 `*_unknown`（INFO），**绝不伪造为通过**；`ok` 仅表示「无 ERROR 级缺陷」，warning/info 是建议、**不阻断交付**；期刊栏宽/阈值是标准版心与**建议性下限、是起点**，权威以 venue**当前**作者指南为准，agent 须核对。预检**只报告，永不改图、永不门禁交付**——由人定夺。
- **图注起草（draft_caption，无 LLM）**：传 `caption_stats`（mean/sd/sem/ci/n/groups/test/p/trend）+ `caption_label`/`caption_title`，纯模板填充叙事——**只叙述给到的数字，不发明任何未提供的发现/显著性/趋势**。
- **落账与渲染**：把返回 artifact 存 `analysis/figure-check-<name>.json`，实验数据面板只读渲染**四组预检清单**（fix_key/locator/severity，unknown 灰显）；再调 `record_run`（`source=figure`，`inputs`=源数据 ref，`outputs`=图 + sidecar + 预检 artifact），让「这张图由哪次 run、基于哪个数据版本产出、过没过投稿预检」可血缘溯源。

## 三、学术海报

- 网格布局（常见 3–4 栏），视觉层级：标题→问题→方法→关键结果图→结论→参考文献/QR。
- 少文字、多图：远距离可读（标题/正文字号分级），关键结果用出版级图表。
- 底部留联系方式/QR/项目链接；引用精简但真实。
- 输出 PDF（矢量）+ 可编辑源文件；尺寸按会议 requirements（A0/36×48in 等）。

## 验证与交付

1. LaTeX 编译通过、零 undefined 引用；`consistency_check.py` exit 0；`verify_citations` 通过。
2. 每张图 ↔ run_id/脚本/源数据可核对；图表数字与正文一致（精修清单第 2 项）；**全文单位/量纲经 `check_units`（只读）校验相容**（坐标轴/表格/正文同一物理量量纲一致，换算因子用 SI 精确定义；°C/°F 仅按差值换算，绝对偏移换算工具拒绝、不伪造），**有效数字按测量精度书写不过度声称**（`sigfigs` 按书写字串判定，整数尾零无小数点不显著）；投稿图过 `check_figure` 预检（ERROR 级缺陷修到 0，warning/info 如实呈现给人定夺，缺失字段标 unknown 不伪造通过）。
3. 交付物清单：PDF/LaTeX 源 + `.bib` + 图（矢量+脚本+源数据+sidecar+`figure-check-*.json` 预检 artifact）+ 海报（如适用）+ 评审记录。
4. 协调者验收后统一 `present`；外发（投稿/上传/分享）类动作必须人工确认。
5. **AI 生成披露（蓝图 §9，默认开·可关）**：稿件内加披露小节（LaTeX `\section*{AI 生成披露}`：生成方式=AI 辅助起草·人类始终在环、生成者、日期、人工评审状态、数据不出本机）；`present` 时平台默认附披露记录 + `AI-DISCLOSURE.md` sidecar，终稿批准后传 `ai_disclosure={"human_review":{"status":"approved","ref":"<G14 或决定 id>"}}`，用户显式退出才传 `false`。**未真批准不得写"已批准"**；传播/投稿按目标刊物与行业共识（Sakana 条款）显著声明 AI 辅助。

## 阶段交接与持久产物

**持久产物**：PDF + LaTeX 源 + `.bib`、图（矢量 + 生成脚本 + 源数据路径）、海报（如适用）、`consistency.json`、评审记录、AI-DISCLOSURE sidecar。上游 = academic-writing 的已批准终稿与冻结契约。

**下游交接（终点站）**：协调者验收后统一 `present` 即交付完成；外发（投稿/上传/分享）逐项人工确认，不存在自动外发通路。若验收发现内容硬伤（数字对不上/引用不实）→ 退回 **academic-writing** 修内容，不在排版层改技术含义。

**阶段标记**：本技能进行中 `set_stage('delivery')`；交付完成后可 `set_stage('')` 清除阶段标记。

## 红线

- 不编造数据、数据点、参考文献；图表必须来自真实 run，数字可溯源。
- 不扩大冻结契约的主张边界；排版美化不改技术含义。
- 色盲安全与误差条/显著性定义不可省；未定义的不画。
- 模板/引用体系以冻结契约与 venue 官方为准，不自造版式。
- 投稿预检只对给定元数据机器可判定：缺失字段标 `*_unknown`，绝不伪造通过；预检只建议、永不改图或门禁交付；期刊栏宽/阈值是建议起点，须核对 venue 当前指南。图注只叙述给定数字，不发明发现。