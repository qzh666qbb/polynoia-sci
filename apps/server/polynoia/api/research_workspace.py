"""One-click research workspace template (track-aware).

Creates a project pre-staffed with the builtin research roles for the chosen
track (``stem`` = 6 roles incl. experiment engineer; ``humanities`` = 5 roles
incl. materials librarian), each bound to its workflow skill packages and
structural tool_role, plus a seeded group brief conversation whose
orchestrator is the research coordinator.

Composes existing surfaces — ``create_contact``, ``create_conversation_endpoint``
and the storage repo — and holds NO burst/merge/dispatch state. The team mapping
is the single source of truth for which preset gets which role + skills; preset
prompts/colors are loaded from the builtin catalog so they stay in sync with the
markdown files. Specs: 科研工作流/18 §18.4⑤ (stem) and 28 §28.5 (humanities).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()

# preset id → (tool_role, bound skill packages). The coordinator orchestrates;
# the rest are builders (runtime-downgraded to group_member inside the group).
# Skills are progressive-disclosure (only name+description stay resident), so
# extra bindings on the coordinator are cheap — it must know each SOP to host
# the corresponding human gates.
_TEAM_STEM: dict[str, tuple[str, list[str]]] = {
    "research__research-coordinator": (
        "orchestrator",
        [
            "literature-review",
            "experiment-data",
            "experiment-design",
            "experiment-run",
            "academic-writing",
            "scientific-delivery",
            "template-extractor",
            "template-compliance",
        ],
    ),
    "research__literature-librarian": ("generalist", ["literature-review"]),
    "research__academic-writer": (
        "generalist",
        [
            "literature-review",
            "academic-writing",
            "scientific-delivery",
            "template-extractor",
            "template-compliance",
        ],
    ),
    "research__peer-reviewer": (
        "generalist",
        ["literature-review", "experiment-data", "experiment-run", "template-compliance"],
    ),
    "research__experiment-analyst": ("generalist", ["experiment-data"]),
    "research__experiment-engineer": (
        "generalist",
        ["experiment-design", "experiment-run"],
    ),
}

_TEAM_HUMANITIES: dict[str, tuple[str, list[str]]] = {
    "research__research-coordinator": (
        "orchestrator",
        [
            "humanities-literature",
            "argumentation-framework",
            "materials-curation",
            "argumentative-writing",
            "scientific-delivery",
            "template-extractor",
            "template-compliance",
        ],
    ),
    "research__literature-librarian": ("generalist", ["humanities-literature"]),
    "research__materials-librarian": ("generalist", ["materials-curation"]),
    "research__academic-writer": (
        "generalist",
        [
            "argumentative-writing",
            "academic-writing",
            "scientific-delivery",
            "template-extractor",
            "template-compliance",
        ],
    ),
    "research__peer-reviewer": (
        "generalist",
        ["argumentative-writing", "humanities-literature", "template-compliance"],
    ),
}

_TEAMS: dict[str, dict[str, tuple[str, list[str]]]] = {
    "stem": _TEAM_STEM,
    "humanities": _TEAM_HUMANITIES,
}

_COORDINATOR = "research__research-coordinator"
_WRITER_PRESET = "research__academic-writer"

# Long-document multi-writer mode (blueprint §13.4 / §2.4): the base 5/6-role
# templates stay untouched; ``writers`` (1-3) adds extra academic-writer contacts
# so the coordinator can dispatch sections in TRUE parallel (each writer is a
# separate contact → separate worktree lane). Parallel sections drift in
# terminology/notation/numbering, so the brief reminds the team to run the
# full-text consistency pass (academic-writing skill) before delivery.
_MULTIWRITER_NOTE = """

## 长文档多写手模式（已启用 {n} 个写手）

本工作区配了 {n} 个论文写手, 用于长文档真并行分节: 协调者按冻结大纲把不同章节 dispatch 给不同写手(各自独立 worktree), 短文档(≤5 节)仍可由单写手串行以保证一致。
**并行分节必然产生术语/记号/编号漂移**——成稿后必须跑 academic-writing 技能的全文一致性 pass(术语表/引用编号/图表数字比对, 含确定性脚本), 再进入评审与终稿审批。分节契约统一注入冻结的术语表与引用规范。
"""

_BRIEF_STEM = """# 科研项目简报（理工轨）

这是一个由「科研团队模板」创建的工作区, 团队已就位:

- 科研协调者(编排): 拆解任务、定契约、主持人工关卡、验收交付
- 文献管家: 文献入库、去重、筛选、证据矩阵
- 论文写手: 按学科规范与冻结大纲写作, 句级归因
- 审稿人: 引用核验、统计严谨性、同 commit 重跑比对
- 实验数据分析师: 数据清洗、统计检验、可视化
- 实验工程师: 实验代码实现与迭代, run 台账

## 启动方式

请协调者先与我确认研究问题与目标, 再选择流水线:

1. 文献综述与写作: 澄清 brief → 证据矩阵 → 多视角大纲(我审批) → 分节写作 → 引用核验(verify_citations) → 评审闭环 → 精修交付(我批终稿)
2. 实验分析: 上传 CSV/Excel → 数据体检 → 口径契约 → 可复现统计 → 图表与报告
3. 实验科研: 方案设计(指标冻结 G5/预算审批 G6) → 基线/迭代 run(G7–G11 关卡) → 台账 → 统计分析(G12 裁决)

模块之间由我显式推进; 实验是独立循环, 方向/止损/收敛由我裁决, 不自动进入写作。
关键标准与决策用 remember 固化; 文献引用须落到具体文献与页码(search_literature), 每个实验数字带 run_id。
"""

_BRIEF_HUMANITIES = """# 科研项目简报（文科轨）

这是一个由「科研团队模板」创建的工作区, 团队已就位:

- 科研协调者(编排): 拆解任务、定契约、主持人工关卡、验收交付
- 文献管家: 学术脉络与争议梳理、文献核查
- 材料管理员: 一手材料搜集、编码、考证、可信度分级与台账
- 论文写手: 分章论证(论点→材料→推演), 论断绑 material_id
- 审稿人: 逻辑/论据/反方/引文逐条溯源审查

## 启动方式

请协调者先与我确认研究问题与目标, 再选择流水线:

1. 文科论证: 选题/文献核查(W1/W2) → 立论与论证框架(W3/W4) → 材料库(W5) → 分章论证(W6/W7/W8) → 审查定稿(W9, 我批准)
2. 文献综述: 学术脉络梳理 → 观点矩阵 → 主题综述(引用核验 verify_citations)

写作即研究本身; 模块之间由我显式推进, 论证循环出口由我判定, 不自动定稿。
关键标准与决策用 remember 固化; 二手文献引用落到文献与页码(search_literature), 一手材料出处记录版本/馆藏/访谈编号。
"""

_BRIEFS = {"stem": _BRIEF_STEM, "humanities": _BRIEF_HUMANITIES}
_WS_DESC = {
    "stem": "科研团队模板(理工): 综述写作 + 实验科研 + 实验分析流水线",
    "humanities": "科研团队模板(文科): 选题立论 + 材料库 + 论证写作流水线",
}


@router.post("/api/research/workspace")
async def create_research_workspace(body: dict):
    """One-click research workspace: project + track team + brief conversation.

    Body: { name?, adapter_id, model, track?, api_key?, api_base_url?,
            use_host_credentials_unverified? }.
    adapter_id + model are required and applied to every role; track ∈
    {stem, humanities} defaults to stem (back-compat); credential opts are
    forwarded to each contact creation. Returns {workspace, contacts, conv_id}.
    """
    from polynoia.api.contacts_routes import create_contact
    from polynoia.api.role_presets import _builtin_presets
    from polynoia.api.routes import create_conversation_endpoint
    from polynoia.domain.entities import Workspace, new_ulid

    adapter_id = (body.get("adapter_id") or "").strip()
    model = (body.get("model") or "").strip()
    if not adapter_id or not model:
        raise HTTPException(status_code=400, detail="adapter_id and model required")
    track = (body.get("track") or "stem").strip()
    if track not in _TEAMS:
        raise HTTPException(status_code=400, detail="track 必须是 stem 或 humanities")
    team = _TEAMS[track]
    raw_writers = body.get("writers", 1)
    if isinstance(raw_writers, bool) or not isinstance(raw_writers, (int, str)):
        raise HTTPException(status_code=400, detail="writers 必须是 1-3 的整数")
    try:
        writers = int(raw_writers)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="writers 必须是 1-3 的整数")
    if not 1 <= writers <= 3:
        raise HTTPException(status_code=400, detail="writers 必须是 1-3 的整数")
    name = (body.get("name") or "").strip() or "科研工作区"

    presets = {p["id"]: p for p in _builtin_presets() if p["division"] == "research"}
    missing = [pid for pid in team if pid not in presets]
    if missing:
        raise HTTPException(status_code=500, detail=f"missing research presets: {missing}")

    cred = {
        k: body[k]
        for k in ("api_key", "api_base_url", "use_host_credentials_unverified")
        if body.get(k) is not None
    }

    contacts: list[dict] = []
    member_roles: dict[str, str] = {}
    coordinator_id: str | None = None
    for preset_id, (tool_role, skill_names) in team.items():
        p = presets[preset_id]
        result = await create_contact(
            {
                "adapter_id": adapter_id,
                "model": model,
                "name": p["name"],
                "tagline": p["description"],
                "color": p["color"],
                "system_prompt": p["body"],
                "tool_role": tool_role,
                "skills": [{"name": s, "instructions": ""} for s in skill_names],
                **cred,
            }
        )
        contact = result["contact"]
        contacts.append(contact)
        member_roles[contact["id"]] = p["name"]
        if preset_id == _COORDINATOR:
            coordinator_id = contact["id"]

    # Long-document multi-writer mode: clone the writer preset into extra
    # contacts (论文写手 2/3) so sections can be dispatched in true parallel.
    # The base templates are unchanged; writers=1 is exactly the old behavior.
    if writers > 1 and _WRITER_PRESET in team:
        wp = presets[_WRITER_PRESET]
        w_role, w_skills = team[_WRITER_PRESET]
        for i in range(2, writers + 1):
            wname = f"{wp['name']} {i}"
            result = await create_contact(
                {
                    "adapter_id": adapter_id,
                    "model": model,
                    "name": wname,
                    "tagline": wp["description"],
                    "color": wp["color"],
                    "system_prompt": wp["body"],
                    "tool_role": w_role,
                    "skills": [{"name": s, "instructions": ""} for s in w_skills],
                    **cred,
                }
            )
            contact = result["contact"]
            contacts.append(contact)
            member_roles[contact["id"]] = wname

    member_ids = [c["id"] for c in contacts]
    ws = Workspace(
        id=new_ulid(),
        server_id="local",
        name=name,
        desc=_WS_DESC[track],
        color="#6366F1",
        role="Owner",
        members=["you", *member_ids],
    )
    async with SessionLocal() as session:
        await storage_repo.upsert_workspace(session, ws)
        await session.commit()

    conv = await create_conversation_endpoint(
        {
            "workspace_id": ws.id,
            "title": "科研启动 · 项目简报",
            "members": ["you", *member_ids],
            "group": True,
            "orchestrator_member_id": coordinator_id,
            "member_roles": member_roles,
        }
    )
    brief = _BRIEFS[track]
    if writers > 1:
        brief = brief + _MULTIWRITER_NOTE.format(n=writers)
    async with SessionLocal() as session:
        await storage_repo.append_message(
            session,
            conv_id=conv["id"],
            sender_id="you",
            payload={"kind": "text", "body": [{"t": "p", "c": brief}]},
        )
        await session.commit()

    return {
        "workspace": ws.model_dump(mode="json"),
        "contacts": contacts,
        "conv_id": conv["id"],
    }