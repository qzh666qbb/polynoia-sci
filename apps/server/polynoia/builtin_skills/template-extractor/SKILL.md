---
name: template-extractor
description: 从上传的刊物/学校模版抽离固定写作 profile：确定性解析（LaTeX/docx/CSL/PDF）先行 + LLM 结构化提取（八块 schema，每字段带置信度与原文证据）+ 存疑项清单 + T1 人工审批冻结。适用于刊物模版抽离、投稿指南解析、LaTeX 模板骨架提取、docx 学校格式、CSL 引用样式、模版 profile、T1 审批、禁止编造字段。
---

# Template Extractor · 刊物模版抽离

把用户上传的模版文件（LaTeX 模版包 / docx 学校格式 / PDF 投稿指南 / 样例论文 / CSL 引用样式）抽离成一套**固定、可复用、经人审批**的写作 profile。设计依据《02-通用-刊物模版库.md》《08-通用-实现-P1-模版库.md》。

**核心立场**：确定性解析先行，LLM 兜底，**人审批收口（T1）**。抽离可能出错，所以每个字段带置信度与证据，解析不出的标"存疑"，**绝不编造**。样例论文归纳出的骨架是"猜测"，置信度低于官方指南，必须标明来源类型。

## 一、输入与落点

- 输入：用户经模版库上传的文件（`POST /api/templates/upload`，落盘 `templates/<id>/v1/original/`，DB 行 status=draft）。协调者把 `template_id` 与原始文件路径写进 dispatch contract。
- 产出：`profile.json`（机读八块）+ `profile.md`（人读）草稿 + 抽离报告（存疑项置顶）。
- 持久化：抽离完成后由**协调者**调 `save_template`（写 profile，置 draft）→ present 抽离卡 → **T1 ask_user** → 批准后 `POST /api/templates/{id}/confirm` 冻结 + `remember(kind=decision)`。worker 只产文件 + report，不自行冻结。

## 二、确定性解析先行（bash 跑脚本）

对原始文件先跑本技能脚本，拿到**真实结构事实**，再让 LLM 在此基础上补齐：

```bash
python scripts/parse_template.py <original/主文件> --format json --out parsed.json
```

| 类型 | 脚本确定性产出 | 备注 |
|---|---|---|
| .tex / .zip | documentclass、usepackage 列表、\section 骨架序列、bibliographystyle、页数/字数注释提示、.cls/.sty/.bst 资产清单 | zip 自动安全解包定位主 .tex（含 \documentclass 者） |
| .docx | styles.xml 标题层级/字号/字体、页边距/页面尺寸（twips） | zipfile+XML，零依赖 |
| .csl | citation/bibliography 布局元素、locale、class | XML 解析 |
| .pdf | `needs_text` 提示 | PDF 结构需文本：用服务器 PDF ingest（pymupdf）或请用户粘贴指南文本，再走 LLM 提取。**不假装能无依赖解析 PDF** |

脚本只报告它**确定看到**的东西；解析不出的留给 LLM 步骤并显式记存疑。

## 三、LLM 结构化提取（固定八块 schema）

在 `parsed.json` 事实之上，按下列 schema 提取。**每个字段附 `confidence`（high/medium/low）与 `evidence`（原文页码/行/命令）**；解析不出 → 值写 `"unknown"` 并进 `open_questions`，禁止编造。

```json
{
  "meta": {"venue_name": "", "aliases": [], "publisher": "", "issn": "", "year_edition": "", "template_type": "latex|docx|pdf-guideline|sample-paper|csl"},
  "skeleton": [{"order": 1, "title": "", "optional": false, "convention": "", "confidence": "high", "evidence": ""}],
  "limits": {"page_cap": null, "word_cap": null, "abstract_word_cap": null, "figure_table_cap": null, "double_blind": false, "confidence": "", "evidence": ""},
  "citations": {"system": "numeric|author-year|footnote|gbt7714", "csl_or_bst_asset": "", "confidence": "", "evidence": ""},
  "required_sections": [{"title": "", "kind": "limitations|checklist|ethics|ai-disclosure|other", "confidence": "", "evidence": ""}],
  "render_assets": {"original_files": [], "compile_entry": "", "docx_template": "", "confidence": "", "evidence": ""},
  "review_deltas": [{"point": "", "confidence": "", "evidence": ""}],
  "extraction": {"source_type": "official-guideline|sample-paper|template-pack", "overall_confidence": "", "open_questions": [], "t1_decision": null}
}
```

**口径**：
- `source_type=sample-paper` 时，skeleton 是归纳猜测，`overall_confidence` 不得高于 medium，T1 卡必须标明"来自样例论文，非官方指南"。
- 官方指南/模版包优先于样例论文；同一字段多来源冲突 → 取官方来源并在 open_questions 记差异。
- `limits` 数值只从确定性解析或指南明文取；样例论文页数是"观察值"不是"上限"，标 medium 并注明。
- profile 超长 → 落盘 workspace 文件，contract 写路径 + 关键硬约束（与蓝图 §14.4 一致）。

## 四、呈卡审批（T1）与冻结

1. 写 `profile.md`（人读：骨架 + 硬限制 + 引用体系 + 必需章节 + **存疑项清单置顶**）+ `profile.json`。
2. `report` 交协调者：产出路径 + 存疑项摘要 + 来源类型与置信度。
3. 协调者 `save_template`（template_id + profile_json + profile_md）→ `present` 抽离卡 → **`ask_user`**：批准 / 否决 / 附修改意见。
   - 批准 → `POST /api/templates/{id}/confirm`（status=confirmed，version 冻结）+ `remember(kind=decision)`（关卡 ID=T1 + 裁决 + template_id）。
   - 附修改意见 → 按意见修订重呈（save_template 新版本，仍 draft）。
   - 否决 → draft 留库可重来，不污染 confirmed 库。
4. **冻结不自动触发写作**：写作仍由人显式推进（理工 G13 / 文科按 23 入口）。

## 五、红线

- 不编造任何字段；不确定就 `"unknown"` + 存疑，交人判断。
- 不跳过 T1 直接 confirm；工具层无法验证人是否真批准，纪律靠本 SOP + remember 留痕（08 §8.4）。
- 模版文件**仅本机存储与使用**，不做分发/共享市场（02 §2.9）。
- 渲染资产（.cls/.sty/docx/CSL）只登记路径，不在抽离阶段编译；编译/套用是写作交付阶段（scientific-delivery / docx-writer）的事，受环境依赖限制。