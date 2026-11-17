---
name: chem-informatics
description: 化学信息学操作手册：用 RDKit 做分子描述符计算（molInfo）、2D 结构绘制（molDraw）、指纹生成（molFingerprint）、子结构检索（molSubstruct）、相似性比对（molSimilarity）。指导宿主 agent 检测/安装 rdkit 后写脚本计算，含 SMILES 校验、立体化学、互变异构、指纹选型等领域约束与输出格式。技能是事实包不代跑计算，依赖由宿主环境决定，缺依赖时诚实降级不编造性质。适用于分子性质分析、虚拟筛选、骨架检索、分子相似性聚类、结构绘图。
---

# 化学信息学（Chem-Informatics）

把分子（SMILES/SDF/MOL）变成可归因、可复现的化学信息学产物。**本技能是操作手册，不是计算运行时**：平台不代跑 RDKit；具体计算由宿主 agent 在自己的 worktree 里写脚本执行。本手册规定领域操作分解、约束、输出格式与验收标准。

> 领域操作分解借鉴 CogitoAgent `rdkit-chem` 插件（Apache-2.0），重写为宿主 agent 操作手册，非代码提取。RDKit 本身为 BSD-3-Clause，由宿主环境自行安装。

## 核心原则（诚实能力标签）

- **依赖由宿主决定，先检测再计算**：动手前先探测 RDKit 是否可用——
  ```bash
  python -c "import rdkit; print(rdkit.__version__)"
  ```
  缺失时：① 指导用户安装（`pip install rdkit` 或 `conda install -c conda-forge rdkit`），安装属宿主环境变更，须用户确认；② 用户不装则**诚实降级**——只做定性/文献层面的分析，把需要计算的字段标 `[需 RDKit 计算]`，**绝不编造分子量/LogP/指纹等计算结果**。
- **计算值与推断值分离**：RDKit 算出的描述符是**计算估计**（如 LogP 是 Wildman-Crippen 估算，非实验测定），标注方法与适用边界；你的化学推断单独表述，不混入计算字段。
- **输入先校验**：SMILES 必须经 RDKit sanitize 解析成功才计算；解析失败如实报错（给出失败原因），不猜测补全、不静默跳过。
- **可复现**：记录 RDKit 版本、脚本路径、输入分子标识、参数（指纹半径/位数、相似性度量与阈值），产物可回溯到具体脚本与输入。

## 领域操作分解（5 类）

| 操作 | 做什么 | RDKit 关键调用 | 输出 |
|---|---|---|---|
| **molInfo** | 分子描述符 | `Descriptors.MolWt` / `CalcMolFormula` / `NumHDonors` / `NumHAcceptors` / `TPSA` / `MolLogP` / `NumRotatableBonds` / `RingCount` / `FindMolChiralCenters` | 描述符表（带单位与方法注） |
| **molDraw** | 2D 结构图 | `Compute2DCoords` → `Draw.MolToFile` / `MolsToGridImage` | SVG/PNG 文件路径 |
| **molFingerprint** | 分子指纹 | `AllChem.GetMorganFingerprintAsBitVect`(radius, nBits) / `MACCSkeys.GenMACCSKeys` / `RDKFingerprint` | 位向量/计数字典（可序列化） |
| **molSubstruct** | 子结构检索 | `mol.HasSubstructMatch(smarts)` / `GetSubstructMatches` | 布尔 + 匹配原子索引列表 |
| **molSimilarity** | 相似性比对 | `DataStructs.TanimotoSimilarity` / `DiceSimilarity` / `BulkTanimotoSimilarity` | 相似度矩阵/排序列表（带度量与阈值） |

### 示例脚本骨架（宿主 agent 按实际输入改写，非平台执行）

```python
from rdkit import Chem, DataStructs
from rdkit.Chem import Descriptors, AllChem, Draw, MACCSkeys

smi = "CC(=O)Oc1ccccc1C(=O)O"  # 阿司匹林
mol = Chem.MolFromSmiles(smi)
if mol is None:
    raise ValueError(f"SMILES 解析失败: {smi}")  # 诚实报错，不编造

info = {
    "formula": Chem.rdMolDescriptors.CalcMolFormula(mol),
    "mw": round(Descriptors.MolWt(mol), 3),          # g/mol，计算值
    "logp": round(Descriptors.MolLogP(mol), 3),      # Wildman-Crippen 估算，非实验
    "hbd": Descriptors.NumHDonors(mol),
    "hba": Descriptors.NumHAcceptors(mol),
    "tpsa": round(Descriptors.TPSA(mol), 3),         # Å²
    "chiral_centers": Chem.FindMolChiralCenters(mol, includeUnassigned=True),
}
fp = AllChem.GetMorganFingerprintAsBitVect(mol, radius=2, nBits=2048)  # ECFP4
Draw.MolToFile(mol, "mol.svg")
```

## 领域约束（必须在产物中体现）

- **立体化学**：用 `FindMolChiralCenters(includeUnassigned=True)` 标出未定义手性中心；E/Z 双键同理。未定义立体不 silently 当作确定结构——描述符与相似性会因立体异构而不同，须注明。
- **互变异构/质子化**：描述符（HBD/HBA、LogP、TPSA）依赖质子化与互变异构态。比较前是否做标准化（`MolStandardize`）须显式声明；不标准化时注明「按输入态计算」。
- **指纹选型**：相似性**依赖指纹与度量**，不是绝对真值。Morgan/ECFP（半径 2≈ECFP4）适合骨架/局部相似；MACCS（166 键）适合粗筛；RDKit 拓扑指纹适合路径相似。报告相似性必须写明指纹类型、半径/位数、度量（Tanimoto/Dice）。
- **相似性阈值有语境**：Tanimoto ≥0.85 常被当作「相似」经验线，但**非普适判据**；阈值由任务定，写明依据，不把经验线当正确性证明。
- **子结构用 SMARTS**：`molSubstruct` 的查询是 SMARTS（含原子/键环境约束），不是 SMILES；区分「子结构匹配」与「精确结构相等」（后者用 canonical SMILES 比对）。
- **绘图先算坐标**：`molDraw` 前必须 `Compute2DCoords`，否则坐标缺失/重叠；多分子网格图用 `MolsToGridImage` 并标注每格分子标识。

## 产物契约

- `chem/inputs.*`：输入分子清单（SMILES/SDF + 稳定标识）。
- `chem/info.csv|json`：molInfo 描述符表，每列带单位与方法注（计算估计 vs 实验）；单位/量纲用 `check_units`（只读）校验——如 TPSA 的 Å² 与 nm² 同为面积可换算，mw 的 g/mol（质量/物质的量）与单分子质量 Da **量纲不同**（数值相等靠阿伏伽德罗常数，非量纲恒等），catch 把面积当长度、把 g/mol 当 Da 等单位错误。
- `chem/figures/*.svg|png`：molDraw 结构图（文件名对应分子标识）。
- `chem/fingerprints.*` + `chem/similarity.csv`：指纹参数 + 相似性矩阵/排序（度量、阈值、依据）。
- `chem/substruct_hits.csv`：子结构检索命中（查询 SMARTS、匹配分子、原子索引）。
- `chem/run_notes.md`：RDKit 版本、脚本路径、参数、降级说明（哪些字段因缺依赖标 `[需 RDKit 计算]`）。

**验收**：每个计算字段可回溯到脚本+输入+参数；解析失败/缺依赖如实标注；立体/互变异构/指纹选型约束已声明；无编造性质。

## 阶段交接与持久产物

**持久产物**：上述 `chem/` 文件 + 脚本 + run_notes（跨会话重入先读这些 + `recall`，不靠上下文记忆）。可复用领域结论用 `remember(kind=finding)` 留卡（附脚本路径、RDKit 版本、适用边界）。

**下游交接（只建议，不自动跳）**：① 虚拟筛选/相似性聚类结果 → **experiment-design**（把筛选转成可验证假设与实验方案，计算化学实验另见其 docking-prep 清单）；② 分子性质需写入论文 → **academic-writing** / **scientific-delivery**；③ 归档。由人确认后协调者才 dispatch。

**阶段标记**：分析阶段 `set_stage('experiment')` 或按团队约定；写作交接后设 `delivery`。

## 团队分工建议

- **科研协调者**：持有任务契约，派活与验收，裁决「缺依赖是否安装/降级」，最终 `present`。
- **化学信息学执行者**：检测依赖、写脚本、跑 5 类操作、落盘产物与 run_notes。
- **审稿人**：核查计算可归因性、约束声明完整性、有无编造性质或把估算当实验值。

单人执行按同一顺序自查即可，产物与验收标准不变。

## 红线

1. 缺 RDKit 不编造计算结果——诚实降级或请用户安装。
2. SMILES 解析失败如实报错，不猜测补全。
3. 相似性/描述符标注方法与边界，计算估计不冒充实验测定。
4. 立体化学、互变异构、指纹选型约束必须显式声明。