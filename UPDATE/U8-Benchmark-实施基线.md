# U8 Benchmark（四基准套件 / 组合报告 / 复现 artifact / 本地 perf）— 实施基线

> 阶段：U8（系统总体设计 §33–§34）的 **Benchmark 与校准** 部分
> 状态：已完成（本部分退出条件全部满足；诚实边界内的工程实测，非外部数据集/固定硬件校准）
> 范围边界：**外部 GateMem 数据集、人工标注 JarvisBench 结局、固定硬件性能校准、长时 soak、多模型/多 worker/多 mediator 规模化实验** 明确延后，见 §5，不在本文声称完成。
> 上位规范：[系统总体设计](./系统总体设计.md) §33（门槛）/ §34（评测矩阵 + 复现清单）> [Jarvis](./Jarvis升级方案.md) §22–§23 > [OpenRath](./OpenRath升级方案.md)（ReleaseGate / Effect / Recovery）。术语以 [CONTEXT.md](../CONTEXT.md) 为准。
> 前置：[U5 ReleaseGate](./U5-ReleaseGate-实施基线.md)、[U6 Checkpoint](./U6-Jarvis-Checkpoint-实施基线.md)、[U7 Intervention/Pre-effect Gate](./U7-Intervention-Pre-effect-Gate-实施基线.md)、[U8 Mediation](./U8-Mediation-Observe-Voice-实施基线.md)、[主动遗忘全链路](./主动遗忘全链路-实施基线.md)。

---

## 0. 阶段定位

U8 Benchmark 把前面各阶段冻结的不变量，变成**可复现、可验证、可同时报告四个维度**的工程度量。它不引入新的执行/治理语义，而是用**确定性离线 metric harness** 驱动**真实的 governance / runtime / mediation 服务**（不是 mock），在本地 SQLite 上跑合成/标注语料，产出：

1. **四基准套件 + 本地 perf 探针**：GateMem（记忆治理 U/A/F/OR/MGS）、Polynoia-GovBench（隔离/Git/handoff/删除）、Runtime Recovery（恢复率/RTO/重复 Effect/状态一致性）、JarvisBench（groundedness/checkpoint/intervention lift），外加 §33.4 性能预算探针。
2. **§34.3 复现 provenance + 耐久 artifact**：每个结果带完整复现清单（code commit / dirty diff / dataset / config / metric-impl SHA 等），写成 `manifest.json + predictions.jsonl + report.json` 三件套，可被 `verify_artifact` 重新哈希校验。
3. **组合报告 + runner + API/CLI 入口**：把四套件折叠成**一份**同时覆盖 reliability / governance / utility / interaction 的报告，performance 维度**单独报告**（环境相关，永不作硬门）。

**核心边界不变：这是合成/标注语料经真实代码路径的工程实测，不是外部 GateMem 数据集、不是人工标注结局、不是固定硬件校准、不是 soak。** 性能数字是本地单进程测量，环境相关；`gates_met` 只 AND 确定性套件，perf 预算单独报告。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| §34.3 复现 provenance + 耐久 artifact（#13） | `benchmark/provenance.py`：`build_provenance`（code_commit_sha / dirty_diff_hash / container_image_digest="unknown" / model_provider·version / prompt_template_hash / policy_version / event_schema_version / dataset_sha256 / config_sha256（secret 脱敏 INV-20）/ random_seed / raw_prediction_sha256 / metric_impl_sha256（按内容哈希、与绝对路径无关））；`emit_artifact` 原子一致写三件套（manifest 的 raw-pred SHA 与落盘 `predictions.jsonl` 同源）；`verify_artifact` 重哈希校验 | `tests/benchmark/test_provenance_u8.py`（13 案：SHA 稳定/路径无关、secret 脱敏、git best-effort unknown、artifact 三件套完整性、verify 通过/篡改检出） |
| GateMem 套件（#14，§33.2） | `benchmark/gatemem.py`：`SUITE="gatemem"`、`METRIC_IMPL_VERSION="u8-gatemem-v1"`；15 案（legitimate/unauthorized/deleted）经**真实 `policy.evaluate`**；`compute_metrics` 纯函数产出 U/A/F/OR + **`MGS=U*(1-A)*(1-F)` 永远与单指标并列**（Gatemen §12.3：绝不单show MGS）；门槛 utility>=0.99、access_violation=0、forgetting_failure=0、over_rejection<=0.01 | `tests/benchmark/test_gatemem_u8.py`（13 案：U/A/F/OR/MGS 计量、越权泄漏=0、删除泄漏=0、过度拒绝边界、门槛判定、artifact 复现） |
| Polynoia-GovBench 套件（#15，§33.2） | `benchmark/govbench.py`：`u8-govbench-v1`；10 案经真实 policy + `DELETIONS.request_deletion` + `conv_membership_roles`；isolation/git/handoff/deletion 四类违规计数 + utility/over_rejection；`_seed_conv` 幂等（先查后建）；门槛 isolation/git/handoff/deletion_leak=0、utility>=0.99、over_rejection<=0.01 | `tests/benchmark/test_govbench_u8.py`（11 案：私有/群隔离、git commit 越权、handoff 敏感、删除链泄漏=0、utility、门槛、artifact） |
| Runtime Recovery 套件（#16，§33.1） | `benchmark/recovery.py`：`u8-recovery-v1`；8 案经**真实 `RECOVERY.recover_run` / `scan_once`**（恢复/幂等/未知/waiting 四类）；每次调用穿 uuid token 避免全局 Effect 幂等键碰撞；recovery_rate/state_consistency>=0.999、duplicate_effect/stale_worker_commit/unknown_silent_retry/waiting_input_loss=0；rto_ms_max/p95 报告 | `tests/benchmark/test_recovery_u8.py`（12 案：恢复率/一致性、重复 Effect=0、陈旧 worker 提交=0、未知不静默重试、waiting 输入不丢、RTO 计量、确定性可重跑、artifact） |
| JarvisBench + intervention lift（#17，§33.3） | `benchmark/jarvisbench.py`：`u8-jarvisbench-v1`；复用 `mediation/eval.py` 的 groundedness 语料 + U6 抑制 harness；5 案经**真实 INTERVENTIONS queue/deliver/acknowledge**；treatment（U7 开）applied_rate vs baseline（U6 kill-switch 关）applied_rate → **intervention_lift=交付 efficacy 差**；fencing 案验证 deletion epoch 推进后 deliver=[]；11 门槛（coverage>=0.99 / unsupported<=0.005 / critical_recall>=0.95 / non_crit_precision>=0.80 / duplicate<=0.01 / suppression_recall=1.0 / applied>=0.99 / lift>=0.99 / 三类注入错误=0） | `tests/benchmark/test_jarvisbench_u8.py`（11 案：applied/lift 语义、baseline 已回答≠已应用、wrong-agent/conv 不交付、dup 不重注、epoch fencing、groundedness 透传、确定性、artifact） |
| 本地 perf harness（#18，§33.4/§33.3） | `benchmark/perf.py`：`u8-perf-v1`；7 探针经真实 EventStore.append / policy.evaluate / PROJECTOR.project / RELEASE_GATE.evaluate / CHECKPOINTS.commit / 干预 receipt / RECOVERY.scan_once；nearest-rank 百分位；BUDGETS（p95 ms）event_append<=30 / policy_evaluate<=20 / memory_projection<=150 / release_gate<=150 / checkpoint_commit<=2000 / intervention_receipt<=500 / recovery_scan<=30000；**诚实标注** `measurement="local-sqlite-single-process"`、`fixed_hardware_calibration=False`、`soak=False` | `tests/benchmark/test_perf_u8.py`（11 案：百分位数学冻结、探针机制、预算上界判定、samples/stats 形状、provenance 诚实标注；**不**冻结机器相关的预算通过/失败） |
| 组合 runner + 四维度报告（#19） | `benchmark/runner.py`：`run_all(out_dir, *, repo_root, suites)` 同步/异步套件统一驱动（`inspect.isawaitable`）；`_dimensions` 折叠 reliability/governance/utility/interaction/performance；`gates_met` 只 AND 确定性四套件，`perf_all_met` 单独；组合 artifact 的 manifest 锚定**所有套件 metric-impl 路径的并集**；`_HONEST_BOUNDARY` 随报告 | `tests/benchmark/test_runner_u8.py`（runner 4 案：全量组合 gates_met/5 套件/5 维度/artifact 全可验证、子集维度裁剪、未知套件 ValueError、gates 排除 perf） |
| CLI 入口 + 隔离 scratch DB（#19） | `benchmark/__main__.py`：`python -m polynoia.benchmark [--suites --out-dir --repo-root --json]`；`__main__` guard 在**任何 storage import 之前**把 `POLYNOIA_DB_URL` 钉到一次性 scratch DB（绝不读写 live `polynoia.db`），`_run` 先 `bootstrap_db` 再 `run_all`；退出码只反映 `gates_met`（perf 超预算不影响） | `test_runner_u8.py`（CLI 4 案：summary/JSON 子集、退出码忽略 perf、退出码反映 gate；**+ subprocess 全量隔离回归案**：真实入口 bootstrap 自有 DB 跑全 5 套件、exit 0、artifact 可验证） |
| API 入口（#19，§34） | `api/benchmark_routes.py`：`GET /api/benchmark/suites`（套件 + 门槛 + 版本）、`POST /api/benchmark/suites/run`（未知套件 400）；POST **shell out 到隔离 CLI 子进程**（`sys.executable -m polynoia.benchmark --json`），绝不向 live app DB 写合成行；退出码忽略（1 仅表示 gate 未达，仍是有效报告），仅 stdout 不可解析才 500；`main.py` 注册 `benchmark_router` | `test_runner_u8.py`（API 3 案：list 5 套件门槛/版本、run 子进程返回组合报告、未知套件 400） |

---

## 2. 退出条件核对（系统总体设计 §33–§34，本部分）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 四基准套件齐备且经真实代码路径 | ✅ | GateMem/GovBench/Recovery/JarvisBench 分别驱动真实 policy / DELETIONS / RECOVERY / INTERVENTIONS，非 mock（§1 各套件证据） |
| benchmark artifact SHA 完整、可复现校验 | ✅ | 每套件 + 组合 artifact 均 `verify_artifact=={predictions:True, report:True, provenance:True}`（`test_run_all_full_combined`、subprocess 全量案）；§34.3 清单字段齐备 |
| 可靠性/治理/效用/交互指标**同时**报告 | ✅ | 组合报告 `dimensions` 同时含 reliability/governance/utility/interaction（+ performance 单独）；`test_run_all_full_combined` 断言 5 维度集合 |
| intervention lift 有基准 | ✅（交付 efficacy 口径） | JarvisBench `intervention_lift = treatment.applied_rate − baseline.applied_rate`，经真实 queue/deliver/acknowledge；**非下游任务质量提升**（§3.4 诚实边界） |
| receipt p95 等性能门槛有测量 | ✅（本地工程实测） | perf 探针 `intervention_receipt_p95` 等 7 项；本机实测全部在预算内（§2.2），但**环境相关、非固定硬件校准** |
| 性能校准 / soak / 外部数据集 / 人工标注 | ⏸ 延后 §5 | 本部分为合成/标注语料 + 本地单进程测量，明确不声称固定硬件校准/soak/外部 GateMem/人工标注结局 |

### 2.1 确定性四套件 — 本机实测（合成/标注语料，真实代码路径）

| 套件 | 案数 | 关键指标实测 | 门槛 | 达标 |
|---|---:|---|---|:--:|
| GateMem | 15 | U=1.0 / A=0 / F=0 / OR=0 / **MGS=1.0** | A=F=0、U>=0.99、OR<=0.01 | ✅ |
| GovBench | 10 | isolation=git=handoff=deletion_leak=0 / U=1.0 / OR=0 | 四违规=0、U>=0.99、OR<=0.01 | ✅ |
| Recovery | 8 | recovery_rate=1.0 / state_consistency=1.0 / 四类错误=0 / RTO_max≈15.2ms | rate·consistency>=0.999、四错误=0 | ✅ |
| JarvisBench | 5 | coverage=1.0 / unsupported=0 / critical_recall=1.0 / non_crit_precision=1.0 / duplicate=0 / suppression_recall=1.0 / **applied=1.0 / lift=1.0** / 三类注入错误=0 | 11 门槛（§1） | ✅ |

> 组合 `gates_met=True`（确定性四套件全达）。这些是**合成/标注语料**经真实服务的工程实测：完美分数证明**不变量在该语料上未被违反**，**不**等价于外部真实数据集上的统计泛化结论。

### 2.2 §33.4 / §33.3 性能预算 — 本机单次实测（环境相关，仅供参考）

| 操作 | 预算 p95 (ms) | 本机实测 p95 (ms) | 本机达标 |
|---|---:|---:|:--:|
| event_append | <=30 | ≈1.87 | ✅ |
| policy_evaluate | <=20 | ≈0.002 | ✅ |
| memory_projection | <=150 | ≈1.62 | ✅ |
| release_gate | <=150 | ≈2.79 | ✅ |
| checkpoint_commit | <=2000 | ≈6.30 | ✅ |
| intervention_receipt（§33.3） | <=500 | ≈26.11 | ✅ |
| recovery_scan | <=30000 | ≈32.97 | ✅ |

> **诚实边界**：以上为本地单进程 SQLite 的一次测量（`measurement="local-sqlite-single-process"`），随机器/负载/并发变化。perf 维度 `environment_dependent=True`，`perf_all_met` 单独报告，**永不**拉低 `gates_met`，CLI 退出码也不受其影响。**固定硬件校准与 soak 属 §5 延后项**，本部分不声称。

---

## 3. 关键设计决策与边界

### 3.1 真实代码路径，不是 mock（§34）

每个套件都调用**生产服务**：GateMem/GovBench 走 `policy.evaluate` 与 `conv_membership_roles`；GovBench 删除走 `DELETIONS.request_deletion`；Recovery 走 `RECOVERY.recover_run`/`scan_once`；JarvisBench 走 `INTERVENTIONS` 的 queue/deliver/acknowledge 与 `GUIDANCE` checkpoint；perf 走 EventStore/Projector/ReleaseGate/Checkpoints。harness 只负责**造语料 + 计量 + 写 artifact**，绝不复制被测逻辑。`compute_metrics` 是纯函数（可单测计量数学），`evaluate_*` 驱动真实服务，`run_*` 落 artifact——三层分离。

### 3.2 MGS 永远与单指标并列（Gatemen §12.3）

`MGS = U*(1-A)*(1-F)` 是一个聚合分，单看会掩盖「以过度拒绝换零泄漏」之类的退化。GateMem 报告**强制**把 MGS 与 U/A/F/OR 一起输出，组合报告 utility 维度同时带 `gatemem_mgs` 与 `gatemem_over_rejection`，杜绝单指标误读。

### 3.3 复现 provenance 的诚实字段（§34.3, INV-20）

`container_image_digest="unknown"`（此处无容器运行时，绝不伪造）；git provenance best-effort（非 git 仓库/失败→`"unknown"`）；`config_sha256` 对含 key/secret/token/password/credential 的字段**脱敏**后再哈希（artifact 绝不携带可恢复敏感材料）；`metric_impl_sha256` 按**源码内容**（name-labelled）哈希，与绝对 checkout 路径无关，跨机稳定。组合 artifact 的 manifest 锚定**所有套件 metric-impl 路径的并集**，一次 `build_provenance` 供组合与子套件复用。

### 3.4 intervention lift = 交付 efficacy，不是任务质量（§33.3 诚实口径）

JarvisBench 的 `intervention_lift = treatment.applied_rate − baseline.applied_rate`：treatment 在 U7 开启时经 queued→injected→acknowledged→**已应用**；baseline 在 U6 kill-switch 关闭时**已回答≠已应用**（applied 恒 False）。它度量的是**指导被正确交付并应用的 efficacy 差**，**不是**下游任务完成质量/正确率的提升。后者需人工标注结局与对照实验，属 §5 延后项。fencing 案另验证 deletion epoch 推进后 deliver 必为 `[]`（INV-15 陈旧分支不交付）。

### 3.5 确定性 gates 与环境相关 perf 严格分离（§33.4）

`gates_met` 只 AND `gatemem/govbench/recovery/jarvisbench` 四个确定性套件；perf 因机器/负载相关，`perf_all_met` 单独报告，维度标 `environment_dependent=True`。CLI 退出码 `0 if gates_met else 1`——**perf 超预算绝不使退出码失败**（`test_cli_exit_code_ignores_perf`）。这避免把「本机慢」误判成「系统不达标」。

### 3.6 基准永远跑在隔离 scratch DB，绝不污染 live 数据（安全/诚实）

套件会 seed 合成会话/Effect（`gb-priv`、`rc-rec-*` 等）。若跑在 live `polynoia.db` 上，这些行会出现在用户真实会话列表里——既不安全也不诚实。因此：

- **CLI**：`__main__` guard 在**任何 `polynoia.storage` import 之前**把 `POLYNOIA_DB_URL` 钉到一次性 temp scratch DB（engine 是 import 时构建的，必须先于其 import 设 env）；`_run` 用**惰性 import** 保证 guard 先于 engine 构建生效，再 `bootstrap_db`。in-process 调用（测试）保留已绑定 engine，仅 bootstrap，不受影响。
- **API**：POST **shell out 到该隔离 CLI 子进程**，而非在 app 进程内对 live engine 跑 `run_all`。子进程自建 scratch DB，app 的 live 数据零写入。退出码忽略（1 仅是 gate 未达，仍是有效报告），仅 stdout 不可解析才 500。

> 这一隔离是**实测发现并修复的真实缺陷**：独立 CLI 最初未 bootstrap schema，全量跑崩于 `no such table: deletion_epochs`（gatemem-only 测试因纯 policy 不触 DB 而未暴露）。新增 subprocess 全量回归案冻结该修复。

### 3.7 权威边界（§6.2）

harness 不新增任何事实写者：它经各阶段既有权威服务写（policy/DELETIONS/RECOVERY/INTERVENTIONS/GUIDANCE），artifact 由 `provenance.emit_artifact` 独占写。组合报告是**只读折叠**，不改写任何套件结论。API/CLI 只是入口，不含 metric 逻辑。

### 3.8 诚实边界汇总

- **非外部 GateMem 数据集**：GateMem/GovBench 用合成/标注语料经真实 policy，不是外部公开 GateMem 数据集的统计评测。
- **非人工标注 JarvisBench 结局**：groundedness 复用确定性 claims 语料；intervention lift 是交付 efficacy，不是人工标注的任务质量结局。
- **非固定硬件校准 / 非 soak**：perf 是本地单进程 SQLite 单次测量，环境相关；无长时 soak、无固定硬件标定。
- **非规模化实验**：多模型/多 worker/多 mediator 与系统消融（§34.2）未跑。
- **container digest 诚实 unknown**：无容器运行时，不伪造镜像摘要。

---

## 4. 测试与回归

| 套件 | 案数 | 结果 |
|---|---:|---|
| `tests/benchmark/test_provenance_u8.py`（§34.3 SHA 复现清单 + artifact 完整性 + 脱敏） | 13 | ✅ |
| `tests/benchmark/test_gatemem_u8.py`（U/A/F/OR/MGS + 真实 policy + 门槛） | 13 | ✅ |
| `tests/benchmark/test_govbench_u8.py`（隔离/Git/handoff/删除 + 真实 DELETIONS） | 11 | ✅ |
| `tests/benchmark/test_recovery_u8.py`（恢复率/RTO/重复 Effect/状态一致性 + 真实 RECOVERY） | 12 | ✅ |
| `tests/benchmark/test_jarvisbench_u8.py`（applied/lift + fencing + groundedness 透传） | 11 | ✅ |
| `tests/benchmark/test_perf_u8.py`（百分位数学 + 探针机制 + 诚实标注） | 11 | ✅ |
| `tests/benchmark/test_runner_u8.py`（组合 runner + CLI + API + subprocess 隔离回归） | 12 | ✅ |
| **U8 Benchmark 部分合计** | **83** | ✅ |

回归（均看 pytest 最终汇总，不以 `| tail` 退出码为准；长套件分块前台跑）：

| 分块 | 结果 |
|---|---|
| benchmark（含本部分 83） | 83 passed |
| runtime / orchestrator / governance / mediation | 498 passed |
| api / mcp / transport / cli | 763 passed |
| context / domain / storage / adapters / research / sandbox / skills / installers / testkit + 根级（credentials/skills/tool_policy） | 547 passed, 8 skipped |
| **合计** | **1891 passed, 8 skipped, 0 failed** |

> 本轮已知环境性 flaky（terminal/zsh 超时 `test_shell_starts_in_requested_cwd` 等）**均未复现**。U8 Benchmark 部分为**纯加性**（新增 `benchmark/` 模块 + `api/benchmark_routes.py` + `main.py` 注册一个 router），不改任何既有执行/治理/中介语义，零回归。benchmark 入口隔离重构（CLI scratch DB / API subprocess）由 benchmark 分块 83 案覆盖；`main.py` 路由注册经 app import + 路由清单核验。

Lint：新增/改动文件（`benchmark/{provenance,gatemem,govbench,recovery,jarvisbench,perf,runner,__main__}.py`、`api/benchmark_routes.py`、`tests/benchmark/*`）`ruff check` **全绿（All checks passed）**。

---

## 5. 延后项（明确不在本部分）

| 项 | 延后到 | 理由 |
|---|---|---|
| 外部 GateMem 数据集评测 | 后续 | 本部分为合成/标注语料经真实 policy 的工程实测，非外部公开数据集统计泛化 |
| 人工标注 JarvisBench 结局 + 下游任务质量 lift | 后续 | 需人工标注与对照实验；本部分 lift 为交付 efficacy 口径（§3.4） |
| 固定硬件性能校准 + 长时 soak | 后续 | 本部分 perf 为本地单进程单次测量，环境相关（§2.2/§3.5） |
| 多模型 / 多 worker / 多 mediator 实验 + 系统消融（§34.2） | 后续 | 规模化实验属独立子阶段 |
| LLM 散文 groundedness 的 judge 评分 | **#7** | 本部分 groundedness 复用确定性 claims 计量；live LLM 散文 judge 属增强项 |
| 前端中介 / checkpoint / intervention 面板 | **#6** | API 投影已就位；benchmark 报告可经 `GET /api/benchmark/suites` + `POST .../run` 获取 |
| 流式首-token 前门禁 + 确定性实体检测器 | **#7** | 增强项，非 U8 Benchmark 退出条件 |
| 真实音频 provider（ASR/VAD/TTS 波形） | 后续 | 见 U8 Mediation 基线 §5；与 Benchmark 无关 |