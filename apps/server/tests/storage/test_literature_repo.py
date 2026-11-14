"""CRUD tests for the literature library table (科研文献库)."""
from __future__ import annotations

import pytest

from polynoia.domain.entities import Literature
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(monkeypatch, tmp_path):
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url", f"sqlite+aiosqlite:///{db_path}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.mark.asyncio
async def test_literature_crud_lifecycle(fresh_db) -> None:
    lit = Literature(
        workspace_id="ws1",
        title="Attention Is All You Need",
        authors=["Ashish Vaswani", "Noam Shazeer"],
        year=2017,
        venue="NeurIPS",
        doi="10.5555/3295222.3295349",
        tags=["transformer", "nlp"],
        status="unread",
    )
    async with SessionLocal() as db:
        await storage_repo.create_literature(db, lit)
        await db.commit()

    async with SessionLocal() as db:
        got = await storage_repo.get_literature(db, lit.id)
    assert got is not None
    assert got.title == lit.title
    assert got.authors == lit.authors
    assert got.status == "unread"
    assert got.workspace_id == "ws1"

    async with SessionLocal() as db:
        updated = await storage_repo.update_literature(
            db, lit.id, {"status": "included", "notes": "核心基线"}
        )
        await db.commit()
    assert updated is not None
    assert updated.status == "included"
    assert updated.notes == "核心基线"
    assert updated.title == lit.title  # untouched fields survive

    async with SessionLocal() as db:
        assert await storage_repo.delete_literature(db, lit.id)
        await db.commit()
    async with SessionLocal() as db:
        assert await storage_repo.get_literature(db, lit.id) is None
        assert not await storage_repo.delete_literature(db, lit.id)


@pytest.mark.asyncio
async def test_literature_filters(fresh_db) -> None:
    async with SessionLocal() as db:
        await storage_repo.create_literature(db, Literature(
            workspace_id="ws1", title="深度学习综述", tags=["survey"], status="read",
            abstract="本文综述了深度学习的发展。",
        ))
        await storage_repo.create_literature(db, Literature(
            workspace_id="ws1", title="RAG for Science", tags=["rag"], status="unread",
        ))
        await storage_repo.create_literature(db, Literature(
            workspace_id="ws2", title="Other Project Paper", tags=["rag"],
        ))
        await storage_repo.create_literature(db, Literature(
            title="Global Library Paper",
        ))
        await db.commit()

    async with SessionLocal() as db:
        ws1 = await storage_repo.list_literature(db, workspace_id="ws1")
        assert len(ws1) == 2
        by_status = await storage_repo.list_literature(db, workspace_id="ws1", status="read")
        assert [it.title for it in by_status] == ["深度学习综述"]
        by_tag = await storage_repo.list_literature(db, workspace_id="ws1", tag="rag")
        assert [it.title for it in by_tag] == ["RAG for Science"]
        cjk = await storage_repo.list_literature(db, query="深度学习")
        assert [it.title for it in cjk] == ["深度学习综述"]
        all_items = await storage_repo.list_literature(db)
        assert len(all_items) == 4


@pytest.mark.asyncio
async def test_update_literature_missing_row(fresh_db) -> None:
    async with SessionLocal() as db:
        assert await storage_repo.update_literature(db, "nope", {"title": "x"}) is None