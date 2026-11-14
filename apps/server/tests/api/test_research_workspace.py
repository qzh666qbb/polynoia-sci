"""API tests for the one-click research workspace template.

``create_contact`` carries credential/CLI gates that need a live harness, so it
is stubbed here with a recorder that still persists a real Agent — letting us
verify the template wiring (team roles, bound skills, workspace membership,
orchestrator designation, seeded brief) without credentials.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from polynoia.api import research_workspace as api
from polynoia.domain.entities import Agent, AgentSetup, AgentSkill
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.fixture
def stub_contact(monkeypatch):
    """Replace create_contact with a recorder that persists a minimal Agent."""
    calls: list[dict] = []

    async def _create(body: dict) -> dict:
        calls.append(body)
        agent = Agent(
            name=body["name"],
            provider="claude",
            handle=f"@{body['name']}",
            initials=body["name"][:2],
            color=body.get("color") or "#000",
            bg="#fff",
            tagline=body.get("tagline"),
            system_prompt=body.get("system_prompt"),
            tool_role=body.get("tool_role") or "generalist",
            skills=[
                AgentSkill(name=s["name"], instructions=s.get("instructions", ""))
                for s in body.get("skills") or []
            ],
            setup=AgentSetup(adapter_id=body["adapter_id"], model=body["model"]),
        )
        async with SessionLocal() as db:
            await storage_repo.upsert_agent(db, agent)
            await db.commit()
        return {"contact": agent.model_dump(mode="json")}

    monkeypatch.setattr("polynoia.api.contacts_routes.create_contact", _create)
    return calls


@pytest.mark.asyncio
async def test_stem_team_roles_skills_and_brief(fresh_db, stub_contact) -> None:
    result = await api.create_research_workspace(
        {"adapter_id": "claudeCode", "model": "m", "name": "测试科研"}
    )
    ws = result["workspace"]
    contacts = result["contacts"]
    assert len(contacts) == 6  # default track = stem, incl. experiment engineer
    assert ws["name"] == "测试科研"

    by_name = {c["name"]: c for c in contacts}
    assert set(by_name) == {
        "科研协调者", "文献管家", "论文写手", "审稿人", "实验数据分析师", "实验工程师",
    }
    # Coordinator orchestrates; everyone else is a builder.
    assert by_name["科研协调者"]["tool_role"] == "orchestrator"
    for n in ("文献管家", "论文写手", "审稿人", "实验数据分析师", "实验工程师"):
        assert by_name[n]["tool_role"] == "generalist"

    def skills(n: str) -> set[str]:
        return {s["name"] for s in by_name[n]["skills"]}

    assert skills("科研协调者") == {
        "literature-review", "experiment-data",
        "experiment-design", "experiment-run", "academic-writing",
        "scientific-delivery", "template-extractor", "template-compliance",
    }
    assert skills("文献管家") == {"literature-review"}
    assert skills("论文写手") == {
        "literature-review", "academic-writing", "scientific-delivery",
        "template-extractor", "template-compliance",
    }
    assert skills("审稿人") == {
        "literature-review", "experiment-data", "experiment-run", "template-compliance",
    }
    assert skills("实验数据分析师") == {"experiment-data"}
    assert skills("实验工程师") == {"experiment-design", "experiment-run"}

    # Workspace roster = you + the six contacts.
    assert set(ws["members"]) == {"you", *(c["id"] for c in contacts)}

    # Group conversation orchestrator is the coordinator.
    async with SessionLocal() as db:
        conv = await storage_repo.get_conversation(db, result["conv_id"])
    assert conv is not None
    assert conv.group is True
    assert conv.workspace_id == ws["id"]
    assert conv.orchestrator_member_id == by_name["科研协调者"]["id"]
    assert set(conv.members) == {"you", *(c["id"] for c in contacts)}

    # A brief message from "you" was seeded, with the stem pipelines.
    async with SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, result["conv_id"])
    assert len(msgs) == 1
    assert msgs[0]["sender_id"] == "you"
    body = msgs[0]["payload"]["body"][0]["c"]
    assert "科研项目简报" in body
    assert "search_literature" in body
    assert "实验科研" in body and "实验工程师" in body
    assert "verify_citations" in body


@pytest.mark.asyncio
async def test_humanities_team_roles_skills_and_brief(fresh_db, stub_contact) -> None:
    result = await api.create_research_workspace(
        {"adapter_id": "claudeCode", "model": "m", "track": "humanities"}
    )
    contacts = result["contacts"]
    assert len(contacts) == 5

    by_name = {c["name"]: c for c in contacts}
    assert set(by_name) == {
        "科研协调者", "文献管家", "材料管理员", "论文写手", "审稿人",
    }
    assert by_name["科研协调者"]["tool_role"] == "orchestrator"
    for n in ("文献管家", "材料管理员", "论文写手", "审稿人"):
        assert by_name[n]["tool_role"] == "generalist"

    def skills(n: str) -> set[str]:
        return {s["name"] for s in by_name[n]["skills"]}

    assert skills("科研协调者") == {
        "humanities-literature", "argumentation-framework",
        "materials-curation", "argumentative-writing", "scientific-delivery",
        "template-extractor", "template-compliance",
    }
    assert skills("文献管家") == {"humanities-literature"}
    assert skills("材料管理员") == {"materials-curation"}
    assert skills("论文写手") == {
        "argumentative-writing", "academic-writing", "scientific-delivery",
        "template-extractor", "template-compliance",
    }
    assert skills("审稿人") == {
        "argumentative-writing", "humanities-literature", "template-compliance",
    }

    async with SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, result["conv_id"])
    body = msgs[0]["payload"]["body"][0]["c"]
    assert "文科" in body
    assert "材料管理员" in body and "论证" in body
    assert "search_literature" in body
    assert "不自动定稿" in body


@pytest.mark.asyncio
async def test_requires_adapter_and_model(fresh_db, stub_contact) -> None:
    with pytest.raises(HTTPException) as ei:
        await api.create_research_workspace({"model": "m"})
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await api.create_research_workspace({"adapter_id": "claudeCode"})
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await api.create_research_workspace(
            {"adapter_id": "claudeCode", "model": "m", "track": "bogus"}
        )
    assert ei.value.status_code == 400
    assert stub_contact == []


@pytest.mark.asyncio
async def test_forwards_credentials_and_default_name(fresh_db, stub_contact) -> None:
    result = await api.create_research_workspace(
        {
            "adapter_id": "claudeCode",
            "model": "m",
            "api_key": "sk-test",
            "api_base_url": "https://example.test/v1",
            "use_host_credentials_unverified": True,
        }
    )
    assert result["workspace"]["name"] == "科研工作区"
    assert len(stub_contact) == 6
    for call in stub_contact:
        assert call["api_key"] == "sk-test"
        assert call["api_base_url"] == "https://example.test/v1"
        assert call["use_host_credentials_unverified"] is True
        assert call["adapter_id"] == "claudeCode"
        assert call["model"] == "m"


@pytest.mark.asyncio
async def test_multiwriter_adds_parallel_writers_and_consistency_note(
    fresh_db, stub_contact
) -> None:
    """writers=3 clones the writer preset into 论文写手 2/3 (true parallel
    sections); base roles stay intact and the brief warns about drift + the
    mandatory consistency pass."""
    result = await api.create_research_workspace(
        {"adapter_id": "claudeCode", "model": "m", "writers": 3}
    )
    contacts = result["contacts"]
    assert len(contacts) == 8  # 6 base stem roles + 2 extra writers
    by_name = {c["name"]: c for c in contacts}
    assert "论文写手 2" in by_name and "论文写手 3" in by_name
    # Extra writers are builders with the SAME skills as the base writer.
    base_skills = {s["name"] for s in by_name["论文写手"]["skills"]}
    for n in ("论文写手 2", "论文写手 3"):
        assert by_name[n]["tool_role"] == "generalist"
        assert {s["name"] for s in by_name[n]["skills"]} == base_skills
    # Still exactly one orchestrator.
    assert sum(c["tool_role"] == "orchestrator" for c in contacts) == 1
    # Roster + conversation include every writer.
    assert set(result["workspace"]["members"]) == {"you", *(c["id"] for c in contacts)}
    async with SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, result["conv_id"])
    body = msgs[0]["payload"]["body"][0]["c"]
    assert "长文档多写手模式" in body and "3 个写手" in body
    assert "一致性" in body  # mandatory consistency pass reminder


@pytest.mark.asyncio
@pytest.mark.parametrize("writers", [None, 1])
async def test_writers_default_one_is_back_compat(fresh_db, stub_contact, writers) -> None:
    """Omitting writers (or writers=1) is exactly the old single-writer team —
    no extra contacts, no multi-writer note."""
    body = {"adapter_id": "claudeCode", "model": "m"}
    if writers is not None:
        body["writers"] = writers
    result = await api.create_research_workspace(body)
    assert len(result["contacts"]) == 6
    assert not any(c["name"].startswith("论文写手 ") for c in result["contacts"])
    async with SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, result["conv_id"])
    assert "长文档多写手模式" not in msgs[0]["payload"]["body"][0]["c"]


@pytest.mark.asyncio
async def test_multiwriter_humanities(fresh_db, stub_contact) -> None:
    result = await api.create_research_workspace(
        {"adapter_id": "claudeCode", "model": "m", "track": "humanities", "writers": 2}
    )
    contacts = result["contacts"]
    assert len(contacts) == 6  # 5 base humanities roles + 1 extra writer
    assert any(c["name"] == "论文写手 2" for c in contacts)


@pytest.mark.asyncio
async def test_writers_validation(fresh_db, stub_contact) -> None:
    for bad in (0, 4, -1, "x", 2.5):
        with pytest.raises(HTTPException) as ei:
            await api.create_research_workspace(
                {"adapter_id": "claudeCode", "model": "m", "writers": bad}
            )
        assert ei.value.status_code == 400
    assert stub_contact == []