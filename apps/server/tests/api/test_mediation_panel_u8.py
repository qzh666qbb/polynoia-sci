"""U8 conv-level mediation picture API tests (§21.2, §30 U8).

Exercises GET /api/conversations/{conv_id}/mediation over a real ASGI app: the
server resolves the conv's latest Run (the frontend tracks no run ids), idempotently
ensures an assist session, and aggregates session + checkpoint cards + interventions
+ released utterances. The headline invariant is 已回答 ≠ 已应用: answering a
checkpoint flips ``answered`` but ``applied`` stays False until a worker receives the
queued intervention.
"""

from __future__ import annotations

import httpx
import pytest
from sqlalchemy import select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import ConversationRow, InteractionCheckpointRow, RuntimeBranchRow

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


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


def _member_roles(conv: str) -> list[Role]:
    return [
        Role(principal_id=HUMAN, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")
    ]


async def _live_run(conv: str, turn: str = "turn-root") -> str:
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid


async def _presented(conv: str = "c1", turn: str = "turn-cp"):
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv, title="panel", members=["orch", "w1"]))
        await s.commit()
    run = await _live_run(conv, turn=turn)
    sess = await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=run, active_run_id=run, mode="assist"
    )
    async with db_module.SessionLocal() as s:
        wbid = await s.scalar(
            select(RuntimeBranchRow).where(
                RuntimeBranchRow.run_id == run, RuntimeBranchRow.agent_id == "w1"
            )
        )
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=run, branch_id=wbid.id,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical", score=1.0, status="detected", active_generation=0,
            )
        )
        await s.commit()
    await GUIDANCE.present_checkpoint(sess.id, cid)
    return sess, run, cid


async def test_no_run_empty_picture(fresh_db, client) -> None:
    resp = await client.get("/api/conversations/empty/mediation")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] is None and body["session"] is None
    assert body["checkpoints"] == [] and body["interventions"] == [] and body["utterances"] == []
    assert body["mediation_enabled"] is True


async def test_ensures_assist_session_idempotent(fresh_db, client) -> None:
    rid = await _live_run("c1")
    first = await client.get("/api/conversations/c1/mediation")
    assert first.status_code == 200
    body = first.json()
    assert body["run_id"] == rid
    assert body["session"]["mode"] == "assist" and body["session"]["status"] == "active"
    again = await client.get("/api/conversations/c1/mediation")
    assert again.json()["session"]["id"] == body["session"]["id"]  # one session per lineage


async def test_pause_and_close_survive_ensure(fresh_db, client) -> None:
    """§21.6: the panel polls GET after every action — ensure must return the
    user-paused/closed session as-is, never mint a fresh active one over it."""
    await _live_run("c1")
    first = await client.get("/api/conversations/c1/mediation")
    sid = first.json()["session"]["id"]

    assert (await client.post(f"/api/mediator-sessions/{sid}/pause")).status_code == 200
    after_pause = await client.get("/api/conversations/c1/mediation")
    assert after_pause.json()["session"]["id"] == sid
    assert after_pause.json()["session"]["status"] == "paused"

    assert (await client.post(f"/api/mediator-sessions/{sid}/resume")).status_code == 200
    after_resume = await client.get("/api/conversations/c1/mediation")
    assert after_resume.json()["session"]["id"] == sid
    assert after_resume.json()["session"]["status"] == "active"

    assert (await client.post(f"/api/mediator-sessions/{sid}/close")).status_code == 200
    after_close = await client.get("/api/conversations/c1/mediation")
    assert after_close.json()["session"]["id"] == sid
    assert after_close.json()["session"]["status"] == "closed"


async def test_answered_not_applied_until_worker_receives(fresh_db, client) -> None:
    _, _, cid = await _presented()
    before = await client.get("/api/conversations/c1/mediation")
    card = before.json()["checkpoints"][0]
    assert card["checkpoint"]["id"] == cid
    assert card["answered"] is False and card["applied"] is False
    assert card["request"]["question"]

    answered = await client.post(
        f"/api/interaction-checkpoints/{cid}/responses", json={"response": {"option": "approve"}}
    )
    assert answered.status_code == 200
    assert answered.json()["answered"] is True and answered.json()["applied"] is False

    after = await client.get("/api/conversations/c1/mediation")
    body = after.json()
    card = body["checkpoints"][0]
    # 已回答 ≠ 已应用: answering queues an intervention; applied stays False.
    assert card["answered"] is True and card["applied"] is False
    assert card["receipt"] == "answered"
    assert len(body["interventions"]) == 1
    iv = body["interventions"][0]
    assert iv["status"] == "queued" and iv["applied"] is False
    assert iv["checkpoint_id"] == cid


async def test_released_utterances_aggregated(fresh_db, client) -> None:
    rid = await _live_run("c1")
    pic = await client.get("/api/conversations/c1/mediation")
    sess_id = pic.json()["session"]["id"]
    await PROJECTOR.project_run(
        sess_id, rid, roles=_member_roles("c1"), requested_level=LEVEL_GOVERNED_DETAIL
    )
    asked = await client.post(
        f"/api/mediator-sessions/{sess_id}/utterances", json={"question": "进度如何"}
    )
    assert asked.status_code == 200
    assert asked.json()["released"] is True
    after = await client.get("/api/conversations/c1/mediation")
    utts = after.json()["utterances"]
    assert len(utts) == 1
    assert utts[0]["release_action"] in ("allow", "redact")
    assert utts[0]["content"]


async def test_mediation_disabled_empty(fresh_db, client, monkeypatch) -> None:
    await _live_run("c1")
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    resp = await client.get("/api/conversations/c1/mediation")
    body = resp.json()
    assert body["session"] is None and body["mediation_enabled"] is False
    assert body["checkpoints"] == [] and body["interventions"] == []