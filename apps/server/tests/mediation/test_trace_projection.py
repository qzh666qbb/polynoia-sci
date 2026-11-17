"""U4-a Trace adapter + authorized projection + EvidenceBundle tests (§11, §15.3, §30 U4).

Freeze the U4-a exit conditions:
* Trace is rebuildable from Runtime facts (and the legacy fallback).
* Event replay never duplicates a frame / projection / event (§11.7).
* No cross-Conversation / cross-Branch leak; no raw reasoning / credentials.
* Policy decides the level; DENY is fail-closed (empty); narrowing is monotonic.
* EvidenceBundle pins trace_cursor so evaluation never cites a future event.
* Shadow-only: the kill switch no-ops; non-shadow modes are rejected (§15.5).
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Action, Grant, Role, ScopeType
from polynoia.mediation.adapter import _SAFE_PAYLOAD_KEYS, ADAPTER, redact_secrets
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
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


async def _run(conv: str = "c1", turn: str = "turn-root"):
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    await C.finish_attempt(turn_id=wturn, status="completed", end_commit_sha="b" * 40)
    return rid, bid, wbid


async def _session(rid: str, conv: str = "c1"):
    return await SESSIONS.open(conv_id=conv, root_run_lineage_id=rid)


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


# ── Trace rebuild + projection ───────────────────────────────────────


async def test_trace_rebuilt_from_runtime_facts(fresh_db) -> None:
    rid, _bid, _wbid = await _run()
    sess = await _session(rid)
    res = await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    assert res is not None
    assert res.decision == "allow"
    assert res.projection_level == LEVEL_SUMMARY  # default requested level
    assert res.new_frames == 5
    frames = await PROJECTOR.list_frames(rid)
    assert [f["trace_seq"] for f in frames] == [1, 2, 3, 4, 5]
    kinds = [f["kind"] for f in frames]
    assert kinds[0] == "run_started"
    assert "task_dispatched" in kinds and "progress" in kinds
    assert all(f["conv_id"] == "c1" and f["run_id"] == rid for f in frames)
    # summary level exposes a redacted summary + source refs, but no detail facts
    assert all(f["summary"] and f["source_refs"] and f["facts"] == {} for f in frames)


async def test_projection_emits_trace_projected_event(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    assert await _count_events("mediation.trace_projected") == 1


async def test_replay_is_idempotent(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    r1 = await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    n_events = await _count_events("mediation.trace_projected")
    r2 = await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    assert r2.projection_id == r1.projection_id
    assert r2.projection_hash == r1.projection_hash
    assert r2.new_frames == 0
    assert r2.total_frames == r1.total_frames
    assert len(await PROJECTOR.list_frames(rid)) == 5
    assert await _count_events("mediation.trace_projected") == n_events  # no dup event


async def test_incremental_projection_adds_only_new_frames(fresh_db) -> None:
    rid, _, wbid = await _run()
    sess = await _session(rid)
    r1 = await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    # A new attempt on the worker branch produces new runtime facts.
    await C.start_attempt(
        run_id=rid, branch_id=wbid, conv_id="c1", turn_id="turn-root-w1-retry", agent_id="w1",
        attempt_no=2,
    )
    await C.finish_attempt(turn_id="turn-root-w1-retry", status="completed")
    r2 = await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    assert r2.projection_id != r1.projection_id  # new window -> new projection
    assert r2.new_frames == 2  # only the two new attempt facts
    assert r2.total_frames == 7
    seqs = [f["trace_seq"] for f in await PROJECTOR.list_frames(rid)]
    assert seqs == list(range(1, 8))  # monotonic, no reuse


# ── Authorization: fail-closed + monotonic narrowing ─────────────────


async def test_policy_deny_yields_empty_projection(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    res = await PROJECTOR.project_run(sess.id, rid)  # no roles/grants -> default deny
    assert res.decision == "deny"
    assert res.new_frames == 0
    assert res.frame_ids == []
    assert await PROJECTOR.list_frames(rid) == []


async def test_redact_decision_caps_level_at_summary(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    grant = Grant(
        grantee_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
        resource_type="conversation",
        resource_id="c1",
        actions=[Action.READ],
        field_mask=["facts"],
    )
    res = await PROJECTOR.project_run(
        sess.id, rid, grants=[grant], requested_level=LEVEL_GOVERNED_DETAIL
    )
    assert res.decision == "redact"
    assert res.projection_level == LEVEL_SUMMARY  # narrowed below the request
    frames = await PROJECTOR.list_frames(rid)
    assert frames and all(f["facts"] == {} for f in frames)


async def test_requested_status_narrows_allow(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    res = await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_STATUS
    )
    assert res.decision == "allow"
    assert res.projection_level == LEVEL_STATUS
    frames = await PROJECTOR.list_frames(rid)
    assert all(
        f["summary"] == "" and f["facts"] == {} and f["source_refs"] == [] for f in frames
    )


async def test_governed_detail_facts_are_whitelisted(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    res = await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    assert res.projection_level == LEVEL_GOVERNED_DETAIL
    frames = await PROJECTOR.list_frames(rid)
    assert frames
    for f in frames:
        assert set(f["facts"]) <= _SAFE_PAYLOAD_KEYS
        assert "reasoning" not in f["facts"] and "content" not in f["facts"]


# ── No cross-Conversation / cross-Branch leak ────────────────────────


async def test_no_cross_conversation_leak(fresh_db) -> None:
    rid1, _, _ = await _run(conv="c1", turn="t1")
    rid2, _, _ = await _run(conv="c2", turn="t2")
    sess = await _session(rid1, conv="c1")
    facts = await ADAPTER.collect_run(rid1) + await ADAPTER.collect_run(rid2)
    await PROJECTOR.project(sess.id, facts, run_id=rid1, roles=_member_roles("c1"))
    frames = await PROJECTOR.list_frames(rid1)
    assert frames
    assert all(f["conv_id"] == "c1" and f["run_id"] == rid1 for f in frames)


async def test_no_cross_branch_leak(fresh_db) -> None:
    rid, bid, wbid = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(sess.id, rid, branch_id=wbid, roles=_member_roles())
    frames = await PROJECTOR.list_frames(rid)
    assert frames
    assert all(f["branch_id"] == wbid for f in frames)
    assert all(f["branch_id"] != bid for f in frames)  # orch branch excluded


# ── No raw reasoning / credentials (§11.4, INV-16) ───────────────────


async def test_adapter_drops_reasoning_and_redacts_secrets(fresh_db) -> None:
    rid, _, _ = await _run()
    async with db_module.SessionLocal() as s:
        await EventStore().append(
            s,
            EventEnvelope(
                event_type="runtime.effect_failed",
                aggregate_type="runtime_run",
                aggregate_id=rid,
                aggregate_seq=0,
                actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=rid,
                payload={
                    "run_id": rid,
                    "effect_id": "eff1",
                    "error_code": "E_TIMEOUT",
                    "reason": "api_key=sk-SECRETSECRETSECRET123",
                    "reasoning": "private chain of thought",
                    "content": "secret body",
                    "stdout": "password=hunter2",
                    "system_prompt": "you are a helpful assistant",
                },
                idempotency_key="redact-probe",
            ),
            conv_id="c1",
        )
        await s.commit()
    facts = await ADAPTER.collect_run(rid)
    ef = next(f for f in facts if f.kind == "tool_failed")
    for forbidden in ("reasoning", "content", "stdout", "system_prompt"):
        assert forbidden not in ef.facts
    assert "[REDACTED]" in ef.facts["reason"]
    assert "sk-SECRET" not in ef.facts["reason"]
    assert "E_TIMEOUT" in ef.summary


async def test_adapter_derives_confidence_from_closure(fresh_db) -> None:
    # NodeVerdict P0-4: a recorded event is a fact (1.0), but a lost-contact
    # effect's outcome is not established -> inferred (<1.0), never hardcoded 1.0.
    rid, _, _ = await _run()
    async with db_module.SessionLocal() as s:
        for etype, eid in (
            ("runtime.effect_completed", "eff-ok"),
            ("runtime.effect_unknown", "eff-lost"),
        ):
            await EventStore().append(
                s,
                EventEnvelope(
                    event_type=etype,
                    aggregate_type="runtime_run",
                    aggregate_id=rid,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=rid,
                    payload={"run_id": rid, "effect_id": eid},
                    idempotency_key=f"conf-probe-{eid}",
                ),
                conv_id="c1",
            )
        await s.commit()
    facts = await ADAPTER.collect_run(rid)
    completed = next(f for f in facts if f.kind == "effect_completed")
    unknown = next(f for f in facts if f.kind == "effect_unknown")
    assert completed.confidence == 1.0
    assert unknown.confidence < 1.0
    assert unknown.confidence == 0.6  # unclosed-outcome ceiling


def test_redact_secrets_patterns() -> None:
    assert "[REDACTED]" in redact_secrets("sk-abcdefghijklmnop")
    assert "[REDACTED]" in redact_secrets("Authorization: Bearer abc.def.ghi")
    assert "[REDACTED]" in redact_secrets("password=hunter2")
    assert "[REDACTED]" in redact_secrets("ghp_abcdefghijklmnopqrst")
    digest = "sha256:" + "a" * 64  # authorized evidence, not a credential
    assert redact_secrets(digest) == digest


# ── EvidenceBundle cursor pin (§15.3) ────────────────────────────────


async def test_evidence_bundle_pins_cursor(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    b = await PROJECTOR.freeze_evidence(sess.id, rid, trace_cursor=3)
    assert b is not None
    assert b.trace_cursor == 3
    assert len(b.source_refs) == 3  # only the first three frames are citeable
    b2 = await PROJECTOR.freeze_evidence(sess.id, rid, trace_cursor=3)
    assert b2.id == b.id  # idempotent freeze
    bfull = await PROJECTOR.freeze_evidence(sess.id, rid)  # default = max trace_seq
    assert bfull.trace_cursor == 5
    assert len(bfull.source_refs) == 5
    assert bfull.id != b.id


async def test_evidence_frozen_event_idempotent(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(sess.id, rid, roles=_member_roles())
    await PROJECTOR.freeze_evidence(sess.id, rid, trace_cursor=2)
    n = await _count_events("mediation.evidence_frozen")
    assert n == 1
    await PROJECTOR.freeze_evidence(sess.id, rid, trace_cursor=2)
    assert await _count_events("mediation.evidence_frozen") == n


# ── Shadow-only boundary + kill switch (§15.5, §31.3) ────────────────


async def test_session_mode_validation(fresh_db, monkeypatch) -> None:
    # U8 promotes observe/voice from the U4 shadow-only boundary (§15.5): an unknown
    # mode is rejected; observe opens when enabled; each user-visible mode is gated
    # by its own kill switch (§31.3).
    rid, _, _ = await _run()
    with pytest.raises(ValueError):
        await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="bogus")
    obs = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="observe")
    assert obs.mode == "observe"
    await SESSIONS.close(obs.id)
    monkeypatch.setattr(settings, "mediator_observe_enabled", False)
    with pytest.raises(ValueError, match="observe"):
        await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="observe")
    with pytest.raises(ValueError, match="voice"):
        await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="voice")


async def test_session_idempotent_and_close(fresh_db) -> None:
    rid, _, _ = await _run()
    s1 = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)
    s2 = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)
    assert s1.id == s2.id
    assert await SESSIONS.close(s1.id) is True
    assert await SESSIONS.close(s1.id) is False  # idempotent
    with pytest.raises(ValueError):
        await PROJECTOR.project_run(s1.id, rid, roles=_member_roles())


async def test_shadow_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid) is None
    monkeypatch.setattr(settings, "mediator_shadow_enabled", True)
    sess = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await PROJECTOR.project_run(sess.id, rid, roles=_member_roles()) is None
    assert await PROJECTOR.freeze_evidence(sess.id, rid) is None
