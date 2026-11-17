"""LingFrame P1-1: adapter-pool recycling now proves resource reclamation.

The pool's close paths drain → close → verify (subprocess exit code / task done /
weakref collected) → emit the delayed retirement fact, or a leak report when a
resource is still live. Verification is best-effort and never gates recycling.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from polynoia.adapters.pool import AdapterPool
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine
from polynoia.storage.models import RuntimeEventRow


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


class _Proc:
    def __init__(self) -> None:
        self.returncode: int | None = None

    async def wait(self) -> int:
        self.returncode = 0
        return 0


class _Task:
    def __init__(self) -> None:
        self._done = False

    def done(self) -> bool:
        return self._done


class _Session:
    """Duck-typed stand-in: exposes the optional retirement_resources hook plus
    is_busy / session_id / close, exactly like a real adapter session."""

    def __init__(self, sid: str, log: list[str], *, leak: bool = False) -> None:
        self.session_id = sid
        self.is_busy = False
        self._proc = None if leak else _Proc()
        self._task = _Task()
        self._leak = leak
        self._log = log

    def retirement_resources(self):
        out = []
        if self._proc is not None:
            out.append(("subprocess", "cli", self._proc))
        if self._task is not None:
            out.append(("task", "stderr", self._task))
        return tuple(out)

    async def close(self) -> None:
        self._log.append(self.session_id)
        if not self._leak:
            if self._proc is not None:
                self._proc.returncode = 0
            self._task._done = True
        self._proc = None
        self._task = None


def _inject(pool: AdapterPool, agent: str, conv: str, sess: _Session) -> None:
    key = (agent, conv)
    pool._sessions[key] = sess
    pool._last_used[key] = time.monotonic()


async def _events() -> list[RuntimeEventRow]:
    async with SessionLocal() as s:
        return list((await s.execute(select(RuntimeEventRow))).scalars().all())


async def test_close_for_conv_proves_retirement(fresh_db) -> None:
    pool = AdapterPool()
    log: list[str] = []
    _inject(pool, "alice", "conv1", _Session("s1", log))
    await pool.close_sessions_for_conv("conv1")
    assert log == ["s1"]  # close ran
    assert not pool._sessions  # detached
    rows = await _events()
    ev = next(r for r in rows if r.event_type == "runtime.resource_retired")
    assert ev.aggregate_type == "harness_session"
    assert ev.conv_id == "conv1"
    assert ev.payload["resource_id"] == "alice:conv1"
    assert ev.payload["retired"] is True
    assert not any(r.event_type == "runtime.resource_leak_detected" for r in rows)


async def test_close_for_conv_reports_leak(fresh_db) -> None:
    pool = AdapterPool()
    log: list[str] = []
    # leak=True: the stderr task is never finished by close → a decidable leak.
    _inject(pool, "bob", "conv2", _Session("s2", log, leak=True))
    await pool.close_sessions_for_conv("conv2")
    assert log == ["s2"]  # recycling still completed (never gated)
    rows = await _events()
    ev = next(r for r in rows if r.event_type == "runtime.resource_leak_detected")
    assert ev.payload["reason"] == "resource_leaked"
    assert any(c["kind"] == "task" for c in ev.payload["leaks"])
    assert not any(r.event_type == "runtime.resource_retired" for r in rows)


async def test_reap_idle_proves_retirement(fresh_db) -> None:
    pool = AdapterPool()
    log: list[str] = []
    _inject(pool, "carol", "conv3", _Session("s3", log))
    pool._last_used[("carol", "conv3")] = time.monotonic() - 1000  # stale
    n = await pool.reap_idle(ttl=600)
    assert n == 1
    assert log == ["s3"]
    rows = await _events()
    assert any(r.event_type == "runtime.resource_retired" for r in rows)


async def test_close_for_agent_proves_retirement(fresh_db) -> None:
    pool = AdapterPool()
    log: list[str] = []
    _inject(pool, "dave", "convA", _Session("sA", log))
    _inject(pool, "dave", "convB", _Session("sB", log))
    _inject(pool, "other", "convA", _Session("sO", log))
    await pool.close_sessions_for_agent("dave")
    assert sorted(log) == ["sA", "sB"]  # only dave's sessions closed
    assert ("other", "convA") in pool._sessions
    rows = await _events()
    retired = [r for r in rows if r.event_type == "runtime.resource_retired"]
    assert {r.payload["resource_id"] for r in retired} == {"dave:convA", "dave:convB"}
