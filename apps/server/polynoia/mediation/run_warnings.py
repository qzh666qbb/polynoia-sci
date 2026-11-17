"""Read-only long-run warning observation (NodeVerdict P1-3, §3.5 / §7.2).

A strictly-shadow signal: replay the latest Run's lifecycle EventEnvelope stream
through the pure ``long_run_observer`` and surface "which Attempt is dragging the
Run down, which hang is most suspicious". It NEVER gates, blocks, or converges a
Run — it is a hint, not a verdict (the budget / governance modules own gating).

Reuses the recorder's two hard guarantees (recorder.py:11-20) in spirit:
* **Never gate business** — this is a read-only recompute served by a GET endpoint,
  outside the turn path; the whole body is exception-isolated so a failure returns
  ``None`` (the panel simply shows no hint) rather than breaking anything.
* **Restart-safe** — the observation is replayed from the authoritative ledger
  (list_runs / list_events / list_branches / list_attempts), never an in-memory map,
  so it reconstructs identically across restarts.

Unlike cost_signal (a daily cost *fact* archived for offline eval), a warning is a
transient INFERENCE (blame / severity), not a fact — so this path writes NOTHING to
the ledger. Archiving an inference as a fact would contradict the P0-4 honesty
boundary; the live GET always recomputes fresh.

Honest boundaries (mirrors long_run_observer.py):
* duration comes from the start/end event PAIR, never ``??0``; an open op is scored
  via openPenalty, not a fabricated 0ms.
* the causal parent map is built incrementally during replay, not rebuilt per snapshot.
* every warning is band="inferred", confidence capped at 0.95 and sample-discounted;
  insufficient evidence yields fewer / no warnings, never a hard guess.
* parent linkage is resolved only from real lineage (retry chain / branch hierarchy);
  a wait with no resolvable parent stays parentless — never a fabricated edge.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any

from polynoia.runtime.coordinator import COORDINATOR
from polynoia.runtime.long_run_observer import observe_events
from polynoia.settings import settings

logger = logging.getLogger(__name__)

_ATTEMPT_START = "runtime.attempt_started"
_ATTEMPT_END = "runtime.attempt_finished"
_WAIT_START = "runtime.wait_created"
_WAIT_END = "runtime.wait_resolved"
_LIFECYCLE = frozenset({_ATTEMPT_START, _ATTEMPT_END, _WAIT_START, _WAIT_END})


def _ms(iso: str | None) -> float | None:
    """ISO-8601 → epoch milliseconds; None on absent / unparseable (never raises)."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso)
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp() * 1000.0


def map_lifecycle_events(
    events: Iterable[Mapping[str, Any]],
    *,
    run_id: str,
    attempts: Iterable[Mapping[str, Any]] = (),
    branches: Iterable[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Pure boundary mapper: ledger lifecycle events → normalized observer events.

    ``events`` carry event_type / payload / occurred_at; ``attempts`` carry
    id / turn_id / branch_id; ``branches`` carry id / parent_branch_id. Only this
    Run's Attempt / Wait lifecycle is kept. Parent linkage (for child→parent blame)
    is resolved from real lineage: a retry charges the attempt it retries, else a
    worker lane charges the attempt on its parent branch. A wait has no resolvable
    parent in the event payload, so it stays parentless (openPenalty still applies).
    """
    turn_to_attempt: dict[str, str] = {}
    branch_to_attempt: dict[str, str] = {}
    for a in attempts:
        aid = a.get("id")
        if not isinstance(aid, str):
            continue
        turn = a.get("turn_id")
        if isinstance(turn, str):
            turn_to_attempt[turn] = aid
        bid = a.get("branch_id")
        if isinstance(bid, str):
            branch_to_attempt[bid] = aid  # latest attempt on the branch wins
    branch_parent: dict[str, str] = {}
    for b in branches:
        bid = b.get("id")
        pid = b.get("parent_branch_id")
        if isinstance(bid, str) and isinstance(pid, str):
            branch_parent[bid] = pid

    def _attempt_parent(payload: Mapping[str, Any]) -> str | None:
        retry = payload.get("retry_of_turn_id")
        if isinstance(retry, str) and retry in turn_to_attempt:
            return turn_to_attempt[retry]
        bid = payload.get("branch_id")
        if isinstance(bid, str):
            pbid = branch_parent.get(bid)
            if pbid is not None and pbid in branch_to_attempt:
                return branch_to_attempt[pbid]
        return None

    out: list[dict[str, Any]] = []
    for ev in events:
        etype = ev.get("event_type")
        if etype not in _LIFECYCLE:
            continue
        payload = ev.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        if payload.get("run_id") != run_id:
            continue
        ts = _ms(ev.get("occurred_at"))
        if ts is None:
            continue
        if etype in (_ATTEMPT_START, _ATTEMPT_END):
            op_id = payload.get("attempt_id")
            if not isinstance(op_id, str) or not op_id:
                continue
            phase = "start" if etype == _ATTEMPT_START else "end"
            event: dict[str, Any] = {"op_id": op_id, "phase": phase, "ts_ms": ts}
            if phase == "start":
                parent = _attempt_parent(payload)
                if parent is not None and parent != op_id:
                    event["parent_id"] = parent
            else:
                status = payload.get("status")
                if isinstance(status, str):
                    event["status"] = status
            out.append(event)
        else:  # wait lifecycle
            op_id = payload.get("wait_id")
            if not isinstance(op_id, str) or not op_id:
                continue
            phase = "start" if etype == _WAIT_START else "end"
            event = {"op_id": op_id, "phase": phase, "ts_ms": ts}
            if phase == "end":
                status = payload.get("status")
                if isinstance(status, str):
                    event["status"] = status
            out.append(event)
    return out


async def observe_run_warnings(conv_id: str) -> dict[str, Any] | None:
    """Compute the latest Run's long-run warnings for one conversation (read-only).

    Returns the observer report (or None). None when shadow is off, the conversation
    has no Run, or any failure occurs — the bypass can never break or gate the Run.
    Writes nothing to the ledger: warnings are transient inferences, not facts.
    """
    if not settings.mediator_shadow_enabled:
        return None
    try:
        runs = await COORDINATOR.list_runs(conv_id)
        if not runs:
            return None
        run = runs[-1]  # latest by created_at
        events = await COORDINATOR.list_events(conv_id=conv_id)
        branches = await COORDINATOR.list_branches(run.id)
        attempts = await COORDINATOR.list_attempts(run.id)
        op_events = map_lifecycle_events(
            (
                {"event_type": e.event_type, "payload": e.payload, "occurred_at": e.occurred_at}
                for e in events
            ),
            run_id=run.id,
            attempts=(
                {"id": a.id, "turn_id": a.turn_id, "branch_id": a.branch_id} for a in attempts
            ),
            branches=(
                {"id": b.id, "parent_branch_id": b.parent_branch_id} for b in branches
            ),
        )
        report = observe_events(op_events)
        report["conv_id"] = conv_id
        report["run_id"] = run.id
        return report
    except Exception:  # bypass must never escape into the business path
        logger.debug("run-warnings bypass observation failed", exc_info=True)
        return None