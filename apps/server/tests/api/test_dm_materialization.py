"""Regression: a contact DM (``dm-<agentId>``) must gain a real ConversationRow
on its first message so the tool-approval gate (keyed on that row + membership)
works from message #1. Before this, every MCP callback from a synthetic DM 404'd
and all tools were denied.

Each test owns a tmp SQLite engine and monkeypatches ``ws_conv.SessionLocal`` —
no global-engine/drop_all fixtures, so this stays isolated from other suites.
"""
from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from polynoia.api import ws_conv
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import Base
from polynoia.storage.models import AgentRow, ConversationRow

AGENT = "agent-x"
DM = f"dm-{AGENT}"


@pytest.fixture
async def dm_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dm.sqlite'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(ws_conv, "SessionLocal", sessions)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with sessions() as session:
        session.add(
            AgentRow(
                id=AGENT,
                name="测试联系人",
                provider="claude",
                handle="@agent-x",
                initials="测",
                color="#000000",
                bg="#ffffff",
            )
        )
        await session.commit()
    try:
        yield sessions
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_dm_materialized_with_canonical_members(dm_db):
    await ws_conv._ensure_dm_conversation(DM)
    async with dm_db() as session:
        conv = await storage_repo.get_conversation(session, DM)
    assert conv is not None
    # The agent MUST be a member, else the approval _conversation check 403s.
    assert conv.members == ["you", AGENT]
    assert conv.direct is True and conv.group is False
    assert conv.approval_mode == "auto"
    assert conv.title == "测试联系人"
    assert conv.workspace_id is None


@pytest.mark.asyncio
async def test_dm_materialization_is_idempotent(dm_db):
    await ws_conv._ensure_dm_conversation(DM)
    await ws_conv._ensure_dm_conversation(DM)
    async with dm_db() as session:
        conv = await storage_repo.get_conversation(session, DM)
        rows = await storage_repo.list_conversations(session)
    assert conv is not None
    assert sum(1 for r in rows if r.id == DM) == 1


@pytest.mark.asyncio
async def test_existing_dm_is_not_overwritten(dm_db):
    async with dm_db() as session:
        session.add(
            ConversationRow(
                id=DM,
                title="自定义标题",
                members=["you", AGENT],
                direct=True,
                group=False,
                approval_mode="manual",
            )
        )
        await session.commit()
    await ws_conv._ensure_dm_conversation(DM)
    async with dm_db() as session:
        conv = await storage_repo.get_conversation(session, DM)
    assert conv.title == "自定义标题"
    assert conv.approval_mode == "manual"


@pytest.mark.asyncio
async def test_unknown_agent_creates_nothing(dm_db):
    await ws_conv._ensure_dm_conversation("dm-does-not-exist")
    async with dm_db() as session:
        assert await storage_repo.get_conversation(session, "dm-does-not-exist") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("conv_id", ["regular-conv", "dm-", "cli-123"])
async def test_non_dm_ids_are_untouched(dm_db, conv_id):
    await ws_conv._ensure_dm_conversation(conv_id)
    async with dm_db() as session:
        assert await storage_repo.get_conversation(session, conv_id) is None