"""U3 ask_user → durable WaitState double-write (系统总体设计 §12.4, INV-13).

The legacy in-memory ask registry stays the wake-up path; these tests freeze the
bypass mirror: register_ask opens a restart-safe pending WaitState, answer_ask
atomically resolves it (live AND orphan paths), replays never re-answer, the kill
switch disables the mirror, and a ledger failure never breaks the ask flow.
"""

from __future__ import annotations

import pytest

from polynoia.api.execution import RUNTIME
from polynoia.api.routes import _ask_conv, _pending_asks, answer_ask, register_ask
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.wait_states import WAITS, WaitStateManager
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    _pending_asks.clear()
    _ask_conv.clear()
    RUNTIME.agent_turn.clear()
    yield
    _pending_asks.clear()
    _ask_conv.clear()
    RUNTIME.agent_turn.clear()


async def _register(conv_id: str, *, agent_id: str = "agent-a") -> str:
    """Seed a ledgered turn, then register a blocking ask through the real endpoint."""
    turn_id = f"turn-{conv_id}"[:40]
    await storage_repo.create_polynoia_turn(
        turn_id=turn_id, conv_id=conv_id, agent_id=agent_id, input_json={"text": "ask"}
    )
    RUNTIME.agent_turn[f"{conv_id}:{agent_id}"] = turn_id
    res = await register_ask(
        conv_id,
        {"agent_id": agent_id, "title": "确认", "questions": [{"prompt": "继续?"}]},
    )
    return res["ask_id"]


async def test_register_ask_creates_pending_waitstate(fresh_db) -> None:
    conv_id = "conv-dw-register"
    ask_id = await _register(conv_id)
    wait = await WAITS.get_by_source("ask_form", ask_id)
    assert wait is not None
    assert wait.status == "pending" and wait.wait_kind == "ask_user"
    assert wait.conv_id == conv_id
    assert wait.payload["agent_id"] == "agent-a"
    assert wait.payload["questions"] == [{"prompt": "继续?"}]
    run = await C.get_run(wait.run_id)
    assert run.status == "waiting"
    assert run.root_turn_id == f"turn-{conv_id}"[:40]


async def test_answer_ask_resolves_waitstate_and_resumes_run(fresh_db) -> None:
    conv_id = "conv-dw-live"
    ask_id = await _register(conv_id)
    res = await answer_ask(conv_id, ask_id, {"answer": "yes"})
    assert res == {"ok": True, "orphaned": False}
    wait = await WAITS.get_by_source("ask_form", ask_id)
    assert wait.status == "answered" and wait.response == {"answer": "yes"}
    assert wait.version == 1
    assert (await C.get_run(wait.run_id)).status == "running"


async def test_answer_ask_replay_never_reanswers_waitstate(fresh_db) -> None:
    """INV-13 at the endpoint: a retried answer POST replays the first result."""
    conv_id = "conv-dw-replay"
    ask_id = await _register(conv_id)
    await answer_ask(conv_id, ask_id, {"answer": "first"})
    await answer_ask(conv_id, ask_id, {"answer": "first"})
    wait = await WAITS.get_by_source("ask_form", ask_id)
    assert wait.response == {"answer": "first"} and wait.version == 1
    resolved = [
        e
        for e in await C.list_events(conv_id=conv_id)
        if e.event_type == "runtime.wait_resolved"
    ]
    assert len(resolved) == 1


async def test_orphan_answer_resolves_waitstate(fresh_db) -> None:
    """The orphan path (live registry lost) still resolves the durable wait."""
    conv_id = "conv-dw-orphan"
    ask_id = await _register(conv_id)
    _pending_asks.clear()
    _ask_conv.clear()
    res = await answer_ask(conv_id, ask_id, {"answer": "after restart"})
    assert res == {"ok": True, "orphaned": True}
    wait = await WAITS.get_by_source("ask_form", ask_id)
    assert wait.status == "answered" and wait.response == {"answer": "after restart"}


async def test_pending_wait_survives_restart(fresh_db) -> None:
    """U3 exit condition: a fresh process rebuilds the pending wait from the ledger."""
    conv_id = "conv-dw-restart"
    ask_id = await _register(conv_id)
    _pending_asks.clear()
    _ask_conv.clear()
    RUNTIME.agent_turn.clear()
    reborn = WaitStateManager()
    pending = await reborn.list_pending(conv_id)
    assert [w.source_object_id for w in pending] == [ask_id]
    assert pending[0].status == "pending"


async def test_kill_switch_disables_mirror_but_not_ask(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.runtime_wait_durable_enabled", False)
    conv_id = "conv-dw-off"
    ask_id = await _register(conv_id)
    assert await WAITS.get_by_source("ask_form", ask_id) is None
    # The legacy ask flow is untouched.
    assert _pending_asks[ask_id] is None and _ask_conv[ask_id] == conv_id
    res = await answer_ask(conv_id, ask_id, {"answer": "still works"})
    assert res == {"ok": True, "orphaned": False}
    assert _pending_asks[ask_id] == "still works"


async def test_ledger_failure_never_breaks_ask(fresh_db, monkeypatch) -> None:
    """A WaitState writer crash is swallowed; register_ask still returns ask_id."""

    async def boom(*args, **kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr("polynoia.runtime.wait_states.WAITS.create", boom)
    conv_id = "conv-dw-isolation"
    ask_id = await _register(conv_id)
    assert ask_id.startswith("ask-")
    assert _pending_asks[ask_id] is None and _ask_conv[ask_id] == conv_id