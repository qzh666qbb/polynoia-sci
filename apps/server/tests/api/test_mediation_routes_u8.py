"""U8 mediation HTTP API tests (系统总体设计 §20.4, §17, §23, §30 U8).

Exercise the U8 §20.4 surface over a real ASGI app:
* POST mediator-sessions (create, idempotent by lineage; mode kill-switch gated),
  GET current (active session for a conv / lineage), GET session trace.
* POST utterances: a progress question composed from frozen evidence and released
  ONLY through the Output ReleaseGate — observe returns content, shadow returns
  none. Idempotent by evidence+question hash (§23.6).
* GET utterances: released-only by default (shadow candidates stay audit-only),
  with an ``after`` cursor for polling.
* MCP callback identities are rejected on these UI-only routes; unknown 404,
  state conflicts 409, invalid mode 400, extra fields 422.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine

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
    await C.finish_attempt(turn_id=wturn, status="completed", end_commit_sha="b" * 40)
    return rid


async def _session_with_evidence(client, conv: str = "c1", mode: str = "observe"):
    """Create a session via the API, then project its Run server-side for evidence."""
    rid = await _live_run(conv)
    resp = await client.post(
        f"/api/conversations/{conv}/mediator-sessions", json={"run_id": rid, "mode": mode}
    )
    assert resp.status_code == 200, resp.text
    sess_id = resp.json()["id"]
    await PROJECTOR.project_run(
        sess_id, rid, roles=_member_roles(conv), requested_level=LEVEL_GOVERNED_DETAIL
    )
    return sess_id, rid


# ── create + current (§20.4) ───────────────────────────────────────────


async def test_create_session_and_current(fresh_db, client) -> None:
    rid = await _live_run("c1")
    created = await client.post(
        "/api/conversations/c1/mediator-sessions", json={"run_id": rid, "mode": "observe"}
    )
    assert created.status_code == 200
    body = created.json()
    assert body["mode"] == "observe" and body["status"] == "active"
    assert body["conv_id"] == "c1" and body["root_run_lineage_id"] == rid
    # current by conv
    cur = await client.get("/api/conversations/c1/mediator-sessions/current")
    assert cur.status_code == 200 and cur.json()["id"] == body["id"]
    # current by lineage
    cur2 = await client.get(f"/api/conversations/c1/mediator-sessions/current?run_id={rid}")
    assert cur2.status_code == 200 and cur2.json()["id"] == body["id"]


async def test_create_session_idempotent(fresh_db, client) -> None:
    rid = await _live_run("c1")
    payload = {"run_id": rid, "mode": "observe"}
    first = await client.post("/api/conversations/c1/mediator-sessions", json=payload)
    again = await client.post("/api/conversations/c1/mediator-sessions", json=payload)
    assert again.json()["id"] == first.json()["id"]  # one active session per lineage


async def test_create_session_default_shadow(fresh_db, client) -> None:
    rid = await _live_run("c1")
    resp = await client.post("/api/conversations/c1/mediator-sessions", json={"run_id": rid})
    assert resp.status_code == 200 and resp.json()["mode"] == "shadow"


async def test_create_session_invalid_mode_400(fresh_db, client) -> None:
    rid = await _live_run("c1")
    resp = await client.post(
        "/api/conversations/c1/mediator-sessions", json={"run_id": rid, "mode": "bogus"}
    )
    assert resp.status_code == 400


async def test_create_session_voice_disabled_400(fresh_db, client) -> None:
    rid = await _live_run("c1")
    # voice defaults OFF (§31.3) — opening it is rejected until enabled
    resp = await client.post(
        "/api/conversations/c1/mediator-sessions", json={"run_id": rid, "mode": "voice"}
    )
    assert resp.status_code == 400


async def test_create_session_observe_disabled_400(fresh_db, client, monkeypatch) -> None:
    rid = await _live_run("c1")
    monkeypatch.setattr(settings, "mediator_observe_enabled", False)
    resp = await client.post(
        "/api/conversations/c1/mediator-sessions", json={"run_id": rid, "mode": "observe"}
    )
    assert resp.status_code == 400


async def test_create_session_mcp_rejected(fresh_db, client) -> None:
    rid = await _live_run("c1")
    resp = await client.post(
        "/api/conversations/c1/mediator-sessions",
        json={"run_id": rid, "mode": "observe"},
        headers=MCP_HEADERS,
    )
    assert resp.status_code == 403


async def test_create_session_extra_field_422(fresh_db, client) -> None:
    rid = await _live_run("c1")
    resp = await client.post(
        "/api/conversations/c1/mediator-sessions", json={"run_id": rid, "bogus": 1}
    )
    assert resp.status_code == 422


async def test_current_no_session_404(fresh_db, client) -> None:
    assert (await client.get("/api/conversations/empty/mediator-sessions/current")).status_code == 404


# ── session trace (§20.4) ──────────────────────────────────────────────


async def test_session_trace(fresh_db, client) -> None:
    sess_id, rid = await _session_with_evidence(client)
    resp = await client.get(f"/api/mediator-sessions/{sess_id}/trace")
    assert resp.status_code == 200
    body = resp.json()
    assert body["run_id"] == rid
    assert body["frames"]  # projected evidence is visible
    assert body["projections"]


async def test_session_trace_unknown_404(fresh_db, client) -> None:
    assert (await client.get("/api/mediator-sessions/nope/trace")).status_code == 404


# ── progress Q&A utterances (§20.4, §17) ───────────────────────────────


async def test_utterance_observe_releases(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    resp = await client.post(
        f"/api/mediator-sessions/{sess_id}/utterances", json={"question": "how far along?"}
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["released"] is True and body["release_action"] == "allow"
    assert body["status"] == "released"
    assert body["content"]  # user-visible grounded answer
    assert body["evidence_bundle_id"]  # bound to frozen evidence (§15.3)
    assert body["coverage"] == 1.0 and body["unsupported"] == 0
    assert body["live_llm"] is False  # deterministic by default


async def test_utterance_shadow_returns_no_content(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="shadow")
    resp = await client.post(f"/api/mediator-sessions/{sess_id}/utterances", json={})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] is True
    assert body["released"] is False and body["release_action"] == "shadow"
    assert body["content"] is None  # NEVER user-visible (§15.5)


async def test_utterance_idempotent(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    url = f"/api/mediator-sessions/{sess_id}/utterances"
    first = await client.post(url, json={"question": "progress?"})
    again = await client.post(url, json={"question": "progress?"})
    assert again.json()["already_answered"] is True
    assert again.json()["utterance_id"] == first.json()["utterance_id"]


async def test_utterance_unknown_session_404(fresh_db, client) -> None:
    resp = await client.post("/api/mediator-sessions/nope/utterances", json={})
    assert resp.status_code == 404


async def test_utterance_mcp_rejected(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    resp = await client.post(
        f"/api/mediator-sessions/{sess_id}/utterances", json={}, headers=MCP_HEADERS
    )
    assert resp.status_code == 403


async def test_utterance_paused_session_409(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    await client.post(f"/api/mediator-sessions/{sess_id}/pause")
    resp = await client.post(f"/api/mediator-sessions/{sess_id}/utterances", json={})
    assert resp.status_code == 409  # session not active


async def test_utterance_extra_field_422(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    resp = await client.post(
        f"/api/mediator-sessions/{sess_id}/utterances", json={"bogus": 1}
    )
    assert resp.status_code == 422


# ── list utterances (released-only + after cursor) ─────────────────────


async def test_list_utterances_released_only(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    await client.post(f"/api/mediator-sessions/{sess_id}/utterances", json={"question": "q1"})
    released = await client.get(f"/api/mediator-sessions/{sess_id}/utterances")
    assert released.status_code == 200
    utts = released.json()["utterances"]
    assert utts and all(u["release_action"] in ("allow", "redact") for u in utts)
    # the audit view (released_only=False) still only has the released one here
    all_utts = await client.get(
        f"/api/mediator-sessions/{sess_id}/utterances?released_only=false"
    )
    assert len(all_utts.json()["utterances"]) >= len(utts)


async def test_list_utterances_hides_shadow(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="shadow")
    await client.post(f"/api/mediator-sessions/{sess_id}/utterances", json={})
    released = await client.get(f"/api/mediator-sessions/{sess_id}/utterances")
    assert released.json()["utterances"] == []  # shadow candidate never exposed
    audit = await client.get(f"/api/mediator-sessions/{sess_id}/utterances?released_only=false")
    assert len(audit.json()["utterances"]) == 1  # audit view sees the shadow record


async def test_list_utterances_after_cursor(fresh_db, client) -> None:
    sess_id, _ = await _session_with_evidence(client, mode="observe")
    await client.post(f"/api/mediator-sessions/{sess_id}/utterances", json={"question": "q1"})
    first = (await client.get(f"/api/mediator-sessions/{sess_id}/utterances")).json()["utterances"]
    assert first
    cursor = first[-1]["created_at"]
    # nothing newer than the last seen → empty incremental poll
    poll = await client.get(f"/api/mediator-sessions/{sess_id}/utterances?after={cursor}")
    assert poll.json()["utterances"] == []


async def test_list_utterances_unknown_404(fresh_db, client) -> None:
    assert (await client.get("/api/mediator-sessions/nope/utterances")).status_code == 404