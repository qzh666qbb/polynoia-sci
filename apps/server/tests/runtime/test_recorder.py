"""U2 bypass recorder tests (系统总体设计 §30 U2: 旁路记录不改变业务行为).

Prove the legacy→ledger mapping (root Run / Branch / Attempt), that the bypass
never changes or breaks the legacy facts, that the kill switch no-ops it, and
that placement is resolved from the ledger (restart-safe), not memory.
"""

from __future__ import annotations

import pytest

from polynoia.runtime import recorder
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.coordinator import RuntimeCoordinator
from polynoia.settings import settings
from polynoia.storage import repo as r
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _replay_dispatch(conv: str = "c1") -> str:
    """Replay the exact signal order ws_conv emits for a dispatched burst."""
    root_turn = "turn-root"
    await r.record_conversation_event(
        conv_id=conv, event_type="user/message", turn_id=root_turn, actor_id="you",
        message_id="m-user", payload={"members": ["orch", "w1"]},
    )
    await r.create_polynoia_turn(
        turn_id=root_turn, conv_id=conv, agent_id="orch", input_json={"is_dispatcher": True},
        user_message_id="m-user", start_commit_sha="a" * 40,
    )
    await r.record_conversation_event(
        conv_id=conv, event_type="task/dispatched", turn_id=root_turn, actor_id="orch",
        task_id="t1", payload={"agent_id": "w1", "worker_turn_id": "turn-w1"},
    )
    await r.create_polynoia_turn(
        turn_id="turn-w1", conv_id=conv, agent_id="w1", input_json={}, parent_turn_id=root_turn,
        start_commit_sha="a" * 40,
    )
    await r.finish_polynoia_turn("turn-w1", status="completed", end_commit_sha="b" * 40)
    await r.finish_polynoia_turn(root_turn, status="completed", end_commit_sha="c" * 40)
    return root_turn


async def test_full_dispatch_replay_builds_lineage(fresh_db) -> None:
    await _replay_dispatch()
    runs = await C.list_runs("c1")
    assert len(runs) == 1
    run = runs[0]
    assert run.root_run_id == run.id and run.status == "completed"
    assert run.trigger_message_id == "m-user"
    branches = await C.list_branches(run.id)
    assert {b.agent_id for b in branches} == {"orch", "w1"}
    worker = next(b for b in branches if b.agent_id == "w1")
    assert worker.task_id == "t1" and worker.lane_key == "turn-w1"
    attempts = await C.list_attempts(run.id)
    assert {a.turn_id for a in attempts} == {"turn-root", "turn-w1"}
    assert all(a.status == "completed" for a in attempts)


async def test_legacy_facts_unchanged_by_bypass(fresh_db) -> None:
    await _replay_dispatch()
    # The authoritative legacy stream is exactly what it always was.
    events = await r.list_conversation_events("c1")
    assert [e.event_type for e in events] == ["user/message", "task/dispatched"]
    assert [e.seq for e in events] == [1, 2]
    orch = await r.get_polynoia_turn("turn-root")
    worker = await r.get_polynoia_turn("turn-w1")
    assert orch.status == "completed" and orch.end_commit_sha == "c" * 40
    assert worker.status == "completed" and worker.end_commit_sha == "b" * 40
    assert worker.parent_turn_id == "turn-root"


async def test_recorder_exception_does_not_break_legacy(fresh_db, monkeypatch) -> None:
    async def boom(**kwargs):
        raise RuntimeError("ledger exploded")

    monkeypatch.setattr(C, "create_root_run", boom)
    # The legacy write must still commit and return its canonical dict.
    result = await r.record_conversation_event(
        conv_id="c1", event_type="user/message", turn_id="turn-x", actor_id="you", message_id="m-x"
    )
    assert result["event_type"] == "user/message" and result["seq"] == 1
    assert await C.list_runs("c1") == []  # ledger failed, business unaffected


async def test_kill_switch_disables_ledger(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_ledger_enabled", False)
    await _replay_dispatch()
    assert await C.list_runs("c1") == []
    # legacy still fully recorded
    assert (await r.get_polynoia_turn("turn-root")).status == "completed"
    assert len(await r.list_conversation_events("c1")) == 2


async def test_retry_placement_via_recorder(fresh_db) -> None:
    await r.record_conversation_event(
        conv_id="c1", event_type="user/message", turn_id="turn-root", actor_id="you", message_id="m1"
    )
    await r.create_polynoia_turn(
        turn_id="turn-root", conv_id="c1", agent_id="orch", input_json={}, user_message_id="m1"
    )
    await r.finish_polynoia_turn("turn-root", status="failed")
    await r.create_polynoia_turn(
        turn_id="turn-retry", conv_id="c1", agent_id="orch", input_json={}, retry_of_turn_id="turn-root"
    )
    runs = await C.list_runs("c1")
    assert len(runs) == 1
    attempts = await C.list_attempts(runs[0].id)
    assert len(attempts) == 2
    retry = next(a for a in attempts if a.turn_id == "turn-retry")
    original = next(a for a in attempts if a.turn_id == "turn-root")
    assert retry.branch_id == original.branch_id  # same lane, new attempt
    assert retry.attempt_no == 2 and original.status == "failed"


async def test_untriggered_turn_fallback_root(fresh_db) -> None:
    # A summary/handoff turn with no user/message and no parent still gets a lineage.
    await r.create_polynoia_turn(
        turn_id="turn-summary", conv_id="c1", agent_id="orch", input_json={}
    )
    runs = await C.list_runs("c1")
    assert len(runs) == 1 and runs[0].root_turn_id == "turn-summary"
    att = await C.get_attempt_by_turn("turn-summary")
    assert att is not None and att.run_id == runs[0].id


async def test_out_of_order_dispatch_anchors_run(fresh_db) -> None:
    # task/dispatched arrives before the dispatcher turn is ledgered.
    await r.record_conversation_event(
        conv_id="c1", event_type="task/dispatched", turn_id="turn-root", actor_id="orch",
        task_id="t1", payload={"agent_id": "w1", "worker_turn_id": "turn-w1"},
    )
    runs = await C.list_runs("c1")
    assert len(runs) == 1  # anchored a root Run on the dispatcher turn
    branches = await C.list_branches(runs[0].id)
    assert any(b.lane_key == "turn-w1" and b.task_id == "t1" for b in branches)


async def test_mention_relay_attaches_to_parent_run(fresh_db) -> None:
    await r.record_conversation_event(
        conv_id="c1", event_type="user/message", turn_id="turn-root", actor_id="you", message_id="m1"
    )
    await r.create_polynoia_turn(
        turn_id="turn-root", conv_id="c1", agent_id="orch", input_json={}, user_message_id="m1"
    )
    # A relayed @mention turn: parent set, no task/dispatched.
    await r.create_polynoia_turn(
        turn_id="turn-relay", conv_id="c1", agent_id="w2", input_json={}, parent_turn_id="turn-root"
    )
    runs = await C.list_runs("c1")
    assert len(runs) == 1
    relay = await C.get_attempt_by_turn("turn-relay")
    assert relay.run_id == runs[0].id
    assert len(await C.list_branches(runs[0].id)) == 2


async def test_resolution_is_restart_safe(fresh_db, monkeypatch) -> None:
    # Pre-create the worker lane via dispatch, then swap in a BRAND-NEW coordinator
    # (simulating a fresh process with no shared memory) and start the worker turn.
    await r.record_conversation_event(
        conv_id="c1", event_type="user/message", turn_id="turn-root", actor_id="you", message_id="m1"
    )
    await r.create_polynoia_turn(
        turn_id="turn-root", conv_id="c1", agent_id="orch", input_json={}, user_message_id="m1"
    )
    await r.record_conversation_event(
        conv_id="c1", event_type="task/dispatched", turn_id="turn-root", actor_id="orch",
        task_id="t1", payload={"agent_id": "w1", "worker_turn_id": "turn-w1"},
    )
    monkeypatch.setattr(recorder, "COORDINATOR", RuntimeCoordinator())
    await recorder.observe_turn_started(
        turn_id="turn-w1", conv_id="c1", agent_id="w1", parent_turn_id="turn-root"
    )
    att = await C.get_attempt_by_turn("turn-w1")
    branch = await C.get_branch(att.branch_id)
    assert branch.lane_key == "turn-w1" and branch.task_id == "t1"  # resolved from DB