"""U6 mediation write HTTP API tests (系统总体设计 §20.4, §21.6, §23.4, §30 U6).

Exercise the canonical §20.4 write surface over a real ASGI app:
* mediator-session pause/resume/close + PATCH mute — pause only controls mediation
  observation, never the RuntimeRun; mute keeps hard gates (§21.6).
* InteractionCheckpoint list / card / responses / dismiss / snooze. A response is
  idempotent by client_request_id (§23.6), resolves the durable wait, and NEVER marks
  guidance applied (已回答 ≠ 已应用, §16.3/§21.5).
* MCP callback identities are rejected on these UI-only routes; unknown resources
  404, state conflicts 409, invalid answers 400.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import InteractionCheckpointRow, RuntimeRunRow

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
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


async def _live_run(conv: str, turn: str = "turn-root") -> str:
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid


async def _presented(conv: str = "c1", rid: str = "r-u6"):
    """Server-side: open an assist session and present a critical checkpoint.

    Presentation is the mediator pipeline's job (§23.5), not a client write, so the
    test drives the managers directly and then exercises the client resolve routes.
    """
    run = await _live_run(conv, turn=rid)
    sess = await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=run, active_run_id=run, mode="assist"
    )
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=run,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical", score=1.0, status="detected", active_generation=0,
            )
        )
        await s.commit()
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    return sess, run, cid, pres.request_id


async def _run_status(rid: str) -> str:
    async with db_module.SessionLocal() as s:
        return (await s.get(RuntimeRunRow, rid)).status


# ── mediator-session lifecycle + mute (§20.4, §21.6) ───────────────────


async def test_pause_resume_close(fresh_db, client) -> None:
    sess, _, _, _ = await _presented()
    paused = await client.post(f"/api/mediator-sessions/{sess.id}/pause")
    assert paused.status_code == 200 and paused.json()["status"] == "paused"
    assert paused.json()["paused_at"] is not None
    resumed = await client.post(f"/api/mediator-sessions/{sess.id}/resume")
    assert resumed.status_code == 200 and resumed.json()["status"] == "active"
    closed = await client.post(f"/api/mediator-sessions/{sess.id}/close")
    assert closed.status_code == 200 and closed.json()["status"] == "closed"
    # a closed session cannot be paused (§17.1)
    again = await client.post(f"/api/mediator-sessions/{sess.id}/pause")
    assert again.status_code == 409


async def test_pause_does_not_change_run(fresh_db, client) -> None:
    sess, run, _, _ = await _presented()
    before = await _run_status(run)
    await client.post(f"/api/mediator-sessions/{sess.id}/pause")
    assert await _run_status(run) == before  # §20.4: mediation pause ≠ Run pause


async def test_mute_via_patch(fresh_db, client) -> None:
    sess, _, _, _ = await _presented()
    muted = await client.patch(f"/api/mediator-sessions/{sess.id}", json={"muted": True})
    assert muted.status_code == 200 and muted.json()["muted"] is True
    unmuted = await client.patch(f"/api/mediator-sessions/{sess.id}", json={"muted": False})
    assert unmuted.status_code == 200 and unmuted.json()["muted"] is False


async def test_patch_version_conflict_and_unknown(fresh_db, client) -> None:
    sess, _, _, _ = await _presented()
    conflict = await client.patch(
        f"/api/mediator-sessions/{sess.id}", json={"muted": True, "expected_version": 999}
    )
    assert conflict.status_code == 409
    missing = await client.patch("/api/mediator-sessions/nope", json={"muted": True})
    assert missing.status_code == 404
    bad = await client.patch(f"/api/mediator-sessions/{sess.id}", json={"mode": "voice"})
    assert bad.status_code == 422  # extra="forbid"


async def test_unknown_session_lifecycle_404(fresh_db, client) -> None:
    for verb in ("pause", "resume", "close"):
        resp = await client.post(f"/api/mediator-sessions/nope/{verb}")
        assert resp.status_code == 404


# ── checkpoint list / card (§23.4, answered ≠ applied) ─────────────────


async def test_list_interaction_checkpoints(fresh_db, client) -> None:
    _, run, cid, _ = await _presented()
    resp = await client.get(f"/api/runs/{run}/interaction-checkpoints")
    assert resp.status_code == 200
    ckpts = resp.json()["checkpoints"]
    assert any(c["id"] == cid and c["status"] == "presented" for c in ckpts)
    presented = await client.get(f"/api/runs/{run}/interaction-checkpoints?status=presented")
    assert all(c["status"] == "presented" for c in presented.json()["checkpoints"])


async def test_get_checkpoint_card(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    resp = await client.get(f"/api/interaction-checkpoints/{cid}")
    assert resp.status_code == 200
    card = resp.json()
    assert card["answered"] is False and card["applied"] is False
    assert card["request"]["response_kind"] == "confirm"
    assert card["wait"]["wait_kind"] == "mediator_checkpoint"
    assert (await client.get("/api/interaction-checkpoints/nope")).status_code == 404


# ── respond (§16.2-16.3, §23.6) ────────────────────────────────────────


async def test_respond_answers_resolves_wait_not_applied(fresh_db, client) -> None:
    _, run, cid, req_id = await _presented()
    assert await _run_status(run) == "waiting"
    resp = await client.post(
        f"/api/interaction-checkpoints/{cid}/responses",
        json={"request_id": req_id, "response": {"option": "approve", "text": "同意"}},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "answered"
    assert body["answered"] is True and body["applied"] is False  # 已回答 ≠ 已应用
    assert body["response"]["decision"] == "approve"
    assert await _run_status(run) == "running"  # durable wait resolved → Run resumed
    card = (await client.get(f"/api/interaction-checkpoints/{cid}")).json()
    assert card["answered"] is True and card["applied"] is False


async def test_respond_idempotent_same_key(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    payload = {"client_request_id": "resp-1", "response": {"option": "approve"}}
    first = await client.post(f"/api/interaction-checkpoints/{cid}/responses", json=payload)
    assert first.status_code == 200 and first.json()["already_responded"] is False
    again = await client.post(f"/api/interaction-checkpoints/{cid}/responses", json=payload)
    assert again.status_code == 200 and again.json()["already_responded"] is True
    assert again.json()["response_id"] == first.json()["response_id"]


async def test_respond_same_key_different_payload_conflicts(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    url = f"/api/interaction-checkpoints/{cid}/responses"
    await client.post(url, json={"client_request_id": "k", "response": {"option": "approve"}})
    conflict = await client.post(url, json={"client_request_id": "k", "response": {"option": "deny"}})
    assert conflict.status_code == 409


async def test_respond_reanswer_conflicts(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    url = f"/api/interaction-checkpoints/{cid}/responses"
    await client.post(url, json={"response": {"option": "approve"}})
    assert (await client.post(url, json={"response": {"option": "deny"}})).status_code == 409


async def test_respond_bad_option_400(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    resp = await client.post(
        f"/api/interaction-checkpoints/{cid}/responses", json={"response": {"option": "nope"}}
    )
    assert resp.status_code == 400


async def test_respond_request_id_mismatch_409(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    resp = await client.post(
        f"/api/interaction-checkpoints/{cid}/responses",
        json={"request_id": "greq_wrong", "response": {"option": "approve"}},
    )
    assert resp.status_code == 409


async def test_respond_unknown_checkpoint_404(fresh_db, client) -> None:
    resp = await client.post(
        "/api/interaction-checkpoints/nope/responses", json={"response": {"option": "approve"}}
    )
    assert resp.status_code == 404


# ── dismiss / snooze (§17.2, §21.4) ────────────────────────────────────


async def test_dismiss(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    resp = await client.post(f"/api/interaction-checkpoints/{cid}/dismiss")
    assert resp.status_code == 200
    assert resp.json()["status"] == "dismissed" and resp.json()["applied"] is False
    card = (await client.get(f"/api/interaction-checkpoints/{cid}")).json()
    assert card["status"] == "dismissed"
    # idempotent
    again = await client.post(f"/api/interaction-checkpoints/{cid}/dismiss")
    assert again.status_code == 200 and again.json()["already_resolved"] is True


async def test_snooze(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    resp = await client.post(f"/api/interaction-checkpoints/{cid}/snooze")
    assert resp.status_code == 200 and resp.json()["status"] == "dismissed"


async def test_dismiss_answered_conflicts(fresh_db, client) -> None:
    _, _, cid, _ = await _presented()
    await client.post(f"/api/interaction-checkpoints/{cid}/responses", json={"response": {"option": "approve"}})
    assert (await client.post(f"/api/interaction-checkpoints/{cid}/dismiss")).status_code == 409


async def test_dismiss_unknown_404(fresh_db, client) -> None:
    assert (await client.post("/api/interaction-checkpoints/nope/dismiss")).status_code == 404
    assert (await client.post("/api/interaction-checkpoints/nope/snooze")).status_code == 404


# ── UI-only guard: MCP callback identities rejected (§23.5) ────────────


async def test_mcp_callback_identity_rejected(fresh_db, client) -> None:
    sess, _, cid, _ = await _presented()
    assert (await client.post(f"/api/mediator-sessions/{sess.id}/pause", headers=MCP_HEADERS)).status_code == 403
    assert (await client.patch(f"/api/mediator-sessions/{sess.id}", json={"muted": True}, headers=MCP_HEADERS)).status_code == 403
    assert (await client.post(f"/api/interaction-checkpoints/{cid}/responses", json={"response": {"option": "approve"}}, headers=MCP_HEADERS)).status_code == 403
    assert (await client.post(f"/api/interaction-checkpoints/{cid}/dismiss", headers=MCP_HEADERS)).status_code == 403