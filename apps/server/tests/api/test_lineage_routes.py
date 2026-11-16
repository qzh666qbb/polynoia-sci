"""Lineage route + repo integration (ErgalicsStudio P0-1).

Load-bearing: the recording endpoint is authenticated (scoped internal MCP
capability + conv membership) and validates structurally (invalid → 400, never a
coerced run); a failed run is persisted; everything (DAG / impact / export) derives
from the one ledger; scopes are isolated; re-recording upserts in place + replaces
artifacts; an unhashed file ref stays honestly "unknown".
"""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from polynoia.api.execution import RUNTIME
from polynoia.api.lineage_routes import (
    export_lineage,
    get_lineage,
    get_lineage_impact,
    list_lineage_runs,
    record_lineage_run,
)
from polynoia.domain.entities import Conversation
from polynoia.research.lineage import LINEAGE_LABEL, FileRef, RunRecord, run_record_from_dict
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'lineage-routes.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _request(conv_id: str, actor: str, *, capability: str | None = None) -> Request:
    token = capability or RUNTIME.issue_internal_callback_capability(conv_id, actor)
    headers = {
        "x-polynoia-internal-token": token,
        "x-polynoia-conv-id": conv_id,
        "x-polynoia-agent-id": actor,
    }
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


async def _create_conv(conv_id: str, workspace_id: str | None, members: list[str]) -> None:
    async with SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="lineage", workspace_id=workspace_id, members=members),
        )
        await db.commit()


def _run(run_id: str, source: str, label: str, **kw) -> dict:
    return {"run_id": run_id, "source": source, "label": label, **kw}


async def _record(conv_id: str, actor: str, payload: dict) -> dict:
    return await record_lineage_run(conv_id, payload, _request(conv_id, actor))


# ── recording trust + validation boundary ─────────────────────────────────────


@pytest.mark.asyncio
async def test_record_requires_valid_internal_capability(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    with pytest.raises(HTTPException) as ei:
        await record_lineage_run(
            "c1", _run("r1", "experiment", "train"), _request("c1", "alice", capability="bogus")
        )
    assert ei.value.status_code == 403


@pytest.mark.asyncio
async def test_record_rejects_non_member(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    with pytest.raises(HTTPException) as ei:
        await _record("c1", "mallory", _run("r1", "experiment", "train"))
    assert ei.value.status_code == 403


@pytest.mark.asyncio
async def test_record_invalid_payload_is_400_not_coerced(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    for bad in (
        _run("r1", "experiment", ""),            # empty label
        _run("r1", "nope", "train"),             # unknown source
        {"run_id": "r1", "source": "experiment"},  # missing label
        _run("r1", "experiment", "x", status="weird"),
    ):
        with pytest.raises(HTTPException) as ei:
            await _record("c1", "alice", bad)
        assert ei.value.status_code == 400
    assert (await list_lineage_runs(workspace_id="ws1"))["runs"] == []


# ── full chain: record → ledger → DAG → impact → export ────────────────────────


@pytest.mark.asyncio
async def test_record_and_derive_full_chain(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", _run(
        "r1", "experiment", "train", seed="42",
        inputs=[{"file_id": "f1", "path": "uploads/data.csv", "sha256": "sha256:aaa"}],
        outputs=[{"file_id": "f2", "path": "runs/model.pkl", "sha256": "sha256:bbb"}],
        metrics={"acc": 0.9},
    ))
    await _record("c1", "alice", _run(
        "r2", "analysis", "evaluate",
        inputs=[{"file_id": "f2", "path": "runs/model.pkl"}],
        outputs=[{"file_id": "f3", "path": "analysis/results.csv"}],
    ))
    await _record("c1", "alice", _run(
        "r3", "figure", "plot",
        inputs=[{"file_id": "f3", "path": "analysis/results.csv"}],
        outputs=[{"file_id": "f4", "path": "analysis/fig1.png"}],
    ))

    runs = (await list_lineage_runs(workspace_id="ws1"))["runs"]
    assert [r["run_id"] for r in runs] == ["r1", "r2", "r3"]
    assert runs[0]["metrics"] == {"acc": 0.9} and runs[0]["seed"] == "42"

    graph = await get_lineage(workspace_id="ws1")
    assert graph["run_count"] == 3 and graph["label"] == LINEAGE_LABEL
    assert {(e["src"], e["dst"], e["kind"]) for e in graph["edges"]} >= {
        ("f1", "r1", "input"), ("r1", "f2", "output"),
        ("f2", "r2", "input"), ("r3", "f4", "output"),
    }
    assert graph["layers"]["f1"] == 0 and graph["layers"]["f4"] == 6

    res = await get_lineage_impact("f1", workspace_id="ws1", direction="downstream")
    assert res["found"] is True
    assert set(res["reachable"]) == {"r1", "f2", "r2", "f3", "r3", "f4"}
    up = await get_lineage_impact("f4", workspace_id="ws1", direction="upstream")
    assert set(up["reachable"]) == {"r3", "f3", "r2", "f2", "r1", "f1"}


@pytest.mark.asyncio
async def test_failed_run_is_persisted(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", _run(
        "rx", "experiment", "boom", status="failed", error="diverged",
        inputs=[{"file_id": "f1", "path": "data.csv"}],
    ))
    runs = (await list_lineage_runs(workspace_id="ws1"))["runs"]
    assert runs[0]["status"] == "failed" and runs[0]["error"] == "diverged"
    graph = await get_lineage(workspace_id="ws1")
    node = next(n for n in graph["nodes"] if n["id"] == "rx")
    assert node["attrs"]["status"] == "failed"


@pytest.mark.asyncio
async def test_unhashed_ref_stays_unknown(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", _run(
        "r1", "manual", "import", inputs=[{"file_id": "f1", "path": "data.csv"}],
    ))
    runs = (await list_lineage_runs(workspace_id="ws1"))["runs"]
    assert runs[0]["inputs"][0]["sha256"] == "unknown"
    assert runs[0]["input_hash"].startswith("sha256:")


# ── scope isolation + upsert ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_scopes_are_isolated(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _create_conv("c2", "ws2", ["you", "bob"])
    await _record("c1", "alice", _run("r1", "experiment", "ws1 run"))
    await _record("c2", "bob", _run("r1", "experiment", "ws2 run"))
    assert [r["label"] for r in (await list_lineage_runs(workspace_id="ws1"))["runs"]] == ["ws1 run"]
    assert [r["label"] for r in (await list_lineage_runs(workspace_id="ws2"))["runs"]] == ["ws2 run"]


@pytest.mark.asyncio
async def test_workspace_less_conv_scopes_by_conv(fresh_db) -> None:
    await _create_conv("solo", None, ["you", "alice"])
    await _record("solo", "alice", _run("r1", "experiment", "solo run"))
    runs = (await list_lineage_runs(conv_id="solo"))["runs"]
    assert len(runs) == 1 and runs[0]["workspace_id"] is None and runs[0]["conv_id"] == "solo"
    # A real workspace scope does not see the workspace-less conv's ledger.
    assert (await list_lineage_runs(workspace_id="ws-other"))["runs"] == []


@pytest.mark.asyncio
async def test_rerecord_upserts_and_replaces_artifacts(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", _run(
        "r1", "experiment", "train",
        inputs=[{"file_id": "f1", "path": "old.csv"}],
        outputs=[{"file_id": "f2", "path": "model.pkl"}],
    ))
    await _record("c1", "alice", _run(
        "r1", "experiment", "train v2", status="failed", error="nan",
        inputs=[{"file_id": "f1b", "path": "new.csv"}],
    ))
    runs = (await list_lineage_runs(workspace_id="ws1"))["runs"]
    assert len(runs) == 1  # one row per run_id, not a duplicate
    assert runs[0]["label"] == "train v2" and runs[0]["status"] == "failed"
    assert [f["file_id"] for f in runs[0]["inputs"]] == ["f1b"]  # replaced
    assert runs[0]["outputs"] == []  # stale output edge gone
    graph = await get_lineage(workspace_id="ws1")
    assert not any(n["id"] == "f2" for n in graph["nodes"])


# ── export + empty scope ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_export_graphml_and_json(fresh_db) -> None:
    await _create_conv("c1", "ws1", ["you", "alice"])
    await _record("c1", "alice", _run(
        "r<x>", "experiment", 'a & b', inputs=[{"file_id": "f1", "path": "data.csv"}],
    ))
    gml = await export_lineage(workspace_id="ws1", format="graphml")
    body = gml.body.decode()
    assert gml.media_type.startswith("application/xml")
    assert "<graphml" in body and "&lt;" in body and "&amp;" in body
    assert "r<x>" not in body
    js = await export_lineage(workspace_id="ws1", format="json")
    parsed = json.loads(js.body.decode())
    assert parsed["label"] == LINEAGE_LABEL and "layers" in parsed
    with pytest.raises(HTTPException) as ei:
        await export_lineage(workspace_id="ws1", format="pdf")
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_empty_scope_is_honest_not_error(fresh_db) -> None:
    graph = await get_lineage()
    assert graph["nodes"] == [] and graph["run_count"] == 0 and graph["label"] == LINEAGE_LABEL
    assert (await list_lineage_runs())["runs"] == []
    res = await get_lineage_impact("f1")
    assert res["found"] is False


@pytest.mark.asyncio
async def test_impact_bad_direction_is_400(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await get_lineage_impact("f1", workspace_id="ws1", direction="sideways")
    assert ei.value.status_code == 400


# ── repo round-trip ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_repo_reconstructs_run_records(fresh_db) -> None:
    rec = run_record_from_dict(_run(
        "r1", "experiment", "train", seed="42",
        inputs=[{"file_id": "f1", "path": "data.csv", "sha256": "sha256:aaa"}],
        outputs=[{"file_id": "f2", "path": "model.pkl"}],
        params={"lr": 0.01}, metrics={"acc": 0.9},
    ))
    assert rec is not None
    async with SessionLocal() as db:
        await storage_repo.record_run(
            db, scope_id="ws1", workspace_id="ws1", conv_id="c1", record=rec
        )
        await db.commit()
    async with SessionLocal() as db:
        loaded = await storage_repo.load_run_records(db, scope_id="ws1")
    assert len(loaded) == 1
    got = loaded[0]
    assert isinstance(got, RunRecord)
    assert got.inputs == (FileRef("f1", "data.csv", "sha256:aaa"),)
    assert got.outputs == (FileRef("f2", "model.pkl", "unknown"),)
    assert got.params == {"lr": 0.01} and got.metrics == {"acc": 0.9} and got.seed == "42"
    assert got.input_hash == rec.input_hash and got.output_hash == rec.output_hash