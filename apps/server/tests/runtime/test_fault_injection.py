"""U3 fault-injection + concurrency tests (系统总体设计 §32.3, §32.4, §22.2-22.3).

Every Ledger operation commits atomically, so a kill at a critical fault point
leaves a well-defined durable state. These tests simulate the post-crash state at
each U3 kill point and assert it is safe / recoverable — never a blind guess:

* §32.3.3 Effect prepare 后、dispatch 前 → prepared, safe to re-dispatch, not a blocker;
* §32.3.4 请求送达后、receipt 前 → dispatched → unknown, NEVER auto-retried (INV-09);
* §32.3.5 Checkpoint prepare/commit 之间 → preparing is NOT recoverable (INV-07);
* §32.3.6 Wait 回答提交前后 → pending survives; a committed answer never re-answers (INV-13);
* §32.4 two workers race for a lease / duplicate resume / checkpoint vs unknown.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY, RecoveryScanner
from polynoia.runtime.wait_states import WAITS
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeRunRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


async def _run(conv: str = "c1", lane: str = "t-root") -> str:
    return await C.create_root_run(conv_id=conv, root_turn_id=lane)


async def _expire(rid: str, conv: str = "c1", worker: str = "dead"):
    return await LEASES.acquire(run_id=rid, conv_id=conv, worker_id=worker, ttl_seconds=0)


async def _checkpoint(rid: str, conv: str = "c1", **kw) -> str:
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, **kw)
    await CHECKPOINTS.commit(h.checkpoint_id)
    return h.checkpoint_id


async def _effect(rid: str, key: str = "k1", conv: str = "c1"):
    return await EFFECTS.prepare(
        run_id=rid,
        conv_id=conv,
        effect_kind="tool",
        target_system="mcp",
        operation="bash",
        idempotency_key=key,
    )


async def _get_run(rid: str) -> RuntimeRunRow:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        assert run is not None
        return run


# ── §32.3.3 kill after Effect prepare, before dispatch ──────────────────


async def test_crash_after_prepare_before_dispatch_is_safe(fresh_db) -> None:
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)  # prepared + committed; crash before dispatch
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    # The external call never happened, so a prepared Effect is NOT a blocker.
    assert d.outcome == "recovered"
    assert (await EFFECTS.get(eff.effect_id)).status == "prepared"


async def test_prepare_idempotency_survives_crash(fresh_db) -> None:
    rid = await _run()
    h1 = await _effect(rid, key="dup")  # crash here
    h2 = await _effect(rid, key="dup")  # resume re-prepares the same key
    assert h1.effect_id == h2.effect_id and h2.created is False
    assert len(await EFFECTS.list_for_run(rid)) == 1


# ── §32.3.4 kill after request delivered, before receipt ────────────────


async def test_crash_after_dispatch_before_receipt_becomes_unknown(fresh_db) -> None:
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)  # request sent; crash before receipt
    await _expire(rid)
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "unknown_effect"
    assert (await EFFECTS.get(eff.effect_id)).status == "unknown"


async def test_crash_window_never_auto_retries(fresh_db) -> None:
    """INV-09: lost contact must not be blindly re-dispatched during recovery."""
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await _expire(rid)

    async def _forbidden(*a, **k):
        raise AssertionError("recovery must never re-dispatch a lost-contact Effect")

    orig = EFFECTS.dispatch
    EFFECTS.dispatch = _forbidden  # type: ignore[method-assign]
    try:
        await RECOVERY.scan_once(now=_future())
    finally:
        EFFECTS.dispatch = orig  # type: ignore[method-assign]
    assert (await EFFECTS.get(eff.effect_id)).attempt == 1


async def test_crash_window_reconciles_with_evidence(fresh_db) -> None:
    async def _provider_query(effect):
        return "completed"  # provider confirms the request landed

    scanner = RecoveryScanner(reconcile_effect=_provider_query)
    rid = await _run()
    await _checkpoint(rid)
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await _expire(rid)
    d = (await scanner.scan_once(now=_future()))[0]
    assert d.outcome == "recovered"
    assert (await EFFECTS.get(eff.effect_id)).status == "completed"


# ── §32.3.5 kill between Checkpoint prepare and commit ──────────────────


async def test_crash_between_checkpoint_prepare_and_commit(fresh_db) -> None:
    """INV-07: a preparing checkpoint left by a crash is never a recovery point."""
    rid = await _run()
    await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")  # crash before commit
    await _expire(rid)
    assert await CHECKPOINTS.get_latest_committed(rid) is None
    d = (await RECOVERY.scan_once(now=_future()))[0]
    assert d.outcome == "unrecoverable" and d.reason == "no_committed_checkpoint"


async def test_checkpoint_commit_atomically_advances_head(fresh_db) -> None:
    """Commit writes status + Run head CAS in one transaction (no torn state)."""
    rid = await _run()
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")
    await CHECKPOINTS.commit(h.checkpoint_id)
    ckpt = await CHECKPOINTS.get(h.checkpoint_id)
    run = await _get_run(rid)
    assert ckpt.status == "committed" and ckpt.committed_at is not None
    assert run.last_checkpoint_id == h.checkpoint_id  # head advanced with the commit


# ── §32.3.6 kill before / after Wait answer commit ──────────────────────


async def test_crash_before_wait_answer_keeps_pending(fresh_db) -> None:
    rid = await _run()
    wid = await WAITS.create(
        run_id=rid,
        conv_id="c1",
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ask1",
    )
    # crash before the answer commits → the wait is still durably pending
    assert (await WAITS.get(wid)).status == "pending"
    assert (await _get_run(rid)).status == "waiting"


async def test_crash_after_wait_answer_never_reanswers(fresh_db) -> None:
    """INV-13: a committed answer is terminal; a replayed answer injects nothing."""
    rid = await _run()
    wid = await WAITS.create(
        run_id=rid,
        conv_id="c1",
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id="ask1",
    )
    first = await WAITS.resolve(wait_id=wid, response={"answer": "yes"})
    assert first.already_resolved is False
    replay = await WAITS.resolve(wait_id=wid, response={"answer": "different"})
    assert replay.already_resolved is True
    assert (await WAITS.get(wid)).response == {"answer": "yes"}  # original kept


# ── §32.4 concurrency ───────────────────────────────────────────────────


async def test_two_workers_race_for_lease(fresh_db) -> None:
    """INV-08: racing acquires produce distinct epochs; only the newest commits."""
    rid = await _run()
    g1, g2 = await asyncio.gather(
        LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A"),
        LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B"),
    )
    assert sorted([g1.epoch, g2.epoch]) == [1, 2]
    newest, stale = (g1, g2) if g1.epoch > g2.epoch else (g2, g1)
    assert await LEASES.validate(run_id=rid, fencing_token=newest.fencing_token) is True
    assert await LEASES.validate(run_id=rid, fencing_token=stale.fencing_token) is False


async def test_concurrent_checkpoint_commit_is_idempotent(fresh_db) -> None:
    rid = await _run()
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")
    before = (await _get_run(rid)).version
    r1, r2 = await asyncio.gather(
        CHECKPOINTS.commit(h.checkpoint_id), CHECKPOINTS.commit(h.checkpoint_id)
    )
    assert r1.status == "committed" and r2.status == "committed"
    assert (await _get_run(rid)).version == before + 1  # head CAS applied once
    committed = [
        e
        for e in await C.list_events(conv_id="c1")
        if e.event_type == "runtime.checkpoint_committed"
    ]
    assert len(committed) == 1


async def test_concurrent_recovery_fences_dead_worker(fresh_db) -> None:
    """Duplicate resume (§32.4): two scanners race; the dead worker stays fenced."""
    rid = await _run()
    await _checkpoint(rid)
    dead = await _expire(rid)
    s1, s2 = RecoveryScanner(worker_id="rec-1"), RecoveryScanner(worker_id="rec-2")
    d1, d2 = await asyncio.gather(s1.recover_run(rid), s2.recover_run(rid))
    assert d1.outcome == "recovered" and d2.outcome == "recovered"
    assert (await _get_run(rid)).status == "running"
    assert await LEASES.validate(run_id=rid, fencing_token=dead.fencing_token) is False
    lease = await LEASES.get(rid)
    assert lease.epoch > dead.epoch  # both acquires bumped past the dead epoch


async def test_checkpoint_commit_blocked_by_unknown_effect(fresh_db) -> None:
    """§32.4 checkpoint vs effect unknown: an unreconciled unknown blocks commit."""
    from polynoia.runtime.checkpoints import CheckpointConflictError

    rid = await _run()
    eff = await _effect(rid)
    await EFFECTS.dispatch(eff.effect_id)
    await EFFECTS.mark_unknown(eff.effect_id)
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id="c1")
    with pytest.raises(CheckpointConflictError):
        await CHECKPOINTS.commit(h.checkpoint_id)
    assert (await CHECKPOINTS.get(h.checkpoint_id)).status == "preparing"