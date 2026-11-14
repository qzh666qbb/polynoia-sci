"""API tests for research RAG routes: config, index rebuild, search."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from polynoia.api import research_routes as api
from polynoia.domain.entities import Literature
from polynoia.research import indexer
from polynoia.research.embeddings import EmbeddingError, load_config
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


class _StubEmbedder:
    dim = 3

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            if "alpha" in t:
                out.append([1.0, 0.0, 0.0])
            elif "beta" in t:
                out.append([0.0, 1.0, 0.0])
            else:
                out.append([0.0, 0.0, 1.0])
        return out


async def _seed_chunks() -> str:
    lit = Literature(workspace_id="ws1", title="测试文献", authors=["张三"], year=2026)
    async with SessionLocal() as db:
        await storage_repo.create_literature(db, lit)
        await storage_repo.replace_chunks(
            db,
            lit.id,
            [
                {"content": "alpha 段落, 讨论检索增强生成。", "page": 1, "chunk_index": 0},
                {"content": "beta 段落, 讨论实验数据处理。", "page": 2, "chunk_index": 1},
            ],
        )
        await db.commit()
    return lit.id


@pytest.mark.asyncio
async def test_config_defaults_and_write_only_key(fresh_db) -> None:
    view = await api.get_embedding_config()
    assert view["mode"] == "local"
    assert view["has_api_key"] is False
    assert view["models"] and view["models"][0]["id"]

    with pytest.raises(HTTPException) as ei:
        await api.put_embedding_config(api.EmbeddingConfigUpdate(mode="api"))
    assert ei.value.status_code == 400

    view = await api.put_embedding_config(
        api.EmbeddingConfigUpdate(
            mode="api",
            api_base_url="https://x.test/v1",
            api_model="m",
            api_key="sk-secret",
        )
    )
    assert view["has_api_key"] is True
    assert "api_key" not in view

    # Omitted key keeps the stored one.
    view = await api.put_embedding_config(api.EmbeddingConfigUpdate(mode="api", api_model="m2"))
    assert view["api_model"] == "m2"
    async with SessionLocal() as db:
        cfg = await load_config(db)
    assert cfg.api_key == "sk-secret"


@pytest.mark.asyncio
async def test_config_test_endpoint(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(api, "get_embedder", lambda cfg: _StubEmbedder())
    out = await api.test_embedding_config()
    assert out["ok"] is True and out["dim"] == 3

    def boom(cfg):
        raise EmbeddingError("后端不可用")

    monkeypatch.setattr(api, "get_embedder", boom)
    with pytest.raises(HTTPException) as ei:
        await api.test_embedding_config()
    assert ei.value.status_code == 400
    assert "后端不可用" in ei.value.detail


@pytest.mark.asyncio
async def test_rebuild_status_and_search(fresh_db, monkeypatch) -> None:
    lit_id = await _seed_chunks()
    monkeypatch.setattr(indexer, "get_embedder", lambda cfg: _StubEmbedder())

    out = await api.rebuild_index()
    assert out["ok"] is True
    await indexer._JOB_TASK

    status = await api.get_index_status()
    assert status["total_chunks"] == 2
    assert status["embedded_chunks"] == 2
    assert status["stale"] is False
    assert status["job"]["state"] == "done"
    assert status["meta"]["model_id"] == status["config_model_id"]

    out = await api.search_literature(api.SearchBody(query="alpha", workspace_id="ws1"))
    results = out["results"]
    assert len(results) == 2
    assert "alpha" in results[0]["content"]
    assert results[0]["literature_id"] == lit_id
    assert results[0]["title"] == "测试文献"
    assert results[0]["page"] == 1
    assert results[0]["score"] > results[1]["score"]

    # Workspace scoping: another workspace sees nothing.
    out = await api.search_literature(api.SearchBody(query="alpha", workspace_id="ws2"))
    assert out["results"] == []


@pytest.mark.asyncio
async def test_search_stale_after_config_change(fresh_db, monkeypatch) -> None:
    await _seed_chunks()
    monkeypatch.setattr(indexer, "get_embedder", lambda cfg: _StubEmbedder())
    await api.rebuild_index()
    await indexer._JOB_TASK

    await api.put_embedding_config(
        api.EmbeddingConfigUpdate(mode="local", local_model="BAAI/bge-small-en-v1.5")
    )
    status = await api.get_index_status()
    assert status["stale"] is True
    with pytest.raises(HTTPException) as ei:
        await api.search_literature(api.SearchBody(query="alpha"))
    assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_search_empty_index_and_busy_rebuild(fresh_db, monkeypatch) -> None:
    # No literature at all → empty results, not an error.
    out = await api.search_literature(api.SearchBody(query="alpha"))
    assert out["results"] == []

    # Chunks exist but none embedded → ask the user to build the index.
    await _seed_chunks()
    with pytest.raises(HTTPException) as ei:
        await api.search_literature(api.SearchBody(query="alpha"))
    assert ei.value.status_code == 409

    monkeypatch.setitem(indexer._JOB, "state", "running")
    with pytest.raises(HTTPException) as ei:
        await api.rebuild_index()
    assert ei.value.status_code == 409


@pytest.mark.asyncio
async def test_evidence_config_defaults_and_write_only_key(fresh_db) -> None:
    view = await api.get_evidence_config()
    assert view["enabled"] is False
    assert view["has_api_key"] is False

    view = await api.put_evidence_config(
        api.EvidenceConfigUpdate(
            api_base_url="https://x.test/v1", api_model="cheap", api_key="sk-secret",
            max_chunks=99,
        )
    )
    assert view["enabled"] is True
    assert view["has_api_key"] is True
    assert "api_key" not in view
    assert view["max_chunks"] == 20  # clamped

    # Omitted key keeps the stored one.
    view = await api.put_evidence_config(api.EvidenceConfigUpdate(api_model="cheap2"))
    assert view["api_model"] == "cheap2"
    from polynoia.research.evidence import load_evidence_config

    async with SessionLocal() as db:
        cfg = await load_evidence_config(db)
    assert cfg.api_key == "sk-secret"


@pytest.mark.asyncio
async def test_evidence_config_test_endpoint(fresh_db, monkeypatch) -> None:
    from polynoia.research.evidence import EvidenceError

    with pytest.raises(HTTPException) as ei:
        await api.test_evidence_config()
    assert ei.value.status_code == 400

    await api.put_evidence_config(
        api.EvidenceConfigUpdate(api_base_url="https://x.test/v1", api_model="cheap")
    )
    monkeypatch.setattr(api, "probe", lambda cfg: None)
    out = await api.test_evidence_config()
    assert out["ok"] is True

    def boom(cfg):
        raise EvidenceError("连不上")

    monkeypatch.setattr(api, "probe", boom)
    with pytest.raises(HTTPException) as ei:
        await api.test_evidence_config()
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_search_evidence_wiring(fresh_db, monkeypatch) -> None:
    await _seed_chunks()
    monkeypatch.setattr(indexer, "get_embedder", lambda cfg: _StubEmbedder())
    await api.rebuild_index()
    await indexer._JOB_TASK

    calls: list[str] = []

    def fake_annotate(query, hits, cfg):
        calls.append("annotate")
        return [{**h, "evidence_summary": "摘要"} for h in hits]

    def fake_contradictions(query, hits, cfg):
        calls.append("contradictions")
        return [{"a": hits[0]["chunk_id"], "b": hits[1]["chunk_id"], "issue": "冲突"}]

    monkeypatch.setattr(api, "annotate_hits", fake_annotate)
    monkeypatch.setattr(api, "detect_contradictions", fake_contradictions)

    # Unconfigured → plain results, no annotation, contradictions unavailable.
    out = await api.search_literature(
        api.SearchBody(query="alpha", detect_contradictions=True)
    )
    assert out["evidence_enabled"] is False
    assert calls == []
    assert out["contradictions"] == []
    assert "contradictions_note" in out
    assert "evidence_summary" not in out["results"][0]

    await api.put_evidence_config(
        api.EvidenceConfigUpdate(api_base_url="https://x.test/v1", api_model="cheap")
    )

    # Configured → auto annotation + contradiction pass.
    out = await api.search_literature(
        api.SearchBody(query="alpha", detect_contradictions=True)
    )
    assert out["evidence_enabled"] is True
    assert calls == ["annotate", "contradictions"]
    assert out["results"][0]["evidence_summary"] == "摘要"
    assert len(out["contradictions"]) == 1

    # Explicit opt-out keeps plain hits.
    calls.clear()
    out = await api.search_literature(api.SearchBody(query="alpha", with_evidence=False))
    assert calls == []
    assert "evidence_summary" not in out["results"][0]


@pytest.mark.asyncio
async def test_verify_citations_endpoint(fresh_db, monkeypatch) -> None:
    with pytest.raises(HTTPException) as ei:
        await api.verify_citations(api.VerifyCitationsBody(citations=[]))
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await api.verify_citations(
            api.VerifyCitationsBody(citations=[{"title": "t"}] * 51)
        )
    assert ei.value.status_code == 400

    async def fake_batch(db, cites, inline_keys=None):
        return {"results": cites, "consistency": None, "summary": {"total": len(cites)}}

    monkeypatch.setattr(api.citations, "verify_batch", fake_batch)
    out = await api.verify_citations(
        api.VerifyCitationsBody(citations=[{"title": "t", "doi": "10.1/x"}])
    )
    assert out["summary"]["total"] == 1


@pytest.mark.asyncio
async def test_citation_config_write_only_key(fresh_db) -> None:
    view = await api.get_citation_config()
    assert view["has_s2_api_key"] is False

    view = await api.put_citation_config(
        api.CitationConfigUpdate(s2_api_key="sk-s2", crossref_mailto="a@b.test")
    )
    assert view["has_s2_api_key"] is True
    assert "s2_api_key" not in view
    assert view["crossref_mailto"] == "a@b.test"

    # Omitted key keeps the stored one.
    view = await api.put_citation_config(api.CitationConfigUpdate(crossref_mailto=""))
    assert view["has_s2_api_key"] is True
    assert view["crossref_mailto"] == ""


@pytest.mark.asyncio
async def test_external_search_config_defaults_and_write_only_env(fresh_db) -> None:
    view = await api.get_external_search_config()
    ids = {s["id"] for s in view["servers"]}
    assert ids == {"arxiv", "paper-search", "zotero"}
    assert all(s["enabled"] is False for s in view["servers"])

    view = await api.put_external_search_config(
        api.ExternalSearchConfigUpdate(
            servers={"zotero": {"enabled": True, "env": {"ZOTERO_API_KEY": "zk-secret"}}}
        )
    )
    zot = next(s for s in view["servers"] if s["id"] == "zotero")
    assert zot["enabled"] is True
    assert zot["has_env"]["ZOTERO_API_KEY"] is True
    assert "zk-secret" not in str(view)

    # Unknown server / undeclared env key → 400.
    with pytest.raises(HTTPException) as ei:
        await api.put_external_search_config(
            api.ExternalSearchConfigUpdate(servers={"evil": {"enabled": True}})
        )
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await api.put_external_search_config(
            api.ExternalSearchConfigUpdate(servers={"arxiv": {"env": {"X": "y"}}})
        )
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_search_external_endpoint_wiring(fresh_db, monkeypatch) -> None:
    calls: list = []

    async def fake_search(db, query, *, limit=10, sources=None, timeout_s=120):
        calls.append({"query": query, "limit": limit, "sources": sources})
        return {"query": query, "results": [], "sources": {}}

    monkeypatch.setattr(api.external_search, "search_external", fake_search)
    out = await api.search_external(api.ExternalSearchBody(query="graph rag", limit=5))
    assert out["query"] == "graph rag"
    assert calls[0]["limit"] == 5

    with pytest.raises(HTTPException) as ei:
        await api.search_external(api.ExternalSearchBody(query="   "))
    assert ei.value.status_code == 400
