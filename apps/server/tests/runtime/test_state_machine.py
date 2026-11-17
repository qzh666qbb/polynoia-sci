"""LingFrame P0-3: declarative state machines + transition ring + intent lock.

Freezes the four-state CAS classifier (OK / IDEMPOTENT / ILLEGAL / CONFLICT), the
bounded transition history ring, and the cross-validation wiring into the
coordinator / recovery authoritative write side. The headline invariant: a cancel
intent (``cancelling``) is physically locked to ``cancelled`` only, so neither a
recovery success nor a late fact-improvement can overwrite it — while every legal
business flow is unchanged (the recorder still never gates business).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY
from polynoia.runtime.state_machine import (
    ATTEMPT_TRANSITIONS,
    BRANCH_TRANSITIONS,
    RUN_TRANSITIONS,
    TRANSITION_RING,
    TransitionOutcome,
    TransitionRecord,
    TransitionRing,
    classify_transition,
    suppresses_recovery,
    table_for,
)
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    TRANSITION_RING.clear()
    yield
    TRANSITION_RING.clear()


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


# ── pure classifier: four states ──────────────────────────────────────


def test_ok_legal_edge() -> None:
    assert classify_transition(RUN_TRANSITIONS, "created", "running") is TransitionOutcome.OK
    assert classify_transition(RUN_TRANSITIONS, "running", "completed") is TransitionOutcome.OK
    assert classify_transition(BRANCH_TRANSITIONS, "active", "waiting") is TransitionOutcome.OK
    assert classify_transition(ATTEMPT_TRANSITIONS, "running", "failed") is TransitionOutcome.OK


def test_idempotent_same_state() -> None:
    assert classify_transition(RUN_TRANSITIONS, "running", "running") is TransitionOutcome.IDEMPOTENT
    # even a terminal state re-observed is idempotent, not illegal
    assert classify_transition(RUN_TRANSITIONS, "completed", "completed") is TransitionOutcome.IDEMPOTENT


def test_illegal_forbidden_edge() -> None:
    # terminal Run never resurrects
    assert classify_transition(RUN_TRANSITIONS, "completed", "running") is TransitionOutcome.ILLEGAL
    assert classify_transition(RUN_TRANSITIONS, "cancelled", "running") is TransitionOutcome.ILLEGAL
    # unknown target / unknown current
    assert classify_transition(RUN_TRANSITIONS, "running", "bogus") is TransitionOutcome.ILLEGAL
    assert classify_transition(RUN_TRANSITIONS, "bogus", "running") is TransitionOutcome.ILLEGAL


def test_conflict_optimistic_version_mismatch() -> None:
    assert classify_transition(
        RUN_TRANSITIONS, "running", "cancelling", expected_version=3, actual_version=5
    ) is TransitionOutcome.CONFLICT
    # matching version → OK
    assert classify_transition(
        RUN_TRANSITIONS, "running", "cancelling", expected_version=5, actual_version=5
    ) is TransitionOutcome.OK
    # idempotent wins over a version mismatch (a re-observed signal is a no-op)
    assert classify_transition(
        RUN_TRANSITIONS, "cancelling", "cancelling", expected_version=3, actual_version=5
    ) is TransitionOutcome.IDEMPOTENT


# ── intent lock: cancelling only -> cancelled ─────────────────────────


def test_cancel_intent_is_locked_to_cancelled() -> None:
    assert RUN_TRANSITIONS["cancelling"] == frozenset({"cancelled"})
    assert classify_transition(RUN_TRANSITIONS, "cancelling", "cancelled") is TransitionOutcome.OK
    # recovery success / fact improvement / re-recovering are all suppressed
    for target in ("running", "waiting", "recovering", "completed", "failed", "superseded"):
        assert classify_transition(RUN_TRANSITIONS, "cancelling", target) is TransitionOutcome.ILLEGAL


def test_cancel_intent_reachable_from_live_states() -> None:
    for src in ("created", "queued", "running", "waiting", "recovering"):
        assert classify_transition(RUN_TRANSITIONS, src, "cancelling") is TransitionOutcome.OK
    # but not from a terminal state
    for src in ("completed", "failed", "cancelled", "superseded"):
        assert classify_transition(RUN_TRANSITIONS, src, "cancelling") is TransitionOutcome.ILLEGAL


def test_suppresses_recovery_only_for_cancel_intent() -> None:
    assert suppresses_recovery("cancelling") is True
    for s in ("created", "running", "waiting", "recovering", "completed", "cancelled"):
        assert suppresses_recovery(s) is False


def test_recovering_is_owned_by_recovery_not_locked() -> None:
    # recovering -> running/waiting/failed is the recovery coordinator's own outcome
    for target in ("running", "waiting", "failed", "cancelling"):
        assert classify_transition(RUN_TRANSITIONS, "recovering", target) is TransitionOutcome.OK


# ── branch re-activation + attempt immutability ───────────────────────


def test_branch_reactivates_on_retry_but_merged_detached_terminal() -> None:
    for src in ("completed", "failed", "cancelled", "waiting"):
        assert classify_transition(BRANCH_TRANSITIONS, src, "active") is TransitionOutcome.OK
    # already-active re-activation is idempotent
    assert classify_transition(BRANCH_TRANSITIONS, "active", "active") is TransitionOutcome.IDEMPOTENT
    for src in ("merged", "detached"):
        assert classify_transition(BRANCH_TRANSITIONS, src, "active") is TransitionOutcome.ILLEGAL


def test_attempt_terminal_is_immutable() -> None:
    for src in ("completed", "failed", "cancelled"):
        assert classify_transition(ATTEMPT_TRANSITIONS, src, "running") is TransitionOutcome.ILLEGAL
        assert ATTEMPT_TRANSITIONS[src] == frozenset()


def test_table_for_unknown_aggregate_raises() -> None:
    assert table_for("runtime_run") is RUN_TRANSITIONS
    with pytest.raises(KeyError):
        table_for("runtime_unknown")


# ── bounded transition ring ───────────────────────────────────────────


def _rec(i: int, agg: str = "a1") -> TransitionRecord:
    return TransitionRecord(
        aggregate_type="runtime_run", aggregate_id=agg, from_status="running",
        to_status=f"s{i}", outcome="ok", reason=None, version=i,
    )


def test_ring_evicts_oldest_at_capacity() -> None:
    ring = TransitionRing(capacity=4)
    for i in range(10):
        ring.record(_rec(i))
    assert len(ring) == 4
    hist = ring.history()
    # newest first, only the last 4 survive
    assert [r.to_status for r in hist] == ["s9", "s8", "s7", "s6"]


def test_ring_history_filters_by_aggregate_and_limit() -> None:
    ring = TransitionRing(capacity=64)
    ring.record(_rec(1, agg="a1"))
    ring.record(_rec(2, agg="a2"))
    ring.record(_rec(3, agg="a1"))
    assert [r.version for r in ring.history("a1")] == [3, 1]
    assert [r.version for r in ring.history("a2")] == [2]
    assert [r.version for r in ring.history(limit=2)] == [3, 2]
    assert ring.history("missing") == []


def test_ring_clear_and_to_dict() -> None:
    ring = TransitionRing(capacity=8)
    ring.record(_rec(1))
    assert len(ring) == 1
    d = ring.history()[0].to_dict()
    assert d["aggregate_id"] == "a1" and d["outcome"] == "ok" and d["to_status"] == "s1"
    assert set(d) == {
        "aggregate_type", "aggregate_id", "from_status", "to_status",
        "outcome", "reason", "version", "at",
    }
    ring.clear()
    assert len(ring) == 0


def test_ring_capacity_floor_is_one() -> None:
    ring = TransitionRing(capacity=0)
    assert ring.capacity == 1
    ring.record(_rec(1))
    ring.record(_rec(2))
    assert len(ring) == 1


# ── coordinator integration: transitions emit facts + record ring ─────


async def _root(conv: str = "c1", turn: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=turn)


async def _start(rid: str, bid: str, turn: str, conv: str = "c1") -> str:
    return await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id=conv, turn_id=turn, agent_id="w1"
    )


async def test_lifecycle_emits_state_transition_facts(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    await C.finish_attempt(turn_id="t-root", status="completed")
    events = await C.list_events(conv_id="c1")
    transitions = [e for e in events if e.event_type == "runtime.state_transition"]
    assert transitions, "status writes must emit state_transition facts"
    # the run reached running then completed via OK transitions
    run_trans = [e.payload for e in transitions if e.aggregate_id == rid]
    pairs = {(p["from_status"], p["to_status"], p["outcome"]) for p in run_trans}
    assert ("created", "running", "ok") in pairs
    assert ("running", "completed", "ok") in pairs
    # ring captured the same history
    ring_pairs = {(r.from_status, r.to_status) for r in C.transition_history(rid)}
    assert ("created", "running") in ring_pairs
    assert ("running", "completed") in ring_pairs


async def test_state_transition_event_registered(fresh_db) -> None:
    from polynoia.runtime.events import REGISTRY

    assert REGISTRY.is_known("runtime.state_transition")


# ── cancel intent methods ─────────────────────────────────────────────


async def test_request_then_confirm_cancel(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    assert await C.request_cancel(rid, reason="user_cancel") is TransitionOutcome.OK
    run = await C.get_run(rid)
    assert run.status == "cancelling" and run.outcome is None
    assert await C.confirm_cancel(rid) is TransitionOutcome.OK
    run = await C.get_run(rid)
    assert run.status == "cancelled" and run.outcome == "cancelled"
    assert run.finished_at is not None


async def test_request_cancel_idempotent(fresh_db) -> None:
    rid = await _root()
    assert await C.request_cancel(rid) is TransitionOutcome.OK
    assert await C.request_cancel(rid) is TransitionOutcome.IDEMPOTENT
    assert (await C.get_run(rid)).status == "cancelling"


async def test_request_cancel_stale_version_conflicts(fresh_db) -> None:
    rid = await _root()
    run = await C.get_run(rid)
    stale = run.version + 99
    assert await C.request_cancel(rid, expected_version=stale) is TransitionOutcome.CONFLICT
    assert (await C.get_run(rid)).status == "created"  # not forced
    assert await C.request_cancel(rid, expected_version=run.version) is TransitionOutcome.OK
    assert (await C.get_run(rid)).status == "cancelling"


async def test_confirm_cancel_only_from_intent(fresh_db) -> None:
    rid = await _root()
    # confirming a cancel that was never requested is suppressed
    assert await C.confirm_cancel(rid) is TransitionOutcome.ILLEGAL
    assert (await C.get_run(rid)).status == "created"


async def test_cancel_unknown_run_is_illegal(fresh_db) -> None:
    assert await C.request_cancel("run_ghost") is TransitionOutcome.ILLEGAL
    assert await C.confirm_cancel("run_ghost") is TransitionOutcome.ILLEGAL


async def test_late_attempt_cannot_resurrect_cancelling_run(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    await C.request_cancel(rid)
    # a late attempt signal arrives after the cancel intent
    await _start(rid, bid, "t-late")
    run = await C.get_run(rid)
    assert run.status == "cancelling"  # intent physically suppresses running
    illegal = [
        e for e in await C.list_events(aggregate_id=rid)
        if e.event_type == "runtime.state_transition" and e.payload["outcome"] == "illegal"
    ]
    assert any(e.payload["to_status"] == "running" for e in illegal)


async def test_finish_heuristic_cannot_overwrite_cancel_intent(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    await C.request_cancel(rid)
    await C.finish_attempt(turn_id="t-root", status="completed")
    run = await C.get_run(rid)
    assert run.status == "cancelling" and run.outcome is None
    # the attempt itself still terminalizes (a fact), only the Run intent is locked
    assert (await C.get_attempt_by_turn("t-root")).status == "completed"


# ── recovery respects the cancel intent ───────────────────────────────


async def _expire(rid: str, conv: str = "c1"):
    return await LEASES.acquire(run_id=rid, conv_id=conv, worker_id="dead", ttl_seconds=0)


async def _checkpoint(rid: str, conv: str = "c1") -> str:
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv)
    await CHECKPOINTS.commit(h.checkpoint_id)
    return h.checkpoint_id


async def test_recovery_skips_cancelling_run(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    await _checkpoint(rid)
    await _expire(rid)
    await C.request_cancel(rid)
    decisions = await RECOVERY.scan_once(now=_future())
    assert len(decisions) == 1
    assert decisions[0].outcome == "skipped"
    assert decisions[0].reason == "run_cancel_intent"
    assert (await C.get_run(rid)).status == "cancelling"


async def test_recovery_finalize_suppressed_by_cancel_intent(fresh_db) -> None:
    # White-box: even if recovery proceeded past the early bail, the _finalize
    # write is physically suppressed once a cancel intent takes over the Run.
    rid = await _root()
    run = await C.get_run(rid)
    await RECOVERY._mark_recovering(run, reason="lease_expired")
    assert (await C.get_run(rid)).status == "recovering"
    await C.request_cancel(rid)  # recovering -> cancelling is legal
    assert (await C.get_run(rid)).status == "cancelling"
    await RECOVERY._finalize(
        run, outcome="recovered", reason=None,
        checkpoint_id="ckpt_x", new_epoch=2, resume_status="running",
    )
    run = await C.get_run(rid)
    assert run.status == "cancelling"  # recovery success did NOT overwrite the intent
    assert run.outcome is None


async def test_recovery_still_recovers_a_normal_run(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="t-root")
    await _start(rid, bid, "t-root")
    await _checkpoint(rid)
    await _expire(rid)
    decisions = await RECOVERY.scan_once(now=_future())
    assert decisions[0].outcome == "recovered"
    assert (await C.get_run(rid)).status == "running"
