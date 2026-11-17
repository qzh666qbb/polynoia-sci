---
name: experiment-run
description: 实验执行与迭代核心循环：基线复现、draft/debug/improve 迭代、run 台账登记、消融执行、G7–G11 人工直觉关卡、长任务后台执行、commit 即实验史。出口由人判定，不自动进入分析或写作。适用于实验执行、迭代、run 台账、基线复现、消融实验。
---

# 实验执行与迭代（Experiment Run）

把冻结的实验方案跑出来、迭代、记录。**实验本身就是产出**：可复现代码 + commit 史 + 台账，即使永远不写论文也完整、可审计、可重入。设计依据《13-理工-实验执行与迭代.md》。

## 独立循环宣言

- **入口自由**：批准的方案可启动；人的临时想法也可启动（先补轻量 plan，指标仍须冻结）。
- **出口由人**：证据够了（→分析）/ 换方向 / 停止（归档台账），全由人判定。**没有"跑完自动分析/自动写论文"的通路。**
- **可重入**：跨会话继续时读 `runs/R-xxx.md` + `recall` 恢复状态（结构化台账由 `record_run` 落账，经血缘视图可查/可溯源），不依赖上下文记忆。

## run：台账最小单位

每次运行必须调 **`record_run`** 登记一条 run——这是**结构化实验台账**（`scientific_runs`/`run_artifacts`），是 file→run→file 血缘图、影响分析、repro.lock 的**唯一事实来源**，取代旧的 `runs/ledger.csv` 约定。`record_run` 字段（旧 CSV 列 → 新字段）：

```
run_id（必填，项目内唯一，如 R-001） | source（必填：experiment/analysis/figure/etl/import/manual）
label（必填＝意图：验证哪条假设/改了什么） | status ∈ ok / failed / killed / superseded
inputs（数据版本＝输入文件 ref 列表） | outputs（产物路径＝日志/模型/图表 ref 列表）
params（配置） | seed | metrics（指标结果，契约全指标） | parent_run | code_commit（代码commit） | note（备注）
每个文件 ref = {file_id, path, sha256?}；sha256 可选——不传则台账诚实标 unknown，绝不编造哈希。
```

- **失败也留档**：`status=failed` + `error` 同样 `record_run`，阴性/被杀/被取代的 run 不许选择性丢弃。
- **同 run_id 重记 = 原地 upsert**（跨会话重入、状态翻转 ok→failed），并整体替换 inputs/outputs，不留陈旧边。
- **记录永不 gate 实验**：`record_run` 只是把已发生的运行结果落账；它失败返回诚实错误，不阻断、不改写实验本身。
- 血缘**只覆盖已记录运行**：未调 `record_run` 的历史 CSV 不回填（产品面诚实标注）。

`runs/R-xxx.md` 每 run 一份：意图 / 配置 / 日志摘录 / 小结。关键 run 用 `remember(kind=artifact)` 指向 run 文件。可复用的结论用 `remember(kind=finding)`（附 confidence + evidence_paths + 适用边界），踩坑教训用 `remember(kind=episode)`；kind 枚举：decision/artifact/contract/finding/episode。**每个 run 对应一个 worktree commit，message 必须含 run_id**——`git log` 可回放任意 run 的代码。轨迹 = 一个分支上的 run 序列；多轨迹各自独立分支，扩展/合并/放弃由人决定。

## 指标契约与基线门禁（metric contract）

基线生命周期：**draft（复现中）→ confirmed（复现达标、人确认）/ waived（人决定不复现直接推进）**。`baselines/` 目录即基线注册表，一个基线一份契约文件 `baselines/<baseline_id>/metric_contract.json`：

```json
{
  "baseline_id": "bert-base-glue",
  "baseline": { "status": "confirmed", "decision_ref": "G7:dec-01" },
  "primary_metric": "accuracy",
  "metrics": {
    "accuracy": {
      "description": "GLUE dev set 准确率",
      "origin_path": "baselines/bert-base-glue/eval_results.json",
      "source_ref": "R-001"
    },
    "f1": {
      "description": "宏平均 F1",
      "derivation": "由 eval_results.json 的 per-class P/R 计算",
      "source_ref": "R-001"
    }
  }
}
```

- **门禁：基线未 confirmed/waived，不许进迭代循环 [1]**。`baseline.status` 只能是 `confirmed` 或 `waived`，且必须带 `decision_ref`（指向人的确认/豁免决策，`remember(kind=decision)` 留痕）。draft 状态的契约过不了 `check_metrics`——这是机器强制，不是口头约定。
- 复现达标 → 人确认 → 写 confirmed 契约；复现不出 → G7 裁决：修环境后确认，或人明确豁免（waived，写明理由，如"原文配置缺失，以自测基线为准"）。**agent 不得自行 waive**。
- 每个指标必须有 `description` + `origin_path`（原始产出文件）或 `derivation`（推导方式）+ `source_ref`（来源 run）；`primary_metric` 必须在 metrics 里。
- **主实验及后续每个 run 必须报告契约里的全部指标**，不许只报好看的那个；额外指标可以报，缺失不行。
- `report` 前先跑 `check_metrics(contract_path=..., metrics={...} 或 metrics_path=...)` 校验：返回 `missing_metric_ids` / `non_numeric_metric_ids` 就先修**提交结果**（补测/换算），再 report。
- **修提交，不修契约**：校验不过时不许改契约文件迁就结果。契约变更（换指标/改口径/改基线状态）= 人的决策，走 G7/G8/G11 + `remember(kind=decision)` 后重写契约并说明理由。

## 循环结构（每一轮都由人驱动）

```
[0] 基线复现
     ├─ 复现达标 + 人确认 → confirmed 契约（门禁通过）
     └─ 复现不出 → G7 基线异常裁决（修环境后确认 / 人豁免 waived）
[1] 迭代循环（基线 confirmed/waived 后才进入；受方案预算约束）
     ├─ 复盘上一轮 run，备 2–3 个下一步选项（draft/debug/improve），各附证据与代价
     ├─ G8 迭代方向选择（人：选一个 / 注入自己的想法 / 暂停）
     ├─ 执行 run → report(run_id+commit+指标+日志) → record_run 落账
     ├─ 意外结果 → G9 意外现象处置
     └─ 连续调试失败 ≥3 次 → G10 调试止损
[2] 消融（按冻结矩阵派发；不同工程师 contact = 真并行泳道）
[3] G11 收敛判定（人：证据够→分析 / 继续迭代→[1] / 换方向 / 停止→归档）
```

**算子之间不自动连跳**：每轮结束回到 G8，人决定下一步。`need_continue` 只用于人批准的一个批次内部（如"把这 3 个消融跑完"），批次结束即停、回到人。

## 参数扫描执行（sweep）

跑 experiment-design 冻结的扫描计划（`analysis/sweep-plan-<name>.json`，由 `plan_sweep` 产）。跨会话重入从该文件 + 台账重建，不依赖会话记忆。

- **逐 cell 执行 + 落账**：每个 cell 是一次运行——`params=cell.params`、`metrics=`契约全指标、`seed`，调 `record_run(source=experiment)` 落账（run_id 项目内唯一，建议含 cell 序号或 cell_key 短码）。**失败 cell 同样 `record_run(status=failed, error=…)`**，不许选择性丢弃；记录永不 gate 实验。
- **确定性计算优先**：能用宿主确定性计算（训练/评测脚本、scipy/numpy）跑的 cell 就走 `bash`/`run_background`，每 cell 一个 worktree commit（message 含 run_id）。
- **断点续跑（cell key）**：重入时把台账里已落账 run 对应的 cell key 收集为 `done_keys`，调 `plan_sweep(…, done_keys=[…])` 拿 `resume.pending` 子集，**只跑 pending**，已跑的不重复。cell_key 是 params 内容哈希，同配置同 seed 必同 key。
- **LLM 逐格扫描的预算门禁**：若每 cell 需一次 agent 运行（成本高），派发前先 `get_budget` 查上限；预算由协调者按 G6 用 `set_budget` 冻结（`run_cap`/`token_cap`/`wall_clock_cap_s`）。平台逐 turn 计量，**耗尽即强制收敛**：停止派发、`ask_user` 问人停止/追加，不自动扩预算。无预算的 LLM 扫描不许启动。
- **聚合与对比（诚实）**：跑完用 `sweep_surface(cells, x_axis, metric[, y_axis])` 产 `analysis/sweep-surface-<name>.json`——**已采样组合的均值折线/热力，非拟合曲面**，未采样组合不插值、非数值指标跳过（n_skipped 如实报）。两个 run 的差异用 `diff_runs(a, b)`——**键集结构差异非统计显著性**，数值变了≠效果成立，收敛判定仍走 G11 由人裁决。
- **事件级差分（diff_traces）**：要回答「候选比基线慢在哪一步、多了哪类调用、错误从哪引入」，用 `diff_traces(baseline, candidate)`（只读：事件序列带限对齐 + 噪声掩码 + 结构分叉 + severity）。**默认只报结构变化**——LLM 值抖动非回归（`structural_only=false` 才报，是人选）；`ambiguous` 就是 ambiguous 不强行归因；blame 置信度是推断封顶 0.95 非事实；similarity 是归一化编辑距离比非统计显著性；带宽溢出尾部转 gap 如实标记（有损非静默）。产 `analysis/trace-diff-<name>.json` 供 Trace 差分面板。severity 阈值是 metric_contract 的可选**建议**字段（`regression.max_severity` + 人类 `decision_ref`），**永不 gate 判定**，是否采纳由人裁决。与 `diff_runs`（指标/参数键集）互补：一个比执行过程，一个比结果面。

## 复现脚本生成（repro script）

确定性 run 跑完后，可把该 run 的执行轨迹（与 `diff_traces` 同形态的事件列表：kind/event_type、payload/facts、occurred_at/t_ms、duration_ms）交给 **`generate_repro_script(events, run_id=…)`**（只读纯生成器：渲染脚本文本，自身不写文件、不起子进程），产一份可运行的 Python 复现脚手架。

- **落盘 + smoke run（审批管辖）**：把返回的 `script` 存为 `analysis/repro-<run_id>.py`，再经 `bash`（审批策略管辖）跑返回的 `smoke_command`（`python analysis/repro-<run_id>.py --check`）验证**可运行性**。工具已做进程内 `compile()` 语法冒烟（`compile_ok`）；`--check` 宿主冒烟更深一层，抓 NameError/import 等运行期缺陷。**先 smoke 通过，再谈重跑**——不重蹈「脚本看着像代码却从未真跑过」的覆辙。
- **默认 dry，--execute 才重跑**：脚本无参数 / `--check` 只走步骤、渲染上下文与相对时序，**不执行任何命令**；`--execute` 是人的显式选择，才经 subprocess 重跑确定性 compute。`--check` 压过 `--execute`（冒烟永不跑计算）。
- **诚实三类步骤**：`compute`（payload 带可执行 command/code 且确定性）才在 `--execute` 下重跑；`replay`（LLM 步骤或标 non_deterministic）以**录制输出回放占位并显式标 non-deterministic，永不重执行**（即便带 command 也已被剥离）；`context`（无可执行 payload 的纯生命周期）只回放录制上下文/时序。**只复现确定性计算，非位级复现**；时间用相对首事件偏移（`t - origin`）非原始 epoch。
- **选择与截断（有损非静默）**：慢操作优先 + 时间尾部保留（cap `max_events` 默认 2000），`dropped`/`truncated` 如实报；上下文截断 12 键 / 每值 500 字 / 每对象 2000 字，防病态轨迹撑爆产物。
- **落账 + 边界**：把 `analysis/repro-<run_id>.py` 作为 outputs ref 调 `record_run` 落账。**指标复现判定归 `repro_lock` 的容差比对，不归本脚本**——本脚本产可执行产物，`repro_lock` 冻输入+契约，二者互补不重复。smoke 验证的是可运行性，不是「实验数字复现了」。

## 五个直觉关卡（ask_user 问题卡，无超时）

卡片结构：背景一句话 + 选项（各附证据：run_id/日志路径）+ 自由输入框（"你的判断"）。直觉类关卡**只备选项与证据，不预设推荐答案，不代判**。每次裁决 `remember(kind=decision)` 留痕（关卡 ID + 人的选择 + 理由）。

| 关卡 | 触发 | agent 备什么 | 人判断什么 |
|---|---|---|---|
| G7 基线异常 | 基线复现差距超阈值 | 环境差异清单、原文配置核对、复现日志 | 环境问题 / 论文问题 / 放弃该基线 |
| G8 迭代方向 | 每轮 run 结束 | 2–3 选项 + 上轮证据 + 各选项代价 | 试哪条；可注入自己的直觉 |
| G9 意外现象 | 阴性/反常/超预期结果 | 现象描述、可能解释清单、排查建议 | bug？新假设？噪声？ |
| G10 调试止损 | 同一 run 连续 debug 失败 ≥3 次 | 失败日志归类、已试方案、简化选项 | 继续修 / 换路线 / 简化问题 |
| G11 收敛判定 | 消融完成或预算将尽 | 假设-证据对照表、剩余缺口 | 证据够不够；停还是继续 |

## 自主权边界

| agent 可自主 | 必须回到人 |
|---|---|
| 机械调试（语法/shape/依赖安装） | 改假设、改指标、改 seed |
| 同配置重跑、记录台账 | 删除或标记"不好看"的 run 为无效 |
| 按已批矩阵跑消融 | 扩大预算（轮数/算力/时间） |
| 备选项、整理证据、写 run 小结 | 新轨迹方向、收敛/停止判定 |
| 批次内 need_continue 推进 | 事后制定异常值剔除规则 |

## 长任务规范

- 长训练/长评测一律 `run_background` + `wait` 轮询（wait 返回 running 可续等），不在前台干等。
- 前台 `bash` 是空闲制超时（默认 30s 无输出才杀）：保持流式日志输出即可续命。
- `ask_user` 无超时——关卡可以等人几天，不要替用户着急。

## 验收与 commit 规范

- `report` 必含 **run_id + commit + 指标 + 日志路径**；没 report = 未验证。有指标契约的 run，report 前必须 `check_metrics` 通过。
- 审稿人验收走**同 commit 同配置重跑比对**，指标一致才通过；LLM 抽查只作补充。
- 下游引用任何数字必须带 run_id；无 run_id 的数字视为未验证。

## 阶段交接与持久产物

**持久产物**：结构化实验台账（`record_run` 落的 `scientific_runs`/`run_artifacts`，血缘/repro.lock 的事实来源）+ `runs/R-xxx.md`、`baselines/<baseline_id>/metric_contract.json`、每 run 的 worktree commit（message 含 run_id）、decision/finding/episode 记忆卡。上游 = experiment-design 的冻结 plan。

**下游交接（G11 由人裁决，只建议不自动跳）**：
- 证据够 → **experiment-data**（交接物 = 已落账台账（record_run）+ 关键 run_id 清单 + 指标契约路径 + 主张-证据现状）；
- 继续迭代 → 回 [1]，人选方向；换方向 → 回 **experiment-design** 走方案变更；
- 停止 → 归档台账，`remember(kind=episode)` 记下止损教训。

分析/写作永不自动启动；跨会话重入读 `runs/R-xxx.md` + `recall`（结构化台账经血缘视图按 run_id 溯源），按 run_id 可回放任意 run。

**阶段标记**：本技能进行中 `set_stage('experiment')`；G11 人裁决去分析后设 `analysis`，换方向回设计设 `design`。实验阶段记忆注入优先发现/经验卡。

## 红线

- 不编造、不美化、不选择性丢弃 run；阴性结果同样登记。
- 指标/seed/假设冻结后不得自主变更；变更走人 + decision 记录。
- 不在未隔离环境下跑来源不可信的代码（第三方复现代码先审读）。
- 不自动衔接分析与写作；循环出口永远是人。
