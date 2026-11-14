"""U3 durable WaitState tests (系统总体设计 §12, INV-13, INV-14).

Freeze the single authoritative blocking wait: a pending wait is reconstructable
from the ledger alone (survives restart), an answer atomically CASes it terminal
and resumes the run, a terminal wait never re-answers (INV-13), concurrent answers
inject at most once (INV-14), and version/lease/expiry are honored.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.leases import LEASES
from polynoia.runtime.wait_states import WAITS, WaitConflictError, WaitStateManager
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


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


async def _open_wait(rid: str, bid: str, *, source: str = "ask-1", **kw) -> str:
    return await WAITS.create(
        run_id=rid,
        conv_id="c1",
        branch_id=bid,
        wait_kind="ask_user",
        source_object_type="ask_form",
        source_object_id=source,
        payload={"question": "proceed?"},
        **kw,
    )


async def test_create_marks_run_and_branch_waiting(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    assert wid.startswith("wait_")
    assert (await C.get_run(rid)).status == "waiting"
    assert (await C.get_branch(bid)).status == "waiting"
    wait = await WAITS.get(wid)
    assert wait.status == "pending" and wait.version == 0
    assert wait.payload == {"question": "proceed?"}


async def test_create_idempotent_per_source(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    w1 = await _open_wait(rid, bid, source="ask-dup")
    w2 = await _open_wait(rid, bid, source="ask-dup")
    assert w1 == w2
    assert len(await WAITS.list_for_run(rid)) == 1


async def test_waiting_input_survives_restart(fresh_db) -> None:
    """U3 exit condition: a pending wait is rebuildable from the ledger alone.

    A brand-new manager (no shared in-memory registry) must find the pending wait
    with its payload intact and be able to answer it — proving no process-local
    state is required to resume after a restart (§12.4).
    """
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid, source="ask-restart")

    reborn = WaitStateManager()  # simulate a fresh process
    pending = await reborn.list_pending("c1")
    assert [w.id for w in pending] == [wid]
    assert pending[0].payload == {"question": "proceed?"}
    assert (await C.get_run(rid)).status == "waiting"

    result = await reborn.resolve(wait_id=wid, response={"answer": "yes"})
    assert result.status == "answered" and not result.already_resolved
    assert (await C.get_run(rid)).status == "running"


async def test_answer_resolves_and_resumes(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    result = await WAITS.resolve(wait_id=wid, response={"answer": "go"})
    assert result.status == "answered" and not result.already_resolved
    assert result.response == {"answer": "go"}
    wait = await WAITS.get(wid)
    assert wait.status == "answered" and wait.version == 1 and wait.resolved_at is not None
    assert (await C.get_run(rid)).status == "running"
    assert (await C.get_branch(bid)).status == "active"


async def test_terminal_wait_never_reanswers(fresh_db) -> None:
    """INV-13: a repeated answer returns the FIRST result, never overwrites."""
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    await WAITS.resolve(wait_id=wid, response={"answer": "first"})
    again = await WAITS.resolve(wait_id=wid, response={"answer": "second"})
    assert again.already_resolved is True
    assert again.response == {"answer": "first"}
    wait = await WAITS.get(wid)
    assert wait.response == {"answer": "first"} and wait.version == 1
    resolved = [
        e for e in await C.list_events(conv_id="c1") if e.event_type == "runtime.wait_resolved"
    ]
    assert len(resolved) == 1


async def test_concurrent_answer_injects_once(fresh_db) -> None:
    """INV-14: racing answers resolve exactly once; the loser replays the winner."""
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    results = await asyncio.gather(
        WAITS.resolve(wait_id=wid, response={"answer": "yes"}),
        WAITS.resolve(wait_id=wid, response={"answer": "yes"}),
    )
    fresh = [r for r in results if not r.already_resolved]
    assert len(fresh) == 1
    assert all(r.response == {"answer": "yes"} for r in results)
    assert (await WAITS.get(wid)).version == 1
    resolved = [
        e for e in await C.list_events(conv_id="c1") if e.event_type == "runtime.wait_resolved"
    ]
    assert len(resolved) == 1


async def test_resolve_version_conflict(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    with pytest.raises(WaitConflictError):
        await WAITS.resolve(wait_id=wid, expected_version=99)
    assert (await WAITS.get(wid)).status == "pending"  # conflict left it untouched
    ok = await WAITS.resolve(wait_id=wid, expected_version=0)
    assert ok.status == "answered"


async def test_resolve_lease_epoch_conflict(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid, expected_lease_epoch=0)
    await LEASES.acquire(run_id=rid, conv_id="c1", worker_id="A")  # epoch 0 -> 1
    with pytest.raises(WaitConflictError):
        await WAITS.resolve(wait_id=wid)
    assert (await WAITS.get(wid)).status == "pending"


async def test_expired_wait_cannot_answer(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    past = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
    wid = await _open_wait(rid, bid, expires_at=past)
    result = await WAITS.resolve(wait_id=wid, response={"answer": "late"})
    assert result.status == "expired"  # durable terminal, not an answer
    wait = await WAITS.get(wid)
    assert wait.status == "expired" and wait.response == {}
    # A later answer replays the expired terminal result (INV-13).
    late = await WAITS.resolve(wait_id=wid, response={"answer": "later"})
    assert late.already_resolved and late.status == "expired"


async def test_dismiss_and_cancel_are_terminal(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    w_dismiss = await _open_wait(rid, bid, source="ask-d")
    w_cancel = await _open_wait(rid, bid, source="ask-c")
    assert (await WAITS.dismiss(wait_id=w_dismiss)).status == "dismissed"
    assert (await WAITS.cancel(wait_id=w_cancel)).status == "canceled"
    # Both terminal → idempotent replay.
    assert (await WAITS.dismiss(wait_id=w_dismiss)).already_resolved
    assert (await WAITS.cancel(wait_id=w_cancel)).already_resolved


async def test_invalid_status_rejected(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    with pytest.raises(ValueError):
        await WAITS.resolve(wait_id=wid, status="pending")  # not a terminal state


async def test_unknown_wait_raises(fresh_db) -> None:
    with pytest.raises(ValueError):
        await WAITS.resolve(wait_id="wait_missing")


async def test_wait_events_emitted(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    wid = await _open_wait(rid, bid)
    await WAITS.resolve(wait_id=wid, response={"answer": "ok"})
    events = await C.list_events(conv_id="c1")
    types = [e.event_type for e in events]
    assert "runtime.wait_created" in types
    assert "runtime.wait_resolved" in types
    created = next(e for e in events if e.event_type == "runtime.wait_created")
    assert created.payload["wait_id"] == wid and created.payload["wait_kind"] == "ask_user"
    resolved = next(e for e in events if e.event_type == "runtime.wait_resolved")
    assert resolved.payload["status"] == "answered"


async def test_list_pending_and_for_run(fresh_db) -> None:
    rid, bid = await _run_with_branch()
    w1 = await _open_wait(rid, bid, source="ask-a")
    w2 = await _open_wait(rid, bid, source="ask-b")
    await WAITS.resolve(wait_id=w1, response={"answer": "done"})
    pending = await WAITS.list_pending("c1")
    assert [w.id for w in pending] == [w2]
    answered = await WAITS.list_for_run(rid, status="answered")
    assert [w.id for w in answered] == [w1]
    assert len(await WAITS.list_for_run(rid)) == 2