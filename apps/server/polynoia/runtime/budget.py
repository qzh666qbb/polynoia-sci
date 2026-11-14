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
import time
from typing import Any

from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

logger = logging.getLogger(__name__)

MAX_LEDGER_ENTRIES = 200  # per-turn consumption history cap
_KEY_PREFIX = "budget:"

# conv_id → stored state dict (or None = "checked, no budget"). The None sentinel
# means the metering hook can skip a conv without re-hitting the DB every turn.
_CACHE: dict[str, dict | None] = {}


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
        "wall_clock_s": 0.0,
        "runs_used": 0,
        "ledger": [],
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
) -> None:
    """Meter one completed turn. No-op (cheap) when the conv has no budget.

    Called from the unified transport on every ``turn.completed``. Best-effort:
    a metering failure must never break the agent's turn.
    """
    state = await _load(conv_id)
    if state is None:
        return
    try:
        tokens = _tokens_from_usage(usage)
        duration_s = max(float(duration_ms), 0.0) / 1000.0
        state["tokens_used"] = int(state.get("tokens_used", 0)) + tokens
        state["cost_usd"] = round(float(state.get("cost_usd", 0.0)) + float(cost_usd or 0.0), 6)
        state["wall_clock_s"] = round(float(state.get("wall_clock_s", 0.0)) + duration_s, 3)
        state["runs_used"] = int(state.get("runs_used", 0)) + 1
        ledger = state.setdefault("ledger", [])
        ledger.append({
            "ts": time.time(),
            "agent_id": agent_id,
            "tokens": tokens,
            "cost_usd": round(float(cost_usd or 0.0), 6),
            "duration_s": round(duration_s, 3),
        })
        if len(ledger) > MAX_LEDGER_ENTRIES:
            del ledger[: len(ledger) - MAX_LEDGER_ENTRIES]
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
        "approvals": state.get("approvals", []),
    }