"""U3 RuntimeLease + fencing (系统总体设计 §13.3, §11.3; OpenRath §9.7).

Every active Run has exactly one commit owner. Acquiring a lease bumps a
monotonic ``epoch`` and mints a fresh ``fencing_token``; every state commit,
Effect dispatch and checkpoint commit must carry the current token. A stale
worker — even one resuming after a pause or a crash — can never overwrite the
new owner (INV-08). The recovery scanner uses lease expiry to detect abandoned
Runs (§13.4).

Like the U2 ledger this targets a local single-user deployment: writes are
serialized by a per-event-loop lock and retried on ``IntegrityError`` so the
unique run/token constraints stay correct under concurrent burst turns. The
in-session :func:`check_fencing` is pure so the coordinator can validate a token
in the SAME transaction as its head CAS (§11.3.2) without a module cycle.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import new_ulid
from polynoia.governance.principals import agent_principal_id
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeLeaseRow, RuntimeRunRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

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


class StaleFencingError(RuntimeError):
    """A commit carried a fencing token that is no longer the current owner.

    Raised by the coordinator's envelope commit when ``check_fencing`` fails; the
    stale head is left untouched (§11.3.8 stale on conflict, never overwrite).
    """


@dataclass(frozen=True)
class LeaseGrant:
    """The result of acquiring a lease — what a worker must carry to commit."""

    run_id: str
    worker_id: str
    epoch: int
    fencing_token: str
    expires_at: str  # ISO-8601


def _fencing_token(run_id: str, epoch: int) -> str:
    """A fresh, unique token per (run, epoch). The nonce guarantees the unique
    index never collides even if two acquires race to the same epoch."""
    return f"{run_id}:{epoch}:{new_ulid()}"


def _ttl(ttl_seconds: int | None) -> int:
    return ttl_seconds if ttl_seconds is not None else settings.runtime_lease_ttl_seconds


async def check_fencing(session: AsyncSession, run_id: str, fencing_token: str) -> bool:
    """Pure in-session check: ``fencing_token`` is the current active, unexpired
    lease for ``run_id``.

    Returns False for a stale, released, expired or absent token — the caller
    MUST NOT commit. Used by the coordinator so fencing is validated in the same
    transaction as the head CAS.
    """
    lease = await session.scalar(
        select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
    )
    if lease is None or lease.fencing_token != fencing_token or lease.status != "active":
        return False
    return lease.expires_at > _now()


class LeaseManager:
    """Authoritative RuntimeLease writer (§13.3)."""

    async def _op(self, fn: Callable[[AsyncSession], Awaitable[_T]]) -> _T:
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
        raise RuntimeError("lease operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        # Lazy import: the coordinator imports check_fencing lazily in turn, so
        # neither module imports the other at load time (no cycle).
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    # ── acquire (§13.3 new owner bumps epoch + mints token) ───────────
    async def acquire(
        self,
        *,
        run_id: str,
        conv_id: str,
        worker_id: str,
        ttl_seconds: int | None = None,
    ) -> LeaseGrant:
        """Claim commit ownership of a Run, fencing out any previous owner.

        Monotonic: each acquire bumps ``epoch`` (1, 2, 3, …) and mints a new
        token, so an older worker's token immediately fails ``check_fencing``.
        Also mirrors ``lease_epoch`` / ``owner_worker_id`` onto the Run.
        """
        ttl = _ttl(ttl_seconds)

        async def fn(session: AsyncSession) -> LeaseGrant:
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                raise ValueError(f"unknown run {run_id!r}")
            lease = await session.scalar(
                select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
            )
            epoch = (lease.epoch + 1) if lease is not None else 1
            token = _fencing_token(run_id, epoch)
            now = _now()
            expires = now + timedelta(seconds=ttl)
            if lease is None:
                lease = RuntimeLeaseRow(
                    id=new_id("lease"),
                    run_id=run_id,
                    conv_id=conv_id,
                    worker_id=worker_id,
                    epoch=epoch,
                    fencing_token=token,
                    status="active",
                    acquired_at=now,
                    expires_at=expires,
                )
                session.add(lease)
            else:
                lease.worker_id = worker_id
                lease.epoch = epoch
                lease.fencing_token = token
                lease.status = "active"
                lease.acquired_at = now
                lease.expires_at = expires
                lease.renewed_at = None
                lease.released_at = None
            run.lease_epoch = epoch
            run.owner_worker_id = worker_id
            run.version += 1
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.lease_acquired",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(worker_id),
                    correlation_id=run.root_run_id,
                    idempotency_key=f"lease_acquired:{run_id}:{epoch}",
                    payload={
                        "run_id": run_id,
                        "worker_id": worker_id,
                        "epoch": epoch,
                        "fencing_token": token,
                    },
                ),
                conv_id=conv_id,
            )
            return LeaseGrant(run_id, worker_id, epoch, token, expires.isoformat())

        return await self._op(fn)

    # ── renew (extend the CURRENT owner only) ─────────────────────────
    async def renew(
        self, *, run_id: str, fencing_token: str, ttl_seconds: int | None = None
    ) -> bool:
        """Extend expiry for the current owner. A stale OR expired token cannot
        renew — an expired lease must be re-acquired at a higher epoch (§13.4)."""
        ttl = _ttl(ttl_seconds)

        async def fn(session: AsyncSession) -> bool:
            lease = await session.scalar(
                select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
            )
            if (
                lease is None
                or lease.fencing_token != fencing_token
                or lease.status != "active"
                or lease.expires_at <= _now()
            ):
                return False
            lease.expires_at = _now() + timedelta(seconds=ttl)
            lease.renewed_at = _now()
            run = await session.get(RuntimeRunRow, run_id)
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.lease_renewed",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(lease.worker_id),
                    correlation_id=run.root_run_id if run is not None else run_id,
                    idempotency_key=f"lease_renewed:{run_id}:{lease.epoch}",
                    payload={"run_id": run_id, "epoch": lease.epoch},
                ),
                conv_id=lease.conv_id,
            )
            return True

        return await self._op(fn)

    # ── release (owner gives up ownership) ────────────────────────────
    async def release(self, *, run_id: str, fencing_token: str) -> bool:
        async def fn(session: AsyncSession) -> bool:
            lease = await session.scalar(
                select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
            )
            if lease is None or lease.fencing_token != fencing_token or lease.status != "active":
                return False
            lease.status = "released"
            lease.released_at = _now()
            run = await session.get(RuntimeRunRow, run_id)
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.lease_released",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(lease.worker_id),
                    correlation_id=run.root_run_id if run is not None else run_id,
                    idempotency_key=f"lease_released:{run_id}:{lease.epoch}",
                    payload={"run_id": run_id, "epoch": lease.epoch},
                ),
                conv_id=lease.conv_id,
            )
            return True

        return await self._op(fn)

    # ── read-only ─────────────────────────────────────────────────────
    async def validate(self, *, run_id: str, fencing_token: str) -> bool:
        async with db_module.SessionLocal() as session:
            return await check_fencing(session, run_id, fencing_token)

    async def get(self, run_id: str) -> RuntimeLeaseRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeLeaseRow).where(RuntimeLeaseRow.run_id == run_id)
            )

    async def list_expired(self, *, now: datetime | None = None) -> list[RuntimeLeaseRow]:
        """Active leases past their expiry — the recovery scanner's worklist."""
        cutoff = now or _now()
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeLeaseRow).where(
                            RuntimeLeaseRow.status == "active",
                            RuntimeLeaseRow.expires_at <= cutoff,
                        )
                    )
                ).all()
            )


# Process-wide lease manager singleton (coordinator + recovery share it).
LEASES = LeaseManager()