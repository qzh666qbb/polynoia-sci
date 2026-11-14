"""U3 RuntimeLease + fencing tests (系统总体设计 §13.3, §11.3, INV-08).

Freeze the single-owner guarantee: acquiring bumps a monotonic epoch and mints a
fresh fencing token; a stale/expired/released token can neither renew nor advance
a branch head, and the rejection is atomic (no partial attempt/envelope persists).
U2 bypass commits (no token) stay unfenced.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.leases import LEASES, StaleFencingError, check_fencing
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeLeaseRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _run_with_branch(conv: str = "c1", lane: str = "t-root") -> tuple[str, str]:
    rid = await C.create_root_run(conv_id=conv, root_turn_id=lane)
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="w1", lane_key=lane)
    return rid, bid


async def _expire(run_id: str) -> None:
    """Deterministically simulate lease expiry (no sleep)."""
    async with db_module.SessionLocal() as session:
        lease = await session.scalar(
            select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
        )
        lease.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
        await session.commit()


async def test_acquire_bumps_epoch_and_mints_token(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    g1 = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    g2 = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    assert g1.epoch == 1 and g2.epoch == 2
    assert g1.fencing_token != g2.fencing_token
    run = await C.get_run(rid)
    assert run.lease_epoch == 2 and run.owner_worker_id == "B"
    # One lease row per run, updated in place.
    async with db_module.SessionLocal() as s:
        rows = (await s.scalars(select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == rid))).all()
    assert len(rows) == 1


async def test_old_worker_cannot_commit(fresh_db) -> None:
    """INV-08: a fenced-out token must not advance the branch head, atomically."""
    rid, bid = await _run_with_branch()
    ga = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    gb = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    with pytest.raises(StaleFencingError):
        await C.start_attempt(
            run_id=rid, branch_id=bid, conv_id="c1", turn_id="t1", agent_id="w1",
            fencing_token=ga.fencing_token,
        )
    # Rejection is atomic: no attempt, no envelope, head/version untouched.
    assert await C.get_attempt_by_turn("t1") is None
    branch = await C.get_branch(bid)
    assert branch.head_envelope_id is None and branch.version == 0
    # The current owner commits fine.
    await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id="c1", turn_id="t1", agent_id="w1",
        fencing_token=gb.fencing_token,
    )
    branch = await C.get_branch(bid)
    assert branch.head_envelope_id is not None and branch.version == 1


async def test_validate_current_vs_stale(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    ga = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    gb = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    assert await LEASES.validate(run_id=rid, fencing_token=gb.fencing_token) is True
    assert await LEASES.validate(run_id=rid, fencing_token=ga.fencing_token) is False
    assert await LEASES.validate(run_id=rid, fencing_token="bogus") is False


async def test_renew_extends_only_current_owner(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    ga = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    gb = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="B")
    assert await LEASES.renew(run_id=rid, fencing_token=ga.fencing_token) is False
    assert await LEASES.renew(run_id=rid, fencing_token=gb.fencing_token) is True
    lease = await LEASES.get(rid)
    assert lease.renewed_at is not None


async def test_expired_lease_cannot_renew_or_commit(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    g = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    await _expire(rid)
    assert await LEASES.validate(run_id=rid, fencing_token=g.fencing_token) is False
    assert await LEASES.renew(run_id=rid, fencing_token=g.fencing_token) is False
    with pytest.raises(StaleFencingError):
        await C.start_attempt(
            run_id=rid, branch_id=bid, conv_id="c1", turn_id="t1", agent_id="w1",
            fencing_token=g.fencing_token,
        )


async def test_release_fences_token(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    g = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    assert await LEASES.release(run_id=rid, fencing_token=g.fencing_token) is True
    assert await LEASES.validate(run_id=rid, fencing_token=g.fencing_token) is False
    lease = await LEASES.get(rid)
    assert lease.status == "released" and lease.released_at is not None


async def test_list_expired_for_recovery(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    assert await LEASES.list_expired() == []
    await _expire(rid)
    expired = await LEASES.list_expired()
    assert [lease.run_id for lease in expired] == [rid]


async def test_no_token_commit_stays_unfenced(fresh_db) -> None:
    """U2 compat: a bypass commit with no token is unaffected by a live lease."""
    rid, bid = await _run_with_branch()
    await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="t1", agent_id="w1")
    assert await C.get_attempt_by_turn("t1") is not None


async def test_check_fencing_in_session(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    g = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    async with db_module.SessionLocal() as s:
        assert await check_fencing(s, rid, g.fencing_token) is True
        assert await check_fencing(s, rid, "stale") is False
        assert await check_fencing(s, "unknown-run", g.fencing_token) is False


async def test_lease_events_emitted(fresh_db) -> None:
    rid, _ = await _run_with_branch()
    g = await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")
    await LEASES.renew(run_id=rid, fencing_token=g.fencing_token)
    await LEASES.release(run_id=rid, fencing_token=g.fencing_token)
    events = await C.list_events(conv_id="c1")
    types = [e.event_type for e in events]
    assert "runtime.lease_acquired" in types
    assert "runtime.lease_renewed" in types
    assert "runtime.lease_released" in types
    acq = next(e for e in events if e.event_type == "runtime.lease_acquired")
    assert acq.payload["epoch"] == 1 and acq.payload["fencing_token"] == g.fencing_token