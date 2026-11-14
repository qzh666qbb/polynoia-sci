"""U3 RuntimeCheckpoint two-phase commit (系统总体设计 §13.1-13.2, INV-07).

A Checkpoint freezes a jointly-recoverable version manifest of multiple state
channels (Envelope head, Message head, MemoryProjection, Event/Effect cursor,
Workspace snapshot, Git base/head, Policy version, deletion epoch).

Two phases (§13.2 / OpenRath §13.3):

* ``prepare`` freezes cursors, collects the manifest, validates that referenced
  objects exist, hashes it canonically and writes ``preparing``;
* ``commit`` re-validates the Run lease (fencing), refuses while any Effect is an
  unreconcilable ``unknown`` (§13.5), re-checks the manifest hash, writes
  ``committed_at`` and CAS-updates the Run's ``last_checkpoint_id``.

ONLY ``committed`` is a recovery start point (INV-07). ``invalidated`` keeps the
audit record but states why it cannot be restored — invalidation is not deletion.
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
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    RuntimeCheckpointRow,
    RuntimeEffectRow,
    RuntimeRunRow,
    WorkspaceSnapshotRow,
)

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


class CheckpointConflictError(RuntimeError):
    """An illegal checkpoint transition or a failed commit precondition."""


@dataclass(frozen=True)
class CheckpointHandle:
    checkpoint_id: str
    status: str
    manifest_hash: str | None


class CheckpointManager:
    """Authoritative RuntimeCheckpoint writer (§13)."""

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
        raise RuntimeError("checkpoint operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    # ── prepare (freeze cursors + manifest + hash → preparing) ────────
    async def prepare(
        self,
        *,
        run_id: str,
        conv_id: str,
        branch_id: str | None = None,
        envelope_id: str | None = None,
        message_head_id: str | None = None,
        memory_projection_id: str | None = None,
        workspace_snapshot_id: str | None = None,
        git_base_sha: str | None = None,
        git_head_sha: str | None = None,
        dirty_snapshot_ref: str | None = None,
        effect_cursor: str | None = None,
        event_cursor: str | None = None,
        policy_version: str | None = None,
        deletion_epoch: str | None = None,
        parent_checkpoint_id: str | None = None,
        manifest_extra: dict[str, Any] | None = None,
    ) -> CheckpointHandle:
        async def fn(session: AsyncSession) -> CheckpointHandle:
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                raise ValueError(f"unknown run {run_id!r}")
            # Validate referenced objects exist (§13.2 "校验所有引用存在").
            if workspace_snapshot_id is not None:
                snap = await session.get(WorkspaceSnapshotRow, workspace_snapshot_id)
                if snap is None:
                    raise ValueError(f"missing workspace snapshot {workspace_snapshot_id!r}")
            manifest: dict[str, Any] = {
                "envelope_id": envelope_id,
                "message_head_id": message_head_id,
                "memory_projection_id": memory_projection_id,
                "workspace_snapshot_id": workspace_snapshot_id,
                "git_base_sha": git_base_sha,
                "git_head_sha": git_head_sha,
                "effect_cursor": effect_cursor,
                "event_cursor": event_cursor,
                "policy_version": policy_version,
                "deletion_epoch": deletion_epoch,
            }
            if manifest_extra:
                manifest.update(manifest_extra)
            manifest_hash = payload_hash(manifest)
            ckpt = RuntimeCheckpointRow(
                id=new_id("checkpoint"),
                run_id=run_id,
                branch_id=branch_id,
                conv_id=conv_id,
                parent_checkpoint_id=parent_checkpoint_id,
                status="preparing",
                envelope_id=envelope_id,
                message_head_id=message_head_id,
                memory_projection_id=memory_projection_id,
                workspace_snapshot_id=workspace_snapshot_id,
                git_base_sha=git_base_sha,
                git_head_sha=git_head_sha,
                dirty_snapshot_ref=dirty_snapshot_ref,
                effect_cursor=effect_cursor,
                event_cursor=event_cursor,
                policy_version=policy_version,
                deletion_epoch=deletion_epoch,
                manifest_json=manifest,
                manifest_hash=manifest_hash,
                prepared_at=_now(),
            )
            session.add(ckpt)
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.checkpoint_prepared",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=run.root_run_id,
                    idempotency_key=f"checkpoint_prepared:{ckpt.id}",
                    payload={
                        "checkpoint_id": ckpt.id,
                        "run_id": run_id,
                        "manifest_hash": manifest_hash,
                    },
                ),
                conv_id=conv_id,
            )
            return CheckpointHandle(ckpt.id, "preparing", manifest_hash)

        return await self._op(fn)

    # ── commit (re-validate lease/Effect/hash → committed + CAS head) ──
    async def commit(
        self, checkpoint_id: str, *, fencing_token: str | None = None
    ) -> CheckpointHandle:
        async def fn(session: AsyncSession) -> CheckpointHandle:
            ckpt = await session.get(RuntimeCheckpointRow, checkpoint_id)
            if ckpt is None:
                raise ValueError(f"unknown checkpoint {checkpoint_id!r}")
            if ckpt.status == "committed":
                return CheckpointHandle(ckpt.id, "committed", ckpt.manifest_hash)  # idempotent
            if ckpt.status != "preparing":
                raise CheckpointConflictError(
                    f"cannot commit checkpoint {checkpoint_id!r} in state {ckpt.status!r}"
                )
            run = await session.get(RuntimeRunRow, ckpt.run_id)
            if run is None:
                raise ValueError(f"unknown run {ckpt.run_id!r}")
            if fencing_token is not None:
                from polynoia.runtime.leases import StaleFencingError, check_fencing

                if not await check_fencing(session, run.id, fencing_token):
                    raise StaleFencingError(f"stale fencing token for run {run.id!r}")
            # §13.5: an unreconcilable unknown Effect blocks a safe checkpoint.
            unknown = await session.scalar(
                select(RuntimeEffectRow.id)
                .where(
                    RuntimeEffectRow.run_id == ckpt.run_id,
                    RuntimeEffectRow.status == "unknown",
                )
                .limit(1)
            )
            if unknown is not None:
                raise CheckpointConflictError(
                    f"run {ckpt.run_id!r} has unknown effects; reconcile before commit (§13.5)"
                )
            # Integrity: the frozen manifest must still hash to its recorded value.
            if ckpt.manifest_hash and payload_hash(ckpt.manifest_json) != ckpt.manifest_hash:
                raise CheckpointConflictError(
                    f"checkpoint {checkpoint_id!r} manifest hash mismatch"
                )
            ckpt.status = "committed"
            ckpt.committed_at = _now()
            # CAS the Run head forward (only committed checkpoints are recoverable).
            run.last_checkpoint_id = ckpt.id
            run.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.checkpoint_committed",
                    aggregate_type="runtime_run",
                    aggregate_id=ckpt.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=run.root_run_id,
                    idempotency_key=f"checkpoint_committed:{ckpt.id}",
                    payload={
                        "checkpoint_id": ckpt.id,
                        "run_id": ckpt.run_id,
                        "envelope_id": ckpt.envelope_id or "",
                    },
                ),
                conv_id=ckpt.conv_id,
            )
            return CheckpointHandle(ckpt.id, "committed", ckpt.manifest_hash)

        return await self._op(fn)

    # ── invalidate (keep audit, state the reason — §13.5) ─────────────
    async def invalidate(self, checkpoint_id: str, *, reason: str) -> bool:
        async def fn(session: AsyncSession) -> bool:
            ckpt = await session.get(RuntimeCheckpointRow, checkpoint_id)
            if ckpt is None:
                raise ValueError(f"unknown checkpoint {checkpoint_id!r}")
            if ckpt.status == "invalidated":
                return False  # idempotent
            if ckpt.status == "garbage_collected":
                raise CheckpointConflictError("cannot invalidate a garbage-collected checkpoint")
            ckpt.status = "invalidated"
            ckpt.invalidated_at = _now()
            ckpt.invalidation_reason = reason[:256]
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.checkpoint_invalidated",
                    aggregate_type="runtime_run",
                    aggregate_id=ckpt.run_id,
                    aggregate_seq=0,
                    actor_principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=ckpt.run_id,
                    idempotency_key=f"checkpoint_invalidated:{ckpt.id}",
                    payload={
                        "checkpoint_id": ckpt.id,
                        "run_id": ckpt.run_id,
                        "reason": reason[:256],
                    },
                ),
                conv_id=ckpt.conv_id,
            )
            return True

        return await self._op(fn)

    # ── read-only ─────────────────────────────────────────────────────
    async def get(self, checkpoint_id: str) -> RuntimeCheckpointRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(RuntimeCheckpointRow, checkpoint_id)

    async def get_latest_committed(self, run_id: str) -> RuntimeCheckpointRow | None:
        """The recovery start point: ONLY committed checkpoints qualify (INV-07)."""
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeCheckpointRow)
                .where(
                    RuntimeCheckpointRow.run_id == run_id,
                    RuntimeCheckpointRow.status == "committed",
                )
                .order_by(RuntimeCheckpointRow.committed_at.desc())
                .limit(1)
            )

    async def list_for_run(
        self, run_id: str, *, status: str | None = None
    ) -> list[RuntimeCheckpointRow]:
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeCheckpointRow).where(RuntimeCheckpointRow.run_id == run_id)
            if status is not None:
                stmt = stmt.where(RuntimeCheckpointRow.status == status)
            return list((await session.scalars(stmt.order_by(RuntimeCheckpointRow.created_at))).all())


# Process-wide checkpoint manager singleton (recovery + adapters share it).
CHECKPOINTS = CheckpointManager()