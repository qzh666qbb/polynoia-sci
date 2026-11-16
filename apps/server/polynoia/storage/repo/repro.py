"""Storage repo — repro_locks (ErgalicsStudio P0-2).

Persistence for frozen reproduction locks. Pure persistence: the six-category
drift verdict, metric tolerance compare and HTML/JSON export are derived in
``polynoia.research.repro_lock`` (zero SQLAlchemy) from the ``ReproLock`` this repo
reconstructs. Caller owns the commit. ``(scope_id, run_id)`` upserts so re-locking
a run replaces its lock in place rather than duplicating.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import new_ulid
from polynoia.research.repro_lock import ReproLock, lock_from_dict
from polynoia.storage.models import ReproLockRow


def _lock_dict(row: ReproLockRow) -> dict[str, Any]:
    return {
        "run_id": row.run_id,
        "scope_id": row.scope_id,
        "workspace_id": row.workspace_id,
        "conv_id": row.conv_id,
        "label": row.label,
        "source": row.source,
        "lock_hash": row.lock_hash,
        "lock": dict(row.lock_json or {}),
        "created_at": row.created_at.isoformat() + "Z" if row.created_at else "",
    }


async def save_lock(
    session: AsyncSession,
    *,
    scope_id: str,
    workspace_id: str | None,
    conv_id: str | None,
    lock: ReproLock,
) -> dict[str, Any]:
    """Upsert one lock by (scope_id, run_id). The stored ``lock_json`` is the core
    lock dict (the integrity anchor); ``lock_hash`` is recomputed from it so the
    persisted hash always matches the persisted content."""
    row = (
        await session.execute(
            select(ReproLockRow).where(
                ReproLockRow.scope_id == scope_id,
                ReproLockRow.run_id == lock.run_id,
            )
        )
    ).scalar_one_or_none()
    core = lock.as_dict()
    if row is None:
        row = ReproLockRow(
            id=new_ulid(),
            scope_id=scope_id,
            workspace_id=workspace_id,
            conv_id=conv_id,
            run_id=lock.run_id,
            label=lock.label,
            source=lock.source,
        )
        session.add(row)
    else:
        row.label = lock.label
        row.source = lock.source
        if workspace_id is not None:
            row.workspace_id = workspace_id
        if conv_id is not None:
            row.conv_id = conv_id
    row.lock_json = core
    row.lock_hash = lock.lock_hash
    await session.flush()
    return _lock_dict(row)


async def list_locks(session: AsyncSession, *, scope_id: str) -> list[dict[str, Any]]:
    rows = list(
        (
            await session.execute(
                select(ReproLockRow)
                .where(ReproLockRow.scope_id == scope_id)
                .order_by(ReproLockRow.created_at, ReproLockRow.run_id)
            )
        ).scalars()
    )
    return [_lock_dict(r) for r in rows]


async def get_lock(
    session: AsyncSession, *, scope_id: str, run_id: str
) -> ReproLock | None:
    """Reconstruct the ReproLock for verify/reproduce, or None if not locked."""
    row = (
        await session.execute(
            select(ReproLockRow).where(
                ReproLockRow.scope_id == scope_id,
                ReproLockRow.run_id == run_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    return lock_from_dict(row.lock_json)


async def delete_lock(session: AsyncSession, *, scope_id: str, run_id: str) -> bool:
    res = await session.execute(
        delete(ReproLockRow).where(
            ReproLockRow.scope_id == scope_id,
            ReproLockRow.run_id == run_id,
        )
    )
    return (res.rowcount or 0) > 0