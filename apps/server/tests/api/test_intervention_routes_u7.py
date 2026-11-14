"""U7 Intervention HTTP API tests (系统总体设计 §16.4, §16.7, §20.4, §30 U7).

Exercise the U7 write/read surface over a real ASGI app:
* respond returns the queued intervention_id but NEVER applied=True; the card
  flips applied only after delivery (已回答 ≠ 已应用).
* GET run interventions / GET one intervention; explicit branch targeting when
  the auto-resolver found no unique lane (§16.4); cancel only before injection
  (§16.7). MCP callback identities are rejected on the write routes.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.intervention import INTERVENTIONS
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import ConversationRow, InteractionCheckpointRow

MCP_HEADERS = {
    "X-Polynoia-Internal-Token": "tok",
    "X-Polynoia-Agent-ID": "w1",
    "X-Polynoia-Conv-ID": "c1",
}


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


async def _presented(conv: str = "c1", *, targeted: bool = True):
    """Server-side detect→present (§23.5); returns (rid, wbid, cid)."""
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv, title="u7-api", members=["orch", "w1"]))
        await s.commit()
    rid = await C.create_root_run(conv_id=conv, root_turn_id="turn-root", trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key="turn-root")
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key="turn-root-w1",
        task_id="t1", parent_branch_id=bid,
    )
    await C.start_attempt(
        run_id=rid, branch_id=wbid, conv_id=conv, turn_id="turn-root-w1", agent_id="w1"
    )
    sess = await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
    )
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=rid,
                branch_id=wbid if targeted else None,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical", score=1.0, status="detected", active_generation=0,
            )
        )
        await s.commit()
    await GUIDANCE.present_checkpoint(sess.id, cid)
    return rid, wbid, cid


async def _respond(client, cid: str):
    return await client.post(
        f"/api/interaction-checkpoints/{cid}/responses", json={"response": {"decision": "approve"}}
    )


# ── respond → queued, never applied (§16.3) ────────────────────────────


async def test_respond_queues_but_never_applies(fresh_db, client) -> None:
    _rid, wbid, cid = await _presented()
    resp = await _respond(client, cid)
    assert resp.status_code == 200
    body = resp.json()
    assert body["answered"] is True and body["applied"] is False
    assert body["intervention_id"] and body["injection_mode"] == "next_turn"
    card = (await client.get(f"/api/interaction-checkpoints/{cid}")).json()
    assert card["answered"] is True and card["applied"] is False
    assert card["receipt"] == "answered"
    assert card["interventions"][0]["status"] == "queued"
    assert card["interventions"][0]["branch_id"] == wbid
    # delivery flips the card to applied (manager-side; the worker boundary)
    await INTERVENTIONS.deliver_next_turn("c1", "w1", "turn-next")
    card = (await client.get(f"/api/interaction-checkpoints/{cid}")).json()
    assert card["applied"] is True and card["receipt"] == "applied"


# ── read surface (§20.4) ───────────────────────────────────────────────


async def test_list_and_get_interventions(fresh_db, client) -> None:
    rid, _, cid = await _presented()
    iid = (await _respond(client, cid)).json()["intervention_id"]
    listed = await client.get(f"/api/runs/{rid}/interventions")
    assert listed.status_code == 200
    rows = listed.json()["interventions"]
    assert len(rows) == 1 and rows[0]["id"] == iid and rows[0]["applied"] is False
    assert (await client.get(f"/api/runs/{rid}/interventions?status=injected")).json()[
        "interventions"
    ] == []
    one = await client.get(f"/api/interventions/{iid}")
    assert one.status_code == 200 and one.json()["status"] == "queued"
    assert (await client.get("/api/interventions/nope")).status_code == 404


# ── explicit targeting (§16.4: ambiguous → user selects) ───────────────


async def test_explicit_targeting_endpoint(fresh_db, client) -> None:
    _rid, wbid, cid = await _presented(targeted=False)  # two live lanes
    body = (await _respond(client, cid)).json()
    assert body["intervention_id"] is None  # never broadcast
    url = f"/api/guidance-responses/{body['response_id']}/interventions"
    ok = await client.post(url, json={"target_branch_id": wbid})
    assert ok.status_code == 200 and ok.json()["status"] == "queued"
    again = await client.post(url, json={"target_branch_id": wbid})
    assert again.json()["id"] == ok.json()["id"]  # INV-14 idempotent
    # a branch from another run is a conflict, not a silent misdelivery
    other = await C.create_root_run(conv_id="c1", root_turn_id="t-other")
    obid = await C.create_branch(run_id=other, conv_id="c1", agent_id="w1", lane_key="t-other")
    assert (await client.post(url, json={"target_branch_id": obid})).status_code == 409
    assert (await client.post(url, json={"target_branch_id": wbid, "x": 1})).status_code == 422
    missing = await client.post(
        "/api/guidance-responses/nope/interventions", json={"target_branch_id": wbid}
    )
    assert missing.status_code == 400


# ── withdrawal (§16.7) ─────────────────────────────────────────────────


async def test_cancel_endpoint(fresh_db, client) -> None:
    _, _, cid = await _presented()
    iid = (await _respond(client, cid)).json()["intervention_id"]
    url = f"/api/interventions/{iid}/cancel"
    ok = await client.post(url)
    assert ok.status_code == 200 and ok.json()["status"] == "canceled"
    assert (await client.post(url)).json()["status"] == "canceled"  # idempotent
    assert (await client.post("/api/interventions/nope/cancel")).status_code == 400


async def test_cancel_after_injection_conflicts(fresh_db, client) -> None:
    _, _, cid = await _presented()
    iid = (await _respond(client, cid)).json()["intervention_id"]
    await INTERVENTIONS.deliver_next_turn("c1", "w1", "turn-next")
    assert (await client.post(f"/api/interventions/{iid}/cancel")).status_code == 409


# ── UI-only boundary (§23.5) ───────────────────────────────────────────


async def test_mcp_identity_rejected_on_writes(fresh_db, client) -> None:
    _, wbid, cid = await _presented(targeted=False)
    body = (await _respond(client, cid)).json()
    resp = await client.post(
        f"/api/guidance-responses/{body['response_id']}/interventions",
        json={"target_branch_id": wbid},
        headers=MCP_HEADERS,
    )
    assert resp.status_code == 403
    targeted = (await _respond(client, (await _presented("c2"))[2])).json()
    resp2 = await client.post(
        f"/api/interventions/{targeted['intervention_id']}/cancel", headers=MCP_HEADERS
    )
    assert resp2.status_code == 403