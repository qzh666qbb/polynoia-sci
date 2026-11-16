"""Per-conversation compute budget + forced convergence (spec 19.2).

The structural anti-loop guards already exist (need_continue ≤ 8 phases,
round-table ≤ 10 rounds, depth ≤ 3). What was missing is a *cost* ceiling:
the 12-contract budget relied on the coordinator's self-discipline. This
module makes it enforceable.

Budget object ``{scope, token_cap, wall_clock_cap_s, run_cap}`` is frozen with
the batch contract (set via API when a batch starts). Metering hooks the
unified adapter→chunk transport (every ``turn.completed``); the enforcement
point is ``ws_conv._mark_burst_task`` — when a cap is hit the orchestrator is
forced to converge (no further auto-dispatch) and must ask the user (stop /
approve extra). Consumption is ledgered per turn so the 14 report can cite cost.

Honest degradation (spec 19.5 待核实): Claude/Codex expose token usage; some
ACP runtimes do not. Wall-clock (sum of active turn durations) and run count
are ALWAYS metered, so a budget never silently no-ops even without tokens.
``wall_clock`` counts active compute time, not idle human think-time.

Storage: the existing research KV store (key ``budget:<conv_id>``) — no schema
change. An in-memory cache keeps the per-turn metering hot path cheap; a conv
with no budget loads once and is then a no-op.
"""

from __future__ import annotations

import logging
import os
import time
from datetime import UTC, datetime
from typing import Any

from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

logger = logging.getLogger(__name__)

MAX_LEDGER_ENTRIES = 200  # per-turn consumption history cap
_KEY_PREFIX = "budget:"

# conv_id → stored state dict (or None = "checked, no budget"). The None sentinel
# means the metering hook can skip a conv without re-hitting the DB every turn.
_CACHE: dict[str, dict | None] = {}

# ── Model price table (CogitoAgent P0-3 借鉴) ───────────────────────────
# USD per 1M tokens (input, output). Representative public list prices — these
# WILL go stale. Override globally via POLYNOIA_MODEL_PRICE_IN / _OUT (USD per
# 1M tokens). A model with no price yields cost=None (honest unknown, never
# fabricated); the turn is still metered for tokens/wall-clock/runs.
MODEL_PRICES: dict[str, tuple[float, float]] = {
    "claude-3-5-sonnet": (3.0, 15.0),
    "claude-3-5-haiku": (0.8, 4.0),
    "claude-3-opus": (15.0, 75.0),
    "claude-sonnet-4": (3.0, 15.0),
    "claude-opus-4": (15.0, 75.0),
    "claude-haiku-4": (1.0, 5.0),
    "gpt-4o": (2.5, 10.0),
    "gpt-4o-mini": (0.15, 0.6),
    "gpt-4.1": (2.0, 8.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "gpt-4.1-nano": (0.1, 0.4),
    "o3": (2.0, 8.0),
    "o4-mini": (1.1, 4.4),
}
_WARNED_UNKNOWN_MODELS: set[str] = set()


def _price_for(model_id: str | None) -> tuple[float, float] | None:
    """Resolve (input, output) USD-per-1M price. Env override wins; else exact
    then prefix match (dated suffixes like ``-20250514``). None when unknown."""
    env_in = os.environ.get("POLYNOIA_MODEL_PRICE_IN")
    env_out = os.environ.get("POLYNOIA_MODEL_PRICE_OUT")
    if env_in is not None and env_out is not None:
        try:
            return (float(env_in), float(env_out))
        except ValueError:
            logger.warning("invalid POLYNOIA_MODEL_PRICE_IN/OUT override; ignoring")
    if not model_id:
        return None
    key = model_id.strip().lower()
    if key in MODEL_PRICES:
        return MODEL_PRICES[key]
    for name, price in MODEL_PRICES.items():
        if key.startswith(name):
            return price
    return None


def estimate_cost(model_id: str | None, usage: dict[str, Any] | None) -> float | None:
    """USD cost from input/output tokens x price. Returns None when the price is
    unknown OR usage lacks the input/output split — honest unknown, never a
    fabricated number (a total-only token count cannot be priced accurately)."""
    price = _price_for(model_id)
    if price is None or not isinstance(usage, dict):
        return None
    inp = usage.get("input_tokens")
    out = usage.get("output_tokens")
    if not isinstance(inp, (int, float)) or not isinstance(out, (int, float)):
        return None
    pin, pout = price
    return round((float(inp) * pin + float(out) * pout) / 1_000_000, 6)


def _warn_unknown_cost(model_id: str | None) -> None:
    key = model_id or "<unknown>"
    if key not in _WARNED_UNKNOWN_MODELS:
        _WARNED_UNKNOWN_MODELS.add(key)
        logger.warning(
            "no price for model %r; cost_usd marked unknown (not fabricated). "
            "Set POLYNOIA_MODEL_PRICE_IN/OUT to override.", key,
        )


def _utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%d")


def _key(conv_id: str) -> str:
    return f"{_KEY_PREFIX}{conv_id}"


def _tokens_from_usage(usage: dict[str, Any] | None) -> int:
    """Best-effort token count across adapter usage shapes."""
    if not isinstance(usage, dict):
        return 0
    total = usage.get("total_tokens")
    if isinstance(total, (int, float)) and total > 0:
        return int(total)
    inp = usage.get("input_tokens") or 0
    out = usage.get("output_tokens") or 0
    try:
        return int(inp) + int(out)
    except (TypeError, ValueError):
        return 0


async def _load(conv_id: str) -> dict | None:
    if conv_id in _CACHE:
        return _CACHE[conv_id]
    try:
        async with SessionLocal() as db:
            raw = await storage_repo.get_research_setting(db, _key(conv_id))
    except Exception:  # noqa: BLE001 — metering must never break a turn
        logger.debug("budget load failed for %s", conv_id, exc_info=True)
        raw = None
    state = raw if isinstance(raw, dict) and raw.get("enabled") else None
    _CACHE[conv_id] = state
    return state


async def _persist(conv_id: str, state: dict) -> None:
    _CACHE[conv_id] = state
    async with SessionLocal() as db:
        await storage_repo.set_research_setting(db, _key(conv_id), state)
        await db.commit()


def _new_state(scope: str, token_cap: int, wall_clock_cap_s: int, run_cap: int) -> dict:
    return {
        "enabled": True,
        "scope": scope,
        "token_cap": max(int(token_cap), 0),
        "wall_clock_cap_s": max(int(wall_clock_cap_s), 0),
        "run_cap": max(int(run_cap), 0),
        "tokens_used": 0,
        "cost_usd": 0.0,
        "cost_unknown_turns": 0,
        "wall_clock_s": 0.0,
        "runs_used": 0,
        "ledger": [],
        "daily": {},
        "approvals": [],
        "exhausted_notified": False,
        "created_at": time.time(),
    }


async def set_budget(
    conv_id: str,
    *,
    scope: str = "",
    token_cap: int = 0,
    wall_clock_cap_s: int = 0,
    run_cap: int = 0,
) -> dict:
    """Freeze a fresh budget for a batch (resets usage). 0 = unlimited cap."""
    state = _new_state(scope, token_cap, wall_clock_cap_s, run_cap)
    await _persist(conv_id, state)
    return state


async def clear_budget(conv_id: str) -> None:
    _CACHE[conv_id] = None
    try:
        async with SessionLocal() as db:
            await storage_repo.set_research_setting(db, _key(conv_id), {"enabled": False})
            await db.commit()
    except Exception:  # noqa: BLE001
        logger.debug("budget clear failed for %s", conv_id, exc_info=True)


async def record_turn(
    conv_id: str,
    agent_id: str,
    *,
    usage: dict[str, Any] | None = None,
    cost_usd: float = 0.0,
    duration_ms: int = 0,
    model_id: str | None = None,
) -> None:
    """Meter one completed turn. No-op (cheap) when the conv has no budget.

    Called from the unified transport on every ``turn.completed``. Best-effort:
    a metering failure must never break the agent's turn.

    Cost honesty (CogitoAgent P0-3): an explicit adapter-provided ``cost_usd``
    wins; otherwise it is estimated from the price table. When no price is known
    the turn's cost is ``None`` (unknown) — counted in ``cost_unknown_turns`` and
    warned once — never fabricated. Tokens/wall-clock/runs are always metered.
    """
    state = await _load(conv_id)
    if state is None:
        return
    try:
        tokens = _tokens_from_usage(usage)
        duration_s = max(float(duration_ms), 0.0) / 1000.0
        explicit = float(cost_usd or 0.0)
        if explicit > 0:
            turn_cost: float | None = explicit
        else:
            turn_cost = estimate_cost(model_id, usage)
        cost_known = turn_cost is not None
        if not cost_known:
            _warn_unknown_cost(model_id)

        state["tokens_used"] = int(state.get("tokens_used", 0)) + tokens
        if cost_known:
            state["cost_usd"] = round(float(state.get("cost_usd", 0.0)) + turn_cost, 6)
        else:
            state["cost_unknown_turns"] = int(state.get("cost_unknown_turns", 0)) + 1
        state["wall_clock_s"] = round(float(state.get("wall_clock_s", 0.0)) + duration_s, 3)
        state["runs_used"] = int(state.get("runs_used", 0)) + 1

        now = time.time()
        ledger = state.setdefault("ledger", [])
        ledger.append({
            "ts": now,
            "agent_id": agent_id,
            "model": model_id,
            "tokens": tokens,
            "cost_usd": round(turn_cost, 6) if cost_known else None,
            "cost_known": cost_known,
            "duration_s": round(duration_s, 3),
        })
        if len(ledger) > MAX_LEDGER_ENTRIES:
            del ledger[: len(ledger) - MAX_LEDGER_ENTRIES]

        # Cross-day archive accumulated in the existing KV state (no new table);
        # survives ledger truncation so daily history is not capped at 200 turns.
        day = _utc_day(now)
        daily = state.setdefault("daily", {})
        bucket = daily.setdefault(day, {
            "day": day, "tokens": 0, "cost_usd": 0.0, "runs": 0, "cost_unknown_turns": 0,
        })
        bucket["tokens"] += tokens
        bucket["runs"] += 1
        if cost_known:
            bucket["cost_usd"] = round(bucket["cost_usd"] + turn_cost, 6)
        else:
            bucket["cost_unknown_turns"] += 1
        await _persist(conv_id, state)
    except Exception:  # noqa: BLE001
        logger.debug("budget metering failed for %s", conv_id, exc_info=True)


def _remaining(state: dict) -> dict:
    def rem(cap: int, used: float) -> float | None:
        return None if cap <= 0 else max(cap - used, 0)

    return {
        "tokens": rem(state["token_cap"], state["tokens_used"]),
        "wall_clock_s": rem(state["wall_clock_cap_s"], state["wall_clock_s"]),
        "runs": rem(state["run_cap"], state["runs_used"]),
    }


def _exhausted_reason(state: dict) -> str | None:
    if state["token_cap"] > 0 and state["tokens_used"] >= state["token_cap"]:
        return "token"
    if state["wall_clock_cap_s"] > 0 and state["wall_clock_s"] >= state["wall_clock_cap_s"]:
        return "wall_clock"
    if state["run_cap"] > 0 and state["runs_used"] >= state["run_cap"]:
        return "run"
    return None


async def check(conv_id: str) -> dict:
    """Return ``{active, exhausted, reason, caps, used, remaining, ...}``.

    ``active`` is False when no budget is set (enforcement is a no-op then).
    """
    state = await _load(conv_id)
    if state is None:
        return {"active": False, "exhausted": False}
    reason = _exhausted_reason(state)
    return {
        "active": True,
        "exhausted": reason is not None,
        "reason": reason,
        "scope": state.get("scope", ""),
        "caps": {
            "token_cap": state["token_cap"],
            "wall_clock_cap_s": state["wall_clock_cap_s"],
            "run_cap": state["run_cap"],
        },
        "used": {
            "tokens": state["tokens_used"],
            "cost_usd": state["cost_usd"],
            "wall_clock_s": state["wall_clock_s"],
            "runs": state["runs_used"],
        },
        # cost_usd is only a LOWER BOUND when some turns had no price. Never
        # present a partial sum as the total (CogitoAgent P0-3 honesty rule).
        "cost_complete": int(state.get("cost_unknown_turns", 0)) == 0,
        "cost_unknown_turns": int(state.get("cost_unknown_turns", 0)),
        "remaining": _remaining(state),
        "exhausted_notified": bool(state.get("exhausted_notified")),
    }


async def mark_notified(conv_id: str) -> None:
    """Record that the user has been asked about exhaustion (avoid re-asking)."""
    state = await _load(conv_id)
    if state is None:
        return
    state["exhausted_notified"] = True
    await _persist(conv_id, state)


async def approve_extra(
    conv_id: str,
    *,
    add_tokens: int = 0,
    add_wall_clock_s: int = 0,
    add_runs: int = 0,
    note: str = "",
) -> dict:
    """Human-approved top-up: raise caps, log the approval, re-arm advance."""
    state = await _load(conv_id)
    if state is None:
        raise ValueError("no active budget for this conversation")
    state["token_cap"] += max(int(add_tokens), 0)
    state["wall_clock_cap_s"] += max(int(add_wall_clock_s), 0)
    state["run_cap"] += max(int(add_runs), 0)
    state["exhausted_notified"] = False
    state.setdefault("approvals", []).append({
        "ts": time.time(),
        "add_tokens": max(int(add_tokens), 0),
        "add_wall_clock_s": max(int(add_wall_clock_s), 0),
        "add_runs": max(int(add_runs), 0),
        "note": note[:300],
    })
    await _persist(conv_id, state)
    return state


async def view(conv_id: str) -> dict:
    """Full status for the API/UI, including the consumption ledger."""
    state = await _load(conv_id)
    if state is None:
        return {"active": False}
    chk = await check(conv_id)
    return {
        **chk,
        "ledger": state.get("ledger", []),
        "daily": _sorted_daily(state),
        "approvals": state.get("approvals", []),
    }


def _sorted_daily(state: dict) -> list[dict]:
    daily = state.get("daily") or {}
    return [daily[k] for k in sorted(daily)]


async def daily_history(conv_id: str) -> list[dict]:
    """Per-day consumption buckets (oldest first), surviving ledger truncation.

    Read-only aggregation for the cost-deviation signal; empty when no budget.
    """
    state = await _load(conv_id)
    if state is None:
        return []
    return _sorted_daily(state)