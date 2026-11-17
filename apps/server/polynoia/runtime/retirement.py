"""Provable resource retirement (LingFrame P1-1).

P0-1 (``skill_routing``) drains in-flight references and proves a version folder is
safe to delete. This module adds the SECOND phase the doc asks for: retirement is
only *announced* once the underlying resources are demonstrably reclaimed, and a
failure produces a diagnostic leak report instead of a silent "cleanup ran".

Pattern borrowed from LingFrame ``卸载可证 GC`` (§3.4: LeakDetectionEvent + delayed
terminal event + hprof reference-chain dump) — Apache-2.0. REWRITTEN for Python; no
Java code is copied, and the 1,017-line reflection cleanup hooks are NOT needed.

Honest boundaries (doc §7.2 P1-1):
* No JVM/GC rhetoric. A skill is a prompt package — there is no Metaspace, no
  ClassLoader to unload. Python refcounting makes most reclamation immediately
  provable; the real difficulty is the host CLI **subprocess** and its background
  tasks, so the manifest is built around those.
* Evidence = a DECIDABLE reclamation signal (subprocess ``returncode`` observed,
  task ``.done()``, handle ``.closed``, weakref dead after ``gc.collect()``, path
  absent), never "the close function returned". ``close()`` may only ``terminate()``
  without reaping (see codex), so we poll the exit code after a bounded wait.
* An resource we cannot introspect is UNKNOWN, not a fabricated pass. UNKNOWN
  blocks the retired verdict unless an operator explicitly forces it.
* The terminal ``runtime.resource_retired`` fact is emitted ONLY on an all-pass
  verdict; otherwise ``runtime.resource_leak_detected`` carries the leak report.
  Both are observe-only AUDIT facts and NEVER gate recycling (recorder law).

The core (probes / verdict / report) is pure: no SQLAlchemy. The thin I/O boundary
(filesystem probe, gc/weakref, and the best-effort event append) lives at the bottom.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import logging
import tracemalloc
import weakref
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

logger = logging.getLogger("polynoia.runtime.retirement")

_MISSING = object()


class ResourceKind(StrEnum):
    SUBPROCESS = "subprocess"
    TASK = "task"
    HANDLE = "handle"
    WEAKREF = "weakref"
    PATH = "path"


class ResourceOutcome(StrEnum):
    RECLAIMED = "reclaimed"  # decidable signal proves the resource is gone
    LEAKED = "leaked"  # decidable signal proves the resource is still live
    UNKNOWN = "unknown"  # not introspectable — never counted as a pass


# Adapter hooks tag handles with these strings so adapters need not import this
# module (keeps the dependency one-way: retirement → nothing in adapters).
_KIND_BY_TAG = {
    "subprocess": ResourceKind.SUBPROCESS,
    "task": ResourceKind.TASK,
    "handle": ResourceKind.HANDLE,
}


@dataclass(frozen=True)
class ResourceCheck:
    kind: ResourceKind
    name: str
    outcome: ResourceOutcome
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "name": self.name,
            "outcome": self.outcome.value,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class RetirementVerdict:
    resource_id: str
    retired: bool
    drain_ok: bool
    checks: tuple[ResourceCheck, ...]
    reason: str
    forced: bool = False

    @property
    def leaks(self) -> tuple[ResourceCheck, ...]:
        return tuple(c for c in self.checks if c.outcome is ResourceOutcome.LEAKED)

    @property
    def unknowns(self) -> tuple[ResourceCheck, ...]:
        return tuple(c for c in self.checks if c.outcome is ResourceOutcome.UNKNOWN)

    def to_dict(self) -> dict[str, Any]:
        return {
            "resource_id": self.resource_id,
            "retired": self.retired,
            "drain_ok": self.drain_ok,
            "forced": self.forced,
            "reason": self.reason,
            "checks": [c.to_dict() for c in self.checks],
        }


# ── Pure decidable probes ─────────────────────────────────────────────


def probe_subprocess(proc: Any, name: str) -> ResourceCheck:
    """Poll the exit code. ``returncode is not None`` is the OS-level proof the
    child was reaped; ``None`` means it is still running (a real leak)."""
    if proc is None:
        return ResourceCheck(ResourceKind.SUBPROCESS, name, ResourceOutcome.RECLAIMED, "no handle")
    rc = getattr(proc, "returncode", _MISSING)
    if rc is _MISSING:
        return ResourceCheck(ResourceKind.SUBPROCESS, name, ResourceOutcome.UNKNOWN, "not pollable")
    if rc is not None:
        return ResourceCheck(ResourceKind.SUBPROCESS, name, ResourceOutcome.RECLAIMED, f"exit={rc}")
    return ResourceCheck(ResourceKind.SUBPROCESS, name, ResourceOutcome.LEAKED, "still running")


def probe_task(task: Any, name: str) -> ResourceCheck:
    if task is None:
        return ResourceCheck(ResourceKind.TASK, name, ResourceOutcome.RECLAIMED, "no task")
    done = getattr(task, "done", None)
    if not callable(done):
        return ResourceCheck(ResourceKind.TASK, name, ResourceOutcome.UNKNOWN, "not a task")
    if task.done():
        return ResourceCheck(ResourceKind.TASK, name, ResourceOutcome.RECLAIMED, "finished")
    return ResourceCheck(ResourceKind.TASK, name, ResourceOutcome.LEAKED, "still running")


def probe_handle(handle: Any, name: str) -> ResourceCheck:
    if handle is None:
        return ResourceCheck(ResourceKind.HANDLE, name, ResourceOutcome.RECLAIMED, "no handle")
    closed = getattr(handle, "closed", _MISSING)
    if closed is _MISSING:
        return ResourceCheck(ResourceKind.HANDLE, name, ResourceOutcome.UNKNOWN, "no .closed")
    if closed:
        return ResourceCheck(ResourceKind.HANDLE, name, ResourceOutcome.RECLAIMED, "closed")
    return ResourceCheck(ResourceKind.HANDLE, name, ResourceOutcome.LEAKED, "still open")


def collectable_check(ref: weakref.ref | None, name: str) -> ResourceCheck:
    """The universal backstop: after the caller drops every strong reference and
    runs ``gc.collect()``, a dead weakref proves the Python object graph (including
    any subprocess wrapper / SDK client it solely owned) was reclaimed. A live
    weakref means something still holds it — e.g. an uncancelled background task."""
    if ref is None:
        return ResourceCheck(ResourceKind.WEAKREF, name, ResourceOutcome.UNKNOWN, "not weakref-able")
    if ref() is None:
        return ResourceCheck(ResourceKind.WEAKREF, name, ResourceOutcome.RECLAIMED, "collected")
    return ResourceCheck(ResourceKind.WEAKREF, name, ResourceOutcome.LEAKED, "still referenced")


def verify_retirement(
    resource_id: str,
    *,
    drain_ok: bool,
    checks: Any,
    forced: bool = False,
) -> RetirementVerdict:
    """Combine the drain proof (P0-1) with the resource manifest into a verdict.

    A confirmed LEAK always blocks retirement, even when forced — forcing accepts
    an unverified/in-flight drain, it cannot make a still-running subprocess gone.
    UNKNOWN blocks unless forced. Only an all-RECLAIMED manifest is announced.
    """
    checks_t = tuple(checks)
    if any(c.outcome is ResourceOutcome.LEAKED for c in checks_t):
        return RetirementVerdict(resource_id, False, drain_ok, checks_t, "resource_leaked", forced)
    if not drain_ok and not forced:
        return RetirementVerdict(resource_id, False, drain_ok, checks_t, "drain_in_flight", forced)
    if any(c.outcome is ResourceOutcome.UNKNOWN for c in checks_t) and not forced:
        return RetirementVerdict(resource_id, False, drain_ok, checks_t, "resource_unverified", forced)
    reason = "forced_reclaimed" if forced else "reclaimed"
    return RetirementVerdict(resource_id, True, drain_ok, checks_t, reason, forced)


# ── Diagnostic leak report (LeakDetectionEvent + hprof analog) ────────


def referrers_summary(obj: Any, limit: int = 8) -> list[str]:
    """Type-level reference chain (the honest Python analog of an hprof dominator
    dump): WHO still holds the leaked object, by type name only. Bounded; never
    repr's user content."""
    if obj is None:
        return []
    with contextlib.suppress(Exception):
        return [type(r).__name__ for r in gc.get_referrers(obj)[:limit]]
    return []


def tracemalloc_summary(limit: int = 5) -> dict[str, Any]:
    """Top allocation sites IF tracemalloc is already tracing; otherwise an honest
    ``{"tracing": False}`` (we never silently enable it or fabricate a heap dump)."""
    if not tracemalloc.is_tracing():
        return {"tracing": False}
    with contextlib.suppress(Exception):
        stats = tracemalloc.take_snapshot().statistics("lineno")[:limit]
        return {
            "tracing": True,
            "top": [
                {
                    "file": s.traceback[0].filename,
                    "line": s.traceback[0].lineno,
                    "size_kb": round(s.size / 1024, 1),
                    "count": s.count,
                }
                for s in stats
            ],
        }
    return {"tracing": True, "top": []}


def build_leak_report(verdict: RetirementVerdict, *, handles: Any = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "resource_id": verdict.resource_id,
        "retired": verdict.retired,
        "drain_ok": verdict.drain_ok,
        "forced": verdict.forced,
        "reason": verdict.reason,
        "leaks": [c.to_dict() for c in verdict.leaks],
        "unknowns": [c.to_dict() for c in verdict.unknowns],
        "referrers": {},
        "tracemalloc": tracemalloc_summary(),
    }
    if handles:
        leaked_names = {c.name for c in verdict.leaks}
        for _tag, name, obj in handles:
            if name in leaked_names and obj is not None:
                report["referrers"][name] = referrers_summary(obj)
    return report


# ── Thin I/O boundary: session teardown + resource capture ────────────


def _safe_weakref(obj: Any) -> weakref.ref | None:
    try:
        return weakref.ref(obj)
    except TypeError:
        return None


def capture_handles(sess: Any) -> tuple[tuple[str, str, Any], ...]:
    """Read the OPTIONAL ``retirement_resources()`` hook (duck-typed, like the
    pool's existing ``is_busy`` / ``transport_dead`` probes). Must be called BEFORE
    close() nulls the handles. Sessions exposing nothing decidable return () and
    are proven by the weakref backstop alone."""
    hook = getattr(sess, "retirement_resources", None)
    if not callable(hook):
        return ()
    with contextlib.suppress(Exception):
        return tuple(hook() or ())
    return ()


async def reap_subprocess(proc: Any, timeout: float) -> None:
    """Give an already-terminated child a bounded chance to exit so its exit code
    becomes observable. Does NOT kill — close() owns termination; this only waits."""
    if proc is None or getattr(proc, "returncode", None) is not None:
        return
    if not callable(getattr(proc, "wait", None)):
        return
    with contextlib.suppress(Exception):
        await asyncio.wait_for(proc.wait(), timeout=timeout)


async def close_and_probe(
    sess: Any, *, subprocess_timeout: float = 2.0
) -> tuple[weakref.ref | None, tuple[tuple[str, str, Any], ...], list[ResourceCheck]]:
    """Phase 2 for one session: capture handles, close, then probe the OS-level
    resources. Returns (weakref, handles, checks) WITHOUT the weakref verdict — the
    caller must drop its own strong refs and ``gc.collect()`` before finalizing, so
    collectability is proven against the real reference graph, not this frame."""
    handles = capture_handles(sess)
    ref = _safe_weakref(sess)
    with contextlib.suppress(Exception):
        await sess.close()
    checks: list[ResourceCheck] = []
    for tag, name, obj in handles:
        kind = _KIND_BY_TAG.get(tag)
        if kind is ResourceKind.SUBPROCESS:
            await reap_subprocess(obj, subprocess_timeout)
            checks.append(probe_subprocess(obj, name))
        elif kind is ResourceKind.TASK:
            checks.append(probe_task(obj, name))
        elif kind is ResourceKind.HANDLE:
            checks.append(probe_handle(obj, name))
        else:
            checks.append(ResourceCheck(ResourceKind.HANDLE, name, ResourceOutcome.UNKNOWN, tag))
    return ref, handles, checks


def finalize_retirement(
    resource_id: str,
    ref: weakref.ref | None,
    handles: Any,
    checks: Any,
    *,
    drain_ok: bool = True,
    forced: bool = False,
) -> RetirementVerdict:
    """Append the weakref backstop and compute the verdict. CALLER CONTRACT: every
    strong reference to the session has been dropped and ``gc.collect()`` has run."""
    all_checks = list(checks)
    all_checks.append(collectable_check(ref, resource_id))
    return verify_retirement(resource_id, drain_ok=drain_ok, checks=all_checks, forced=forced)


def probe_path_absent(path: str | Path, name: str) -> ResourceCheck:
    """Filesystem proof for folder retirement (a skill version / whole skill)."""
    if not Path(path).exists():
        return ResourceCheck(ResourceKind.PATH, name, ResourceOutcome.RECLAIMED, "removed")
    return ResourceCheck(ResourceKind.PATH, name, ResourceOutcome.LEAKED, "still present")


async def record_retirement_event(
    verdict: RetirementVerdict,
    *,
    aggregate_type: str,
    aggregate_id: str,
    conv_id: str,
    idempotency_suffix: str,
    handles: Any = None,
) -> None:
    """Best-effort durable AUDIT fact + structured log. Emits ``resource_retired``
    only on an all-pass verdict, else ``resource_leak_detected`` with the report.
    NEVER raises into the recycler (recorder "never gate business" law). ``conv_id``
    may be "" for global (non-conv-scoped) skill retirement — the ledger keys conv_id
    as a plain indexed string with no FK."""
    if verdict.retired:
        logger.info("resource retired: %s (%s)", verdict.resource_id, verdict.reason)
    else:
        logger.warning(
            "resource retirement NOT proven: %s (%s) leaks=%s",
            verdict.resource_id,
            verdict.reason,
            [c.to_dict() for c in verdict.leaks],
        )
    try:
        from polynoia.governance.principals import DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID
        from polynoia.runtime.coordinator import EventStore
        from polynoia.runtime.events import EventEnvelope, payload_hash
        from polynoia.storage.db import SessionLocal

        if verdict.retired:
            event_type = "runtime.resource_retired"
            payload = verdict.to_dict()
        else:
            event_type = "runtime.resource_leak_detected"
            payload = build_leak_report(verdict, handles=handles)
        digest = payload_hash({"a": aggregate_id, "s": idempotency_suffix})[7:23]
        async with SessionLocal() as db:
            await EventStore().append(
                db,
                EventEnvelope(
                    event_type=event_type,
                    aggregate_type=aggregate_type,
                    aggregate_id=aggregate_id[:40],
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID,
                    idempotency_key=f"{event_type}:{digest}",
                    payload=payload,
                ),
                conv_id=conv_id,
            )
            await db.commit()
    except Exception:
        logger.debug("retirement event append skipped", exc_info=True)
