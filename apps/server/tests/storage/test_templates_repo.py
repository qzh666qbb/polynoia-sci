"""CRUD + scoping tests for the venue template table (spec 08 §8.2)."""

from __future__ import annotations

import pytest

from polynoia.domain.entities import VenueTemplate
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.mark.asyncio
async def test_template_crud_lifecycle(fresh_db) -> None:
    tpl = VenueTemplate(
        venue_name="ACL",
        aliases=["Annual Meeting of the ACL"],
        issn="1234-5678",
        template_type="latex",
        year_edition="2026",
        profile_json={"limits": {"word_cap": 8000}},
    )
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()

    async with SessionLocal() as db:
        got = await storage_repo.get_template(db, tpl.id)
        assert got is not None
        assert got.venue_name == "ACL"
        assert got.aliases == ["Annual Meeting of the ACL"]
        assert got.status == "draft"
        assert got.version == 1
        assert got.profile_json["limits"]["word_cap"] == 8000

    async with SessionLocal() as db:
        updated = await storage_repo.update_template(
            db, tpl.id, {"status": "confirmed", "version": 2, "year_edition": "2027"}
        )
        await db.commit()
        assert updated.status == "confirmed"
        assert updated.version == 2
        assert updated.year_edition == "2027"

    async with SessionLocal() as db:
        assert await storage_repo.delete_template(db, tpl.id) is True
        await db.commit()
    async with SessionLocal() as db:
        assert await storage_repo.get_template(db, tpl.id) is None


@pytest.mark.asyncio
async def test_update_ignores_unknown_fields(fresh_db) -> None:
    tpl = VenueTemplate(venue_name="X")
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    async with SessionLocal() as db:
        updated = await storage_repo.update_template(
            db, tpl.id, {"venue_name": "Y", "bogus": "ignored", "embedding": b"x"}
        )
        await db.commit()
        assert updated.venue_name == "Y"
        assert updated.embedding is None  # not in _UPDATABLE


@pytest.mark.asyncio
async def test_confirmed_scoping_global_plus_workspace(fresh_db) -> None:
    global_tpl = VenueTemplate(venue_name="GlobalVenue", status="confirmed")
    ws_tpl = VenueTemplate(venue_name="WsVenue", workspace_id="ws1", status="confirmed")
    other_tpl = VenueTemplate(venue_name="OtherVenue", workspace_id="ws2", status="confirmed")
    draft_tpl = VenueTemplate(venue_name="DraftVenue", status="draft")
    async with SessionLocal() as db:
        for t in (global_tpl, ws_tpl, other_tpl, draft_tpl):
            await storage_repo.create_template(db, t)
        await db.commit()

    # workspace_id=None → only global confirmed
    async with SessionLocal() as db:
        only_global = await storage_repo.list_confirmed_templates(db)
        names = {t.venue_name for t in only_global}
        assert names == {"GlobalVenue"}

    # ws1 → global + ws1, not ws2, not draft
    async with SessionLocal() as db:
        scoped = await storage_repo.list_confirmed_templates(db, workspace_id="ws1")
        names = {t.venue_name for t in scoped}
        assert names == {"GlobalVenue", "WsVenue"}


@pytest.mark.asyncio
async def test_set_template_embedding(fresh_db) -> None:
    tpl = VenueTemplate(venue_name="X", status="confirmed")
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    async with SessionLocal() as db:
        await storage_repo.set_template_embedding(db, tpl.id, b"\x00\x01")
        await db.commit()
    async with SessionLocal() as db:
        got = await storage_repo.get_template(db, tpl.id)
        assert got.embedding == b"\x00\x01"
        await storage_repo.set_template_embedding(db, tpl.id, None)
        await db.commit()
    async with SessionLocal() as db:
        got = await storage_repo.get_template(db, tpl.id)
        assert got.embedding is None


@pytest.mark.asyncio
async def test_list_templates_filters(fresh_db) -> None:
    async with SessionLocal() as db:
        await storage_repo.create_template(db, VenueTemplate(venue_name="ACL", status="confirmed"))
        await storage_repo.create_template(db, VenueTemplate(venue_name="NeurIPS", status="draft"))
        await db.commit()
    async with SessionLocal() as db:
        confirmed = await storage_repo.list_templates(db, status="confirmed")
        assert {t.venue_name for t in confirmed} == {"ACL"}
        queried = await storage_repo.list_templates(db, query="neur")
        assert {t.venue_name for t in queried} == {"NeurIPS"}