"""API tests for the writing-quality evaluation routes (blueprint §7 / P1-D).

Routes are called directly as async functions (no HTTP server). Network is
stubbed: verify_batch + the evidence config are monkeypatched in the engine
module the routes delegate to.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from polynoia.api import writing_eval_routes as we_api
from polynoia.domain.entities import Literature
from polynoia.research import writing_eval as we
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    )
    monkeypatch.setattr(we.settings, "files_dir", tmp_path / "files")

    async def _fake_verify(session, citations, inline_keys=None):
        n = len(citations)
        return {
            "results": [], "consistency": None,
            "summary": {
                "verified": n, "matched": 0, "mismatch": 0, "not_found": 0,
                "manual_review": 0, "error": 0, "total": n,
                "truth_rate": 1.0 if n else None,
            },
        }

    monkeypatch.setattr(we.citations, "verify_batch", _fake_verify)

    async def _fake_cfg(session):
        return we.EvidenceConfig()

    monkeypatch.setattr(we, "load_evidence_config", _fake_cfg)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.mark.asyncio
async def test_list_sets_includes_seed(fresh_db) -> None:
    out = await we_api.list_sets()
    assert any(s["set_id"] == "writing-seed-v1" for s in out["sets"])


@pytest.mark.asyncio
async def test_create_get_delete_set(fresh_db) -> None:
    body = we.EvalSet(
        set_id="api-set", version="1.0", variant="stem", discipline="stem",
        cases=[we.EvalCase(case_key="c1", claim="x")],
    )
    created = await we_api.create_set(body)
    assert created["set_id"] == "api-set"
    assert created["source"] == "disk"

    got = await we_api.get_set("api-set")
    assert got["version"] == "1.0"
    assert len(got["cases"]) == 1

    assert (await we_api.delete_set("api-set")) == {"ok": True}
    with pytest.raises(HTTPException) as ei:
        await we_api.get_set("api-set")
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_invalid_set_id_rejected_at_model(fresh_db) -> None:
    # The route body is an EvalSet, so a bad set_id pattern is rejected by
    # pydantic (FastAPI → 422) before the handler runs.
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        we.EvalSet(set_id="Bad ID", version="1.0")


@pytest.mark.asyncio
async def test_create_too_many_cases_400(fresh_db) -> None:
    # Passes the model but save_eval_set enforces MAX_CASES → handler 400.
    cases = [we.EvalCase(case_key=f"c{i}") for i in range(we.MAX_CASES + 1)]
    with pytest.raises(HTTPException) as ei:
        await we_api.create_set(we.EvalSet(set_id="big", version="1.0", cases=cases))
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_delete_bundled_seed_404(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await we_api.delete_set("writing-seed-v1")
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_run_unknown_set_404(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await we_api.run_set(we_api.RunBody(set_id="nope"))
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_run_empty_set_400(fresh_db) -> None:
    await we_api.create_set(we.EvalSet(set_id="empty", version="1.0", cases=[]))
    with pytest.raises(HTTPException) as ei:
        await we_api.run_set(we_api.RunBody(set_id="empty"))
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_run_seed_then_panel_aggregation(fresh_db) -> None:
    agg = await we_api.run_set(we_api.RunBody(set_id="writing-seed-v1", model="m1"))
    assert agg["n_cases"] == 3
    assert agg["version"] == "1.0"
    assert agg["variant"] == "seed-example"
    # the seed has gold labels → alignment is judged (gold-label method)
    assert "gold-label" in agg["alignment_methods"]

    panel = await we_api.writing_quality()
    assert panel["total_runs"] == 3
    assert len(panel["groups"]) == 1
    g = panel["groups"][0]
    assert g["set_id"] == "writing-seed-v1"
    assert g["version"] == "1.0"
    # negative control drags alignment below 1.0 (2 supported / 1 not)
    assert g["metrics"][we.METRIC_ALIGNMENT] == pytest.approx(2 / 3, abs=1e-3)
    assert g["avg_review_rounds"] == pytest.approx(2.0)  # (2+3+1)/3


@pytest.mark.asyncio
async def test_build_then_run_from_library(fresh_db) -> None:
    async with SessionLocal() as db:
        lit = Literature(workspace_id="ws1", title="A Paper", authors=["X"], year=2024,
                         doi="10.1234/x")
        await storage_repo.create_literature(db, lit)
        await storage_repo.replace_chunks(db, lit.id, [
            {"chunk_index": 0, "page": 1, "content": "A novel method for topic X. Details."},
            {"chunk_index": 1, "page": 2, "content": "Unrelated commuting survey study."},
        ])
        await db.commit()

    es = await we_api.build_set(we_api.BuildBody(
        set_id="lib-set", version="1.0", workspace_id="ws1", sample=2,
    ))
    assert len(es["cases"]) == 4  # 2 positive + 2 negative
    agg = await we_api.run_set(we_api.RunBody(set_id="lib-set", workspace_id="ws1"))
    assert agg["n_cases"] == 4
    panel = await we_api.writing_quality()
    assert panel["total_runs"] == 4


@pytest.mark.asyncio
async def test_build_empty_library_400(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await we_api.build_set(we_api.BuildBody(set_id="x", version="1.0"))
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_writing_quality_empty(fresh_db) -> None:
    panel = await we_api.writing_quality()
    assert panel["total_runs"] == 0
    assert panel["groups"] == []
