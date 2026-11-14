"""U3 Effect bypass tests (系统总体设计 §14, §22.2, INV-09).

Freeze the observe-only guarantee: wrapping a tool execution records the right
Effect (completed / failed / unknown) but NEVER changes the tool's result or
exception; human_wait tools, the kill switch, a missing lane, and a ledger crash
all fall back to running the tool unrecorded.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from polynoia.mcp.effect_bypass import execute_with_ledger
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


async def _seed(conv: str = "c1", worker: str = "worker-1") -> tuple[str, str]:
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id=worker, lane_key="t-root")
    return rid, bid


def _ctx(conv: str = "c1", worker: str = "worker-1"):
    return SimpleNamespace(conv_id=conv, agent_id="adapter-1", turn_agent_id=worker)


def _tool(*, concurrent: bool = False, human_wait: bool = False):
    return SimpleNamespace(is_concurrent_safe=concurrent, human_wait=human_wait)


async def test_records_completed_effect(fresh_db) -> None:
    rid, bid = await _seed()

    async def factory():
        return {"kind": "ok", "commit_sha": "abc"}

    res = await execute_with_ledger(
        ctx=_ctx(), impl=_tool(), arguments={"command": "ls"}, name="bash", execute=factory
    )
    assert res == {"kind": "ok", "commit_sha": "abc"}  # result unchanged
    effs = await EFFECTS.list_for_run(rid)
    assert len(effs) == 1
    eff = effs[0]
    assert eff.status == "completed" and eff.operation == "bash" and eff.branch_id == bid
    assert eff.result_summary == {"kind": "ok", "commit_sha": "abc"}
    assert eff.risk_level == "L1" and eff.retry_policy == "conditional"


async def test_reader_is_l0_idempotent(fresh_db) -> None:
    rid, _ = await _seed()

    async def factory():
        return {"kind": "ok"}

    await execute_with_ledger(
        ctx=_ctx(), impl=_tool(concurrent=True), arguments={"pattern": "*.py"},
        name="glob", execute=factory,
    )
    eff = (await EFFECTS.list_for_run(rid))[0]
    assert eff.risk_level == "L0" and eff.retry_policy == "idempotent"


async def test_exception_records_failed_and_reraises(fresh_db) -> None:
    rid, _ = await _seed()

    async def factory():
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await execute_with_ledger(
            ctx=_ctx(), impl=_tool(), arguments={}, name="bash", execute=factory
        )
    eff = (await EFFECTS.list_for_run(rid))[0]
    assert eff.status == "failed" and eff.error_code == "ValueError"


async def test_timeout_records_unknown(fresh_db) -> None:
    """INV-09: a lost-contact timeout is unknown, not a clean failure."""
    rid, _ = await _seed()

    async def factory():
        return {"timed_out": True, "tool": "bash"}

    res = await execute_with_ledger(
        ctx=_ctx(), impl=_tool(), arguments={}, name="bash", execute=factory
    )
    assert res == {"timed_out": True, "tool": "bash"}
    eff = (await EFFECTS.list_for_run(rid))[0]
    assert eff.status == "unknown"


async def test_human_wait_skips_ledger(fresh_db) -> None:
    rid, _ = await _seed()

    async def factory():
        return {"kind": "ask"}

    res = await execute_with_ledger(
        ctx=_ctx(), impl=_tool(human_wait=True), arguments={}, name="ask_user", execute=factory
    )
    assert res == {"kind": "ask"}
    assert await EFFECTS.list_for_run(rid) == []


async def test_kill_switch_skips_ledger(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr("polynoia.settings.settings.runtime_effect_ledger_enabled", False)
    rid, _ = await _seed()

    async def factory():
        return {"kind": "ok"}

    res = await execute_with_ledger(
        ctx=_ctx(), impl=_tool(), arguments={}, name="bash", execute=factory
    )
    assert res == {"kind": "ok"}
    assert await EFFECTS.list_for_run(rid) == []


async def test_no_live_lane_runs_unrecorded(fresh_db) -> None:
    rid, _ = await _seed(worker="someone-else")

    async def factory():
        return {"kind": "ok"}

    res = await execute_with_ledger(
        ctx=_ctx(worker="ghost"), impl=_tool(), arguments={}, name="bash", execute=factory
    )
    assert res == {"kind": "ok"}
    assert await EFFECTS.list_for_run(rid) == []


async def test_ledger_failure_never_breaks_tool(fresh_db, monkeypatch) -> None:
    rid, _ = await _seed()

    async def boom(*args, **kwargs):
        raise RuntimeError("ledger down")

    monkeypatch.setattr("polynoia.runtime.effects.EFFECTS.prepare", boom)

    async def factory():
        return {"kind": "ok"}

    res = await execute_with_ledger(
        ctx=_ctx(), impl=_tool(), arguments={}, name="bash", execute=factory
    )
    assert res == {"kind": "ok"}  # tool ran despite the ledger crash
    assert await EFFECTS.list_for_run(rid) == []


async def test_identical_retry_dedups_one_effect(fresh_db) -> None:
    rid, _ = await _seed()
    calls = {"n": 0}

    async def factory():
        calls["n"] += 1
        return {"kind": "ok"}

    for _ in range(2):
        await execute_with_ledger(
            ctx=_ctx(), impl=_tool(), arguments={"command": "ls"}, name="bash", execute=factory
        )
    assert calls["n"] == 2  # the bypass never gates execution
    assert len(await EFFECTS.list_for_run(rid)) == 1  # but one logical effect