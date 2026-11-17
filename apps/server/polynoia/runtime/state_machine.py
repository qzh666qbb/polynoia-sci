"""Declarative aggregate state machines + transition history ring (LingFrame P0-3).

OpenRath's coordinator already converges authoritative writes and CAS-advances
heads, but the Run / Branch / Attempt state machines were §11.4 / §11.5 skeletons:
legal edges lived implicitly at each call site and there was no audit trail of
*how* a status was reached. This module makes the legal edges a single declarative
table per aggregate and adds the four-state CAS result + a bounded transition ring.

Pattern borrowed from LingFrame ``core/fsm/StateMachine.java`` (OK / IDEMPOTENT /
ILLEGAL / CONFLICT + TransitionRingBuffer) and ``RuntimeStatus`` intent suppression
(STOPPING only -> REMOVED) — Apache-2.0. REWRITTEN for Python as pure functions over
the existing runtime vocabulary; no Java code is copied.

Cross-validation, not a refactor (doc §7.1 P0-3 boundary):
* The tables enumerate every edge the coordinator / recovery / wait paths already
  exercise, so wiring them through :func:`classify_transition` changes no legal
  business flow.
* ``cancelling`` is an INTENT-LOCKED Run state: its only legal successor is
  ``cancelled``. The matrix therefore *physically suppresses* a recovery-success
  (``recovering -> running``) or a late fact-improvement from overwriting a cancel
  in progress — the LingFrame "意图态压制事实好转" write priority.
* This module is pure: no SQLAlchemy, no I/O. The recorder's "never gate business"
  law is untouched — classification only guards the coordinator's authoritative
  write side, and the bypass recorder already swallows every ledger failure.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from threading import Lock

# ── Aggregate state vocabulary (storage.models §11.4 / §11.5 / §7.1) ──
#
# Run:     created | queued | running | waiting | recovering | completed | failed
#          | cancelled | superseded   (+ cancelling intent, see below)
# Branch:  active | waiting | completed | failed | cancelled | detached | merged
# Attempt: running | completed | failed | cancelled

RUN_TERMINAL = frozenset({"completed", "failed", "cancelled", "superseded"})
BRANCH_TERMINAL = frozenset({"failed", "cancelled", "merged", "detached"})
ATTEMPT_TERMINAL = frozenset({"completed", "failed", "cancelled"})

# ``cancelling`` is the explicit cancel INTENT (LingFrame STOPPING analog): the Run
# has been asked to stop but is not yet terminal. It is intent-locked — the only
# legal successor is ``cancelled`` — so recovery / late signals cannot resurrect it.
RUN_CANCEL_INTENT = "cancelling"
# Intent states that suppress recovery and fact-improvement (only the cancel intent
# is hard-locked; ``recovering`` is owned by the recovery coordinator itself).
RUN_INTENT_LOCKED = frozenset({RUN_CANCEL_INTENT})

# ── Declarative legal-transition tables (current -> allowed successors) ──
#
# A terminal state maps to the empty set: it never transitions again. Continuation
# / retry create a CHILD Run or a NEW Attempt instead of resurrecting the old one.

RUN_TRANSITIONS: dict[str, frozenset[str]] = {
    "created": frozenset(
        {"queued", "running", "waiting", "recovering", "cancelling",
         "completed", "failed", "superseded"}
    ),
    "queued": frozenset(
        {"running", "waiting", "recovering", "cancelling",
         "completed", "failed", "superseded"}
    ),
    "running": frozenset(
        {"waiting", "recovering", "cancelling", "completed", "failed", "superseded"}
    ),
    "waiting": frozenset(
        {"running", "recovering", "cancelling", "completed", "failed", "superseded"}
    ),
    "recovering": frozenset(
        {"running", "waiting", "cancelling", "completed", "failed", "superseded"}
    ),
    # INTENT LOCK: a cancel in progress may only finalize to cancelled. This single
    # row is what physically suppresses "recovery success overwrites cancelling".
    "cancelling": frozenset({"cancelled"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "superseded": frozenset(),
}

# A Branch lane re-activates on worker retry (a NEW Attempt on the SAME lane), so
# completed / failed / cancelled are re-activatable; merged / detached are terminal.
BRANCH_TRANSITIONS: dict[str, frozenset[str]] = {
    "active": frozenset({"waiting", "completed", "failed", "cancelled", "detached", "merged"}),
    "waiting": frozenset({"active", "completed", "failed", "cancelled", "detached", "merged"}),
    "completed": frozenset({"active"}),
    "failed": frozenset({"active"}),
    "cancelled": frozenset({"active"}),
    "detached": frozenset(),
    "merged": frozenset(),
}

# An Attempt is immutable once terminal (§7.3.6: retry never overwrites the old one).
ATTEMPT_TRANSITIONS: dict[str, frozenset[str]] = {
    "running": frozenset({"completed", "failed", "cancelled"}),
    "completed": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}

TABLES: dict[str, dict[str, frozenset[str]]] = {
    "runtime_run": RUN_TRANSITIONS,
    "runtime_branch": BRANCH_TRANSITIONS,
    "runtime_attempt": ATTEMPT_TRANSITIONS,
}


class TransitionOutcome(StrEnum):
    """The four-state CAS result (LingFrame StateMachine.TransitionResult)."""

    OK = "ok"  # legal edge, applied
    IDEMPOTENT = "idempotent"  # already in the target state, no-op
    ILLEGAL = "illegal"  # edge forbidden by the table, suppressed
    CONFLICT = "conflict"  # optimistic-version mismatch, suppressed


def table_for(aggregate_type: str) -> dict[str, frozenset[str]]:
    """Return the transition table for an aggregate type (raises on unknown)."""
    try:
        return TABLES[aggregate_type]
    except KeyError:  # pragma: no cover - programmer error
        raise KeyError(f"no transition table for aggregate {aggregate_type!r}") from None


def classify_transition(
    table: dict[str, frozenset[str]],
    current: str,
    target: str,
    *,
    expected_version: int | None = None,
    actual_version: int | None = None,
) -> TransitionOutcome:
    """Pure four-state classification of ``current -> target``.

    Order: an already-reached target is IDEMPOTENT (a re-observed signal never
    duplicates work); then an optimistic-version mismatch is CONFLICT (the caller
    read a stale head); then the declarative table decides OK vs ILLEGAL. An unknown
    current state or a target outside the allowed set is ILLEGAL.
    """
    if current == target:
        return TransitionOutcome.IDEMPOTENT
    if (
        expected_version is not None
        and actual_version is not None
        and expected_version != actual_version
    ):
        return TransitionOutcome.CONFLICT
    allowed = table.get(current)
    if allowed is not None and target in allowed:
        return TransitionOutcome.OK
    return TransitionOutcome.ILLEGAL


def suppresses_recovery(status: str) -> bool:
    """True when a Run status is an intent lock that recovery must not overwrite."""
    return status in RUN_INTENT_LOCKED


# ── Bounded transition history ring (LingFrame TransitionRingBuffer(64)) ──
#
# In-process recent-history view for "how did this status get here" auditing. The
# DURABLE audit trail is the ``runtime.state_transition`` event (queryable via the
# EventStore); this ring is the fast bounded snapshot, not a new table (doc P0-3).

RING_CAPACITY = 64


@dataclass(frozen=True)
class TransitionRecord:
    """One classified transition attempt (applied or suppressed)."""

    aggregate_type: str
    aggregate_id: str
    from_status: str
    to_status: str
    outcome: str
    reason: str | None
    version: int
    at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def to_dict(self) -> dict[str, object]:
        return {
            "aggregate_type": self.aggregate_type,
            "aggregate_id": self.aggregate_id,
            "from_status": self.from_status,
            "to_status": self.to_status,
            "outcome": self.outcome,
            "reason": self.reason,
            "version": self.version,
            "at": self.at,
        }


class TransitionRing:
    """Thread-safe bounded ring of recent transitions (oldest evicted at capacity)."""

    def __init__(self, capacity: int = RING_CAPACITY) -> None:
        self._capacity = max(1, capacity)
        self._buf: deque[TransitionRecord] = deque(maxlen=self._capacity)
        self._lock = Lock()

    @property
    def capacity(self) -> int:
        return self._capacity

    def record(self, rec: TransitionRecord) -> None:
        with self._lock:
            self._buf.append(rec)

    def history(
        self, aggregate_id: str | None = None, *, limit: int | None = None
    ) -> list[TransitionRecord]:
        """Recent transitions, newest first; optionally filtered by aggregate."""
        with self._lock:
            items = list(self._buf)
        if aggregate_id is not None:
            items = [r for r in items if r.aggregate_id == aggregate_id]
        items.reverse()
        if limit is not None:
            items = items[: max(0, limit)]
        return items

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buf)


# Process-wide ring shared by the coordinator + recovery write paths.
TRANSITION_RING = TransitionRing()
