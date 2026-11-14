"""Real Harness resume — durable intent + on-connect driver (§13.4 live integration).

The recovery scanner establishes a fenced recovery point but never re-drives the
Harness itself (§30 U3 bypass boundary). This module closes that gap WITHOUT a
second execution path:

* :func:`request_resume` is the scanner's injected ResumeHook. After recovery it
  abandons the dead worker's still-running Attempts (the higher lease epoch is
  the evidence the worker is gone), then leaves a durable ``resume_requested_at``
  intent on the Run + a ``runtime.run_resume_requested`` event.
* The conversation's WS connection consumes the intent (``pending_resumes`` →
  ``claim_resume`` atomic CAS) and re-drives the orphaned turn through the SAME
  retry primitive the ``retry_turn`` protocol op uses — a real adapter turn, not
  a fake running loop.

Conservative skips (never guess a resume, §13.5): a Run blocked on a pending
WaitState (the wait owns the blocking), a legacy turn still ``running`` (a live
worker exists — lease lapse alone is not proof of death), an already-requested
Run (idempotent across sweep cycles), or a terminal Run.

Kill switch: ``settings.runtime_resume_enabled`` (plus the U3/ledger masters).
Every entry point is exception-isolated — a resume failure never breaks recovery
or the legacy execution path.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.principals import agent_principal_id
from polynoia.runtime.coordinator import COORDINATOR, RUN_TERMINAL
from polynoia.runtime.events import EventEnvelope
from polynoia.runtime.wait_states import WAITS
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    PolynoiaTurnRow,
    RuntimeCheckpointRow,
    RuntimeRunRow,
)

logger = logging.getLogger(__name__)

_append_locks: dict[int, asyncio.Lock] = {}


def _append_lock() -> asyncio.Lock:
    key = id(asyncio.get_running_loop())
    lock = _append_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _append_locks[key] = lock
    return lock


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _enabled() -> bool:
    return (
        getattr(settings, "runtime_resume_enabled", True)
        and getattr(settings, "runtime_u3_enabled", True)
        and getattr(settings, "runtime_ledger_enabled", True)
    )


async def _op[T](fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
    async with _append_lock():
        for attempt in range(3):
            async with db_module.SessionLocal() as session:
                try:
                    result = await fn(session)
                    await session.commit()
                    return result
                except IntegrityError:
                    await session.rollback()
                    if attempt == 2:
                        raise
                    continue
    raise RuntimeError("resume operation failed after retries")


async def request_resume(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow, new_epoch: int
) -> None:
    """ResumeHook: leave a durable re-drive intent for a recovered Run.

    Injected into the RecoveryScanner at startup. Fully isolated — the scanner
    has already committed the recovery decision; a failure here must not turn a
    recovered Run into a scanner_error.
    """
    if not _enabled():
        return
    try:
        await _request_resume(run, ckpt, new_epoch)
    except Exception:
        logger.exception("resume request failed for run %s", run.id)


async def _request_resume(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow, new_epoch: int
) -> None:
    from polynoia.storage import repo as storage_repo

    fresh = await COORDINATOR.get_run(run.id)
    if fresh is None or fresh.status in RUN_TERMINAL:
        return
    if fresh.resume_requested_at is not None:
        return  # idempotent across repeated sweep cycles
    if await WAITS.list_for_run(run.id, status="pending"):
        return  # the wait owns the blocking; answering it drives the wake-up
    attempts = await COORDINATOR.list_attempts(run.id)
    if not attempts:
        return
    latest = max(attempts, key=lambda a: (a.started_at, a.attempt_no))
    prior_turn = await storage_repo.get_polynoia_turn(latest.turn_id)
    if prior_turn is None or prior_turn.status == "running":
        # No legacy fact, or a live worker still owns the turn — never fake a
        # resume on top of it (§13.5 fail-closed).
        return

    # The fenced-out worker's attempts are abandoned. advance_run=False keeps
    # the Run's status owned by recovery (running, awaiting the re-drive) —
    # the retry's start_attempt / finish_attempt advance it from here.
    for att in attempts:
        if att.status == "running":
            await COORDINATOR.finish_attempt(
                turn_id=att.turn_id, status="failed", advance_run=False
            )

    async def fn(session: AsyncSession) -> None:
        row = await session.get(RuntimeRunRow, run.id)
        if row is None or row.resume_requested_at is not None or row.status in RUN_TERMINAL:
            return
        row.resume_requested_at = _now()
        row.version += 1
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(
            session,
            EventEnvelope(
                event_type="runtime.run_resume_requested",
                aggregate_type="runtime_run",
                aggregate_id=row.id,
                aggregate_seq=0,
                actor_principal_id=agent_principal_id("recovery-scanner"),
                correlation_id=row.root_run_id,
                idempotency_key=f"run_resume_requested:{row.id}:{row.version}",
                payload={
                    "run_id": row.id,
                    "turn_id": latest.turn_id,
                    "agent_id": latest.agent_id,
                    "checkpoint_id": ckpt.id,
                    "new_epoch": new_epoch,
                },
            ),
            conv_id=row.conv_id,
        )

    await _op(fn)


async def pending_resumes(conv_id: str) -> list[RuntimeRunRow]:
    """Runs in this conversation with an unconsumed resume intent."""
    if not _enabled():
        return []
    async with db_module.SessionLocal() as session:
        return list(
            (
                await session.scalars(
                    select(RuntimeRunRow)
                    .where(
                        RuntimeRunRow.conv_id == conv_id,
                        RuntimeRunRow.resume_requested_at.is_not(None),
                        RuntimeRunRow.status.not_in(RUN_TERMINAL),
                    )
                    .order_by(RuntimeRunRow.resume_requested_at)
                )
            ).all()
        )


async def claim_resume(run_id: str) -> bool:
    """Atomically consume the intent (CAS clear). Exactly one driver wins."""
    if not _enabled():
        return False

    async def fn(session: AsyncSession) -> bool:
        result = await session.execute(
            update(RuntimeRunRow)
            .where(
                RuntimeRunRow.id == run_id,
                RuntimeRunRow.resume_requested_at.is_not(None),
            )
            .values(resume_requested_at=None)
        )
        return bool(result.rowcount)

    return await _op(fn)


async def resume_target_turn(run_id: str) -> PolynoiaTurnRow | None:
    """The legacy turn a resume should re-drive: the Run's latest Attempt."""
    from polynoia.storage import repo as storage_repo

    attempts = await COORDINATOR.list_attempts(run_id)
    if not attempts:
        return None
    latest = max(attempts, key=lambda a: (a.started_at, a.attempt_no))
    return await storage_repo.get_polynoia_turn(latest.turn_id)