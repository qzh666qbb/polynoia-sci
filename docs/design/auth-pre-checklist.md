# 未来用户认证最小正确清单（前置参考，本期不实施）

- **状态**：checklist / 仅文档化。**本期不写任何认证代码**，只把「将来加全局用户鉴权时的最小正确姿态」钉成清单，避免届时临时拍脑袋。
- **日期**：2026-11-17
- **来源**：LingFrame 蒸馏与学习借鉴方案 P1-3（§3.8 Dashboard fail-closed token）。LingFrame 为 Java/JVM/Spring 栈，**代码一行不可直移**；本清单只借**姿态与比较/轮换细节**，逐项给出 Python 映射。
- **相关**：[`../ADR/ADR-025-tool-approval-workflow.md`](../ADR/ADR-025-tool-approval-workflow.md)（首版无全局鉴权的权威决策）、[`tool-approval-modes-2026-11-13.md`](tool-approval-modes-2026-11-13.md)、`apps/server/polynoia/api/tool_permissions.py:1-7`（已知缺口 docstring）。

---

## 1. 已知缺口（现状，不是本清单要修的）

ADR-025 背景 #2 与「代价」节已明确接受以下首版限制：

1. **后端没有全局用户鉴权，公共 API 匿名。** 任何能到达端口的客户端都可调 UI API。
2. **回调能力域 ≠ 用户认证。** `X-Polynoia-Internal-Token` / `X-Polynoia-Agent-ID` / `X-Polynoia-Conv-ID` 只用于**限定 agent 回调请求的作用域**（见 `tool_permissions.py:_actor`），明确**不接受用于用户决策**；`_user_action` 反而禁止带这些头的请求改模式/批准审批。
3. **宿主进程可绕 UI 直接调端点。** 这些头可被省略（`tool_permissions.py:1-7` docstring 明言：这不保护公共 UI API 免受任意宿主代码/匿名客户端）。
4. **审批 ≠ OS 沙箱。** full_access 只跳过「问人」，不提权、不关闭隔离；批准的 Shell 仍以用户权限访问宿主。

> 本清单**不改变**上述任何现状。它只是 ADR-025「反例」触发时的施工前置参考。

## 2. 触发条件（何时这份清单转为必做）

ADR-025 反例节：**若要把服务暴露给不可信用户、或多租户托管**，则必须补「OS 沙箱 + 全局鉴权 + 适配器原生工具统一拦截」，届时首版排除项转为必做，审批层退居其中一环。

- 单用户本地 / 可信内网 demo：**不需要**本清单（当前姿态）。
- 公网暴露 / 多租户 / 不可信用户：**需要**，且认证只是其中一环，不能单独宣称「已安全」。

## 3. 借鉴清单（LingFrame §3.8 → Python 映射）

LingFrame `AccessTokenProperties.java` / `AccessTokenVerifier.java` 的真实做法（均读过源码），逐项映射到未来 Polynoia 实现：

| # | LingFrame 做法 | 最小正确姿态 | Python 落法（未来） |
| --- | --- | --- | --- |
| C1 | `enabled` 默认 true；token 为空 → `afterPropertiesSet` Assert **启动失败** | **fail-closed：缺关键凭据拒启**，不是「空 token 也放行」 | 启动期（`main.py` lifespan 或 settings 校验器）断言：认证开启时 token 非空，否则 raise 拒启。与 P1-2 拦截顺序断言同姿态（fail-fast，非告警） |
| C2 | `MessageDigest.isEqual` **恒时比较** | 凭据比较必须**恒时**，杜绝时序侧信道 | `hmac.compare_digest(a, b)`，**禁用 `==`** 比较 token/口令摘要 |
| C3 | `secondaryTokens` 支持**轮换** | 双 token（primary + secondary）重叠窗口，轮换不停机 | settings 持 `primary` + `secondary` 列表；验证器两者都认；轮换 = 新 token 进 secondary → 切 primary → 旧 token 过期移除 |
| C4 | 弱口令（<8 位或 `123456/password/admin/token/changeme/lingframe`）在 `allow-weak=false` 时**拒启** | 弱口令**显式开关**，且**生产默认拒** | settings `allow_weak_token: bool`；生产默认 **False**；开启认证且口令命中弱清单时拒启 |
| C5 | 验证器只认 Header `X-Access-Token` / `Bearer`，失败 **401** | 凭据只走显式 Header/Bearer，失败 401（非 403/500 混淆） | FastAPI 依赖/中间件读取 `Authorization: Bearer` 或专用头；缺失/不符 → `HTTPException(401)` |
| C6 | 「默认 DX + 显式生产清单 + 启动姿态告警」三段式（§3.8 / 审计结论） | 默认值偏开发体验时，**必须**配生产硬化清单 + 启动期姿态 WARN，不代运维做决定 | settings 治理沿用：DX 默认值 + 本清单 + 启动期 WARN 提示当前是 DX 姿态还是生产姿态 |

### ⚠️ C4 的默认值陷阱（LingFrame 自己踩过的坑）

LingFrame `allow-weak` **默认 true**（弱口令仅告警）——DX 优先；其 Live Demo token `lingframe` **本身就在弱口令清单里**。production-hardening 清单明确要求生产改 `false`。

> **Polynoia future 实现必须直接取生产姿态**：`allow_weak_token` 生产默认 **False**，不要复制 LingFrame 的 DX 默认值再指望运维去改。若为本地 demo 保留宽松默认，必须按 C6 在启动期 WARN 显著标注「当前非生产姿态」。

## 4. 诚实边界（不借什么 / 不宣称什么）

1. **不借身份模型。** LingFrame 的 token 是**单进程控制面门禁**（一个共享 secret 把门），**不是多用户认证**（无用户/角色/会话/吊销/审计身份）。本清单只借 fail-closed 姿态 + 恒时比较 + 轮换 + 弱口令开关这些**与身份模型无关的细节**。多用户身份体系是更大的独立设计，不在本清单范围。
2. **认证 ≠ 工具审批，二者正交。** Polynoia 审批已强于 LingFrame 权限模型（fail-closed + SHA256 参数绑定 + L3 高危地板，见 ADR-025 / `approval_policy.py`）。加用户认证**不替代、不削弱**审批层；认证解决「谁能调 API」，审批解决「agent 的某次工具调用要不要问人」。
3. **认证 ≠ OS 沙箱。** 即便加了认证，批准的 Shell 仍以宿主用户权限运行；OS 级隔离是另一独立工程（Docker 已否决，worktree 非安全沙箱）。不可因「已加登录」宣称「已安全隔离」。
4. **本清单不实施。** 本期（LingFrame P1-3）只产出文档；**不写认证模块、不改 settings 字段、不动公共 API 的匿名现状**。实施是 ADR-025 反例触发后的独立工作。
5. **SQLite 控制面存储不借。** Polynoia 已有 SQLAlchemy + 幂等迁移（ADR-007），未来凭据/轮换状态走现有存储路线，不引入 LingFrame 的 Dashboard SQLite。

## 5. 未来落点（实施时，非本期）

- **配置**：`apps/server/polynoia/settings.py` 新增认证开关 + token/secondary + `allow_weak_token`（生产默认 False）+ 姿态字段。
- **新模块**：独立 auth 模块（验证器 + 恒时比较 + 轮换 + 启动期 fail-closed 断言），不混入 `approval_policy.py` / `tool_permissions.py`（审批与认证概念分离，ADR-025）。
- **启动期**：`main.py` lifespan 增 fail-closed 断言（缺 token / 弱口令生产拒启），与 P0-2 契约冻结、P1-2 拦截顺序断言并列；姿态 WARN 按 C6。
- **接线**：公共 UI API 路由加认证依赖；**内部回调能力域（`_actor`）保持不变**——它是 agent 作用域，不是用户认证，二者不可互相替代。
- **测试**：缺 token 拒启、恒时比较（`hmac.compare_digest`）、轮换重叠窗口、弱口令生产拒启 / DX 告警、401 而非 403、认证不削弱审批/L3 地板的回归。

## 6. 施工前逐项核对（future implementer 勾选）

- [ ] 触发条件成立（ADR-025 反例：不可信用户 / 多租户 / 公网）？否则不做。
- [ ] C1 缺凭据 fail-closed 拒启（非空放行）？
- [ ] C2 恒时比较 `hmac.compare_digest`，无 `==` 比较凭据？
- [ ] C3 双 token 轮换重叠窗口，轮换不停机？
- [ ] C4 弱口令显式开关，**生产默认 False**（不复制 LingFrame DX 默认 true）？
- [ ] C5 只认 Header/Bearer，失败 401？
- [ ] C6 DX 默认值配生产清单 + 启动姿态 WARN？
- [ ] 边界：未借身份模型 / 未削弱审批 / 未宣称 OS 沙箱 / 内部回调能力域未被当成用户认证？
- [ ] 与 OS 沙箱、适配器原生工具统一拦截的协同是否一并规划（认证只是其中一环）？