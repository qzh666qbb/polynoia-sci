"""NodeVerdict P0-1 integration: governed Trace -> waterfall + causal DAG.

Exercises the REAL adapter -> projector -> trace_view path over coordinator Runs
and the HTTP endpoints (系统总体设计 §10.3-10.5, §11.5; 借鉴方案 §3.4/§3.6/§6.3).
Freezes the P0-1 governance contract:

* The waterfall consumes ONLY level-narrowed frames; projection_level caps every
  visible field. At ``status`` labels/refs are stripped -> no declared edge can
  resolve; at ``summary`` effect_id is stripped -> effects degrade to point spans.
* A recorded causation link draws a DECLARED solid fact edge; a missing link is
  GAP_HEALED to the virtual root (dashed, low) — never a fabricated solid edge.
* DENY is fail-closed (empty view); the ensure-projection route is idempotent.
* Duration comes from lifecycle event PAIRS, never a fabricated zero.
"""

from __future__ import annotations

import httpx
import pytest

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation import inspector
from polynoia.mediation.projector import (
    LEVEL_GOVERNED_DETAIL,
    LEVEL_STATUS,
    LEVEL_SUMMARY,
    PROJECTOR,
)
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.coordinator import EventStore
from polynoia.runtime.events import EventEnvelope
from polynoia.runtime.trace_view import VIRTUAL_ROOT_ID
from polynoia.settings import settings
from polynoia.storage import db as db_module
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


async def _run(conv: str = "c1", turn: str = "turn-root") -> tuple[str, str, str]:
    """A real Run lineage: root + orch branch + worker branch + one closed attempt."""
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    await C.finish_attempt(turn_id=wturn, status="completed", end_commit_sha="b" * 40)
    return rid, bid, wbid


async def _bare_run(conv: str = "c1", turn: str = "turn-bare") -> str:
    """A Run with only the root frame (no branches/attempts) — isolates effects."""
    return await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")


async def _append_event(
    rid: str,
    conv: str,
    *,
    event_id: str,
    event_type: str,
    occurred_at: str,
    effect_id: str | None = None,
    causation: str | None = None,
) -> None:
    payload: dict = {"run_id": rid}
    if effect_id is not None:
        payload["effect_id"] = effect_id
    async with db_module.SessionLocal() as s:
        await EventStore().append(
            s,
            EventEnvelope(
                event_id=event_id,
                event_type=event_type,
                aggregate_type="runtime_run",
                aggregate_id=rid,
                aggregate_seq=0,
                actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=rid,
                causation_event_id=causation,
                occurred_at=occurred_at,
                payload=payload,
                idempotency_key=f"p01-{event_id}",
            ),
            conv_id=conv,
        )
        await s.commit()


async def _project(rid: str, conv: str, level: str) -> str:
    sess = await SESSIONS.open(conv_id=conv, root_run_lineage_id=rid)
    await PROJECTOR.project_run(sess.id, rid, roles=_member_roles(conv), requested_level=level)
    return sess.id


# ── Governed read: inspector.get_trace_view over a real Run ──────────


async def test_trace_view_maps_real_run_governed_detail(fresh_db) -> None:
    rid, _bid, _wbid = await _run()
    await _project(rid, "c1", LEVEL_GOVERNED_DETAIL)
    view = await inspector.get_trace_view(rid)
    assert view["run_id"] == rid and view["conv_id"] == "c1"
    assert view["projection_level"] == LEVEL_GOVERNED_DETAIL
    assert view["stats"]["frame_count"] == 5
    # 3 point events (run_started + 2 task_dispatched) + 1 folded attempt span.
    assert view["stats"]["span_count"] == 4
    attempt = next(s for s in view["spans"] if s["kind"] == "progress" and s["duration_ms"] is not None)
    assert attempt["duration_ms"] >= 0.0  # start -> finish pair, never a fabricated 0
    assert attempt["closed"] is True
    # The live coordinator path records no causation -> every edge is gap-healed.
    assert view["stats"]["declared_count"] == 0
    assert view["stats"]["gap_heal_count"] == 4
    assert all(e["dashed"] is True and e["from_span_id"] == VIRTUAL_ROOT_ID for e in view["edges"])
    assert view["virtual_root_id"] == VIRTUAL_ROOT_ID
    assert all(s["span_id"] != VIRTUAL_ROOT_ID for s in view["spans"])  # root is never a span


async def test_trace_view_status_level_strips_labels_and_edges(fresh_db) -> None:
    rid, _, _ = await _run()
    await _project(rid, "c1", LEVEL_STATUS)
    view = await inspector.get_trace_view(rid)
    assert view["projection_level"] == LEVEL_STATUS
    # status strips summary + source_refs -> no label, no event id, no declared edge.
    assert all(s["label"] == "" for s in view["spans"])
    assert all(s["source_event_id"] is None for s in view["spans"])
    assert view["stats"]["declared_count"] == 0
    assert all(e["edge_kind"] == "gap_healed" and e["dashed"] for e in view["edges"])
    # turn_id is always visible, so the attempt duration survives even at status.
    assert any(s["kind"] == "progress" and s["duration_ms"] is not None for s in view["spans"])


async def test_trace_view_summary_strips_effect_id_no_pairing(fresh_db) -> None:
    rid = await _bare_run(conv="c-sum", turn="t-sum")
    await _append_event(
        rid, "c-sum", event_id="ev-prep", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:00Z", effect_id="eff-x",
    )
    await _append_event(
        rid, "c-sum", event_id="ev-comp", event_type="runtime.effect_completed",
        occurred_at="2026-11-17T00:00:02Z", effect_id="eff-x",
    )
    await _project(rid, "c-sum", LEVEL_SUMMARY)
    view = await inspector.get_trace_view(rid)
    assert view["projection_level"] == LEVEL_SUMMARY
    # summary strips facts -> effect_id gone -> the two effects cannot pair.
    effect_spans = [s for s in view["spans"] if s["kind"] in ("effect_prepared", "effect_completed")]
    assert len(effect_spans) == 2
    assert all(s["duration_ms"] is None for s in effect_spans)
    assert all("facts" not in s and "source_refs" not in s for s in view["spans"])


async def test_trace_view_governed_detail_pairs_effects(fresh_db) -> None:
    rid = await _bare_run(conv="c-det", turn="t-det")
    await _append_event(
        rid, "c-det", event_id="ev-prep", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:00Z", effect_id="eff-x",
    )
    await _append_event(
        rid, "c-det", event_id="ev-comp", event_type="runtime.effect_completed",
        occurred_at="2026-11-17T00:00:02Z", effect_id="eff-x",
    )
    await _project(rid, "c-det", LEVEL_GOVERNED_DETAIL)
    view = await inspector.get_trace_view(rid)
    assert view["projection_level"] == LEVEL_GOVERNED_DETAIL
    # governed_detail exposes effect_id -> prepared+completed fold into ONE span.
    effect_spans = [s for s in view["spans"] if s["kind"] == "effect_completed"]
    assert len(effect_spans) == 1
    span = effect_spans[0]
    assert span["duration_ms"] == pytest.approx(2000.0, abs=1.0)
    assert span["closed"] is True
    assert span["confidence"] == 1.0 and span["band"] == "fact"
    assert len(span["frame_ids"]) == 2  # both lifecycle frames folded


async def test_trace_view_declared_edge_from_recorded_causation(fresh_db) -> None:
    rid = await _bare_run(conv="c-caus", turn="t-caus")
    # Two DISTINCT effects (separate spans); the second declares the first as parent.
    await _append_event(
        rid, "c-caus", event_id="ev-a", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:00Z", effect_id="eff-a",
    )
    await _append_event(
        rid, "c-caus", event_id="ev-b", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:01Z", effect_id="eff-b", causation="ev-a",
    )
    await _project(rid, "c-caus", LEVEL_GOVERNED_DETAIL)
    view = await inspector.get_trace_view(rid)
    declared = [e for e in view["edges"] if e["edge_kind"] == "declared"]
    assert len(declared) == 1
    edge = declared[0]
    assert edge["dashed"] is False
    assert edge["confidence"] == 1.0 and edge["band"] == "fact"
    by_event = {s["source_event_id"]: s["span_id"] for s in view["spans"]}
    assert edge["from_span_id"] == by_event["ev-a"]
    assert edge["to_span_id"] == by_event["ev-b"]
    assert view["stats"]["declared_count"] == 1


async def test_trace_view_missing_causation_gap_heals_dashed(fresh_db) -> None:
    rid = await _bare_run(conv="c-gap", turn="t-gap")
    await _append_event(
        rid, "c-gap", event_id="ev-a", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:00Z", effect_id="eff-a",
    )
    await _append_event(
        rid, "c-gap", event_id="ev-b", event_type="runtime.effect_prepared",
        occurred_at="2026-11-17T00:00:01Z", effect_id="eff-b",
    )
    await _project(rid, "c-gap", LEVEL_GOVERNED_DETAIL)
    view = await inspector.get_trace_view(rid)
    assert view["stats"]["declared_count"] == 0
    assert all(e["edge_kind"] == "gap_healed" for e in view["edges"])
    assert all(e["dashed"] is True and e["confidence"] < 1.0 for e in view["edges"])
    assert all(e["from_span_id"] == VIRTUAL_ROOT_ID for e in view["edges"])


async def test_trace_view_deny_is_fail_closed_empty(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)
    res = await PROJECTOR.project_run(sess.id, rid)  # no roles/grants -> default deny
    assert res.decision == "deny"
    view = await inspector.get_trace_view(rid)
    assert view["spans"] == [] and view["edges"] == []
    assert view["stats"]["frame_count"] == 0 and view["stats"]["span_count"] == 0


async def test_causation_map_is_structural_and_scoped(fresh_db) -> None:
    from polynoia.mediation.adapter import ADAPTER

    rid, _, _ = await _run(conv="c1", turn="t-scope")
    other, _, _ = await _run(conv="c2", turn="t-other")
    cmap = await ADAPTER.causation_map(rid)
    assert cmap  # structural event_id -> causation_event_id (content-free)
    assert all(v is None or isinstance(v, str) for v in cmap.values())
    # A foreign Run's events never enter this Run's causation map.
    other_map = await ADAPTER.causation_map(other)
    assert set(cmap).isdisjoint(set(other_map))
    assert await ADAPTER.causation_map("run_does_not_exist") == {}


# ── HTTP endpoints over the real ASGI app ────────────────────────────


async def test_waterfall_endpoint_ensures_projection_idempotent(fresh_db, client) -> None:
    rid, _, _ = await _run()
    r1 = await client.get(f"/api/mediation/runs/{rid}/waterfall")
    assert r1.status_code == 200
    v1 = r1.json()
    assert v1["projection_level"] == LEVEL_GOVERNED_DETAIL  # default request
    assert v1["stats"]["span_count"] == 4
    r2 = await client.get(f"/api/mediation/runs/{rid}/waterfall")
    v2 = r2.json()
    assert v2["stats"] == v1["stats"]  # idempotent ensure-projection, no dup frames
    assert len(await PROJECTOR.list_frames(rid)) == 5


async def test_waterfall_endpoint_level_param_narrows(fresh_db, client) -> None:
    rid, _, _ = await _run()
    resp = await client.get(f"/api/mediation/runs/{rid}/waterfall?level=status")
    assert resp.status_code == 200
    view = resp.json()
    assert view["projection_level"] == LEVEL_STATUS
    assert all(s["label"] == "" for s in view["spans"])
    assert view["stats"]["declared_count"] == 0


async def test_waterfall_level_switch_does_not_accumulate_frames(fresh_db, client) -> None:
    """Regression: each projection level has its own frame_hash, so re-projecting at
    a narrower level APPENDS frames to the ledger. The waterfall must scope to ONE
    projection — requesting status after governed_detail must not double the spans,
    and the reported level must follow the request, not stay pinned to the first."""
    rid, _, _ = await _run()
    detail = (await client.get(f"/api/mediation/runs/{rid}/waterfall")).json()
    assert detail["projection_level"] == LEVEL_GOVERNED_DETAIL
    assert detail["stats"]["span_count"] == 4

    status = (await client.get(f"/api/mediation/runs/{rid}/waterfall?level=status")).json()
    assert status["projection_level"] == LEVEL_STATUS
    assert status["stats"]["span_count"] == 4  # not 8 — never the union of both levels
    assert all(s["label"] == "" for s in status["spans"])
    assert status["stats"]["declared_count"] == 0

    again = (await client.get(f"/api/mediation/runs/{rid}/waterfall")).json()
    assert again["projection_level"] == LEVEL_GOVERNED_DETAIL
    assert again["stats"]["span_count"] == 4
    assert any(s["label"] for s in again["spans"])

    # The ledger really did accumulate both levels (5 + 5 frames); the read scopes.
    assert len(await PROJECTOR.list_frames(rid)) == 10

    conv_status = (await client.get("/api/conversations/c1/trace-view?level=status")).json()
    assert conv_status["projection_level"] == LEVEL_STATUS
    assert conv_status["stats"]["span_count"] == 4


async def test_waterfall_endpoint_never_leaks_facts_or_refs(fresh_db, client) -> None:
    rid, _, _ = await _run()
    view = (await client.get(f"/api/mediation/runs/{rid}/waterfall?level=summary")).json()
    assert view["projection_level"] == LEVEL_SUMMARY
    for s in view["spans"]:
        assert "facts" not in s and "source_refs" not in s


async def test_waterfall_unknown_run_404(fresh_db, client) -> None:
    resp = await client.get("/api/mediation/runs/run_nope/waterfall")
    assert resp.status_code == 404


async def test_waterfall_disabled_returns_empty(fresh_db, client, monkeypatch) -> None:
    rid, _, _ = await _run()  # create while enabled
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    resp = await client.get(f"/api/mediation/runs/{rid}/waterfall")
    assert resp.status_code == 200
    view = resp.json()
    assert view["mediation_enabled"] is False
    assert view["spans"] == [] and view["edges"] == []
    assert view["stats"]["frame_count"] == 0


async def test_conv_trace_view_resolves_latest_run(fresh_db, client) -> None:
    rid1, _, _ = await _run(conv="c1", turn="t-first")
    rid2, _, _ = await _run(conv="c1", turn="t-second")
    resp = await client.get("/api/conversations/c1/trace-view")
    assert resp.status_code == 200
    view = resp.json()
    assert view["run_id"] == rid2 and view["run_id"] != rid1
    assert view["stats"]["span_count"] == 4


async def test_conv_trace_view_no_run_empty(fresh_db, client) -> None:
    resp = await client.get("/api/conversations/c-empty/trace-view")
    assert resp.status_code == 200
    view = resp.json()
    assert view["run_id"] is None
    assert view["spans"] == [] and view["edges"] == []
    assert view["stats"]["frame_count"] == 0