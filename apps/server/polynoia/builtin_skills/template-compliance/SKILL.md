---
name: template-compliance
description: 交付前按冻结刊物模版 profile 做确定性合规检查：字数/摘要字数上限、必需章节存在性、引用格式抽样、双盲匿名化扫描（作者名/致谢/基金号残留标记交人）。脚本检查不靠 LLM 自觉，不合规派写手修复复检，终稿仍走人工关卡。适用于模版合规、投稿前检查、字数限制、必需章节、Limitations/checklist/伦理声明、匿名化扫描、引用格式抽检、venue 合规。
---

# Template Compliance · 交付前模版合规

写作侧消费冻结 profile 的**最后一环**（02 §2.7 / 08 §8.8）。合规检查是**确定性脚本**，不靠 LLM 自觉；检查不通过 → 派写手修复 → 复检；终稿仍走人审批（理工 G14 / 文科 W9），**模版合规不豁免终稿关卡**。

**前提**：contract 携带经 T1 冻结的模版 profile（`get_template` 取 profile_json + 路径）。无 profile 时本技能不适用（退回学科规范包 base 层）。

## 一、确定性检查（bash 跑脚本）

```bash
python scripts/compliance_check.py <稿件.md/.tex> --profile <profile.json> --out compliance.json --format json
```

| 检查 | 判据 | 失败处理 |
|---|---|---|
| 字数 / 摘要字数 | profile.limits.word_cap / abstract_word_cap（CJK 字符 + 拉丁词） | 硬 issue → 派写手压缩 |
| 必需章节存在性 | profile.required_sections[].title 归一化匹配（如 ACL Limitations、NeurIPS checklist、伦理声明、AI 使用披露） | 硬 issue → 补写 |
| 引用格式抽样 | 按 profile.citations.system 检测编号制/作者-年/脚注模式，输出计数 + 样本 | 供人工核对一致性；正确性另走 verify_citations |
| 匿名化扫描 | 双盲时扫 email / 致谢 / 基金号 / 资助文本 | **标记交人复核，不自动删**（02 §2.7） |

脚本退出码：0=无硬 issue，1=有硬 issue。页数检查需编译产物（`pdfinfo`/pymupdf），有 TeX 环境时单独跑；无环境则明示"页数未核验"，不假装通过。

## 二、评审增量（rubric 维度）

peer-reviewer 评审时，rubric = 学科 rubric（蓝图 §15）+ **模版评审增量**（profile.review_deltas）。contract 含 review_deltas 时按增量追加 venue 合规审查维度（纯文本，零环境依赖）。

## 三、闭环

1. 分节 contract 已携带硬限制与必需章节 → 写手写作时即受约束（前置预防）。
2. 交付前跑本脚本 → compliance.json 进 report。
3. 不合规 → 协调者 dispatch 写手修复（指明 issue）→ 复检。
4. 匿名化疑似残留 → present 给人确认（可能误报，如正文引用他人基金号），人裁决后才改。
5. 终稿仍走 G14/W9 人审批。

## 四、红线

- 脚本只做**机械检查**；论证质量、摘要↔结论一致性、 paraphrase 等仍是 LLM/评审职责，不夸大为脚本能判。
- 匿名化扫描**不自动删除**任何内容（误删会破坏正文）；只标记交人。
- 无 TeX/python-docx 环境时渲染层回退规则层产物并**明示**（08 §8.7），不静默失败。
- 合规通过 ≠ 终稿通过；人工关卡不可跳过。