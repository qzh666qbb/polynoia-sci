"""U4-b deterministic shadow progress answer tests (§15.3, §15.5, §30 U4).

Freeze the U4-b answer exit conditions:
* Every factual claim is grounded in TraceFrames inside the frozen EvidenceBundle
  whose trace_seq <= the bundle cursor; coverage 1.0, zero unsupported (§15.3).
* No evidence -> explicit "unknown", zero claims, confidence 0 (never a guess).
* The answer is recorded as a shadow MediatorUtterance, NEVER user-visible.
* Replay over the same evidence is idempotent (same utterance, no dup event).
* observe_run drives the full shadow pipeline without presenting or blocking.
"""

from __future__ import annotations

from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.answer import (
    ANSWER,
    MODEL_ID,
    RELEASE_SHADOW,
    UNKNOWN_ANSWER,
    build_claims,
    compose_answer,
)
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.mediation.shadow import observe_run
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    MediatorUtteranceRow,
    RuntimeEventRow,
    RuntimeWaitStateRow,
)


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


def _fact(
    kind: str,
    run_id: str,
    *,
    seq: int,
    conv_id: str = "c1",
    branch_id: str | None = None,
    facts: dict | None = None,
) -> TraceFact:
    return TraceFact(
        kind=kind,
        run_id=run_id,
        conv_id=conv_id,
        branch_id=branch_id,
        turn_id=None,
        actor_id=None,
        phase="executing",
        status=None,
        summary=kind,
        facts=facts or {},
        source_refs=[
            {"type": "runtime_event", "id": f"evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}
        ],
        risk_tags=[],
        confidence=1.0,
        occurred_at="2026-11-13T00:00:00Z",
        runtime_seq=seq,
    )


# ── Pure claim builder (no DB) ───────────────────────────────────────


def test_build_claims_empty_is_unknown() -> None:
    assert build_claims([]) == []
    assert compose_answer([]) == UNKNOWN_ANSWER


def test_build_claims_counts_and_cites_frames() -> None:
    frames = [
        {"id": "f1", "kind": "run_started", "source_refs": [{"id": "e1"}]},
        {"id": "f2", "kind": "tool_failed", "source_refs": [{"id": "e2"}]},
        {"id": "f3", "kind": "tool_failed", "source_refs": [{"id": "e3"}]},
    ]
    claims = build_claims(frames)
    by_kind = {c.kind: c for c in claims}
    assert by_kind["tool_failed"].statement == "2 external call(s) failed."
    assert by_kind["tool_failed"].frame_ids == ["f2", "f3"]
    assert {r["id"] for r in by_kind["tool_failed"].source_refs} == {"e2", "e3"}
    assert all(c.frame_ids and c.source_refs for c in claims)  # every claim is grounded


# ── Grounded shadow answer over a real Run ───────────────────────────


async def test_shadow_answer_grounded_and_recorded(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, rid)
    assert ans is not None
    assert ans.claims  # the run produced evidence
    assert ans.coverage == 1.0
    assert ans.unsupported == 0
    assert ans.confidence == 1.0
    assert ans.content != UNKNOWN_ANSWER
    assert ans.release_action == RELEASE_SHADOW
    assert ans.model_id == MODEL_ID
    # persisted utterance is shadow-only, never user-visible
    row = await ANSWER.get_utterance(ans.utterance_id)
    assert row is not None
    assert row.release_action == RELEASE_SHADOW
    assert row.model_id == MODEL_ID
    assert row.kind == "progress_answer"
    assert row.evidence_bundle_id == ans.evidence_bundle_id
    assert await _count_events("mediation.utterance_recorded") == 1


async def test_shadow_answer_records_mediator_utterance_release_decision(fresh_db) -> None:
    """U5 (§17, §33.2): even the observe-only shadow answer passes the ReleaseGate
    so every mediator utterance carries a ReleaseDecision. The gate records the
    decision but the utterance stays shadow — NEVER user-visible (§15.5)."""
    from polynoia.governance.release import RELEASE_GATE

    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, rid)
    assert ans is not None
    assert ans.release_action == RELEASE_SHADOW

    decisions = await RELEASE_GATE.list_decisions(sess.conv_id, channel="mediator_utterance")
    assert len(decisions) == 1
    assert decisions[0]["action"] == "allow"
    # The gate decision does NOT promote the shadow utterance to user-visible.
    row = await ANSWER.get_utterance(ans.utterance_id)
    assert row.release_action == RELEASE_SHADOW


async def test_claims_supported_by_frozen_bundle(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, rid)
    bundle = await PROJECTOR.freeze_evidence(sess.id, rid)
    bundle_refs = {r["id"] for r in bundle.source_refs}
    for c in ans.claims:
        assert c.source_refs
        assert {r["id"] for r in c.source_refs} <= bundle_refs  # §15.3 grounding


async def test_no_evidence_yields_unknown(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    # No projection -> no frames -> honest "unknown", never a guess.
    ans = await ANSWER.answer(sess.id, rid)
    assert ans is not None
    assert ans.claims == []
    assert ans.content == UNKNOWN_ANSWER
    assert ans.confidence == 0.0
    assert ans.coverage == 1.0  # vacuously: no claim is unsupported
    assert ans.unsupported == 0
    assert ans.trace_cursor == 0


async def test_cursor_pins_claims_to_visible_frames(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, rid, trace_cursor=2)
    assert ans.trace_cursor == 2
    visible = await PROJECTOR.list_frames(rid, through_seq=2)
    visible_ids = {f["id"] for f in visible}
    assert visible_ids
    for c in ans.claims:
        assert set(c.frame_ids) <= visible_ids  # never cites a future frame (§15.3)


async def test_answer_replay_is_idempotent(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    a1 = await ANSWER.answer(sess.id, rid)
    n = await _count_events("mediation.utterance_recorded")
    a2 = await ANSWER.answer(sess.id, rid)
    assert a2.utterance_id == a1.utterance_id
    assert a2.prompt_hash == a1.prompt_hash
    assert await _count_events("mediation.utterance_recorded") == n  # no dup event
    async with db_module.SessionLocal() as s:
        count = await s.scalar(
            select(func.count(MediatorUtteranceRow.id)).where(
                MediatorUtteranceRow.session_id == sess.id
            )
        )
    assert count == 1


async def test_answer_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid)
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await ANSWER.answer(sess.id, rid) is None


# ── Synthetic evidence: exact claim grounding ────────────────────────


async def test_synthetic_facts_produce_grounded_claims(fresh_db) -> None:
    rid = "r-syn"
    sess = await _session(rid)
    facts = [
        _fact("run_started", rid, seq=1),
        _fact("effect_completed", rid, seq=2, facts={"effect_id": "e1"}),
        _fact("tool_failed", rid, seq=3, facts={"error_code": "E_X"}),
    ]
    await PROJECTOR.project(
        sess.id, facts, run_id=rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, rid)
    assert ans.coverage == 1.0 and ans.unsupported == 0
    kinds = {c.kind for c in ans.claims}
    assert {"run_started", "effect_completed", "tool_failed"} <= kinds


# ── Full shadow pipeline (observe_run) ───────────────────────────────


async def test_observe_run_full_pipeline_is_shadow_only(fresh_db) -> None:
    rid, _, _ = await _run()
    obs = await observe_run("c1", rid)
    assert obs is not None
    assert obs.projection is not None and obs.projection.decision == "allow"
    assert obs.answer is not None and obs.answer.release_action == RELEASE_SHADOW
    assert obs.detection is not None
    for c in obs.detection.checkpoints:
        assert c.status in ("detected", "suppressed")  # never presented in U4
    # Shadow observe never creates a blocking wait state (§15.5).
    async with db_module.SessionLocal() as s:
        waits = await s.scalar(select(func.count(RuntimeWaitStateRow.id)))
    assert waits == 0


async def test_observe_run_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await observe_run("c1", rid) is None
