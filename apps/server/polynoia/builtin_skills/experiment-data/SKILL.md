---
name: experiment-data
description: 实验数据处理流水线：数据体检、统计口径契约、可复现的 pandas 清洗与统计检验、效应量与置信区间、matplotlib 图表与结论先行的分析报告。强调统计严谨与一键复现，不删改不利数据。适用于实验数据分析、问卷统计、测量数据整理与论文数据章节支撑。
---

# 实验数据处理流水线（Experiment Data）

把原始实验数据变成可信的统计结论和可复现的图表报告。本技能规定流程与红线；执行时所有计算都落成脚本，不手算、不口算统计量。

## 核心原则

- **可复现**：清洗、统计、画图全部写成 Python 脚本保存在 workspace（建议 `analysis/` 目录），用进程工具运行；报告附脚本路径与运行命令，队友能一键重跑。
- **口径先行**：分析目标、分组方式、显著性水平、异常值规则在动手前确定，用 `remember`（kind=contract）固化；变更用 `remember`（kind=decision）记录原因。
- **统计严谨**：报效应量与置信区间，不只报 p 值；说明检验前提是否满足；样本量小时明确提示结论强度有限。
- **主张-run_id 绑定**：分析实验 run 产物时，报告里每个经验性数字必须标注来源 run_id（对照结构化台账——`record_run` 落的 run，经血缘视图按 run_id 溯源）；**无 run_id 的数字视为未验证，不得进入报告**。产出 `docs/主张-证据对齐表.md`：主张 / run_id 列表 / 支持强度；证据不足的显式标 **[证据不足]**，不得静默升级为结论。
- **分析也落账**：本技能产出的分析/图表运行同样调 `record_run`（`source=analysis`/`figure`，`inputs`=上游 run 产物文件 ref，`outputs`=`analysis/results.csv`/`figures/*`），让「这张图由哪次分析、基于哪个数据版本产出」可血缘溯源；失败也留档，sha256 不传则诚实标 unknown。

## 阶段流水线

### 阶段 1 · 数据体检
读取原始数据（CSV/Excel，通常在 workspace 的 `uploads/` 目录），先报告再分析：
- 行列数、字段名与含义、单位；
- 缺失值分布（哪些列、缺多少、是否随机缺失）；
- 异常值与重复行（列出候选，不直接删）；
- 分组变量的水平数与样本量。

**机器可判定体检（check_data_quality，只读）**：人工体检之外，调 `check_data_quality` 把数据质量变成结构化证据，不靠 eyeball。传 `data_path`（workspace 内 `.csv`/`.json` 行记录文件）或 `rows`（内联行对象）；`expectations`（或 `expectations_path`）声明列规则——`required`/`kind`(number|integer|string|boolean)/`unique`/`minimum`/`maximum`/`allowed`/`pattern`/`unit`(量纲表达式)/`severity`，外加复合 `unique_keys`。不传 expectations = 仅画像。返回三块：

- **quality**：每条规则一个 issue，带 `row_indices`（**上限 50 防报告膨胀**）+ 真实 `row_count`（受影响行数，永不截断）；`ok` 仅当无 error/fatal 行。
- **profile**：单遍画像——推断列型、缺失数、精确去重基数、有限数值 min/max/mean、**IQR 离群候选**（启发式，`iqr_outliers_heuristic=true`，是候选不是定论）。
- **split**：**dead-letter 隔离**——只有 error/fatal 级行证据才进 `rejected`，warning/info 行留在 `accepted`（「99.9% 好行不被坏行阻断」）。用 `accepted` 继续分析，`rejected` 行落 dead-letter 台账（index + 原因），**不静默丢弃**。

口径与红线：expectations 的阈值/severity 在阶段 2 契约里冻结后再跑；**离群候选 ≠ 自动剔除**——剔除必须按事先声明的规则执行并写进报告（见红线），工具只判定不删改数据。CSV 数值列按 pandas 风格保守推断类型；**带前导零的标识符列声明 `kind=string`** 保留原文（字符串列跳过数值强转）。Excel 先用宿主 pandas 导出 `df.to_json(orient="records")` 成 typed JSON 再喂本端点。

**量纲校验（check_units，只读）**：体检发现单位混杂、或分析脚本要换算/合并物理量时，调 `check_units` 把量纲变成机器证据，catch agent 单位错误（如把 `J/(mol·K)` 当能量、把 `cd` 当「厘·天」）。传 `expr`（单位表达式，递归下降解析 `J/(mol·K)`、`Pa·m^3`、`km/h`，SI 词头最长优先）；可选 `compatible_with`（判量纲相容）、`value`+`to`（换算，`difference=true` 走差值）、`sigfigs`（书写字串的有效数字位数）。`check_data_quality` 的 `unit` 期望复用同一引擎：**纯数字按声明单位采信**（有限性交给 kind/min/max），**带单位的量纲串（如 `"5 J"`）必须能解析且与声明单位量纲相容**，否则报 `unit_unparseable`/`unit_incompatible`。诚实边界：**只做线性量纲代数**（乘/除/幂，7 个 SI 指数），不是完整量值演算；**°C/°F 是仿射单位，只按差值换算**（Δ°C=ΔK、Δ°F=5/9·ΔK），**绝对偏移换算明确放弃**（报 EUNSUPPORTED，绝不伪造数字）；换算因子用 SI 精确定义/钉死常数（eV/cal/atm/Da），非测量不确定度；**有效数字按书写字串分解**——整数尾零无小数点视为不显著（`100`→1、`100.`→3、`1.00e2`→3，约定非猜测），全零记 1，不发明浮点已丢失的精度。工具只判定不删改数据。

**机器可判定 schema 推断（infer_schema，只读）**：体检之外，调 `infer_schema` 在分析前把数据结构变成可确认的候选 schema。传 `data_path`（workspace 内 `.csv`/`.json` 行记录文件）或 `rows`（内联行对象）。返回四块：

- **schema**：每列 7 型推断（integer/number/boolean/date/datetime/categorical/string）+ 正则指纹（email/uuid/url/iso 日期等）+ 缺失/去重基数 + **主键候选**、**函数依赖 A→B 候选**（≤40 列才搜）、**数值 Pearson≥0.7 相关候选**。
- **json_schema**：draft-07 投影（nullable→type 数组、categorical→enum、数值→min/max），可直接喂下游校验。
- **contract**：由 schema 生成的**建议数据契约**（P0-5 expectations 同构，复用同一校验引擎）——**severity 一律 warning**，是「待人确认的建议」不是定论；拿它当 `check_data_quality` 的 expectations 起点，阶段 2 由人冻结阈值/severity 后才升级为 error 门禁。
- **drift**（可选）：传 `baseline_schema_path`（上一版 schema 报告 JSON，含 `columns` 列表，**不是** JSON Schema）比对 7 类漂移（列增删/型变/可空性变/类别扩缩/值域漂移），分级 info/warning/error。**换数据版本重跑时用它**：型变=error 要人复核，列增/类别缩=info 提示。

口径与红线：**型/主键/依赖/相关都是启发式候选，不是 ground truth**——`type_heuristic`/`pk_candidate_heuristic`/`fd_heuristic`/`correlation_heuristic` 标志位明示，须人确认后才写进契约。CSV 单元格按**原文**读入（`numeric=False`），带前导零的标识符（如 `007`）保持 string 不被静默转 int。**漂移只告警，永不自动改数据、永不阻断分析**；建议契约 warning 级只建议，门禁升级是阶段 2 的人工决定。把 schema 报告存 `analysis/schema.json`（换版本存 `analysis/schema-<版本>.json`，并传上一版做 `baseline_schema_path`），实验数据面板只读渲染候选 schema 与漂移。

**产物**：体检报告（markdown）+ `check_data_quality` 结构化输出（quality/profile/split）+ `infer_schema` 输出（schema/json_schema/contract，换版本时附 drift）。**验收**：用户能据此判断数据是否可用、口径是否需要调整。

### 阶段 2 · 确认口径
与用户确认：分析目标（比较/相关/预测）、分组与对照、显著性水平（默认 α=0.05）、异常值处理规则、缺失值策略。确认后 `remember`（kind=contract）。
**红线**：异常值剔除规则必须在此阶段事先声明；事后按「结果好不好看」决定去留是学术不端。

### 阶段 3 · 可复现分析脚本
脚本结构约定（pandas / scipy / matplotlib，缺库时先 `pip install`）：

```python
# analysis/analyze.py — 一键复现: python analysis/analyze.py
import pandas as pd
from scipy import stats

RAW = "uploads/<原始文件>"          # 只读, 永不覆盖原始数据
df = pd.read_csv(RAW)

# 1) 清洗: 按阶段 2 契约执行, 每步记录影响行数
# 2) 统计: 检验 + 效应量 + 置信区间
# 3) 图表: 保存到 analysis/figures/, 统一量纲与误差条
# 4) 结果: 汇总表写入 analysis/results.csv
```

要求：
- 清洗每一步记录影响行数（删了几行、为什么）；
- 原始文件只读，所有产物写入 `analysis/`；
- 随机过程固定 seed；
- 脚本可重复运行且结果一致（幂等）。

**可审计数据整理（run_etl，只读）**：清洗/整理优先走 `run_etl` 的**可序列化步骤链**，而非不透明 bash——每一步可复查、可重放、可导出代码。传 `data_path`（workspace 内 `.csv`/`.json` 行记录文件）或 `rows`（内联行对象）+ `steps`（有序 `{kind, params, label?}` 列表）。10 种变换：`filter`/`map`/`reduce`/`join`/`groupBy`/`pivot`/`melt`/`impute`/`normalize`/`coerceType`。返回三块：
- **result**：变换后行（`rows` 是** capped 预览**，`row_count` 是真实总数，`rows_truncated` 明示截断）+ 逐步 `trace`（`rows_in`/`rows_out`/`ms`/`ok`/`error`）；某步失败即停，错误诚实入 trace，前序输出保留以便定位断点。
- **code**：导出 `pandas`/`r`/`sql` 三语言脚本（`export` 可选方言，默认全出）。SQL 为 CTE 链；**`pivot`/`melt` 在 SQL 输出占位模板**（结果列名依赖导出时未知的数据值——诚实），pandas/R 出真实动态代码；复杂 `map` 表达式无法忠实翻译时出占位注释，绝不静默误译。
- **steps**：原样回显步骤链，便于存档。

口径与红线：`map` 表达式在**宿主受限求值器**里跑（列名引用 + 算术/比较/布尔 + 固定数学函数白名单），**绝不是 eval/exec、无属性访问、无 import、无任意调用**——表达式碰不到文件系统/网络/Python 全局。CSV 单元格按**原文**读入（`numeric=False`），带前导零的标识符保持 string，类型转换必须是**显式 `coerceType` 步骤**（不静默强转）。`run_etl` 只读不写文件：把返回的 artifact 存 `analysis/etl-<name>.json`，再调 `record_run`（`source=etl`，`inputs`=原始数据文件 ref，`outputs`=`analysis/etl-<name>.json` 及整理后数据），让「这份整理后数据由哪条步骤链、基于哪个数据版本产出」可血缘溯源；失败也留档，sha256 不传则诚实标 unknown。导出代码是忠实起点而非位级复现（浮点次序/空值语义跨引擎有别）。实验数据面板只读渲染步骤链 + trace + 导出代码。

### 阶段 4 · 统计检验选择
按数据类型与目标选检验，并核查前提：
- 两组均值比较：独立样本 t 检验（先查正态性/方差齐性，不满足用 Welch 或 Mann-Whitney）；配对设计用配对检验；
- 多组比较：ANOVA + 事后检验，**必须做多重比较校正**（Bonferroni/Holm），不逐对裸 t 检验；
- 相关/回归：报系数、CI 与 R²，说明线性假设是否成立；
- 计数/分类：卡方或 Fisher（期望频数小时用 Fisher）。

每个检验报告：统计量、p 值、**效应量**（Cohen's d / η² / r 等）、置信区间、前提核查结论。样本量小（如 n<10/组）时明确写「结论强度有限」。

### 阶段 5 · 图表规范

**选型跟着研究问题走**，不跟着好看走：

| 研究问题 | 图型 |
|---|---|
| 随 epoch/步数/预算/规模的趋势 | 折线图 |
| 少量类别对比（共同零基线） | 柱状图 |
| 对比且置信区间重要 | 点图 + 区间线（point-range） |
| 真实分布问题 | 箱线图/小提琴/直方图（散点叠加），不只画均值柱 |
| 矩阵结构本身就是结果 | 热力图（此外不用） |

一条简单主张不画仪表盘式 crowded 大图。

**配色纪律**：全项目固定一套色盲安全调色板（默认 Okabe-Ito，见 scientific-delivery），写进口径契约；同一含义跨图同色（主方法/基线/各消融各占一色，全套图不变）。有序量用单向渐变、围绕零/参照的差值用中性中点的发散色、类别用离散色；**禁 rainbow/jet**。多系列辅以线型/标记，不只靠颜色。

**绘制与导出**：
- 坐标轴标签、单位、图例完整；误差条注明是 SD 还是 SE/CI；多图对比统一量纲；
- 论文图按期刊版心设计：单栏约 89mm、双栏约 183mm 宽，缩小后字号仍可读；
- 导出 PNG（报告用）+ SVG/PDF（论文用，线条与文字保持矢量），文件名含内容（如 `fig1_group_comparison.png`）；白底、浅网格、图例不遮数据。

**强制审图循环**：渲染 → **实际查看导出的图**（不能只看脚本退出码）→ 修间距/标签/图例/层次/配色 → 重新导出。"渲染成功"≠"图完成"，**看过并修过才算完成**。

**每张图完成前自查**：图型匹配研究问题；标签/单位/基线明确；跨图颜色语义一致；源数据路径已知；生成脚本路径已知；能从落盘文件一键重生成；按真实缩放后仍可读；一眼能看出主信息。

**机器可判定投稿预检（check_figure，只读）**：论文图在自查之外调 `check_figure` 把投稿规范变成结构化证据。产图时传 `template`（`ieee`/`elsevier`/`nature`/`generic` 或自定义 config）+ `columns`（1/2），拿返回的 `template_code`（宿主 matplotlib 片段：mm 版心 figsize、最小字号、`pdf.fonttype=42` **真矢量 PDF** 嵌字体、Okabe-Ito 色环）套着画——**不借鉴 Ergalics「PDF 内嵌栅格」妥协**。模板同时落 `<图名>.json` sidecar；预检传 `figure_path`（自动发现同名 sidecar，PNG 的 dpi/尺寸/色模式从文件头解析）或 inline `meta`。返回四组规则 verdict（image/annotation/text/metadata），**每个不合格项带 `fix_key`+`locator`** 可定位修复。口径与红线：**只对给定元数据机器可判定**——缺失字段报 `*_unknown`（INFO）**绝不伪造通过**；`ok` 仅「无 ERROR 级缺陷」，warning/info 建议**不阻断**；期刊栏宽/阈值是**建议起点**须核对 venue 当前指南；预检**只报告不改图、不门禁交付**。`caption_stats` 可纯模板起草图注（**无 LLM，只叙述给定数字不发明发现**）。把 artifact 存 `analysis/figure-check-<name>.json`（实验数据面板只读渲染四组预检清单），再调 `record_run`（`source=figure`）接血缘。详见 scientific-delivery §二。

### 阶段 6 · 报告与交付
报告**结论先行**：
1. 关键发现（1–3 条，每条附统计证据与来源 run_id）；
2. 数据与口径（来源、样本量、契约摘要、清洗影响）；
3. 方法与结果（检验选择理由、完整统计表、图表）；
4. 局限（样本量、前提违背、未控制的混杂）；
5. 复现方式（脚本路径 + 运行命令 + 依赖）。

结论裁决由人做（G12）：统计显著 ≠ 科学上有说服力。备齐效应量、样本量、前提违背与未控制混杂，用 `ask_user` 请人裁决：结论成立 / 补实验（回实验循环，人指定补什么）/ 主张降级。裁决 `remember(kind=decision)` 留痕。

用 `present` 提交报告 + 图表 + 脚本路径。涉及文献对照时用 `search_literature` 检索本库证据，引用带文献标题与页码。

## 阶段交接与持久产物

**持久产物**：口径契约（memory）、`analysis/` 全部脚本 + `results.csv` + `figures/`、`docs/主张-证据对齐表.md`、分析报告。上游 = experiment-run 的台账与指标契约（每个数字带 run_id）。

**下游交接（G12 由人裁决，只建议不自动跳）**：
- 结论成立 → **academic-writing**（交接物 = 报告路径 + 主张-证据对齐表 + 图表目录 + run_id 索引；写作契约直接引用这些，不重算数字）；
- 补实验 → 回 **experiment-run**（人指定补什么，写进 decision）；
- 主张降级 → 更新对齐表并 `remember(kind=decision)`，可复用教训落 finding/episode 卡。

**阶段标记**：本技能进行中 `set_stage('analysis')`；G12 人裁决去写作后设 `writing`，补实验设 `experiment`。

## 红线

- 不删除「不好看」的数据点；剔除异常值必须按事先声明的规则执行并写进报告。
- 不迎合预期结果：数据不足以支撑结论时直说，阴性结果同样如实报告。
- 不做未声明的多重比较；不事后更换检验方法直到显著（p-hacking）。
- 统计量一律来自脚本输出，不凭印象填写。
- 每个数字来自 run 产物或脚本输出，不来自印象；[证据不足] 的主张不得静默写成结论。

## 团队分工建议

- **实验数据分析师**：阶段 1–6 执行。
- **审稿人**：核查统计前提、多重比较、可复现性——**同 commit 同配置重跑关键 run/脚本比对指标**，一致才通过；LLM 抽查只作补充，不作唯一依据。
- **科研协调者**：持有口径契约，验收后交付；不自动进入写作（是否写论文由人决定）。

单人执行时按同一顺序自查即可。与通用 data-analyst/excel-analyst 技能的区别：本技能面向科研实验场景，强制口径契约、效应量报告与学术红线。