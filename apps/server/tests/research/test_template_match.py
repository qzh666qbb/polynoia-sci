"""Matching tests for the venue template library (spec 02 §2.6 / 08 §8.6).

Covers normalization, ISSN→name→alias priority, year-edition warning, honest
miss, and the semantic fallback (with a fake embedder) + threshold filtering.
"""

from __future__ import annotations

import pytest

from polynoia.domain.entities import VenueTemplate
from polynoia.research import template_match as tm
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


def test_normalize_name() -> None:
    assert tm.normalize_name("  Annual Meeting of the ACL! ") == "annual meeting of the acl"
    assert tm.normalize_name("计算机学报") == "计算机学报"
    assert tm.normalize_name("IEEE/CVF") == "ieee cvf"


def test_normalize_issn() -> None:
    assert tm.normalize_issn("1234-5678") == "12345678"
    assert tm.normalize_issn("1234 567X") == "1234567X"


async def _confirm(**kw) -> str:
    tpl = VenueTemplate(status="confirmed", **kw)
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    return tpl.id


@pytest.mark.asyncio
async def test_issn_beats_name(fresh_db) -> None:
    await _confirm(venue_name="Venue A", issn="1111-2222")
    await _confirm(venue_name="Venue B", issn="9999-8888")
    async with SessionLocal() as db:
        res = await tm.match_templates(db, "Venue A", issn="99998888")
    # ISSN exact wins over the name match on a different template
    assert res[0]["venue_name"] == "Venue B"
    assert res[0]["match_type"] == "issn"


@pytest.mark.asyncio
async def test_name_and_alias_match(fresh_db) -> None:
    await _confirm(venue_name="Annual Meeting of the ACL", aliases=["ACL"])
    async with SessionLocal() as db:
        by_name = await tm.match_templates(db, "annual meeting of the acl")
        by_alias = await tm.match_templates(db, "ACL")
    assert by_name[0]["match_type"] == "name"
    assert by_alias[0]["match_type"] == "alias"


@pytest.mark.asyncio
async def test_year_warning_and_miss(fresh_db) -> None:
    await _confirm(venue_name="ACL", year_edition="2025")
    async with SessionLocal() as db:
        warned = await tm.match_templates(db, "ACL", year_edition="2026")
        matched = await tm.match_templates(db, "ACL", year_edition="2025")
        miss = await tm.match_templates(db, "Totally Unknown Venue")
    assert warned[0]["warning"]
    assert matched[0]["warning"] is None
    assert miss == []


@pytest.mark.asyncio
async def test_draft_not_matchable(fresh_db) -> None:
    tpl = VenueTemplate(venue_name="DraftOnly", status="draft")
    async with SessionLocal() as db:
        await storage_repo.create_template(db, tpl)
        await db.commit()
    async with SessionLocal() as db:
        assert await tm.match_templates(db, "DraftOnly") == []


class _FakeEmbedder:
    dim = 3

    def __init__(self, mapping):
        self.mapping = mapping

    def embed(self, texts):
        return [self.mapping.get(t, [0.0, 0.0, 1.0]) for t in texts]


@pytest.mark.asyncio
async def test_semantic_fallback_when_no_name_hit(fresh_db, monkeypatch) -> None:
    # No "ACL" alias → name/alias miss → semantic fallback should hit.
    tid = await _confirm(venue_name="Annual Meeting of the ACL")
    async with SessionLocal() as db:
        await storage_repo.set_template_embedding(db, tid, tm._encode([1.0, 0.0, 0.0]))
        await db.commit()

    fake = _FakeEmbedder({"ACL": [1.0, 0.0, 0.0]})
    monkeypatch.setattr(tm, "get_embedder", lambda cfg: fake)

    async def _cfg(db):
        return object()

    monkeypatch.setattr(tm, "load_config", _cfg)
    async with SessionLocal() as db:
        res = await tm.match_templates(db, "ACL")
    assert len(res) == 1
    assert res[0]["match_type"] == "semantic"
    assert res[0]["score"] == pytest.approx(1.0, abs=1e-3)


@pytest.mark.asyncio
async def test_semantic_threshold_filters_low_similarity(fresh_db, monkeypatch) -> None:
    tid = await _confirm(venue_name="Some Distant Venue")
    # cosine 0.5 with query [1,0,0] → below SEMANTIC_THRESHOLD (0.82) → miss
    async with SessionLocal() as db:
        await storage_repo.set_template_embedding(db, tid, tm._encode([0.5, 0.866, 0.0]))
        await db.commit()

    fake = _FakeEmbedder({"unrelated query": [1.0, 0.0, 0.0]})
    monkeypatch.setattr(tm, "get_embedder", lambda cfg: fake)

    async def _cfg(db):
        return object()

    monkeypatch.setattr(tm, "load_config", _cfg)
    async with SessionLocal() as db:
        res = await tm.match_templates(db, "unrelated query")
    assert res == []  # honest miss, no silent substitution


@pytest.mark.asyncio
async def test_semantic_skipped_without_embeddings(fresh_db, monkeypatch) -> None:
    await _confirm(venue_name="No Embedding Venue")

    def _boom(cfg):
        raise AssertionError("embedder must not be called when no embeddings exist")

    monkeypatch.setattr(tm, "get_embedder", _boom)
    async with SessionLocal() as db:
        res = await tm.match_templates(db, "No Embedding Venue")
    # name match still works without any embedding backend
    assert len(res) == 1 and res[0]["match_type"] == "name"