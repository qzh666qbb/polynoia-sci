# U1 Principal、Policy 与投影 — 实施基线

> 阶段：U1（系统总体设计 §30）  
> 状态：已完成（退出条件全部满足）  
> 上位规范：[系统总体设计](./系统总体设计.md) §8–10 / §36.2 > [GateMem](./Gatemen升级方案.md) §8 / §15.2  
> 前置：[U0 治理止血与契约冻结](./U0-治理止血与契约冻结-实施基线.md)。术语以 [CONTEXT.md](../CONTEXT.md) 为准。

---

## 1. 本阶段已完成

| 项 | 落地 | 证据 |
|---|---|---|
| Principal / Role / Relation / Grant 域模型 | `governance/types.py`：统一 Principal、时间有界 Role/Relation、显式 Grant（含 deny / field_mask / purpose / 有效期）、RequestEnvelope、PolicyDecision、PolicyEvaluation、MemoryClaim | `tests/governance/test_policy.py` |
| `"you"` 迁移 | `governance/principals.py`：`"you"`→默认本地 Human Principal；`system`→Service；agent ULID→确定性 Agent Principal；未知→None（默认拒绝） | `test_policy.py::test_you_resolves_to_local_human` 等 |
| 统一策略函数（PDP） | `governance/policy.py::evaluate`：七级优先级（删除墓碑 > 显式拒绝 > 撤销/过期 > 强制策略 > 显式授权 > 角色规则 > 默认拒绝）；read≠disclose；删除返回 not_found | `test_policy.py`（24 案） |
| MemoryProjection + 单调收窄 + staleness | `governance/projection.py`：逐条过 `evaluate`，只留 allow/redact；`narrows`（R_M⊆R_P）；`projection_is_stale`（fingerprint 任一输入变化即 stale） | `test_projection.py`（16 案） |
| MemoryClaim 兼容层 | `governance/memory.py::claim_from_conv_memory_row`：旧 `ConvMemoryRow`→governed `MemoryClaim`（author==owner，lifecycle 状态 1:1 映射，source_ref→source_refs）。旧表仍权威，不新建表 | `test_memory.py`（21 案） |
| recall 与 Composer 同口径 | `context/shared.py` 与 `api/conversations_routes.py::get_conv_memory` 都调用 `authorize_conv_memory` / `authorize_memory_rows`（同一 `evaluate`）。成员判断收敛进统一 Policy（§36.2） | `test_recall_governance.py`（8 案，含 HTTP 注入）、`test_shared_memory_crossconv.py`、`test_pool_memory_invalidation.py::test_all_harness_families_receive_the_same_shared_memory_contract` |
| Harness fingerprint 治理字段 | `governance/fingerprint.py` + `adapters/pool.py`：指纹并入 principal_id / policy_version / grant_version / membership_version / deletion_epoch；成员变化→指纹变→不 resume→重建授权投影 | `test_fingerprint.py`（9 案）、`test_pool_memory_invalidation.py` |

---

## 2. 退出条件核对（系统总体设计 §30 U1）

| 退出条件 | 状态 | 证据 |
|---|---|---|
| 同一资源对不同 Principal 返回正确决策 | ✅ | `test_policy.py`：owner / conv 成员 / 非成员 / 未知 /  suspended 各自决策 |
| recall 和 Context Composer 口径一致 | ✅ | 两者共用 `authorize_conv_memory`；`test_recall_governance.py::test_recall_and_composer_share_identical口径`（在 `test_memory.py`）+ HTTP 端到端 |
| membership/delegation 变化即时使 projection stale | ✅ | `test_projection.py::test_membership_change_marks_stale`；Harness `membership_version` 随成员/编排者变化 |
| 未知身份默认拒绝 | ✅ | `test_policy.py::test_unknown_principal_default_deny`；`test_recall_governance.py::test_non_member_agent_recall_denied_even_with_valid_token` |

---

## 3. 关键设计决策与边界

### 3.1 本地单用户模式的 Principal/Role 来源

U1 不新建治理表。Principal 由现有 sender/agent 结构确定性派生（`principals.py`），Role 由 `conv.members` + `orchestrator_member_id` 投影（`memory.py::conv_membership_roles`）：

- 本地 Human（`principal_local_you`）→ 每个本地 conv 的 CONVERSATION **owner** 角色（§17.3）。这是真实 Principal 持真实角色，**不是引擎内的 `"you"` 特例**。
- agent 成员 → CONVERSATION **member**（被指定时为 **orchestrator**）。
- 非成员 / 未知 → 无角色 → 引擎默认拒绝。

依据：GateMem §8.4「旧 ConvMemoryRow 通过兼容层迁移，不立即删除旧 API」「**建议**新增 MemoryClaimRow 并兼容旧表」。U1 退出条件不要求新表，故采用兼容层 + 派生身份。

### 3.2 延后项（明确不在 U1）

| 项 | 延后到 | 理由 |
|---|---|---|
| 持久化治理表（PrincipalRow / PrincipalRoleRow / AccessGrantRow / PolicyEvaluationRow / MemoryProjectionRow 等） | U2+（Runtime 需要 principal 归属、显式 Grant 时） | U1 退出条件可由兼容层 + 派生身份满足；避免无消费者的投机建表与 migration 风险 |
| 显式 Grant / Relation 的持久化与 CRUD | 引入显式授权需求时 | 本地模式当前无显式 Grant（grant_version="0"）；引擎已支持，待数据源接入 |
| deletion epoch 单一权威 | U-deletion | 当前 deletion_epoch="0"；引擎已支持墓碑最高优先级 |
| AUDIT 动作的细粒度治理（history 视图） | 后续 | history 视图是 owner 审计轨迹，故意展示 revoked/superseded；U1 只对 working-context（context/active）施加 USE 口径 |

### 3.3 recall 路由的身份解析

`GET /api/conversations/{conv_id}/memory` 同时服务 agent `recall` 工具与用户 Memory Inspector：

- 带**有效 scoped 内部回调头**（X-Polynoia-Agent-ID/Conv-ID/Internal-Token）→ Agent Principal（purpose=work）。
- 无头 / 头不匹配 / capability 校验失败 → 本地 Human owner（purpose=inspect）。
- `request: Request = None`：FastAPI 按注解注入真实 Request；直接（非 HTTP）调用保持可用（既有测试以直调方式调用）。
- **成员判断由 Policy 强制**：非成员 agent 即便持有效 token 也读不到正文（`test_non_member_agent_recall_denied_even_with_valid_token`）。

---

## 4. 测试与回归

- 新增治理单测：`tests/governance/`（policy 24 + projection 16 + memory 21 + fingerprint 9 = **70 案**）。
- 新增 recall 治理集成：`tests/api/test_recall_governance.py`（**8 案**，含 ASGI HTTP 注入验证）。
- 既有回归保持绿：`tests/context/`、`tests/adapters/`、`tests/api/test_memory_ledger.py`、`tests/api/test_memory_security.py`、`tests/runtime/`（合计 265 passed / 7 skipped）。
- 已知**先前存在**、与 U1 无关的失败（U0 已记录，属用户未提交科研改动）：`tests/mcp/test_tools.py::test_is_concurrent_safe_surfaces_as_readonly_hint`、`tests/api/test_role_presets.py::test_hire_creates_contact_with_preset_prompt`（全量序偶发）。

---

## 5. 新增/改动文件清单

新增：
- `polynoia/governance/{__init__,types,principals,policy,projection,memory,fingerprint}.py`
- `tests/governance/{__init__,test_policy,test_projection,test_memory,test_fingerprint}.py`
- `tests/api/test_recall_governance.py`

改动（外科式）：
- `polynoia/context/shared.py`：conv board + own-memory 经统一授权。
- `polynoia/api/conversations_routes.py`：`_recall_principal` + `get_conv_memory` 授权（working-context 视图）。
- `polynoia/adapters/pool.py`：fingerprint 并入治理字段。
- `polynoia/runtime/events.py`：新增 `projection` ID 前缀（U1 投影需要）。