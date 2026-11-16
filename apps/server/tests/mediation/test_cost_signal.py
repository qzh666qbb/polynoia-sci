"""Read-only cost-deviation signal (CogitoAgent P0-3, §15.5 shadow).

Freeze the honesty + shadow invariants:
* Insufficient evidence (<3 complete-cost prior days) → no signal, never a guess.
* Conservative threshold (>3x median); at/below threshold → no signal.
* A detected deviation is bypass-recorded into the ledger, idempotent per day.
* Shadow kill switch / no budget → None. The signal NEVER gates anything.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from polynoia.mediation.cost_signal import cost_deviation, observe_cost_signal
from polynoia.runtime import budget
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture(autouse=True)
async def _clear_cache():
    budget._CACHE.clear()
    yield
    budget._CACHE.clear()


# ── pure signal ─────────────────────────────────────────────────────


def test_insufficient_samples_no_signal() -> None:
    assert cost_deviation(100.0, [1.0, 1.0]) is None  # only 2 samples
    assert cost_deviation(100.0, []) is None


def test_below_threshold_no_signal() -> None:
    assert cost_deviation(2.0, [1.0, 1.0, 1.0]) is None  # 2x ≤ 3x
    assert cost_deviation(3.0, [1.0, 1.0, 1.0]) is None  # exactly 3x is not >3x


def test_above_threshold_signals() -> None:
    sig = cost_deviation(10.0, [1.0, 1.0, 1.0])
    assert sig is not None
    assert sig["kind"] == "cost_deviation"
    assert sig["severity"] == "warning"
    assert sig["ratio"] == 10.0
    assert sig["baseline_median_usd"] == 1.0
    assert sig["sample_size"] == 3


def test_nonpositive_current_no_signal() -> None:
    assert cost_deviation(0.0, [1.0, 1.0, 1.0]) is None
    assert cost_deviation(None, [1.0, 1.0, 1.0]) is None


def test_nonpositive_baseline_filtered() -> None:
    # Zero/negative baseline days are dropped; only 2 positive remain → no signal.
    assert cost_deviation(100.0, [0.0, -1.0, 1.0, 1.0]) is None


def test_median_not_mean() -> None:
    # Median of [1, 1, 100] is 1 (not 34); 5x median → signal.
    sig = cost_deviation(5.0, [1.0, 1.0, 100.0])
    assert sig is not None and sig["baseline_median_usd"] == 1.0


# ── observe + ledger bypass ─────────────────────────────────────────


def _day(offset: int) -> str:
    return (datetime.now(UTC) + timedelta(days=offset)).strftime("%Y-%m-%d")


async def _seed_daily(conv: str, today_cost: float, *, prior_unknown: bool = False) -> None:
    await budget.set_budget(conv, token_cap=100_000)
    state = await budget._load(conv)
    daily = {}
    for off in (-3, -2, -1):
        d = _day(off)
        daily[d] = {
            "day": d, "tokens": 100, "cost_usd": 0.01, "runs": 1,
            "cost_unknown_turns": 1 if prior_unknown else 0,
        }
    td = _day(0)
    daily[td] = {
        "day": td, "tokens": 100, "cost_usd": today_cost, "runs": 1, "cost_unknown_turns": 0,
    }
    state["daily"] = daily
    await budget._persist(conv, state)


async def _signal_event_count(conv: str) -> int:
    async with db_module.SessionLocal() as session:
        return await session.scalar(
            select(func.count())
            .select_from(RuntimeEventRow)
            .where(
                RuntimeEventRow.conv_id == conv,
                RuntimeEventRow.event_type == "mediation.cost_signal_observed",
            )
        )


async def test_observe_records_signal_and_is_idempotent(fresh_db) -> None:
    await _seed_daily("c1", today_cost=0.10)  # 10x the 0.01 median
    sig = await observe_cost_signal("c1")
    assert sig is not None and sig["conv_id"] == "c1"
    assert sig["ratio"] == 10.0
    assert await _signal_event_count("c1") == 1
    # Re-observation the same day does not duplicate the ledger fact.
    await observe_cost_signal("c1")
    assert await _signal_event_count("c1") == 1


async def test_observe_no_signal_when_normal(fresh_db) -> None:
    await _seed_daily("c2", today_cost=0.01)  # same as median
    assert await observe_cost_signal("c2") is None
    assert await _signal_event_count("c2") == 0


async def test_observe_excludes_incomplete_baseline(fresh_db) -> None:
    # Prior days have unknown-cost turns → excluded from baseline → no signal.
    await _seed_daily("c3", today_cost=0.10, prior_unknown=True)
    assert await observe_cost_signal("c3") is None


async def test_observe_kill_switch_noops(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    await _seed_daily("c4", today_cost=0.10)
    assert await observe_cost_signal("c4") is None
    assert await _signal_event_count("c4") == 0


async def test_observe_no_budget_noops(fresh_db) -> None:
    assert await observe_cost_signal("no-budget") is None