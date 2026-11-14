"""U2 Run Inspector HTTP API tests (系统总体设计 §20.3, §30 U2).

Exercise the read-only runtime endpoints over a real ASGI app: run lineage list,
run detail, timeline reconstruction, reconciliation, and 404 for unknown runs.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.storage import repo as r
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.fixture
async def client():
    from polynoia.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def _seed(conv: str = "c1") -> None:
    await r.record_conversation_event(
        conv_id=conv, event_type="user/message", turn_id="turn-root", actor_id="you", message_id="m1"
    )
    await r.create_polynoia_turn(
        turn_id="turn-root", conv_id=conv, agent_id="orch", input_json={}, user_message_id="m1",
        start_commit_sha="a" * 40,
    )
    await r.record_conversation_event(
        conv_id=conv, event_type="task/dispatched", turn_id="turn-root", actor_id="orch",
        task_id="t1", payload={"agent_id": "w1", "worker_turn_id": "turn-w1"},
    )
    await r.create_polynoia_turn(
        turn_id="turn-w1", conv_id=conv, agent_id="w1", input_json={}, parent_turn_id="turn-root"
    )
    await r.finish_polynoia_turn("turn-w1", status="completed", end_commit_sha="b" * 40)
    await r.finish_polynoia_turn("turn-root", status="completed", end_commit_sha="c" * 40)


async def test_list_runs_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/conversations/c1/runs")
    assert resp.status_code == 200
    runs = resp.json()["runs"]
    assert len(runs) == 1
    assert runs[0]["root_run_id"] == runs[0]["id"]
    assert runs[0]["status"] == "completed"


async def test_get_run_detail_endpoint(fresh_db, client) -> None:
    await _seed()
    rid = (await client.get("/api/conversations/c1/runs")).json()["runs"][0]["id"]
    resp = await client.get(f"/api/runtime/runs/{rid}")
    assert resp.status_code == 200
    detail = resp.json()
    assert len(detail["branches"]) == 2
    attempts = [a for b in detail["branches"] for a in b["attempts"]]
    assert {a["turn_id"] for a in attempts} == {"turn-root", "turn-w1"}
    assert all(b["envelopes"] for b in detail["branches"])


async def test_run_timeline_endpoint_ordered(fresh_db, client) -> None:
    await _seed()
    rid = (await client.get("/api/conversations/c1/runs")).json()["runs"][0]["id"]
    resp = await client.get(f"/api/runtime/runs/{rid}/timeline")
    assert resp.status_code == 200
    events = resp.json()["events"]
    seqs = [e["global_seq"] for e in events]
    assert seqs == sorted(seqs)
    types = [e["event_type"] for e in events]
    assert types[0] == "runtime.run_created"
    assert "runtime.attempt_finished" in types


async def test_conversation_timeline_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/conversations/c1/runtime/timeline")
    assert resp.status_code == 200
    assert len(resp.json()["events"]) > 0


async def test_reconcile_endpoint_threshold_met(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/conversations/c1/runtime/reconcile")
    assert resp.status_code == 200
    rec = resp.json()
    assert rec["threshold_met"] is True
    assert rec["turns"]["matched"] == 2 and rec["turns"]["missing"] == []
    assert rec["branches"]["missing_task_ids"] == []


async def test_get_unknown_run_404(fresh_db, client) -> None:
    resp = await client.get("/api/runtime/runs/run_does_not_exist")
    assert resp.status_code == 404