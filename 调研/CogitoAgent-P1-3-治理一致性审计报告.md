# CogitoAgent P1-3 · 治理一致性审计报告

> 落点：`调研/CogitoAgent蒸馏与学习借鉴方案.md` §7.2 P1-3。
> 性质：**审计，不是新功能**。核查 Polynoia 是否存在 CogitoAgent 的两个反面教训
> （子 agent 路径绕过治理 / 第二条执行路径绕过净化）。发现缺口按严重度另立修复项。
> 审计日期：2026-11-13 · 分支 `feat/distillation-plans`。

## 结论速览

| 轴 | 核查项 | 判定 | 证据 |
| --- | --- | --- | --- |
| 1 | dispatch 子 agent 工具调用全过审批 + 预算 | **对称 ✓** | 单一 MCP 咽喉点 + 单一 transport 咽喉点 |
| 2 | subprocess spawn 收敛到净化咽喉点 | **缺口已由 P1-1 修复 ✓** | 两咽喉点共享 `PYTHON_INJECTION_VARS`；`_tool_child_env` strip `PYTHON*` + pin `PYTHONNOUSERSITE/HASHSEED` |
| 3 | transcript 截断/导出保持 tool 边界完整 | **架构上安全 ✓** | 游标截断 + effect 生命周期 + 只读 shadow，不回灌宿主 transcript |

## 轴 1 · 子 agent 工具调用治理对称性 —— 对称 ✓

**审批**：所有 MCP 工具调用（root 与 dispatch worker 同构）收敛到唯一咽喉点
`mcp/server.py:374 _call` → `mcp/server.py:303 _execute_with_approval`，后者对每个工具
强制 `ToolApproval.prepare()`（`mcp/approval.py:73`）+ `consume()`（:98）。prepare 经
`/api/internal/.../tool-approvals` 回调 `api/tool_permissions.py:173 prepare_tool_approval`
→ `approval_policy.classify_tool`。角色过滤只收窄工具集（`tools_for_role`），**不改派发路径**；
每个 (conv, agent, turn_agent) 起独立 MCP server，但 `_call` 处理器同一份。无绕过分支。
参数绑定一次性授权（`arguments_digest`，consume 时重校验 + preflight 重跑）保留。

**预算**：`runtime/budget.py:202 record_turn` 只在唯一 transport
`transport/adapter_to_chunk.py:276`（`turn.completed`）调用。该 transport 同时被
1v1/多路复用 WS（`api/ws_conv.py:2023`）与 orchestrator dispatch worker
（`orchestrator/runtime.py:489`，`is_final=False` 多 sub-agent 复用一条 WS）使用。
**每个完成的 worker turn 都计量**，无旁路。

**Effect 台账**：`mcp/effect_bypass.py:143 execute_with_ledger` 包裹每个已批准工具；
L3 高危 shell 在 dispatch 前过 `_pre_effect_gate`（fail-closed）。root/worker 同构。

## 轴 2 · subprocess 净化咽喉点 —— 一处缺口（低-中）

全量 `create_subprocess` / `subprocess` / `os.exec*` 核查后分两类：

- **宿主 agent CLI spawn**（claude/codex/acp 适配器）→ 唯一咽喉点
  `sandbox/_core.py:2261 env_for_agent`，**白名单构造式**（PATH/LANG/LC_ALL/TERM +
  代理白名单 + LLM-endpoint 白名单 + HOME/凭据重定向 + POLYNOIA_* 记账 + UV/npm 本地化）。
  不继承宿主 `PYTHON*`。三适配器一致（`claude_code.py:248`、`codex.py:576`、`acp.py:1481`）。
- **平台内部 spawn**（git 快照 `runtime/snapshots.py`、安装器、benchmark、onboarding 版本探测、
  role_presets、skills git clone、lsof 探测）→ **非 agent 执行面**，不需要 env_for_agent，正确分离。

**第二执行面 = MCP 模型可控 shell 子进程**（bash/run_background 等，`mcp/tools.py:263/696/791/1154`）
→ 咽喉点 `mcp/tools.py:629 _tool_child_env`，**继承后删除式**：strip 整个 `POLYNOIA_*` 命名空间，
其余继承 MCP 进程 `os.environ`。该 base **并非裸宿主 env**——MCP 进程 env 源自宿主 CLI 的
`env_for_agent` 输出 + MCP config env 块，故已上游净化。两条路径**并非危险意义上的不对称**。

**缺口**：MCP config 为 MCP server 自身 import 注入 `PYTHONPATH=<server pkg root>`
（`claude_code.py:226`、`acp.py:1364`、`codex.py:257` 段），而 `_tool_child_env` 只 strip
`POLYNOIA_*`、**不 strip `PYTHON*`**。于是平台注入的 `PYTHONPATH` 泄漏进模型可控 shell 子进程。
- **严重度（低-中）**：泄漏的是平台自身包根（非凭据），但属控制平面坐标，违背
  `_tool_child_env`「strip 控制平面坐标」的本意；且让 agent 的 python 脚本可 import polynoia 内部、
  改变模块解析顺序——正是 P1-1「PYTHON* 注入面逐项加固」的目标。
- **修复归属**：**P1-1**（§7.6 阶段二，随本审计结果）——**已落地**，见下「P1-1 修复后记」。
- **边界（诚实标注）**：宿主 CLI 内部再 spawn 的进程平台管不到；加固只覆盖平台直接 spawn 层。

### P1-1 修复后记（已落地）

- **单一事实源**：canonical `PYTHON_INJECTION_VARS = {PYTHONPATH, PYTHONHOME, PYTHONSTARTUP,
  PYTHONRC, VIRTUAL_ENV}` 定义于 `sandbox/_core.py`，经 `sandbox/__init__.py` 导出；
  `mcp/tools.py` 改为 import 复用（删除本地副本），两咽喉点**不再各写一份**（呼应 P1-2 防清单分叉）。
  较审计建议补入 `PYTHONRC`（IPython 启动向量），与借鉴 secureEnv 清单逐项对齐。
- **MCP 子进程**（`_tool_child_env`）：strip 全部 `PYTHON_INJECTION_VARS` + `POLYNOIA_*`，
  pin `PYTHONNOUSERSITE=1`（隔离宿主 user site-packages）+ `PYTHONHASHSEED=0`（科学脚本确定性）。
  agent 自身 project venv 由 uv `UV_PROJECT_ENVIRONMENT` 本地解析，丢弃继承的 `VIRTUAL_ENV` 不破坏 `uv run`。
- **宿主 CLI**（`env_for_agent`）：base 白名单 + settings 仅 auth（`ANTHROPIC_/CLAUDE_CODE_/API_TIMEOUT_MS`）
  天然排除 `PYTHON*`；唯一残余路径 `extra` 增**防御性 strip**（caller 无法经 extra 注入宿主 `PYTHON*`），
  其余 key（PATH/ANTHROPIC_*/代理/IS_SANDBOX）仍照旧生效。
- **诚实边界**：借鉴清单中的「PATH 截断」**不引入**——`_agent_subprocess_path()` 刻意保留宿主 PATH +
  已知 CLI 位置，截断会打断 agent 工具链（uv/node/git）；「O_EXCL 临时脚本写入」**不适用**——
  bash 工具直接 spawn 命令，无临时脚本写入路径。scientificMode 式放宽开关不引入。

## 轴 3 · transcript 截断/导出 tool 边界 —— 架构上安全 ✓

借鉴 `session.ts:797-811` 的对齐思想（截断不得把 tool_use 与其 tool_result 拆散，否则回灌模型 API 报错）。
Polynoia 对应面是 mediation Trace 投影（`mediation/projector.py`）：

- **游标截断**：`trace_seq <= cursor`（`projector.py:529/624`）按单调序列号截，**非任意 mid-message 切片**。
- **tool 表示为显式 effect 生命周期**（`mediation/adapter.py:68-73`）：
  `effect_prepared → tool_started → effect_completed / tool_failed / effect_unknown`。
  游标落在 tool_started 与 completed 之间时，该 tool 诚实呈「executing / unknown」，
  **不是悬空半条消息**；`effect_unknown` 显式处理失联（INV-09）。
- **只读 shadow，绝不回灌宿主 transcript**：计算外包宿主 CLI，宿主自管 transcript；
  mediation Trace 仅供观察/离线评估，不作为 tool_use/tool_result 对回灌任何模型 API。
  故 session.ts 所防的「无效 tool 对」风险在 Polynoia 架构下**不适用**。
- 未发现把 tool 对拆散后喂模型的 transcript 压缩/导出路径。

## 回归测试钉住

`tests/governance/test_execution_symmetry.py`（P1-1 后共 5 个 pin，全绿）：
1. `test_python_injection_vars_single_source` —— 钉住两咽喉点共享同一 canonical set（含 `PYTHONRC`），防分叉。
2. `test_env_for_agent_excludes_host_python_injection` —— 钉住宿主 CLI 白名单排除全部 `PYTHON*`。
3. `test_env_for_agent_strips_python_injection_from_extra` —— 钉住 `extra` 防御性 strip（普通 key 仍生效）。
4. `test_tool_child_env_strips_polynoia_control_plane` —— 钉住 MCP 子进程 strip `POLYNOIA_*`。
5. `test_tool_child_env_strips_python_injection` —— 原 `..._pythonpath_gap_characterization` 特征化 pin
   **已转为不变量**：strip 全部 `PYTHON_INJECTION_VARS` + pin `PYTHONNOUSERSITE=1/HASHSEED=0`，PATH 不截断。

轴 1 预算对称由既有 transport 计量测试 + P0-3 新增 session-model 计量测试覆盖；
轴 1 审批/轴 3 边界为结构性事实，证据见上（file:line）。

## 移交清单

| 缺口 | 严重度 | 修复项 | 状态 |
| --- | --- | --- | --- |
| `_tool_child_env` 漏 strip 平台 `PYTHONPATH`（及防御性 `PYTHON*`） | 低-中 | **P1-1** | **已落地 ✓**（canonical set 共享 + extra strip + NOUSERSITE/HASHSEED pin；5 pin 全绿） |

> 测试状态诚实标注：`tests/governance/test_execution_symmetry.py` 5 pin 全绿。
> `tests/sandbox` 48 passed / 1 skipped / **1 pre-existing 失败**
> （`test_merge_helpers.py::test_commit_pending_worktrees_only_owner`：`ws_sandbox_root` fixture
> 未建 DB schema，`commit_pending_worktrees` → `record_workspace_event` 查 `workspace_events` 表报
> `no such table`）。经 stash 验证该失败在 P1-1 之前的 HEAD 同样复现，**与本次 env 加固无关**，
> 属另一独立测试夹具缺口，不在 P1-1 范围内修复。