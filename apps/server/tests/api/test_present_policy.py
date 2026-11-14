from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import polynoia.storage.db as db_module
from polynoia.api import routes
from polynoia.domain.entities import Conversation, new_ulid
from polynoia.storage import repo as storage_repo


@pytest.fixture
async def route_db(monkeypatch, tmp_path: Path):
    db_url = f"sqlite+aiosqlite:///{tmp_path}/present-policy.db"
    engine = create_async_engine(
        db_url,
        echo=False,
        future=True,
        connect_args={"check_same_thread": False},
    )
    session_maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", session_maker)
    monkeypatch.setattr(routes, "SessionLocal", session_maker)
    async with engine.begin() as conn:
        await conn.run_sync(db_module.Base.metadata.create_all)
    try:
        yield
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_group_member_present_is_deferred(route_db) -> None:
    conv_id = new_ulid()
    worker = "agent-worker"
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="group",
                members=["you", "agent-orch", worker],
                group=True,
                orchestrator_member_id="agent-orch",
            ),
        )
        await db.commit()

    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": worker,
            "ws": "workspace-1",
            "path": "dist/index.html",
        }
    )

    assert res["ok"] is True
    assert res["deferred"] is True
    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=20)
    assert [m for m in msgs if m["payload"].get("kind") == "files"] == []


@pytest.mark.asyncio
async def test_direct_agent_present_is_allowed(route_db) -> None:
    conv_id = new_ulid()
    agent = "agent-direct"
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="dm",
                members=["you", agent],
                direct=True,
                group=False,
            ),
        )
        await db.commit()

    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": agent,
            "ws": "conv:direct",
            "path": "demo.html",
            "message": "demo ready",
        }
    )

    assert res["ok"] is True
    assert "message_id" in res
    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=20)
    files = [m for m in msgs if m["payload"].get("kind") == "files"]
    assert len(files) == 1
    assert files[0]["sender_id"] == agent
    assert files[0]["payload"]["message"] == "demo ready"
    assert files[0]["payload"]["files"][0]["name"] == "demo.html"


@pytest.mark.asyncio
async def test_present_card_carries_turn_id(route_db, monkeypatch) -> None:
    """present is a REST callback outside run_adapter_turn — it must stamp the
    agent's LIVE turn (from RUNTIME.agent_turn) so the files ANCHOR card has a
    stable turn_id (event-log invariant INV2). Regression for the dropped-turn_id
    bug on dispatch/discuss/present anchors."""
    conv_id = new_ulid()
    agent = "agent-direct"
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="dm", members=["you", agent], direct=True, group=False),
        )
        await db.commit()

    # Simulate being mid-turn: run_adapter_turn records conv:agent → turn_id here.
    monkeypatch.setitem(routes._conv_agent_turn, f"{conv_id}:{agent}", "turn-present-xyz")

    res = await routes.present_file(
        {"conv_id": conv_id, "agent_id": agent, "ws": "conv:direct", "path": "demo.html"}
    )
    assert res["ok"] is True

    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=20)
    files = [m for m in msgs if m["payload"].get("kind") == "files"]
    assert len(files) == 1
    # turn_id must be persisted (column or payload fallback)
    assert (files[0].get("turn_id") or files[0]["payload"].get("turn_id")) == "turn-present-xyz"


@pytest.mark.asyncio
async def test_direct_agent_present_can_show_links_without_files(route_db) -> None:
    conv_id = new_ulid()
    agent = "agent-direct"
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="dm",
                members=["you", agent],
                direct=True,
                group=False,
            ),
        )
        await db.commit()

    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": agent,
            "ws": "conv:direct",
            "links": [
                {
                    "url": "/api/deploy/static/demo/index.html",
                    "label": "部署预览",
                    "kind": "web",
                    "note": "static",
                },
                {
                    "url": "/api/workspaces/ws/archive",
                    "label": "source.zip",
                    "kind": "download",
                    "bytes": 1024,
                },
            ],
            "message": "deploy ready",
        }
    )

    assert res["ok"] is True
    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=20)
    files = [m for m in msgs if m["payload"].get("kind") == "files"]
    assert len(files) == 1
    assert files[0]["payload"]["message"] == "deploy ready"
    assert files[0]["payload"]["files"] == []
    assert files[0]["payload"]["links"] == [
        {
            "url": "/api/deploy/static/demo/index.html",
            "kind": "web",
            "label": "部署预览",
            "note": "static",
        },
        {
            "url": "/api/workspaces/ws/archive",
            "kind": "download",
            "label": "source.zip",
            "bytes": 1024,
        },
    ]


# ── AI-generation disclosure (blueprint §9, 默认开·可关) ──────────────────────


async def _make_direct_conv() -> tuple[str, str]:
    conv_id = new_ulid()
    agent = "agent-direct"
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="dm", members=["you", agent], direct=True, group=False),
        )
        await db.commit()
    return conv_id, agent


async def _files_payload(conv_id: str) -> dict:
    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=20)
    files = [m for m in msgs if m["payload"].get("kind") == "files"]
    assert len(files) == 1
    return files[0]["payload"]


@pytest.mark.asyncio
async def test_manuscript_present_attaches_disclosure_by_default(route_db) -> None:
    conv_id, agent = await _make_direct_conv()
    res = await routes.present_file(
        {"conv_id": conv_id, "agent_id": agent, "ws": "conv:direct", "path": "paper.docx"}
    )
    assert res["ok"] is True
    payload = await _files_payload(conv_id)
    disc = payload.get("ai_disclosure")
    assert disc is not None
    assert disc["generated_by"] == agent
    assert disc["data_local"] is True
    assert disc["opt_out"] is False
    assert disc["human_review"]["status"] == "unspecified"


@pytest.mark.asyncio
async def test_html_present_has_no_disclosure(route_db) -> None:
    conv_id, agent = await _make_direct_conv()
    await routes.present_file(
        {"conv_id": conv_id, "agent_id": agent, "ws": "conv:direct", "path": "demo.html"}
    )
    payload = await _files_payload(conv_id)
    assert "ai_disclosure" not in payload


@pytest.mark.asyncio
async def test_manuscript_disclosure_opt_out(route_db) -> None:
    conv_id, agent = await _make_direct_conv()
    await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": agent,
            "ws": "conv:direct",
            "path": "paper.docx",
            "ai_disclosure": False,
        }
    )
    payload = await _files_payload(conv_id)
    assert "ai_disclosure" not in payload


@pytest.mark.asyncio
async def test_manuscript_disclosure_records_human_approval(route_db) -> None:
    conv_id, agent = await _make_direct_conv()
    await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": agent,
            "ws": "conv:direct",
            "path": "paper.docx",
            "ai_disclosure": {
                "human_review": {"status": "approved", "ref": "G14", "note": "终稿批准"}
            },
        }
    )
    payload = await _files_payload(conv_id)
    disc = payload["ai_disclosure"]
    assert disc["human_review"] == {"status": "approved", "ref": "G14", "note": "终稿批准"}
