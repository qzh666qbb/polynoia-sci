"""Skill version gray-release routing + drain retirement (LingFrame P0-1).

Polynoia skills are the de-facto plugin system, but install was all-or-nothing and
uninstall deleted the folder outright: a broken skill hit every session with no
rollback. This module adds the governed evolution path — multiple versions coexist,
an operator ramps weight (a NEW version defaults to weight 0), admission is stopped
independently of lifecycle, in-flight references drain to zero on an event signal,
and only then is one precise ``skill_id:version`` retired.

Pattern borrowed from LingFrame ``core/routing/ProviderWeightRouter.java`` (immutable
WeightState snapshot + ``epoch:sequence`` revision optimistic concurrency, conflict
NOT auto-retried; all-zero-weight fallback to the first candidate; precise
``lingId:version`` retirement) and ``core/ling/LingInstance.java`` /
``DefaultLingLifecycleEngine.java`` (admission independent of lifecycle; beginInvocation
register-then-recheck; exit() signals idle at zero; awaitIdle(timeout) with a
configurable force/abort dual strategy + an active-invocation summary) — Apache-2.0.
REWRITTEN for Python asyncio; no Java code is copied.

Honest boundaries (doc §7.1 P0-1 / §6.3):
* Skill gray-release is "which SESSION reads which version of the prompt", NOT traffic
  splitting. There is no "never 404" analog: a skill is context text, not a routed
  request, so a retired version simply stops being selected.
* A session is VERSION-STICKY: once pinned it keeps that version for the session's
  life even if weight drops to 0 or admission stops, otherwise the prompt would
  contradict itself turn to turn. Only NEW sessions pick by weight.
* Retirement proves "no in-flight reference + the folder is safe to delete" — it does
  NOT delete files itself (that is ``skills.remove_skill_version``) and does NOT promise
  GC-level reclamation (that resource proof is P1-1).
* Routing only engages once an operator has published weights for a skill. With no
  snapshot entry every resolver returns None and the live folder is served unchanged,
  so existing single-version skills behave exactly as before.

Pure in-memory module: no SQLAlchemy, no filesystem I/O. ``to_state`` / ``restore_state``
give the control plane a pull-able snapshot (LingFrame deliberately emits no weight-change
event to avoid an event storm); the version FILES live in ``skills.py``.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from polynoia.runtime.events import payload_hash

ROUTING_SCHEMA = "polynoia.skill-routing/v1"


def _now() -> str:
    return datetime.now(UTC).isoformat()


# ── Immutable weight snapshot (LingFrame WeightState) ──────────────────


@dataclass(frozen=True)
class VersionWeight:
    """One candidate version's ramp weight. ``weight`` is a non-negative integer;
    a newly published version defaults to 0 (coexists but takes no new sessions)."""

    skill_id: str
    version: str
    weight: int

    def __post_init__(self) -> None:
        if self.weight < 0:
            raise ValueError(f"weight must be >= 0: {self.skill_id}:{self.version}={self.weight}")

    def to_dict(self) -> dict[str, Any]:
        return {"skill_id": self.skill_id, "version": self.version, "weight": self.weight}


@dataclass(frozen=True)
class WeightSnapshot:
    """Immutable, deterministically hashed routing snapshot at a revision."""

    revision: int
    weights: tuple[VersionWeight, ...]
    sha256: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": ROUTING_SCHEMA,
            "revision": self.revision,
            "weights": [w.to_dict() for w in self.weights],
            "sha256": self.sha256,
        }

    def for_skill(self, skill_id: str) -> tuple[VersionWeight, ...]:
        return tuple(w for w in self.weights if w.skill_id == skill_id)


def build_snapshot(revision: int, weights: Iterable[VersionWeight]) -> WeightSnapshot:
    """Sort + de-dup (last wins per ``skill_id:version``) then hash. Two semantically
    equal weight sets always produce the same snapshot sha (one hashing convention:
    ``runtime.events.payload_hash``, shared with contracts / provenance)."""
    dedup: dict[tuple[str, str], VersionWeight] = {}
    for w in weights:
        dedup[(w.skill_id, w.version)] = w
    ordered = tuple(dedup[k] for k in sorted(dedup))
    sha = payload_hash(
        {"schema": ROUTING_SCHEMA, "revision": revision, "weights": [w.to_dict() for w in ordered]}
    )
    return WeightSnapshot(revision=revision, weights=ordered, sha256=sha)


class WeightConflictError(RuntimeError):
    """Optimistic-revision mismatch on publish. Raised, NEVER auto-retried — the
    conflict is handed back to the operator (LingFrame ConcurrentModificationException)."""


# ── In-flight reference + retirement result ────────────────────────────


@dataclass(frozen=True)
class InFlightRef:
    """One live reference to a version. ``holder`` is a session or turn id."""

    holder: str
    acquired_at: str = field(default_factory=_now)

    def to_dict(self) -> dict[str, Any]:
        return {"holder": self.holder, "acquired_at": self.acquired_at}


@dataclass(frozen=True)
class RetirementResult:
    """Outcome of a drain retirement. ``retired`` means "safe to delete the folder",
    not "files deleted" and not "GC-proven". ``in_flight`` is the active-reference
    summary captured at decision time (empty on a clean drain)."""

    skill_id: str
    version: str
    retired: bool
    forced: bool
    timed_out: bool
    in_flight: tuple[InFlightRef, ...]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "skill_id": self.skill_id,
            "version": self.version,
            "retired": self.retired,
            "forced": self.forced,
            "timed_out": self.timed_out,
            "in_flight": [r.to_dict() for r in self.in_flight],
            "reason": self.reason,
        }


# ── Router ─────────────────────────────────────────────────────────────


class SkillRouter:
    """Process-wide gray-release router. Weight publishing is CAS-guarded by revision;
    selection is session-sticky; retirement drains in-flight references on an
    ``asyncio.Event`` (the awaitIdle analog). acquire/release/select run on the event
    loop thread (asyncio.Event is not thread-safe); a cheap Lock guards the dicts so a
    sync control-plane caller cannot corrupt them mid-mutation."""

    def __init__(self, *, rng: random.Random | None = None) -> None:
        self._lock = Lock()
        self._snapshot = build_snapshot(0, [])
        self._pins: dict[str, dict[str, str]] = {}
        self._admission: dict[tuple[str, str], bool] = {}
        self._inflight: dict[tuple[str, str], dict[str, InFlightRef]] = {}
        self._idle: dict[tuple[str, str], asyncio.Event] = {}
        self._rng = rng if rng is not None else random.Random()

    # -- snapshot / publish ------------------------------------------------

    @property
    def snapshot(self) -> WeightSnapshot:
        with self._lock:
            return self._snapshot

    def has_routing(self, skill_id: str) -> bool:
        """True once an operator has published any version weight for this skill.
        The fast in-memory guard that keeps the default (unrouted) path free of I/O."""
        with self._lock:
            return bool(self._snapshot.for_skill(skill_id))

    def set_weights(
        self, weights: Iterable[VersionWeight], *, expected_revision: int
    ) -> WeightSnapshot:
        """Replace the whole weight set under optimistic concurrency. A stale
        ``expected_revision`` raises WeightConflictError (no auto-retry)."""
        with self._lock:
            return self._replace_locked(list(weights), expected_revision)

    def publish_version(
        self, skill_id: str, version: str, *, expected_revision: int, weight: int = 0
    ) -> WeightSnapshot:
        """Add/replace ONE version, preserving the others. Defaults to weight 0 so a
        new version coexists without taking new sessions until explicitly ramped."""
        with self._lock:
            merged = [
                w for w in self._snapshot.weights if (w.skill_id, w.version) != (skill_id, version)
            ]
            merged.append(VersionWeight(skill_id, version, weight))
            return self._replace_locked(merged, expected_revision)

    def _replace_locked(
        self, weights: list[VersionWeight], expected_revision: int
    ) -> WeightSnapshot:
        if expected_revision != self._snapshot.revision:
            raise WeightConflictError(
                f"revision conflict: expected {expected_revision}, "
                f"current {self._snapshot.revision}"
            )
        self._snapshot = build_snapshot(self._snapshot.revision + 1, weights)
        for w in self._snapshot.weights:
            self._admission.setdefault((w.skill_id, w.version), True)
        return self._snapshot

    # -- admission (停流, independent of lifecycle) ------------------------

    def stop_admission(self, skill_id: str, version: str) -> None:
        """Block NEW references only. In-flight holders keep their version; weight is
        untouched. This is "停流" separated from "停命" (LingFrame setAcceptNewRequests)."""
        with self._lock:
            self._admission[(skill_id, version)] = False

    def start_admission(self, skill_id: str, version: str) -> None:
        with self._lock:
            self._admission[(skill_id, version)] = True

    def is_admitted(self, skill_id: str, version: str) -> bool:
        with self._lock:
            return self._admission.get((skill_id, version), True)

    # -- selection (session-sticky) ---------------------------------------

    def pinned_version(self, session_key: str, skill_id: str) -> str | None:
        with self._lock:
            return self._pins.get(session_key, {}).get(skill_id)

    def select_version(
        self, skill_id: str, *, session_key: str | None, available: Sequence[str]
    ) -> str | None:
        """Pick the version this session reads. Returns None when no routing is
        configured or no candidate is available on disk (caller serves the live folder).

        Sticky: an already-pinned session keeps its version even at weight 0 / stopped
        admission. New sessions pick by weight among admitted, available candidates;
        an all-zero pool falls back to the first candidate (no silent empty spin)."""
        avail = set(available)
        with self._lock:
            candidates = self._snapshot.for_skill(skill_id)
            if not candidates:
                return None
            live = [w for w in candidates if w.version in avail]
            if not live:
                return None
            if session_key is not None:
                pinned = self._pins.get(session_key, {}).get(skill_id)
                if pinned is not None and pinned in avail and any(
                    w.version == pinned for w in candidates
                ):
                    # An existing pin is an in-flight reference, not a new request:
                    # register it regardless of admission so drain can see it.
                    self._register_locked(skill_id, pinned, session_key)
                    return pinned
            eligible = [
                w
                for w in live
                if self._admission.get((skill_id, w.version), True) and w.weight > 0
            ]
            pool = eligible or live
            chosen = self._weighted_pick(pool)
            if session_key is not None:
                self._pins.setdefault(session_key, {})[skill_id] = chosen.version
                self._register_locked(skill_id, chosen.version, session_key)
            return chosen.version

    def _weighted_pick(self, pool: list[VersionWeight]) -> VersionWeight:
        total = sum(w.weight for w in pool)
        if total <= 0:
            return pool[0]
        needle = self._rng.random() * total
        acc = 0
        for w in pool:
            acc += w.weight
            if needle < acc:
                return w
        return pool[-1]

    # -- in-flight registry (beginInvocation / exit) ----------------------

    def acquire(self, skill_id: str, version: str, holder: str) -> bool:
        """Register a NEW in-flight reference. Refused (False) when admission is
        stopped and the holder is not already registered — 停流只挡新请求,不打断在途."""
        with self._lock:
            key = (skill_id, version)
            refs = self._inflight.get(key, {})
            if holder in refs:
                return True
            if not self._admission.get(key, True):
                return False
            self._register_locked(skill_id, version, holder)
            return True

    def release(self, skill_id: str, version: str, holder: str) -> None:
        """Drop a reference; signal idle the instant the count reaches zero. Also
        clears a session pin held by this holder so a later select re-picks."""
        with self._lock:
            key = (skill_id, version)
            refs = self._inflight.get(key)
            if refs and holder in refs:
                del refs[holder]
                if not refs:
                    self._idle_event_locked(key).set()
            pin = self._pins.get(holder)
            if pin and pin.get(skill_id) == version:
                pin.pop(skill_id, None)
                if not pin:
                    self._pins.pop(holder, None)

    def _register_locked(self, skill_id: str, version: str, holder: str) -> None:
        key = (skill_id, version)
        refs = self._inflight.setdefault(key, {})
        if holder not in refs:
            refs[holder] = InFlightRef(holder=holder)
            self._idle_event_locked(key).clear()

    def active_refs(self, skill_id: str, version: str) -> tuple[InFlightRef, ...]:
        with self._lock:
            refs = self._inflight.get((skill_id, version), {})
            return tuple(refs[h] for h in sorted(refs))

    def active_count(self, skill_id: str, version: str) -> int:
        with self._lock:
            return len(self._inflight.get((skill_id, version), {}))

    def _idle_event_locked(self, key: tuple[str, str]) -> asyncio.Event:
        ev = self._idle.get(key)
        if ev is None:
            ev = asyncio.Event()
            # No live reference yet → idle is already true.
            if not self._inflight.get(key):
                ev.set()
            self._idle[key] = ev
        return ev

    # -- drain retirement (awaitIdle) -------------------------------------

    async def retire(
        self,
        skill_id: str,
        version: str,
        *,
        timeout: float,
        force_on_timeout: bool = True,
    ) -> RetirementResult:
        """Stop admission, then wait for in-flight references to drain to zero.

        Clean drain → retired (safe to delete). Timeout with ``force_on_timeout`` →
        retired but ``forced`` (FORCE_DRAIN: proceed despite the summarized holders).
        Timeout without force → aborted, admission restored, nothing retired. Only the
        exact ``skill_id:version`` key is touched — never a prefix (so retiring
        ``user-ling`` cannot clear ``user-ling-v2``)."""
        key = (skill_id, version)
        with self._lock:
            prior_admission = self._admission.get(key, True)
            self._admission[key] = False
            ev = self._idle_event_locked(key)
        timed_out = False
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout)
        except TimeoutError:
            timed_out = True
        with self._lock:
            refs = tuple(
                self._inflight.get(key, {})[h] for h in sorted(self._inflight.get(key, {}))
            )
            if not timed_out:
                self._forget_locked(key)
                return RetirementResult(
                    skill_id, version, True, False, False, (), "drained"
                )
            if force_on_timeout:
                self._forget_locked(key)
                return RetirementResult(
                    skill_id, version, True, True, True, refs, "force_drain_timeout"
                )
            self._admission[key] = prior_admission
            return RetirementResult(
                skill_id, version, False, False, True, refs, "aborted_timeout_in_flight"
            )

    def _forget_locked(self, key: tuple[str, str]) -> None:
        """Drop all routing state for one exact version after a successful retire:
        the weight candidate (revision bumps), in-flight refs, idle event, admission,
        and any sticky pin. Sibling versions and other skills are never touched."""
        skill_id, version = key
        remaining = [
            w for w in self._snapshot.weights if (w.skill_id, w.version) != key
        ]
        self._snapshot = build_snapshot(self._snapshot.revision + 1, remaining)
        self._inflight.pop(key, None)
        self._idle.pop(key, None)
        self._admission.pop(key, None)
        for session in list(self._pins):
            pin = self._pins[session]
            if pin.get(skill_id) == version:
                pin.pop(skill_id, None)
                if not pin:
                    self._pins.pop(session, None)

    # -- control-plane snapshot pull (no weight-change event) -------------

    def to_state(self) -> dict[str, Any]:
        """Pull-able routing state: snapshot + sticky pins + admission. In-flight
        references and idle events are process-runtime and are NOT serialized."""
        with self._lock:
            return {
                "schema": ROUTING_SCHEMA,
                "snapshot": self._snapshot.to_dict(),
                "pins": {s: dict(p) for s, p in self._pins.items()},
                "admission": [
                    {"skill_id": s, "version": v, "admitted": admitted}
                    for (s, v), admitted in self._admission.items()
                ],
            }

    def restore_state(self, state: dict[str, Any]) -> None:
        """Restore weights + pins + admission from a pulled snapshot (e.g. after a
        restart). Live in-flight references start empty; a sticky select re-registers
        them on demand."""
        snap = state.get("snapshot") or {}
        weights = [
            VersionWeight(w["skill_id"], w["version"], int(w["weight"]))
            for w in snap.get("weights", [])
        ]
        with self._lock:
            self._snapshot = build_snapshot(int(snap.get("revision", 0)), weights)
            self._pins = {s: dict(p) for s, p in (state.get("pins") or {}).items()}
            self._admission = {
                (a["skill_id"], a["version"]): bool(a["admitted"])
                for a in (state.get("admission") or [])
            }
            self._inflight = {}
            self._idle = {}


# Process-wide router shared by the identity layer + sandbox native delivery.
SKILL_ROUTER = SkillRouter()
