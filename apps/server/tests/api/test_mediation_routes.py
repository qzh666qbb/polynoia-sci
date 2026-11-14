"""U4-c Trace / Mediation Inspector HTTP API tests (§20.3, §15.5, §30 U4).

Exercise the observe-only U4 endpoints over a real ASGI app: mediator sessions,
the authorized Trace (projections + frames), frozen EvidenceBundles, detected
InteractionCheckpoints and shadow MediatorUtterances. Every utterance must be
``shadow`` (never user-visible) and the Inspector must never trigger the pipeline.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.answer import ANSWER
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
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


def _member_roles(conv: str) -> list[Role]:
    return [
        Role(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


def _fact(kind: str, rid: str, *, seq: int, conv: str, facts: dict | None = None) -> TraceFact:
    return TraceFact(
        kind=kind,
        run_id=rid,
        conv_id=conv,
        branch_id=None,
        turn_id=None,
        actor_id=None,
        phase="executing",
        status=None,
        summary=kind,
        facts=facts or {},
        source_refs=[
            {"type": "runtime_event", "id": f"{rid}_evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}
        ],
        risk_tags=[],
        confidence=1.0,
        occurred_at="2026-11-13T00:00:00Z",
        runtime_seq=seq,
    )


async def _seed(conv: str = "c1", rid: str = "r-api") -> str:
    """Populate shadow records via the managers (the Inspector only reads them)."""
    sess = await SESSIONS.open(conv_id=conv, root_run_lineage_id=rid)
    facts = [
        _fact("run_started", rid, seq=1, conv=conv),
        _fact("waiting_permission", rid, seq=2, conv=conv, facts={"wait_id": "w1"}),
    ]
    await PROJECTOR.project(
        sess.id, facts, run_id=rid, roles=_member_roles(conv), requested_level=LEVEL_GOVERNED_DETAIL
    )
    await ANSWER.answer(sess.id, rid)
    await DETECTOR.detect(sess.id, rid)
    return sess.id


async def test_sessions_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/conversations/c1/mediator/sessions")
    assert resp.status_code == 200
    sessions = resp.json()["sessions"]
    assert len(sessions) == 1
    assert sessions[0]["mode"] == "shadow" and sessions[0]["status"] == "active"
    assert sessions[0]["conv_id"] == "c1"


async def test_trace_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/mediation/runs/r-api/trace")
    assert resp.status_code == 200
    body = resp.json()
    assert body["projections"] and body["frames"]
    assert all(f["conv_id"] == "c1" for f in body["frames"])
    assert body["projections"][0]["projection_level"] == LEVEL_GOVERNED_DETAIL
    # through_seq narrows the frame window
    narrowed = (await client.get("/api/mediation/runs/r-api/trace?through_seq=1")).json()
    assert all(f["trace_seq"] <= 1 for f in narrowed["frames"])
    assert len(narrowed["frames"]) < len(body["frames"])


async def test_evidence_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/mediation/runs/r-api/evidence")
    assert resp.status_code == 200
    evidence = resp.json()["evidence"]
    assert evidence
    assert evidence[0]["trace_cursor"] >= 1
    assert evidence[0]["source_refs"]
    assert evidence[0]["bundle_hash"].startswith("sha256:")


async def test_checkpoints_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/mediation/runs/r-api/checkpoints")
    assert resp.status_code == 200
    ckpts = resp.json()["checkpoints"]
    assert any(c["trigger_kind"] == "policy_requires_human_consent" for c in ckpts)
    assert all(c["status"] in ("detected", "suppressed") for c in ckpts)  # never presented
    detected = (await client.get("/api/mediation/runs/r-api/checkpoints?status=detected")).json()
    assert detected["checkpoints"]
    assert all(c["status"] == "detected" for c in detected["checkpoints"])


async def test_utterances_endpoint_is_shadow_only(fresh_db, client) -> None:
    sid = await _seed()
    resp = await client.get(f"/api/mediation/sessions/{sid}/utterances")
    assert resp.status_code == 200
    utterances = resp.json()["utterances"]
    assert len(utterances) == 1
    assert utterances[0]["release_action"] == "shadow"  # never user-visible (§15.5)
    assert utterances[0]["model_id"] == "deterministic-shadow"
    assert utterances[0]["kind"] == "progress_answer"


async def test_overview_endpoint(fresh_db, client) -> None:
    await _seed()
    resp = await client.get("/api/mediation/runs/r-api/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) >= {
        "run_id", "sessions", "projections", "frames", "evidence", "checkpoints", "utterances"
    }
    assert body["sessions"] and body["projections"] and body["frames"]
    assert body["evidence"] and body["checkpoints"] and body["utterances"]
    assert all(u["release_action"] == "shadow" for u in body["utterances"])


async def test_unknown_run_returns_empty(fresh_db, client) -> None:
    rid = "run_does_not_exist"
    assert (await client.get(f"/api/mediation/runs/{rid}/trace")).json()["frames"] == []
    assert (await client.get(f"/api/mediation/runs/{rid}/evidence")).json()["evidence"] == []
    assert (await client.get(f"/api/mediation/runs/{rid}/checkpoints")).json()["checkpoints"] == []
    overview = (await client.get(f"/api/mediation/runs/{rid}/overview")).json()
    assert overview["sessions"] == [] and overview["utterances"] == []
    assert (await client.get("/api/conversations/nope/mediator/sessions")).json()["sessions"] == []


async def test_inspector_does_not_trigger_pipeline(fresh_db, client) -> None:
    """Reading an unknown run must not create sessions / frames / utterances."""
    rid = "run_read_only"
    await client.get(f"/api/mediation/runs/{rid}/overview")
    await client.get(f"/api/mediation/runs/{rid}/trace")
    assert (await client.get("/api/conversations/c1/mediator/sessions")).json()["sessions"] == []
    assert (await client.get(f"/api/mediation/runs/{rid}/trace")).json()["frames"] == []
