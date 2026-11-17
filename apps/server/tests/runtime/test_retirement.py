"""LingFrame P1-1: provable resource retirement.

Freezes the honest acceptance semantics: retirement is announced ONLY when every
resource check is a decidable RECLAIMED signal (subprocess exit code / task done /
handle closed / weakref collected / path absent). A confirmed leak blocks even a
forced drain; an un-introspectable resource is UNKNOWN, never a fabricated pass.
The terminal event is delayed until evidence is complete; failure yields a leak
report instead. No JVM/GC rhetoric — these are Python refcount/subprocess signals.
"""

from __future__ import annotations

import asyncio
import gc
import tracemalloc
import weakref

import pytest
from sqlalchemy import select

from polynoia.runtime import retirement as ret
from polynoia.runtime.events import REGISTRY, Owner
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


# ── Fakes (decidable public attrs only) ───────────────────────────────


class FakeProc:
    def __init__(self, returncode: int | None = None) -> None:
        self.returncode = returncode

    async def wait(self) -> int:
        self.returncode = 0
        return 0


class StuckProc:
    """terminate() was called but the child never exits within the reap window."""

    returncode = None

    async def wait(self) -> int:
        await asyncio.sleep(10)
        return 0


class FakeTask:
    def __init__(self, done: bool) -> None:
        self._done = done

    def done(self) -> bool:
        return self._done


class FakeHandle:
    def __init__(self, closed: bool) -> None:
        self.closed = closed


class FakeSession:
    def __init__(self, proc=None, task=None, *, kill_on_close: bool = True) -> None:
        self.session_id = "sess-fake"
        self._proc = proc
        self._task = task
        self._kill = kill_on_close
        self.was_closed = False

    def retirement_resources(self):
        out = []
        if self._proc is not None:
            out.append(("subprocess", "p", self._proc))
        if self._task is not None:
            out.append(("task", "t", self._task))
        return tuple(out)

    async def close(self) -> None:
        self.was_closed = True
        if self._kill:
            if self._proc is not None:
                self._proc.returncode = 0
            if self._task is not None:
                self._task._done = True
        self._proc = None
        self._task = None


# ── Pure probes ───────────────────────────────────────────────────────


def test_probe_subprocess_states() -> None:
    assert ret.probe_subprocess(None, "p").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_subprocess(FakeProc(0), "p").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_subprocess(FakeProc(-9), "p").detail == "exit=-9"
    assert ret.probe_subprocess(FakeProc(None), "p").outcome is ret.ResourceOutcome.LEAKED
    assert ret.probe_subprocess(object(), "p").outcome is ret.ResourceOutcome.UNKNOWN


def test_probe_task_states() -> None:
    assert ret.probe_task(None, "t").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_task(FakeTask(True), "t").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_task(FakeTask(False), "t").outcome is ret.ResourceOutcome.LEAKED
    assert ret.probe_task(object(), "t").outcome is ret.ResourceOutcome.UNKNOWN


def test_probe_handle_states() -> None:
    assert ret.probe_handle(None, "h").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_handle(FakeHandle(True), "h").outcome is ret.ResourceOutcome.RECLAIMED
    assert ret.probe_handle(FakeHandle(False), "h").outcome is ret.ResourceOutcome.LEAKED
    assert ret.probe_handle(object(), "h").outcome is ret.ResourceOutcome.UNKNOWN


def test_collectable_check_states() -> None:
    assert ret.collectable_check(None, "w").outcome is ret.ResourceOutcome.UNKNOWN
    obj = FakeHandle(True)  # a class instance is weakref-able; object() is not
    ref = weakref.ref(obj)
    assert ret.collectable_check(ref, "w").outcome is ret.ResourceOutcome.LEAKED
    del obj
    gc.collect()
    assert ret.collectable_check(ref, "w").outcome is ret.ResourceOutcome.RECLAIMED


def test_probe_path_absent(tmp_path) -> None:
    gone = tmp_path / "missing"
    assert ret.probe_path_absent(gone, "f").outcome is ret.ResourceOutcome.RECLAIMED
    here = tmp_path / "present"
    here.mkdir()
    assert ret.probe_path_absent(here, "f").outcome is ret.ResourceOutcome.LEAKED


# ── Verdict combinator ────────────────────────────────────────────────


def _ok(name: str = "p") -> ret.ResourceCheck:
    return ret.ResourceCheck(ret.ResourceKind.SUBPROCESS, name, ret.ResourceOutcome.RECLAIMED)


def _leak(name: str = "p") -> ret.ResourceCheck:
    return ret.ResourceCheck(ret.ResourceKind.SUBPROCESS, name, ret.ResourceOutcome.LEAKED)


def _unknown(name: str = "p") -> ret.ResourceCheck:
    return ret.ResourceCheck(ret.ResourceKind.HANDLE, name, ret.ResourceOutcome.UNKNOWN)


def test_verify_all_reclaimed() -> None:
    v = ret.verify_retirement("r", drain_ok=True, checks=[_ok()])
    assert v.retired and v.reason == "reclaimed" and not v.forced


def test_verify_leak_blocks_even_forced() -> None:
    v = ret.verify_retirement("r", drain_ok=True, checks=[_leak()], forced=True)
    assert not v.retired and v.reason == "resource_leaked" and v.forced


def test_verify_drain_in_flight() -> None:
    v = ret.verify_retirement("r", drain_ok=False, checks=[_ok()])
    assert not v.retired and v.reason == "drain_in_flight"


def test_verify_forced_overrides_drain() -> None:
    v = ret.verify_retirement("r", drain_ok=False, checks=[_ok()], forced=True)
    assert v.retired and v.reason == "forced_reclaimed"


def test_verify_unknown_blocks_unless_forced() -> None:
    v = ret.verify_retirement("r", drain_ok=True, checks=[_unknown()])
    assert not v.retired and v.reason == "resource_unverified"
    vf = ret.verify_retirement("r", drain_ok=True, checks=[_unknown()], forced=True)
    assert vf.retired and vf.reason == "forced_reclaimed"


def test_verdict_properties_and_dict() -> None:
    v = ret.verify_retirement("r", drain_ok=True, checks=[_ok(), _leak("q"), _unknown("u")])
    assert [c.name for c in v.leaks] == ["q"]
    assert [c.name for c in v.unknowns] == ["u"]
    d = v.to_dict()
    assert d["resource_id"] == "r" and len(d["checks"]) == 3
    assert d["checks"][0]["outcome"] == "reclaimed"


# ── Leak report (hprof / tracemalloc analog) ──────────────────────────


def test_referrers_summary_type_level_and_bounded() -> None:
    obj = object()
    holders = [obj for _ in range(20)]
    names = ret.referrers_summary(obj, limit=3)
    assert len(names) <= 3
    assert "list" in names
    assert ret.referrers_summary(None) == []
    del holders


def test_tracemalloc_summary_honest_when_disabled() -> None:
    assert not tracemalloc.is_tracing()
    assert ret.tracemalloc_summary() == {"tracing": False}


def test_tracemalloc_summary_when_enabled() -> None:
    tracemalloc.start()
    try:
        _blob = bytearray(1024)
        snap = ret.tracemalloc_summary(limit=3)
        assert snap["tracing"] is True
        assert isinstance(snap["top"], list) and len(snap["top"]) <= 3
    finally:
        tracemalloc.stop()


def test_build_leak_report_carries_referrers() -> None:
    proc = FakeProc(None)
    v = ret.verify_retirement("r", drain_ok=True, checks=[_leak("p")])
    report = ret.build_leak_report(v, handles=[("subprocess", "p", proc)])
    assert report["reason"] == "resource_leaked"
    assert report["leaks"][0]["name"] == "p"
    assert "p" in report["referrers"]
    assert report["tracemalloc"] == {"tracing": False}


# ── Capture + reap + close_and_probe ──────────────────────────────────


def test_capture_handles_optional_hook() -> None:
    assert ret.capture_handles(object()) == ()
    sess = FakeSession(FakeProc(0), FakeTask(True))
    assert len(ret.capture_handles(sess)) == 2

    class Boom:
        def retirement_resources(self):
            raise RuntimeError("boom")

    assert ret.capture_handles(Boom()) == ()


async def test_reap_subprocess_observes_exit() -> None:
    proc = FakeProc(None)
    await ret.reap_subprocess(proc, timeout=0.2)
    assert proc.returncode == 0


async def test_reap_subprocess_timeout_is_suppressed() -> None:
    proc = StuckProc()
    await ret.reap_subprocess(proc, timeout=0.05)
    assert proc.returncode is None  # still running — honest leak, not a fake pass


async def test_reap_skips_already_exited() -> None:
    proc = FakeProc(3)
    await ret.reap_subprocess(proc, timeout=0.05)
    assert proc.returncode == 3


async def test_close_and_probe_clean() -> None:
    sess = FakeSession(FakeProc(None), FakeTask(False), kill_on_close=True)
    ref, handles, checks = await ret.close_and_probe(sess, subprocess_timeout=0.2)
    assert sess.was_closed
    assert len(handles) == 2
    assert all(c.outcome is ret.ResourceOutcome.RECLAIMED for c in checks)
    assert ref is not None


async def test_close_and_probe_leak() -> None:
    sess = FakeSession(StuckProc(), FakeTask(False), kill_on_close=False)
    _ref, _handles, checks = await ret.close_and_probe(sess, subprocess_timeout=0.05)
    assert any(c.kind is ret.ResourceKind.SUBPROCESS and c.outcome is ret.ResourceOutcome.LEAKED for c in checks)
    assert any(c.kind is ret.ResourceKind.TASK and c.outcome is ret.ResourceOutcome.LEAKED for c in checks)


async def test_two_phase_finalizes_retired() -> None:
    sess = FakeSession(FakeProc(None), FakeTask(False), kill_on_close=True)
    ref, handles, checks = await ret.close_and_probe(sess, subprocess_timeout=0.2)
    del sess
    gc.collect()
    v = ret.finalize_retirement("r", ref, handles, checks)
    assert v.retired
    assert all(c.outcome is ret.ResourceOutcome.RECLAIMED for c in v.checks)


async def test_weakref_backstop_detects_retained_session() -> None:
    sess = FakeSession(FakeProc(0), FakeTask(True))
    ref, handles, checks = await ret.close_and_probe(sess, subprocess_timeout=0.2)
    gc.collect()
    # ``sess`` is still strongly held by this frame → not collectable → not proven.
    v = ret.finalize_retirement("r", ref, handles, checks)
    assert not v.retired
    assert any(c.kind is ret.ResourceKind.WEAKREF and c.outcome is ret.ResourceOutcome.LEAKED for c in v.checks)
    del sess


# ── Durable event emission (delayed terminal fact) ────────────────────


async def test_event_specs_registered() -> None:
    assert REGISTRY.is_known("runtime.resource_retired")
    assert REGISTRY.is_known("runtime.resource_leak_detected")
    assert REGISTRY.get("runtime.resource_retired").owner is Owner.RUNTIME
    assert REGISTRY.get("runtime.resource_leak_detected").owner is Owner.RUNTIME


async def test_record_retired_event(fresh_db) -> None:
    v = ret.verify_retirement("agent:conv", drain_ok=True, checks=[_ok()])
    await ret.record_retirement_event(
        v,
        aggregate_type="harness_session",
        aggregate_id="conv",
        conv_id="conv",
        idempotency_suffix="sess-1",
    )
    async with SessionLocal() as s:
        rows = (await s.execute(select(RuntimeEventRow))).scalars().all()
    types = [r.event_type for r in rows]
    assert "runtime.resource_retired" in types
    assert "runtime.resource_leak_detected" not in types


async def test_record_leak_event(fresh_db) -> None:
    v = ret.verify_retirement("agent:conv", drain_ok=True, checks=[_leak()])
    await ret.record_retirement_event(
        v,
        aggregate_type="harness_session",
        aggregate_id="conv",
        conv_id="conv",
        idempotency_suffix="sess-2",
        handles=[("subprocess", "p", FakeProc(None))],
    )
    async with SessionLocal() as s:
        rows = (await s.execute(select(RuntimeEventRow))).scalars().all()
    leak = next(r for r in rows if r.event_type == "runtime.resource_leak_detected")
    assert leak.payload["reason"] == "resource_leaked"
    assert leak.payload["leaks"][0]["name"] == "p"
    assert not any(r.event_type == "runtime.resource_retired" for r in rows)


async def test_record_event_never_raises(monkeypatch) -> None:
    v = ret.verify_retirement("r", drain_ok=True, checks=[_ok()])

    def _boom():
        raise RuntimeError("db unavailable")

    monkeypatch.setattr("polynoia.storage.db.SessionLocal", _boom)
    # The recycler is never gated: a persistence failure is swallowed + logged.
    await ret.record_retirement_event(
        v,
        aggregate_type="harness_session",
        aggregate_id="conv",
        conv_id="conv",
        idempotency_suffix="x",
    )
