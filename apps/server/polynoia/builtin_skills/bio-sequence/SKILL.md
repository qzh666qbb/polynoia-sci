---
name: bio-sequence
description: 生物序列分析操作手册：用 Biopython 做序列读写（seqIO）、统计与变换（seqStats：GC/互补/转录/翻译）、比对（align：双序列/多序列）、模体与酶切/ORF（motif）、系统发育（phylo）、结构解析（structure：PDB/mmCIF）、远程 BLAST/Entrez（blast）。指导宿主 agent 检测/安装 biopython 后写脚本，含密码子表、阅读框、比对打分、IUPAC 简并、NCBI 网络礼仪等领域约束与输出格式。技能是事实包不代跑计算，依赖与网络由宿主决定，缺失时诚实降级不编造结果。适用于序列分析、翻译/ORF、比对、酶切图谱、进化树、蛋白结构解析、文献序列检索。
---

# 生物序列分析（Bio-Sequence）

把序列（FASTA/GenBank/FASTQ）与结构（PDB/mmCIF）变成可归因、可复现的分析产物。**本技能是操作手册，不是计算运行时**：平台不代跑 Biopython；计算由宿主 agent 在自己的 worktree 里写脚本执行。本手册规定领域操作分解、约束、输出格式与验收标准。

> 领域操作分解借鉴 CogitoAgent `biopython-bio` 插件（Apache-2.0），重写为宿主 agent 操作手册，非代码提取。Biopython 本身为 BSD 类许可，由宿主环境自行安装。

## 核心原则（诚实能力标签）

- **依赖由宿主决定，先检测再计算**：
  ```bash
  python -c "import Bio; print(Bio.__version__)"
  ```
  缺失时：① 指导用户安装（`pip install biopython`），属宿主环境变更须用户确认；② 不装则**诚实降级**——只做定性/文献层面分析，需计算的字段标 `[需 Biopython 计算]`，**绝不编造 GC 含量/翻译产物/比对得分/进化关系**。
- **网络操作单独标注**：`blast`（NCBIWWW BLAST / Entrez fetch）依赖外网与 NCBI 服务。离线/被限流时如实说明并降级到本地分析，**不编造命中**。遵守 NCBI 礼仪：带 `tool`/`email` 参数、无 API key 时 ≤3 请求/秒、大批量走 Entrez 批处理。外部检索结果是**发现线索而非已核验证据**。
- **计算值与推断值分离**：比对得分、GC、翻译产物是计算结果；生物学解释（同源、功能、进化关系）是推断，单独表述并给依据。
- **输入先校验**：序列格式/字母表先解析成功；非法字符、空序列、格式错配如实报错，不猜测补全。
- **可复现**：记录 Biopython 版本、脚本路径、输入标识、参数（密码子表、打分矩阵、空位罚分、酶库），产物可回溯。

## 领域操作分解（7 类）

| 操作 | 做什么 | Biopython 关键调用 | 输出 |
|---|---|---|---|
| **seqIO** | 格式读写/转换 | `SeqIO.parse` / `SeqIO.convert`（fasta/genbank/fastq） | 标准化序列文件 + 记录数 |
| **seqStats** | 统计与变换 | `SeqUtils.gc_content` / `Seq.complement` / `reverse_complement` / `transcribe` / `translate(table, to_stop)` | 统计表 + 变换序列 |
| **align** | 双/多序列比对 | `Align.PairwiseAligner`(substitution_matrix, gap penalties) / `AlignIO.read` | 比对文件 + 得分 + 一致性% |
| **motif** | 模体/酶切/ORF | `SeqUtils.nt_search` / `Restriction` 酶库 / 六框 ORF 扫描 | 位点列表 / 酶切图谱 / ORF 表 |
| **phylo** | 系统发育 | `Phylo.read`(newick/nexus) / `DistanceCalculator` / `DistanceTreeConstructor` | 树文件 + 距离矩阵 + 支持度 |
| **structure** | 蛋白/核酸结构 | `Bio.PDB.PDBParser` / `MMCIFParser` / `Selection.unfold_entities` | 链/残基/原子统计 + 缺失/altloc 报告 |
| **blast** | 远程检索 | `Bio.Blast.NCBIWWW.qblast` / `NCBIXML.read` / `Bio.Entrez.efetch` | 命中表（带 evalue/identity，标外部线索） |

### 示例脚本骨架（宿主 agent 按实际输入改写，非平台执行）

```python
from Bio import SeqIO
from Bio.SeqUtils import gc_content
from Bio.Seq import Seq

rec = next(SeqIO.parse("input.fasta", "fasta"))
seq = rec.seq
stats = {"id": rec.id, "len": len(seq), "gc": round(gc_content(seq), 4)}
# 翻译须显式选密码子表与终止处理；简并残基(N/X)如实保留，不猜测
protein = seq.translate(table=1, to_stop=True)  # table=1 标准密码子；线粒体另选
```

## 领域约束（必须在产物中体现）

- **密码子表与阅读框**：翻译必须写明 `table`（1=标准，2=脊椎动物线粒体…）与 `to_stop`/`stop_symbol`；ORF 扫描覆盖**六框**（正反各 3），标出起止与框号。不同表/框产物不同，不默认「应该用标准表」。
- **IUPAC 简并残基**：N/X/R/Y 等简并码如实保留并统计；翻译遇简并密码子可能产 X，注明而非静默丢弃。
- **比对打分有语境**：双序列比对写明打分矩阵（核酸 match/mismatch 或蛋白 BLOSUM62/PAM）与空位开放/延伸罚分；**比对得分不是生物学真值**，一致性%与覆盖度一并报告，同源推断另给依据。
- **酶切图谱**：写明酶库来源与识别位点（回文/简并）、是否考虑甲基化敏感性；`Restriction` 批次酶切注明缓冲液兼容性假设。
- **结构解析**：PDB/mmCIF 报告**缺失残基、altloc（多构象）、杂原子/水、分辨率**；链/残基计数基于实际解析，不补全缺失坐标。
- **进化树是假设**：距离法（NJ/UPGMA）写明距离模型与假设；分支支持度（bootstrap）若有则报告，无则注明「未做支持度评估」，不把树当定论。
- **GC/统计窗口**：全长 GC 与滑窗 GC 区分；滑窗写明窗宽/步长。

## 产物契约

- `bio/inputs.*`：输入序列/结构清单（格式 + 稳定标识）。
- `bio/stats.csv`：seqStats 统计（长度/GC/简并计数，带单位）。
- `bio/translated.*` + `bio/orfs.csv`：翻译产物（密码子表/框号）+ 六框 ORF 表。
- `bio/alignments.*`：比对文件 + 得分/一致性/覆盖度 + 打分参数。
- `bio/restriction.csv` / `bio/motifs.csv`：酶切位点/模体命中（酶库/查询、位置）。
- `bio/tree.*` + `bio/distances.csv`：进化树 + 距离矩阵 + 方法/支持度说明。
- `bio/structure_report.md`：链/残基/原子统计 + 缺失/altloc/分辨率。
- `bio/blast_hits.csv`：远程命中（evalue/identity/accession，**标外部线索、须核验**）。
- `bio/run_notes.md`：Biopython 版本、脚本路径、参数、网络可用性与降级说明。

**验收**：每个计算字段可回溯到脚本+输入+参数；密码子表/框/打分矩阵/酶库已声明；缺依赖/离线如实标注；外部命中标线索；无编造结果。

## 阶段交接与持久产物

**持久产物**：上述 `bio/` 文件 + 脚本 + run_notes（跨会话重入先读这些 + `recall`）。可复用领域结论用 `remember(kind=finding)` 留卡（附脚本路径、版本、适用边界）。

**下游交接（只建议，不自动跳）**：① 序列/结构发现 → **experiment-design**（转成可验证假设与方案）；② 外部 BLAST/Entrez 命中的文献 → **literature-review**（入库核验，不凭外部摘要直接引用）；③ 分析写入论文 → **academic-writing** / **scientific-delivery**；④ 归档。由人确认后协调者才 dispatch。

**阶段标记**：分析阶段 `set_stage('experiment')` 或按团队约定；写作交接后设 `delivery`。

## 团队分工建议

- **科研协调者**：持有任务契约，派活与验收，裁决「缺依赖/离线是否安装/降级」，最终 `present`。
- **序列分析执行者**：检测依赖、写脚本、跑 7 类操作、落盘产物与 run_notes。
- **审稿人**：核查计算可归因性、约束声明完整性、外部命中是否标线索、有无编造结果。

单人执行按同一顺序自查即可，产物与验收标准不变。

## 红线

1. 缺 Biopython/离线不编造计算或检索结果——诚实降级或请用户安装/联网。
2. 翻译/比对/酶切/进化参数（密码子表、框、矩阵、酶库、距离模型）必须显式声明。
3. 外部 BLAST/Entrez 命中是线索非证据，引用前须核验。
4. 计算结果与生物学推断分离，比对得分/进化树不冒充真值。