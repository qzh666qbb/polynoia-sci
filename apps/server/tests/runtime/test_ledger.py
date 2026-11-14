"""U2 Runtime Coordinator + EventStore tests (系统总体设计 §11, §19, §32.1).

Freeze the minimal ledger mechanics: root Run lineage, idempotent Branch/Attempt,
retry-as-new-attempt, canonical envelope hashing, monotonic per-aggregate + total
global ordering, atomic event+outbox, unknown-event recordability and terminal
Run immutability.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.coordinator import EventStore
from polynoia.runtime.events import REGISTRY, EventEnvelope, payload_hash
from polynoia.storage import db as db_module
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine
from polynoia.storage.models import RuntimeEventRow, RuntimeOutboxRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _root(conv: str = "c1", turn: str = "turn-root") -> str:
    return await C.create_root_run(
        conv_id=conv, root_turn_id=turn, trigger_message_id="m1"
    )


async def test_root_run_lineage_and_idempotency(fresh_db) -> None:
    rid = await _root()
    run = await C.get_run(rid)
    assert run is not None
    assert run.root_run_id == rid  # §7.3.2
    assert run.parent_run_id is None
    assert run.trigger_message_id == "m1"
    # Re-observing the same user goal is idempotent.
    assert await _root() == rid
    assert len(await C.list_runs("c1")) == 1


async def test_child_run_shares_stable_root_lineage(fresh_db) -> None:
    root = await _root()
    child = await C.create_root_run(
        conv_id="c1",
        root_turn_id="turn-continue",
        parent_run_id=root,
        continuation_reason="auto_continue",
    )
    crow = await C.get_run(child)
    assert crow is not None
    assert crow.root_run_id == root  # stable lineage (§7.3.4)
    assert crow.parent_run_id == root
    assert crow.id != root


async def test_branch_idempotent_per_lane(fresh_db) -> None:
    rid = await _root()
    b1 = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    b1again = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    b2 = await C.create_branch(
        run_id=rid, conv_id="c1", agent_id="w1", lane_key="turn-w1", task_id="t1", parent_branch_id=b1
    )
    assert b1 == b1again
    assert b2 != b1
    assert len(await C.list_branches(rid)) == 2
    worker = await C.get_branch(b2)
    assert worker.task_id == "t1" and worker.parent_branch_id == b1


async def test_retry_creates_new_attempt_on_same_branch(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="w1", lane_key="turn-w1")
    a1 = await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-w1", agent_id="w1"
    )
    await C.finish_attempt(turn_id="turn-w1", status="failed")
    a2 = await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-w1-retry", agent_id="w1",
        attempt_no=2, retry_of_turn_id="turn-w1",
    )
    assert a1 != a2
    old = await C.get_attempt_by_turn("turn-w1")
    new = await C.get_attempt_by_turn("turn-w1-retry")
    assert old.status == "failed"  # old attempt preserved (§7.3.6)
    assert new.attempt_no == 2 and new.branch_id == bid
    assert new.retry_of_turn_id == "turn-w1"
    assert len(await C.list_attempts(rid)) == 2


async def test_envelope_hash_canonical_and_seq_monotonic(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    await C.finish_attempt(turn_id="turn-root", status="completed", end_commit_sha="b" * 40)
    envs = await C.list_envelopes(bid)
    assert [e.seq for e in envs] == [1, 2]
    assert all(e.envelope_hash.startswith("sha256:") for e in envs)
    # hash is the canonical hash of the body
    assert envs[0].envelope_hash == payload_hash(envs[0].body)
    # parent linkage chains the envelopes
    assert envs[1].parent_envelope_id == envs[0].id
    # reference-only: no large content fields
    assert set(envs[0].body) == {
        "identity", "lineage", "governance", "context", "workspace", "execution", "integrity"
    }


async def test_event_and_outbox_atomic_and_equal(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    await C.finish_attempt(turn_id="turn-root", status="completed")
    async with db_module.SessionLocal() as s:
        ne = await s.scalar(select(func.count(RuntimeEventRow.id)))
        no = await s.scalar(select(func.count(RuntimeOutboxRow.id)))
        # every event has exactly one committed outbox row (§22.1.7)
        joined = await s.scalar(
            select(func.count(RuntimeEventRow.id)).join(
                RuntimeOutboxRow, RuntimeOutboxRow.event_id == RuntimeEventRow.id
            )
        )
    assert ne == no == joined
    assert ne > 0


async def test_global_seq_total_order_and_aggregate_seq_monotonic(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    await C.finish_attempt(turn_id="turn-root", status="completed")
    events = await C.list_events(conv_id="c1")
    globals_ = [e.global_seq for e in events]
    assert globals_ == sorted(set(globals_))  # strict total order, no dupes
    run_events = [e for e in events if e.aggregate_id == rid]
    assert [e.aggregate_seq for e in run_events] == list(range(1, len(run_events) + 1))


async def test_unknown_event_is_recordable(fresh_db) -> None:
    rid = await _root()
    assert not REGISTRY.is_known("runtime.some_future_event")
    async with db_module.SessionLocal() as s:
        row = await EventStore().append(
            s,
            EventEnvelope(
                event_type="runtime.some_future_event",
                aggregate_type="runtime_run",
                aggregate_id=rid,
                aggregate_seq=0,
                actor_principal_id="principal_local_you",
                payload={"novel": 1},
                idempotency_key="future-1",
            ),
            conv_id="c1",
        )
        await s.commit()
    assert row.event_type == "runtime.some_future_event"
    assert row.payload == {"novel": 1}


async def test_idempotency_key_dedups_event(fresh_db) -> None:
    rid = await _root()
    store = EventStore()
    for _ in range(2):
        async with db_module.SessionLocal() as s:
            await store.append(
                s,
                EventEnvelope(
                    event_type="runtime.run_started",
                    aggregate_type="runtime_run",
                    aggregate_id=rid,
                    aggregate_seq=0,
                    actor_principal_id="principal_local_you",
                    payload={"run_id": rid},
                    idempotency_key="dup-key",
                ),
                conv_id="c1",
            )
            await s.commit()
    async with db_module.SessionLocal() as s:
        n = await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(
                RuntimeEventRow.idempotency_key == "dup-key"
            )
        )
    assert n == 1


async def test_terminal_run_never_returns_to_running(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    await C.finish_attempt(turn_id="turn-root", status="completed")
    assert (await C.get_run(rid)).status == "completed"
    # A late attempt on the terminal Run must not resurrect it (§11.4).
    await C.start_attempt(
        run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-late", agent_id="orch"
    )
    assert (await C.get_run(rid)).status == "completed"


async def test_finish_attempt_idempotent_and_unknown_noop(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    await C.finish_attempt(turn_id="turn-root", status="completed", end_commit_sha="b" * 40)
    n_before = len(await C.list_events(aggregate_id=rid))
    await C.finish_attempt(turn_id="turn-root", status="completed")  # re-observe
    assert len(await C.list_events(aggregate_id=rid)) == n_before
    # finishing a turn that was never ledgered is a safe no-op
    await C.finish_attempt(turn_id="turn-ghost", status="failed")
    assert await C.get_attempt_by_turn("turn-ghost") is None


async def test_branch_head_cas_advances(fresh_db) -> None:
    rid = await _root()
    bid = await C.create_branch(run_id=rid, conv_id="c1", agent_id="orch", lane_key="turn-root")
    await C.start_attempt(run_id=rid, branch_id=bid, conv_id="c1", turn_id="turn-root", agent_id="orch")
    b_mid = await C.get_branch(bid)
    await C.finish_attempt(turn_id="turn-root", status="completed")
    b_end = await C.get_branch(bid)
    assert b_end.version > b_mid.version
    assert b_end.head_envelope_id != b_mid.head_envelope_id
    envs = await C.list_envelopes(bid)
    assert b_end.head_envelope_id == envs[-1].id