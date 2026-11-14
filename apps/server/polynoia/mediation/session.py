"""MediatorSession lifecycle (系统总体设计 §15.2, §15.5, §17.1, §30 U4/U6).

A MediatorSession is one Principal's governed mediation over a Run lineage. U4
opens ``shadow`` mode (progress answers and checkpoints recorded for offline
evaluation, NEVER shown). U6 adds ``assist`` mode: a detected checkpoint can be
presented to the user, block the Run via a RuntimeWaitState and accept a
GuidanceResponse. The session owns no Run lifecycle and never dispatches or
replans (§15.1); pause/resume/mute are user controls (§21.6), not Run commands.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import MediatorSessionRow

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


class MediatorSessionManager:
    """Authoritative MediatorSession writer (§15.2). Shadow-only in U4."""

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
        raise RuntimeError("mediator session operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def open(
        self,
        *,
        conv_id: str,
        root_run_lineage_id: str,
        principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
        active_run_id: str | None = None,
        mode: str = "shadow",
        policy_evaluation_id: str | None = None,
        deletion_epoch_snapshot_id: str | None = None,
    ) -> MediatorSessionRow | None:
        """Open (or return the existing) active session. None when disabled.

        U4 opens ``shadow`` (record-only); U6 adds ``assist`` (checkpoint-capable:
        present/block/answer); U8 adds ``observe`` (gate-released progress answers,
        no checkpoint/intervention) and ``voice`` (assist + speech I/O). Each
        user-visible mode is gated by its own kill switch (§15.5, §31.3).
        """
        if not settings.mediator_shadow_enabled:
            return None
        if mode not in ("shadow", "assist", "observe", "voice"):
            raise ValueError(
                f"mode {mode!r} is unavailable; supported modes are 'shadow' (U4), "
                "'assist' (U6), 'observe' (U8), 'voice' (U8) (§15.5)"
            )
        if mode == "observe" and not settings.mediator_observe_enabled:
            raise ValueError("observe mode is disabled (POLYNOIA_MEDIATOR_OBSERVE_ENABLED=0)")
        if mode == "voice" and not settings.mediator_voice_enabled:
            raise ValueError("voice mode is disabled (POLYNOIA_MEDIATOR_VOICE_ENABLED=0)")

        async def fn(session: AsyncSession) -> MediatorSessionRow:
            existing = await session.scalar(
                select(MediatorSessionRow).where(
                    MediatorSessionRow.principal_id == principal_id,
                    MediatorSessionRow.root_run_lineage_id == root_run_lineage_id,
                    MediatorSessionRow.status == "active",
                )
            )
            if existing is not None:
                return existing  # idempotent: one active session per (principal, lineage)
            row = MediatorSessionRow(
                id=new_id("mediator_session"),
                conv_id=conv_id,
                root_run_lineage_id=root_run_lineage_id,
                active_run_id=active_run_id,
                principal_id=principal_id,
                mode=mode,
                status="active",
                policy_evaluation_id=policy_evaluation_id,
                deletion_epoch_snapshot_id=deletion_epoch_snapshot_id,
            )
            session.add(row)
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.session_opened",
                    aggregate_type="mediator_session",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=principal_id,
                    correlation_id=root_run_lineage_id,
                    idempotency_key=f"mediator_session_opened:{row.id}",
                    payload={
                        "session_id": row.id,
                        "conv_id": conv_id,
                        "root_run_lineage_id": root_run_lineage_id,
                        "mode": mode,
                    },
                ),
                conv_id=conv_id,
            )
            return row

        return await self._op(fn)

    async def close(self, session_id: str, *, reason: str = "closed") -> bool:
        async def fn(session: AsyncSession) -> bool:
            row = await session.get(MediatorSessionRow, session_id)
            if row is None:
                raise ValueError(f"unknown mediator session {session_id!r}")
            if row.status == "closed":
                return False  # idempotent
            row.status = "closed"
            row.closed_at = _now()
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.session_closed",
                    aggregate_type="mediator_session",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=row.principal_id,
                    correlation_id=row.root_run_lineage_id,
                    idempotency_key=f"mediator_session_closed:{row.id}",
                    payload={"session_id": row.id, "reason": reason[:256]},
                ),
                conv_id=row.conv_id,
            )
            return True

        return await self._op(fn)

    async def pause(self, session_id: str, *, reason: str = "user_paused") -> bool:
        """active/degraded -> paused (§17.1). Idempotent; a closed session raises."""

        async def fn(session: AsyncSession) -> bool:
            row = await session.get(MediatorSessionRow, session_id)
            if row is None:
                raise ValueError(f"unknown mediator session {session_id!r}")
            if row.status == "closed":
                raise ValueError(f"mediator session {session_id!r} is closed")
            if row.status == "paused":
                return False
            row.status = "paused"
            row.paused_at = _now()
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.session_paused",
                    aggregate_type="mediator_session",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=row.principal_id,
                    correlation_id=row.root_run_lineage_id,
                    idempotency_key=f"mediator_session_paused:{row.id}:{row.version}",
                    payload={"session_id": row.id, "reason": reason[:256]},
                ),
                conv_id=row.conv_id,
            )
            return True

        return await self._op(fn)

    async def resume(self, session_id: str) -> bool:
        """paused -> active (§17.1). Idempotent; a closed session raises."""

        async def fn(session: AsyncSession) -> bool:
            row = await session.get(MediatorSessionRow, session_id)
            if row is None:
                raise ValueError(f"unknown mediator session {session_id!r}")
            if row.status == "closed":
                raise ValueError(f"mediator session {session_id!r} is closed")
            if row.status == "active":
                return False
            row.status = "active"
            row.paused_at = None
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.session_resumed",
                    aggregate_type="mediator_session",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=row.principal_id,
                    correlation_id=row.root_run_lineage_id,
                    idempotency_key=f"mediator_session_resumed:{row.id}:{row.version}",
                    payload={"session_id": row.id},
                ),
                conv_id=row.conv_id,
            )
            return True

        return await self._op(fn)

    async def mute(self, session_id: str, *, muted: bool = True) -> bool:
        """Set the per-session mute (§21.6). Muted suppresses proactive soft
        checkpoints (user_muted) but keeps mandatory hard-governance gates (§14.4).
        Returns True when the flag changed."""

        async def fn(session: AsyncSession) -> bool:
            row = await session.get(MediatorSessionRow, session_id)
            if row is None:
                raise ValueError(f"unknown mediator session {session_id!r}")
            if row.muted == muted:
                return False
            row.muted = muted
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.session_muted",
                    aggregate_type="mediator_session",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=row.principal_id,
                    correlation_id=row.root_run_lineage_id,
                    idempotency_key=f"mediator_session_muted:{row.id}:{row.version}",
                    payload={"session_id": row.id, "muted": muted},
                ),
                conv_id=row.conv_id,
            )
            return True

        return await self._op(fn)

    async def advance_trace_cursor(self, session_id: str, *, through_seq: int) -> int:
        """Monotonically advance the session's trace cursor (never backwards)."""

        async def fn(session: AsyncSession) -> int:
            row = await session.get(MediatorSessionRow, session_id)
            if row is None:
                raise ValueError(f"unknown mediator session {session_id!r}")
            if through_seq > row.trace_cursor:
                row.trace_cursor = through_seq
                row.version += 1
            return row.trace_cursor

        return await self._op(fn)

    async def get(self, session_id: str) -> MediatorSessionRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(MediatorSessionRow, session_id)

    async def get_active(
        self, *, principal_id: str, root_run_lineage_id: str
    ) -> MediatorSessionRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(MediatorSessionRow).where(
                    MediatorSessionRow.principal_id == principal_id,
                    MediatorSessionRow.root_run_lineage_id == root_run_lineage_id,
                    MediatorSessionRow.status == "active",
                )
            )


# Process-wide session manager singleton (projector + eval harness share it).
SESSIONS = MediatorSessionManager()