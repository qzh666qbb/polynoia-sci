"""Per-conversation compute budget (spec 19.2): caps, metering, forced
convergence, human-approved top-up, and the consumption ledger.

No network. The transport metering hook is exercised with canned adapter
events; the API endpoints are called directly (same pattern as other route
tests).
"""

from __future__ import annotations

import pytest

from polynoia.runtime import budget
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture(autouse=True)
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")
    budget._CACHE.clear()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield
    budget._CACHE.clear()


def test_tokens_from_usage_shapes() -> None:
    assert budget._tokens_from_usage({"total_tokens": 100}) == 100
    assert budget._tokens_from_usage({"input_tokens": 30, "output_tokens": 12}) == 42
    assert budget._tokens_from_usage(None) == 0
    assert budget._tokens_from_usage({}) == 0
    assert budget._tokens_from_usage({"input_tokens": "x"}) == 0


@pytest.mark.asyncio
async def test_no_budget_is_noop() -> None:
    await budget.record_turn("c1", "a", usage={"total_tokens": 999}, duration_ms=1000)
    chk = await budget.check("c1")
    assert chk["active"] is False and chk["exhausted"] is False
    assert (await budget.view("c1"))["active"] is False


@pytest.mark.asyncio
async def test_set_meter_and_ledger() -> None:
    await budget.set_budget("c1", scope="batch-1", token_cap=1000, run_cap=5)
    await budget.record_turn("c1", "writer", usage={"total_tokens": 120}, cost_usd=0.01, duration_ms=2000)
    await budget.record_turn("c1", "reviewer", usage={"input_tokens": 50, "output_tokens": 30}, duration_ms=1000)
    view = await budget.view("c1")
    assert view["active"] is True
    assert view["used"]["tokens"] == 200
    assert view["used"]["runs"] == 2
    assert view["used"]["wall_clock_s"] == 3.0
    assert view["used"]["cost_usd"] == 0.01
    assert len(view["ledger"]) == 2
    assert view["ledger"][0]["agent_id"] == "writer"
    assert view["remaining"]["tokens"] == 800
    assert view["exhausted"] is False


@pytest.mark.asyncio
async def test_exhaustion_by_each_cap() -> None:
    # token cap
    await budget.set_budget("ct", token_cap=100)
    await budget.record_turn("ct", "a", usage={"total_tokens": 100})
    chk = await budget.check("ct")
    assert chk["exhausted"] is True and chk["reason"] == "token"
    # run cap
    await budget.set_budget("cr", run_cap=2)
    await budget.record_turn("cr", "a")
    assert (await budget.check("cr"))["exhausted"] is False
    await budget.record_turn("cr", "a")
    chk = await budget.check("cr")
    assert chk["exhausted"] is True and chk["reason"] == "run"
    # wall-clock cap
    await budget.set_budget("cw", wall_clock_cap_s=5)
    await budget.record_turn("cw", "a", duration_ms=5000)
    chk = await budget.check("cw")
    assert chk["exhausted"] is True and chk["reason"] == "wall_clock"


@pytest.mark.asyncio
async def test_unlimited_cap_never_exhausts() -> None:
    await budget.set_budget("c0", token_cap=0, run_cap=0, wall_clock_cap_s=0)
    await budget.record_turn("c0", "a", usage={"total_tokens": 10**9}, duration_ms=10**9)
    chk = await budget.check("c0")
    assert chk["exhausted"] is False
    assert chk["remaining"]["tokens"] is None


@pytest.mark.asyncio
async def test_approve_extra_rearms() -> None:
    await budget.set_budget("c1", token_cap=100, run_cap=1)
    await budget.record_turn("c1", "a", usage={"total_tokens": 100})
    assert (await budget.check("c1"))["exhausted"] is True
    await budget.mark_notified("c1")
    assert (await budget.check("c1"))["exhausted_notified"] is True
    await budget.approve_extra("c1", add_tokens=50, add_runs=2, note="user approved")
    chk = await budget.check("c1")
    assert chk["exhausted"] is False
    assert chk["exhausted_notified"] is False
    assert chk["caps"]["token_cap"] == 150 and chk["caps"]["run_cap"] == 3
    view = await budget.view("c1")
    assert view["approvals"][0]["add_tokens"] == 50
    assert view["approvals"][0]["note"] == "user approved"


@pytest.mark.asyncio
async def test_approve_without_budget_raises() -> None:
    with pytest.raises(ValueError):
        await budget.approve_extra("none", add_tokens=10)


@pytest.mark.asyncio
async def test_clear_budget() -> None:
    await budget.set_budget("c1", token_cap=100)
    await budget.clear_budget("c1")
    assert (await budget.check("c1"))["active"] is False


@pytest.mark.asyncio
async def test_set_budget_resets_usage() -> None:
    await budget.set_budget("c1", token_cap=100)
    await budget.record_turn("c1", "a", usage={"total_tokens": 80})
    await budget.set_budget("c1", scope="new-batch", token_cap=200)
    view = await budget.view("c1")
    assert view["used"]["tokens"] == 0 and view["scope"] == "new-batch"


# ── transport metering hook ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_transport_meters_turn_completed() -> None:
    from polynoia.adapters.base import TurnCompletedEvent
    from polynoia.transport.adapter_to_chunk import adapter_events_to_chunks

    await budget.set_budget("convX", token_cap=1000, run_cap=10)

    async def _events():
        yield TurnCompletedEvent(
            turn_id="t", task_id="x",
            usage={"input_tokens": 40, "output_tokens": 60},
            cost_usd=0.02, duration_ms=1500,
        )

    async for _ in adapter_events_to_chunks(
        _events(), agent_id="writer", conv_id="convX", is_final=True
    ):
        pass
    view = await budget.view("convX")
    assert view["used"]["tokens"] == 100
    assert view["used"]["runs"] == 1
    assert view["used"]["wall_clock_s"] == 1.5
    assert view["used"]["cost_usd"] == 0.02


@pytest.mark.asyncio
async def test_transport_no_budget_still_streams() -> None:
    from polynoia.adapters.base import TurnCompletedEvent
    from polynoia.transport.adapter_to_chunk import adapter_events_to_chunks

    async def _events():
        yield TurnCompletedEvent(turn_id="t", task_id="x", usage={"total_tokens": 5})

    frames = [
        f async for f in adapter_events_to_chunks(
            _events(), agent_id="a", conv_id="no-budget-conv", is_final=True
        )
    ]
    assert any("[DONE]" in f for f in frames)
    assert (await budget.check("no-budget-conv"))["active"] is False


# ── API endpoints ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_budget_api_lifecycle() -> None:
    from polynoia.api import conversations_routes as api

    assert (await api.get_conv_budget("c1"))["active"] is False
    view = await api.put_conv_budget("c1", api.BudgetSet(scope="b", token_cap=100, run_cap=2))
    assert view["active"] is True and view["caps"]["run_cap"] == 2

    await budget.record_turn("c1", "a", usage={"total_tokens": 100})
    assert (await api.get_conv_budget("c1"))["exhausted"] is True

    view = await api.approve_conv_budget("c1", api.BudgetApprove(add_tokens=100, note="ok"))
    assert view["exhausted"] is False and view["caps"]["token_cap"] == 200

    from fastapi import HTTPException

    with pytest.raises(HTTPException) as ei:
        await api.approve_conv_budget("missing", api.BudgetApprove(add_tokens=1))
    assert ei.value.status_code == 404

    assert (await api.delete_conv_budget("c1"))["active"] is False