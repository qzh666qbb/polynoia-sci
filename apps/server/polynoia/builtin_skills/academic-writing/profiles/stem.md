# 学科规范包 · 理工（STEM：CS/AI/工程/实验科学）

> academic-writing 技能的学科 profile。核心：方法+实验是主体，靠实验数据证明贡献；证据 = 二手文献 + 实验数据，引用基本可 DOI 核验。种子版 v1（2026-11-12），真实 venue 模板优先于本文件。

## 章节骨架

Abstract → Introduction → Related Work → (Preliminaries) → Method → Experiments → (Discussion) → Conclusion → (Acknowledgments) → References → (Appendix)

括号 = 可选节。**顶会短文变体**（ACL/ICML/USENIX 等）：压缩 Discussion（并入 Conclusion）、精简 Preliminaries、严守页数上限；**期刊长文变体**：Discussion 独立成章、Appendix 完整。

## 分节写作约定

- **Introduction**：问题与动机 → 现有方法缺陷（引 Related Work 证据）→ 本文贡献清单（每条可验证）。
- **Related Work**：按主题/方法族组织，不按论文流水账；前人工作 → 局限 → 本文弥补；比较性结论给条件与出处。
- **Method**：整体架构 → 分模块 → 公式/算法；记号全文统一（**单位/量纲经 `check_units` 校验相容**，换算因子用 SI 精确定义；°C/°F 只按差值换算，绝对偏移换算工具明确拒绝，不伪造数字）；**有效数字按测量精度书写，不过度声称**（`check_units` 的 `sigfigs` 按书写字串判定，整数尾零无小数点视为不显著）；每个设计选择对应一条主张。
- **Experiments**：设置（数据/基线/指标/实现细节，可复现）→ 主结果 → **消融**（每个消融对应一条主张）→ 额外分析；每个数字 ↔ run_id；主张-证据对齐表中标 [证据不足] 的内容不得写成结论。
- **Discussion/Conclusion**：区分本文发现与推测；局限如实写；主张不超出冻结边界。

## 引用体系

- 编号制（IEEE/ACM）或作者-年，按目标 venue 统一；参考文献表从 BibTeX 导出生成。
- 句级归因绑证据块（chunk_id）；经验数字绑 run_id。
- 交付前 `verify_citations` 走 DOI 路径（Crossref/S2）；mismatch/not_found 必须修正。

## 评审 rubric 要点（供 peer-reviewer 对照）

实验严谨性：对照充分 / 基线公平（同数据同预算）/ 消融必要且对应主张 / 统计恰当（效应量+CI、多重比较校正）/ 可复现（同 commit 同配置重跑比对）。写作规范：结构完整、术语一致、图表质量、引用真实。
