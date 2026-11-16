"""U3 Effect Ledger (系统总体设计 §14; OpenRath §9.7).

RuntimeEffect records ONE execution side-effect (tool / Shell / file / Git / API /
notification). Deletion cleanup uses DeletionActionRow, never this table (§14.1).

Protocol (§14.3, §22.2): the DB transaction only PREPARES + outboxes; the external
call holds NO DB transaction; the receipt commits INDEPENDENTLY afterwards. A
lost-contact window records ``unknown`` and is NEVER auto-retried before a
provider/human reconciliation (INV-09).

State machine (§14.2)::

    prepared -> dispatched -> completed | failed | unknown
    failed   -> dispatched          # only when retry_policy permits
    unknown  -> completed | failed | compensating   # reconcile only
    completed -> compensating -> compensated | failed

Idempotency is keyed by (target_system, operation, idempotency_key): re-preparing
the same logical operation returns the existing effect instead of duplicating it.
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

from polynoia.domain.errors import NON_RETRIABLE_ERROR_CODES
from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeEffectRow, RuntimeRunRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# States from which a (re)dispatch is legal (§14.2). ``failed`` is conditional on
# retry_policy; ``unknown`` is deliberately excluded (INV-09).
_DISPATCHABLE = frozenset({"prepared", "failed"})
_RETRYABLE_POLICY = frozenset({"idempotent", "conditional", "compensable"})
# Closed states: no automatic transition out (only a manual reconcile/compensate).
_CLOSED = frozenset({"completed", "compensated", "compensating"})
# Legal reconcile targets per current state (§14.2). This is the ONLY exit from
# ``unknown`` — there is no automatic retry path.
_RECONCILE_TARGETS: dict[str, frozenset[str]] = {
    "unknown": frozenset({"completed", "failed", "compensating"}),
    "completed": frozenset({"compensating"}),
    "compensating": frozenset({"compensated", "failed"}),
}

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


class EffectConflictError(RuntimeError):
    """An illegal Effect transition (e.g. auto-retry of an unknown effect)."""


@dataclass(frozen=True)
class EffectHandle:
    effect_id: str
    status: str
    created: bool  # True when this prepare minted a new effect (False on dedup)


class EffectManager:
    """Authoritative RuntimeEffect writer (§14)."""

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
        raise RuntimeError("effect ledger operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    # ── prepare (idempotent per logical operation — §14.3) ────────────
    async def prepare(
        self,
        *,
        run_id: str,
        conv_id: str,
        effect_kind: str,
        target_system: str,
        operation: str,
        idempotency_key: str,
        branch_id: str | None = None,
        request_hash: str | None = None,
        request_ref: str | None = None,
        retry_policy: str | None = None,
        risk_level: str | None = None,
    ) -> EffectHandle:
        """Persist an Effect + idempotency key BEFORE the external call.

        Re-preparing the same (target_system, operation, idempotency_key) returns
        the existing effect (created=False) so a crash-retry never duplicates the
        side-effect record.
        """

        async def fn(session: AsyncSession) -> EffectHandle:
            existing = await session.scalar(
                select(RuntimeEffectRow).where(
                    RuntimeEffectRow.target_system == target_system,
                    RuntimeEffectRow.operation == operation,
                    RuntimeEffectRow.idempotency_key == idempotency_key,
                )
            )
            if existing is not None:
                return EffectHandle(existing.id, existing.status, created=False)
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                raise ValueError(f"unknown run {run_id!r}")
            eff = RuntimeEffectRow(
                id=new_id("effect"),
                run_id=run_id,
                branch_id=branch_id,
                conv_id=conv_id,
                effect_kind=effect_kind,
                target_system=target_system,
                operation=operation,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                request_ref=request_ref,
                status="prepared",
                attempt=1,
                retry_policy=retry_policy,
                risk_level=risk_level,
                result_summary={},
            )
            session.add(eff)
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_prepared",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=run.root_run_id,
                    idempotency_key=f"effect_prepared:{eff.id}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": run_id,
                        "effect_kind": effect_kind,
                        "idempotency_key": idempotency_key,
                    },
                ),
                conv_id=conv_id,
            )
            return EffectHandle(eff.id, "prepared", created=True)

        return await self._op(fn)

    # ── dispatch (prepared/failed -> dispatched; NEVER from unknown) ──
    async def dispatch(
        self,
        effect_id: str,
        *,
        provider_operation_id: str | None = None,
        fencing_token: str | None = None,
    ) -> bool:
        """Mark the external call as in flight. Returns False for a no-op.

        INV-09: an ``unknown`` effect raises EffectConflictError — it must be
        reconciled, never blindly re-dispatched. A stale fencing token raises
        StaleFencingError (§13.4: Effect dispatch carries fencing).
        """

        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            if fencing_token is not None:
                from polynoia.runtime.leases import StaleFencingError, check_fencing

                if not await check_fencing(session, eff.run_id, fencing_token):
                    raise StaleFencingError(f"stale fencing token for run {eff.run_id!r}")
            if eff.status == "unknown":
                raise EffectConflictError(
                    f"effect {effect_id!r} is unknown; reconcile before retry (INV-09)"
                )
            if eff.status == "dispatched":
                return False  # already in flight — idempotent no-op
            if eff.status in _CLOSED:
                return False
            if eff.status == "failed":
                if eff.retry_policy not in _RETRYABLE_POLICY:
                    return False  # policy forbids retry
                # Error-taxonomy tightening (CogitoAgent P1-2 / Ergalics P0-5):
                # a KNOWN non-retriable failure (denied/invalid/conflict/…) cannot
                # be fixed by retrying. Canonical codes only — legacy/unknown codes
                # are absent from the deny-list, so existing behavior is unchanged.
                # This only TIGHTENS; INV-09 (unknown) and retry_policy still gate.
                if eff.error_code in NON_RETRIABLE_ERROR_CODES:
                    return False
                eff.attempt += 1
            elif eff.status not in _DISPATCHABLE:
                return False
            eff.status = "dispatched"
            eff.dispatched_at = _now()
            if provider_operation_id is not None:
                eff.provider_operation_id = provider_operation_id
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_dispatched",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_dispatched:{eff.id}:{eff.attempt}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "provider_operation_id": eff.provider_operation_id or "",
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    # ── terminal receipt (dispatched -> completed/failed/unknown) ─────
    async def complete(
        self,
        effect_id: str,
        *,
        response_hash: str | None = None,
        response_ref: str | None = None,
        result_summary: dict[str, Any] | None = None,
        provider_operation_id: str | None = None,
    ) -> bool:
        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            if eff.status != "dispatched":
                return False
            eff.status = "completed"
            eff.completed_at = _now()
            if response_hash is not None:
                eff.response_hash = response_hash
            if response_ref is not None:
                eff.response_ref = response_ref
            if result_summary is not None:
                eff.result_summary = result_summary
            if provider_operation_id is not None:
                eff.provider_operation_id = provider_operation_id
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_completed",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_completed:{eff.id}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "response_hash": eff.response_hash or "",
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    async def fail(
        self,
        effect_id: str,
        *,
        error_code: str,
        result_summary: dict[str, Any] | None = None,
    ) -> bool:
        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            if eff.status != "dispatched":
                return False
            eff.status = "failed"
            eff.error_code = error_code
            eff.completed_at = _now()
            if result_summary is not None:
                eff.result_summary = result_summary
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_failed",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_failed:{eff.id}:{eff.attempt}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "error_code": error_code,
                        "risk_level": eff.risk_level or "",
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    async def reject(self, effect_id: str, *, error_code: str) -> bool:
        """Pre-dispatch rejection (U7 pre-effect gate): prepared → failed.

        The external call NEVER happened — distinct from :meth:`fail`, which
        receipts a dispatched call. A rejected effect is never auto-retried.
        """

        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            if eff.status != "prepared":
                return False
            eff.status = "failed"
            eff.error_code = error_code
            eff.completed_at = _now()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_failed",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_failed:{eff.id}:{eff.attempt}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "error_code": error_code,
                        "risk_level": eff.risk_level or "",
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    async def mark_unknown(self, effect_id: str, *, risk: str | None = None) -> bool:
        """Record a lost-contact window (§14.5). Blocks any auto-retry (INV-09)."""

        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            if eff.status != "dispatched":
                return False
            eff.status = "unknown"
            if risk is not None:
                eff.risk_level = risk
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_unknown",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_unknown:{eff.id}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "risk": eff.risk_level or "",
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    # ── reconcile (the ONLY exit from unknown — manual/provider-confirmed) ──
    async def reconcile(
        self,
        effect_id: str,
        *,
        status: str,
        response_hash: str | None = None,
        result_summary: dict[str, Any] | None = None,
        error_code: str | None = None,
        provider_operation_id: str | None = None,
    ) -> bool:
        """Confirm an effect's true outcome after a crash/lost-contact window.

        Legal only along §14.2's reconcile edges (unknown -> completed/failed/
        compensating; completed -> compensating; compensating -> compensated/
        failed). Anything else raises EffectConflictError.
        """

        async def fn(session: AsyncSession) -> bool:
            eff = await session.get(RuntimeEffectRow, effect_id)
            if eff is None:
                raise ValueError(f"unknown effect {effect_id!r}")
            allowed = _RECONCILE_TARGETS.get(eff.status)
            if allowed is None or status not in allowed:
                raise EffectConflictError(
                    f"cannot reconcile effect {effect_id!r} {eff.status!r} -> {status!r}"
                )
            eff.status = status
            eff.reconciled_at = _now()
            if response_hash is not None:
                eff.response_hash = response_hash
            if result_summary is not None:
                eff.result_summary = result_summary
            if error_code is not None:
                eff.error_code = error_code
            if provider_operation_id is not None:
                eff.provider_operation_id = provider_operation_id
            if status in {"completed", "compensated"}:
                eff.completed_at = _now()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.effect_reconciled",
                    aggregate_type="runtime_run",
                    aggregate_id=eff.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=eff.run_id,
                    idempotency_key=f"effect_reconciled:{eff.id}:{status}",
                    payload={
                        "effect_id": eff.id,
                        "run_id": eff.run_id,
                        "status": status,
                    },
                ),
                conv_id=eff.conv_id,
            )
            return True

        return await self._op(fn)

    # ── read-only ─────────────────────────────────────────────────────
    async def get(self, effect_id: str) -> RuntimeEffectRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(RuntimeEffectRow, effect_id)

    async def get_by_idempotency(
        self, target_system: str, operation: str, idempotency_key: str
    ) -> RuntimeEffectRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeEffectRow).where(
                    RuntimeEffectRow.target_system == target_system,
                    RuntimeEffectRow.operation == operation,
                    RuntimeEffectRow.idempotency_key == idempotency_key,
                )
            )

    async def list_for_run(
        self, run_id: str, *, status: str | None = None
    ) -> list[RuntimeEffectRow]:
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeEffectRow).where(RuntimeEffectRow.run_id == run_id)
            if status is not None:
                stmt = stmt.where(RuntimeEffectRow.status == status)
            return list((await session.scalars(stmt.order_by(RuntimeEffectRow.prepared_at))).all())

    async def list_unknown(self, conv_id: str | None = None) -> list[RuntimeEffectRow]:
        """Effects awaiting reconciliation (recovery scanner input — §13.5)."""
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeEffectRow).where(RuntimeEffectRow.status == "unknown")
            if conv_id is not None:
                stmt = stmt.where(RuntimeEffectRow.conv_id == conv_id)
            return list((await session.scalars(stmt.order_by(RuntimeEffectRow.prepared_at))).all())

    async def list_in_flight(self, conv_id: str | None = None) -> list[RuntimeEffectRow]:
        """Dispatched-but-unreceipted effects (crash-window candidates — §22.2)."""
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeEffectRow).where(RuntimeEffectRow.status == "dispatched")
            if conv_id is not None:
                stmt = stmt.where(RuntimeEffectRow.conv_id == conv_id)
            return list((await session.scalars(stmt.order_by(RuntimeEffectRow.prepared_at))).all())


# Process-wide effect manager singleton (MCP bypass + recovery share it).
EFFECTS = EffectManager()