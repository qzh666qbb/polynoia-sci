"""Read-only cost-deviation observation (CogitoAgent P0-3 借鉴, §15.5 shadow).

A strictly-shadow signal: when a conversation's *today* compute cost spikes far
above its own prior-day median, we surface a warning — nothing more. It NEVER
gates, blocks, or converges a Run (that is the budget module's job, §19.2). The
signal is recomputed live from the budget daily buckets and bypass-recorded into
the Runtime Ledger via the recorder for offline evaluation.

Honesty rules (mirrors budget.py):
* Only *complete-cost* prior days form the baseline — a day with unknown-cost
  turns has an under-counted total and would manufacture false spikes.
* Conservative threshold (>3x median) and ≥3 baseline samples before any signal.
* The warning is a hint, not a verdict: cost deviation ≠ wrongdoing.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from polynoia.runtime import budget, recorder
from polynoia.settings import settings

DEFAULT_THRESHOLD = 3.0
_MIN_BASELINE_SAMPLES = 3


def _today() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


def cost_deviation(
    current_cost: float | None,
    baseline_costs: Iterable[float | None],
    *,
    threshold: float = DEFAULT_THRESHOLD,
) -> dict[str, Any] | None:
    """Pure signal: today's cost vs the median of prior complete-cost days.

    Returns a warning dict when ``current_cost > threshold x median`` with at
    least 3 positive baseline samples; otherwise None. Never raises on sparse
    data — insufficient evidence means "no signal", not "no cost".
    """
    samples = sorted(
        float(c) for c in baseline_costs if isinstance(c, (int, float)) and c > 0
    )
    if len(samples) < _MIN_BASELINE_SAMPLES:
        return None
    if not isinstance(current_cost, (int, float)) or current_cost <= 0:
        return None
    median = statistics.median(samples)
    if median <= 0:
        return None
    ratio = float(current_cost) / median
    if ratio <= threshold:
        return None
    return {
        "kind": "cost_deviation",
        "severity": "warning",
        "current_cost_usd": round(float(current_cost), 6),
        "baseline_median_usd": round(median, 6),
        "ratio": round(ratio, 2),
        "threshold": threshold,
        "sample_size": len(samples),
        "note": "只读提示：今日成本显著高于历史中位数，不阻断执行",
    }


async def observe_cost_signal(conv_id: str) -> dict[str, Any] | None:
    """Compute + bypass-record today's cost deviation for one conversation.

    Read-only: returns the signal (or None). None when shadow is off, no budget
    history exists, or evidence is insufficient. The ledger write goes through
    the recorder bypass so it can never break or gate the Run.
    """
    if not settings.mediator_shadow_enabled:
        return None
    history = await budget.daily_history(conv_id)
    if not history:
        return None
    today = _today()
    current = 0.0
    baseline: list[float | None] = []
    for bucket in history:
        day = bucket.get("day")
        if day == today:
            current = float(bucket.get("cost_usd") or 0.0)
        elif day and day < today and int(bucket.get("cost_unknown_turns", 0)) == 0:
            baseline.append(bucket.get("cost_usd"))
    signal = cost_deviation(current, baseline)
    if signal is None:
        return None
    signal = {"conv_id": conv_id, "day": today, **signal}
    await recorder.observe_cost_signal(conv_id=conv_id, signal=signal)
    return signal