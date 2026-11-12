# 工具审批三模式设计（Manual / Auto / Full Access）

**作者**: dev + Qoder (AI 协作)
**日期**: 2026-11-13
**状态**: 已实现并通过回归（审批 API 104 / MCP 138 / 私聊 7 / CLI 24 / 前端面板 25）；首版为「审批流程版」，**非 OS 沙箱、无全局用户鉴权**
**相关**: [ADR-025](../ADR/ADR-025-tool-approval-workflow.md)、ADR-005（merge-mode）、ADR-007（无 Alembic）、ADR-009（长轮询）、ADR-013（角色化 MCP 工具）、[`diff-sandbox-mcp-2026-05-27.md`](diff-sandbox-mcp-2026-05-27.md)

---

## 1. 背景与目标

Agent 通过 Polynoia MCP 工具执行 Shell、读写文件、控制进程等操作。需要给用户一个**会话级**的控制旋钮，决定哪些操作要先问人、哪些自动放行：

1. **每次询问（manual）** — 普通低风险只读免问；Shell / 文件修改 / 外部网络等请求人工确认。
2. **自动审批（auto，默认）** — 确定低风险自动执行；潜在风险 / 未知行为询问。
3. **完全访问（full_access）** — 跳过人工审批，但**不**自动提权、**不**关闭任何已有隔离。

核心原则：**审批控制层（要不要弹窗问人）与沙箱隔离层（操作系统硬隔离）是两件事**。本功能只做前者；后者当前并不存在（见 §9 边界）。

## 2. 范围与非目标

**做**：Polynoia MCP 工具的统一审批拦截、会话级模式持久化、审批卡与记录、一次性授权、失败闭合（fail closed）。

**不做（首版明确排除）**：
- 不引入 OS 级沙箱（现有 `Sandbox` 只是路径检查 + git worktree，不是安全隔离）。
- 不引入全局用户登录 / 鉴权系统。
- 不统一封堵各适配器（Claude Code / Codex / OpenCode）的**原生工具**旁路——它们不一定走 Polynoia MCP。
- 不复活已废弃的 `merge_mode` 手动逐次编辑审批（pending-edit），不改合并 / 冲突承重流程。

## 3. 核心概念

- `Conversation.approval_mode ∈ {manual, auto, full_access}`，默认 `auto`。**会话级、全体成员共享**，与 `merge_mode`、角色工具权限相互独立。
- 审批轨道独立于合并轨道：切换审批模式不影响分支合并策略。
- 风险分类是**确定性保守规则**（`approval_policy.py`），不用 LLM 判断放行；分类器只是「软防护」，不是「该命令不能访问宿主」的证据。

## 4. 风险分类（`approval_policy.classify_tool`）

判定顺序：非法 mode → `ValueError`；`full_access` → 免问（`unrestricted`）；协作工具 → 免问；`path` 命中敏感 → 询问；只读工具 → 免问；其余按工具类型。

| 工具 / 情形 | manual | auto | full_access | reason |
|---|---|---|---|---|
| `read`/`grep`/`glob`/`wait`（非敏感路径） | 免问 | 免问 | 免问 | `read_only` |
| 任意工具 `path` 命中敏感名 | 询问 | 询问 | 免问 | `sensitive_path` |
| `write`/`edit`（worktree 内） | 询问 | 免问 | 免问 | `workspace_edit` |
| `bash` 极简字面量命令 | 询问 | 免问 | 免问 | `shell_command` |
| `bash` 其它（拼接/替换/重定向/解释器/网络等） | 询问 | 询问 | 免问 | `shell_command` |
| `run_background`/`kill` | 询问 | 询问 | 免问 | `process_control` |
| `resolve_conflict` | 询问 | 询问 | 免问 | `conflict_write` |
| 协作工具（dispatch/discuss/remember/recall/report/ask_user/present/search_literature 等） | 免问 | 免问 | 免问 | `collaboration`（沿用其既有成员/人类问答门控） |
| 未知工具 | 询问 | 询问 | 免问 | `unknown_tool` |

**敏感名**：`.git .polynoia .ssh .aws .config .claude .codex .opencode credentials.json id_rsa id_ed25519 AGENTS.md CLAUDE.md`，以及 `.env*`、`*.pem`、`*.key`（按路径 parts 匹配）。

**极简 Shell 白名单**（仅 auto 免问）：`pwd` / `pwd -P` / `pwd -L`；`ls` 仅允许 `-[alhF]+` 开关与字面相对路径（禁绝对路径、`..`、敏感名）。任何含 `; & | < > \` $ ( ) { } * ? [ ] ~ \` 换行等的命令一律询问。`git status` 也询问（防 git 配置 / helper 的隐藏执行）。

**grep 内容防绕过**：grep 作为只读免问工具，**无条件跳过敏感文件**（即使 full_access），并返回 `skipped_sensitive` 计数与提示「改用 `read(path)`」（read 仍受敏感路径审批）；逐文件复查符号链接是否越界。这是内容级防护，不是 OS 隔离。

**full_access 不跳过硬限制**：角色工具白名单（ADR-013）、本地路径边界、危险命令 preflight 在所有模式下照常生效。

## 5. 审批生命周期与状态机

```
pending ──approve──▶ approved ──consume──▶ consumed
   │                    │
   ├─reject──▶ rejected ├─（模式切换/取消/过期）──▶ cancelled / expired
   └─（超时/取消/模式切换）──▶ expired / cancelled
```

- **TTL 600 秒**；过期不可批准 / 消费。
- **参数绑定**：`SHA256(tool + canonical JSON args)`（`sort_keys`、`ensure_ascii=False`、禁 NaN）。批准只对用户审阅过的那组参数生效；消费时重算 digest，参数被调包即拒绝。
- **一次性消费**：`approved → consumed` 条件更新，重复消费 409；并发消费至多执行一次。
- **执行前再 preflight**：等待期间符号链接可能变化，消费前重跑路径 / 命令检查（仍非完全 TOCTOU 保证）。
- **模式切换**取消所有 `pending` 与 `approved-未消费` 记录；**不追溯停止已启动的进程**。
- **相同 request id 重试**幂等：不复活终态、不延长寿命；conv/actor/capability/args-hash 必须全匹配。
- 自动 / 完全访问免问时仍落审批行，但 `args_json={}`（不记录每次读取 / 大文件正文）；需人工询问时存完整参数供审批卡展示。

## 6. 执行拦截点（`mcp/server.py`）

统一入口 `_call` → `_execute_with_approval`：

1. 角色工具检查（已有）→ 本地 preflight → `ToolApproval.prepare()`（POST 创建 + 长轮询 `/wait` 等人工决策）。
2. **人工等待在并发锁与工具执行 timeout 之外**——等审批不占执行锁、不算工具超时；等待期间其它工具仍可获取并发锁。
3. 批准后获取执行锁 → `consume()`（一次性授权 + 再 preflight）→ 执行。
4. **fail closed**：拒绝 / 过期 / 取消 / 服务失联 / 身份缺失 → 返回 `rejected`，工具不执行。
5. `finally` 释放锁并 best-effort `cancel()` 未消费授权；排队取消不再泄露并发锁（修复 `_ConcurrencyGate.acquire` 的取消路径）。

长轮询沿用 ADR-009 的机制（MCP 跑在独立 stdio 子进程，跨进程不能共享 `asyncio.Future`），但这是**独立的新审批轨**，不是复活 pending-edit。

## 7. 身份与能力（callback capability）

- MCP 子进程回调带 `X-Polynoia-Internal-Token`，由后端**进程级随机 secret** HMAC 派生，绑定 `(conv_id, agent_id)`；`X-Polynoia-Conv-ID` 必须等于路由 conv，actor 必须是会话成员。
- **回调身份不能调用 UI 决策 / 模式修改端点**（带任一 callback header → 403）——Agent 不能自批。
- 内部路由拒绝伪造 / 缺失 / spoof / 跨运行时 / root-secret token。
- **这不是完整鉴权**：公共 UI API 仍是匿名的，能删 header 的宿主程序仍可调用。首版接受此风险（见 §9）。

## 8. 存储、API 与前端

**存储**（ADR-007 幂等迁移，无 Alembic）：
- `conversations.approval_mode` 列：`ALTER TABLE ... DEFAULT 'auto'`。
- 新表 `tool_approvals`（id/conv_id/agent_id/capability_hash/tool_name/args_hash/args_json/mode/reason/status/created_at/expires_at/decided_at）。
- 启动 reap：把所有 `pending`/`approved` 置 `cancelled`（后端重启不残留旧授权）。
- 删除会话 / 清空消息时手动级联删除审批行（SQLite `foreign_keys` 默认 OFF）。

**API**（`api/tool_permissions.py`，独立 router）：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/conversations/{conv}/tool-permissions` | 快照 `{mode, sandbox:"workspace-only", pending[]}` |
| PATCH | `/api/conversations/{conv}/tool-permissions` | 改模式（full_access 需 `confirm_full_access`） |
| POST | `/api/internal/conversations/{conv}/tool-approvals` | 内部：创建审批请求 |
| GET | `/api/internal/.../tool-approvals/{id}/wait` | 内部：长轮询等决策 |
| POST | `/api/conversations/{conv}/tool-approvals/{id}/decide` | UI：批准 / 拒绝 |
| POST | `/api/internal/.../tool-approvals/{id}/consume` | 内部：一次性消费 |
| POST | `/api/internal/.../tool-approvals/{id}/cancel` | 内部：取消（终态返回真实状态） |

**前端**（`ToolPermissionsPanel.tsx`，挂在 `ChatPane`）：会话模式选择器 + 模式详情折叠 + 常驻安全警告 + 待审批卡（工具 / actor / 原因 / 可折叠完整 JSON 参数 / 仅本次允许 / 拒绝）。控制器 2s 轮询、GET 不重叠、revision 挡旧响应、写时暂停轮询、卸载 / 切换 conv 全 fencing；full_access 走 `window.confirm`；无成功响应不乐观切模式；中英双语（`i18n.ts`）。

## 9. 入口兼容性

- **快捷私聊 `dm-<agentId>`**：原本无 DB 行，会导致首个 MCP 回调 404、工具全被拒。现在首条用户消息在 WS 入口正规落库（成员 `[you, agent]`、direct、默认 auto），保留同一 id，幂等防竞态；未知联系人不建行。模式切换在落库后可用（此前默认 auto，Shell / 未知 / 敏感仍会询问）。
- **独立 CLI（`polynoia.cli.chat`）**：原本进程内 `AdapterPool` 自签 token，与后端 secret 不一致 → 工具全 403。现改为**经运行中后端的 HTTP/WS 瘦客户端**，后端统一签发能力；不共享密钥、不关审批。新增 `--server`、`--mode`；流式中以 NOTICE 提示待审批（去重），批准走 Web UI / decide 端点；无人值守可用 `--mode full_access`。

## 10. 已知边界与风险（诚实清单）

- **非 OS 沙箱**：批准的 Shell 命令仍以用户权限访问宿主文件与网络。`Sandbox` 仅路径检查 + worktree。
- **无全局鉴权**：公共 API 匿名；任意已批准宿主 Shell 可绕过 UI 直接调端点。勿将服务暴露给不可信用户。
- **适配器原生工具未统一覆盖**：仅 Polynoia MCP 工具走审批；provider-native 工具可能旁路。
- **风险分类是软防护**：存在误判 / 漏判可能；分类器不构成「命令无法访问宿主」的证明。
- **grep 跳过敏感是内容级**：不是 OS 隔离；full_access 下显式 `read(path)` 仍可读敏感文件。
- **模式切换不追溯**：不撤销已启动进程。

## 11. 测试与上线

**测试**：审批 API 104（含能力 scoping、跨 conv/actor 隔离、一次性消费、过期、迁移、cancel 终态回包）；MCP 全量 138；私聊落库 7；CLI 24；前端面板 25；前端 tsc + 生产构建通过。

**整库回归**（纯审批提交）：后端 958 passed / 8 skipped / 1 failed。唯一失败 `test_hire_creates_contact_with_preset_prompt` 为**既有环境依赖失败**（hire 凭证门控，父提交同样失败），与审批无关；审批相关分组全绿。

**上线**：需**重启后端**以应用 `approval_mode` 列迁移与启动 reap。切换模式取消未执行旧授权，但不追溯停止已运行进程。