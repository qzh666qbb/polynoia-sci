"""U3 durable WaitState (系统总体设计 §12; OpenRath §9.9).

The single authoritative blocking wait. AskForm / Policy Approval / Interaction
Checkpoint keep their domain extension objects, but blocking, answer idempotency,
restart recovery and the resume signal are owned ONLY here. During migration the
adapter double-writes a WaitState alongside the legacy in-memory ask registry,
which becomes a same-process wake-up optimization (§12.4).

Atomic answer (§12.3): in ONE transaction validate principal/token/status/version
/expiry, write the structured response, CAS the wait to terminal, append
``runtime.wait_resolved`` (its outbox row is the resume command), and optionally
lift the run back to running. A repeated request returns the FIRST result — a
terminal wait never re-answers (INV-13).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeBranchRow, RuntimeRunRow, RuntimeWaitStateRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# Terminal wait states (§12.1). Once terminal, a wait can never re-answer.
WAIT_TERMINAL = frozenset({"answered", "dismissed", "expired", "canceled", "superseded"})
RUN_TERMINAL = frozenset({"completed", "failed", "cancelled", "superseded"})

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


class WaitConflictError(RuntimeError):
    """An answer raced a version/lease change or hit a non-pending wait."""


@dataclass(frozen=True)
class ResolveResult:
    wait_id: str
    status: str
    response: dict[str, Any] | None
    already_resolved: bool  # True when this call returned a prior terminal result


class WaitStateManager:
    """Authoritative RuntimeWaitState writer (§12)."""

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
        raise RuntimeError("wait state operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    # ── create (idempotent per source object) ─────────────────────────
    async def create(
        self,
        *,
        run_id: str,
        conv_id: str,
        wait_kind: str,
        source_object_type: str,
        source_object_id: str,
        branch_id: str | None = None,
        payload: dict[str, Any] | None = None,
        requested_by_principal_id: str | None = None,
        expected_run_version: int | None = None,
        expected_lease_epoch: int | None = None,
        resume_strategy: str = "same_attempt",
        wait_token_hash: str | None = None,
        expires_at: datetime | None = None,
    ) -> str:
        """Idempotently open a durable wait; return its wait_id.

        Re-opening the same source object returns the existing wait (so a retried
        ask registration does not duplicate). A non-terminal run/lane is moved to
        ``waiting`` (§11.4/§11.5).
        """

        async def fn(session: AsyncSession) -> str:
            return await self._create_in_session(
                session,
                run_id=run_id,
                conv_id=conv_id,
                wait_kind=wait_kind,
                source_object_type=source_object_type,
                source_object_id=source_object_id,
                branch_id=branch_id,
                payload=payload,
                requested_by_principal_id=requested_by_principal_id,
                expected_run_version=expected_run_version,
                expected_lease_epoch=expected_lease_epoch,
                resume_strategy=resume_strategy,
                wait_token_hash=wait_token_hash,
                expires_at=expires_at,
            )

        return await self._op(fn)

    async def _create_in_session(
        self,
        session: AsyncSession,
        *,
        run_id: str,
        conv_id: str,
        wait_kind: str,
        source_object_type: str,
        source_object_id: str,
        branch_id: str | None = None,
        payload: dict[str, Any] | None = None,
        requested_by_principal_id: str | None = None,
        expected_run_version: int | None = None,
        expected_lease_epoch: int | None = None,
        resume_strategy: str = "same_attempt",
        wait_token_hash: str | None = None,
        expires_at: datetime | None = None,
    ) -> str:
        """Create the wait inside ``session`` (no commit). Lets a caller (e.g. the
        U6 checkpoint presenter) map the blocking wait atomically with its own
        domain record in ONE transaction, avoiding a nested SQLite write."""
        existing = await session.scalar(
            select(RuntimeWaitStateRow).where(
                RuntimeWaitStateRow.source_object_type == source_object_type,
                RuntimeWaitStateRow.source_object_id == source_object_id,
            )
        )
        if existing is not None:
            return existing.id
        run = await session.get(RuntimeRunRow, run_id)
        if run is None:
            raise ValueError(f"unknown run {run_id!r}")
        wait = RuntimeWaitStateRow(
            id=new_id("wait"),
            run_id=run_id,
            branch_id=branch_id,
            conv_id=conv_id,
            wait_kind=wait_kind,
            source_object_type=source_object_type,
            source_object_id=source_object_id,
            status="pending",
            wait_token_hash=wait_token_hash,
            requested_by_principal_id=requested_by_principal_id,
            expected_run_version=expected_run_version,
            expected_lease_epoch=expected_lease_epoch,
            resume_strategy=resume_strategy,
            payload=payload or {},
            expires_at=expires_at,
            version=0,
        )
        session.add(wait)
        await session.flush()
        if run.status not in RUN_TERMINAL:
            run.status = "waiting"
            run.version += 1
        if branch_id is not None:
            branch = await session.get(RuntimeBranchRow, branch_id)
            if branch is not None and branch.status not in {"failed", "cancelled", "merged", "detached"}:
                branch.status = "waiting"
        await self._emit(
            session,
            EventEnvelope(
                event_type="runtime.wait_created",
                aggregate_type="runtime_run",
                aggregate_id=run_id,
                aggregate_seq=0,
                actor_principal_id=requested_by_principal_id or DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=run.root_run_id,
                idempotency_key=f"wait_created:{wait.id}",
                payload={
                    "wait_id": wait.id,
                    "run_id": run_id,
                    "wait_kind": wait_kind,
                    "source_object_id": source_object_id,
                },
            ),
            conv_id=conv_id,
        )
        return wait.id

    # ── resolve (atomic, idempotent — §12.3, INV-13) ──────────────────
    async def resolve(
        self,
        *,
        wait_id: str,
        response: dict[str, Any] | None = None,
        status: str = "answered",
        principal_id: str | None = None,
        expected_version: int | None = None,
    ) -> ResolveResult:
        """Atomically answer a wait. A terminal wait returns its FIRST result.

        ``status`` must be a terminal state. Version/lease/expiry are validated in
        the same transaction; the CAS to terminal + response + event + run resume
        all commit together. Repeated calls are idempotent (INV-13).
        """
        if status not in WAIT_TERMINAL:
            raise ValueError(f"invalid terminal wait status: {status!r}")

        async def fn(session: AsyncSession) -> ResolveResult:
            return await self._resolve_in_session(
                session,
                wait_id=wait_id,
                response=response,
                status=status,
                principal_id=principal_id,
                expected_version=expected_version,
            )

        return await self._op(fn)

    async def _resolve_in_session(
        self,
        session: AsyncSession,
        *,
        wait_id: str,
        response: dict[str, Any] | None = None,
        status: str = "answered",
        principal_id: str | None = None,
        expected_version: int | None = None,
    ) -> ResolveResult:
        """Resolve the wait inside ``session`` (no commit); see :meth:`resolve`."""
        if status not in WAIT_TERMINAL:
            raise ValueError(f"invalid terminal wait status: {status!r}")
        wait = await session.get(RuntimeWaitStateRow, wait_id)
        if wait is None:
            raise ValueError(f"unknown wait {wait_id!r}")
        # Idempotent replay: a terminal wait never re-answers.
        if wait.status in WAIT_TERMINAL:
            return ResolveResult(wait.id, wait.status, wait.response, already_resolved=True)
        run = await session.get(RuntimeRunRow, wait.run_id)
        now = _now()
        if wait.expires_at is not None and wait.expires_at <= now:
            # Lazy expiry is a DURABLE terminal transition (§12.1), not an
            # answer and not a retryable conflict: commit it so a late answer
            # can never resurrect the wait (INV-13).
            effective_status, effective_response = "expired", None
        else:
            # Optimistic-concurrency / fencing conflicts are retryable: raise
            # without mutating so the caller can re-read and retry.
            if expected_version is not None and wait.version != expected_version:
                raise WaitConflictError(
                    f"wait {wait_id!r} version {wait.version} != expected {expected_version}"
                )
            if (
                wait.expected_lease_epoch is not None
                and run is not None
                and run.lease_epoch != wait.expected_lease_epoch
            ):
                raise WaitConflictError(f"wait {wait_id!r} lease epoch changed")
            effective_status, effective_response = status, response
        # CAS to terminal + structured response.
        wait.status = effective_status
        wait.response = effective_response or {}
        wait.resolved_at = now
        wait.version += 1
        # Resume the run/lane for a same-attempt answer (§11.4 waiting→running).
        if (
            effective_status == "answered"
            and wait.resume_strategy == "same_attempt"
            and run is not None
        ):
            if run.status == "waiting":
                run.status = "running"
                run.version += 1
            if wait.branch_id is not None:
                branch = await session.get(RuntimeBranchRow, wait.branch_id)
                if branch is not None and branch.status == "waiting":
                    branch.status = "active"
        await self._emit(
            session,
            EventEnvelope(
                event_type="runtime.wait_resolved",
                aggregate_type="runtime_run",
                aggregate_id=wait.run_id,
                aggregate_seq=0,
                actor_principal_id=principal_id or DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                correlation_id=run.root_run_id if run is not None else wait.run_id,
                idempotency_key=f"wait_resolved:{wait.id}",
                payload={
                    "wait_id": wait.id,
                    "run_id": wait.run_id,
                    "status": effective_status,
                    "resume_strategy": wait.resume_strategy,
                },
            ),
            conv_id=wait.conv_id,
        )
        return ResolveResult(wait.id, effective_status, wait.response, already_resolved=False)

    async def dismiss(self, *, wait_id: str, principal_id: str | None = None) -> ResolveResult:
        return await self.resolve(wait_id=wait_id, status="dismissed", principal_id=principal_id)

    async def cancel(self, *, wait_id: str, principal_id: str | None = None) -> ResolveResult:
        return await self.resolve(wait_id=wait_id, status="canceled", principal_id=principal_id)

    # ── read-only ─────────────────────────────────────────────────────
    async def get(self, wait_id: str) -> RuntimeWaitStateRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(RuntimeWaitStateRow, wait_id)

    async def get_by_source(
        self, source_object_type: str, source_object_id: str
    ) -> RuntimeWaitStateRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeWaitStateRow).where(
                    RuntimeWaitStateRow.source_object_type == source_object_type,
                    RuntimeWaitStateRow.source_object_id == source_object_id,
                )
            )

    async def list_for_run(
        self, run_id: str, *, status: str | None = None
    ) -> list[RuntimeWaitStateRow]:
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeWaitStateRow).where(RuntimeWaitStateRow.run_id == run_id)
            if status is not None:
                stmt = stmt.where(RuntimeWaitStateRow.status == status)
            return list((await session.scalars(stmt.order_by(RuntimeWaitStateRow.created_at))).all())

    async def list_pending(self, conv_id: str) -> list[RuntimeWaitStateRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeWaitStateRow)
                        .where(
                            RuntimeWaitStateRow.conv_id == conv_id,
                            RuntimeWaitStateRow.status == "pending",
                        )
                        .order_by(RuntimeWaitStateRow.created_at)
                    )
                ).all()
            )


# Process-wide wait manager singleton (ask endpoints + recovery share it).
WAITS = WaitStateManager()