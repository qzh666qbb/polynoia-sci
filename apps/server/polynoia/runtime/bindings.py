"""SandboxBinding lifecycle observer (OpenRath §9.8, 系统总体设计 §13.4).

Records which isolated execution target (workspace worktree) a Run/Branch is
bound to, so recovery can verify the frozen workspace base instead of guessing.
The sandbox layer itself is storage-agnostic; these observers live in the
runtime layer and are called from the DB-touching edges:

* turn start  → ``observe_turn_binding``  (state=active; the lane's previous
  bindings are released — the disposable-branch reset destroys their state)
* turn end    → ``freeze_turn_binding``   (state=frozen; worktree preserved)
* conv delete → ``release_conv_bindings`` (state=released)

Bypass invariant: every writer is flag-gated (U3 + ledger masters) and swallows
its own errors — a binding failure never breaks the legacy turn.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.runtime.coordinator import COORDINATOR
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import SandboxBindingRow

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
    return bool(
        getattr(settings, "runtime_u3_enabled", True)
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
    raise RuntimeError("sandbox binding operation failed after retries")


async def observe_turn_binding(
    conv_id: str,
    agent_id: str,
    turn_id: str,
    *,
    workspace_id: str,
    base_commit_sha: str | None = None,
) -> None:
    """Bind the turn's Run/Branch to its workspace worktree (state=active)."""
    if not _enabled():
        return
    try:
        attempt = await COORDINATOR.get_attempt_by_turn(turn_id)
        if attempt is None:
            return  # turn not ledgered (ledger off / bypass failure)
        from polynoia.sandbox import Sandbox, workspace_root_for

        worktree = await Sandbox.workspace_worktree_path(
            workspace_id=workspace_id, conv_id=conv_id, agent_id=agent_id
        )
        ws_root = workspace_root_for(workspace_id)
        branch = f"agent/{agent_id}/conv-{conv_id}"

        async def fn(session: AsyncSession) -> None:
            # The lane's previous bindings lose their execution target: the
            # turn-start reset reuses the worktree for THIS run only.
            prior = await session.scalars(
                select(SandboxBindingRow).where(
                    SandboxBindingRow.conv_id == conv_id,
                    SandboxBindingRow.agent_id == agent_id,
                    SandboxBindingRow.state != "released",
                )
            )
            for row in prior:
                row.state = "released"
                row.released_at = _now()
            existing = await session.scalar(
                select(SandboxBindingRow).where(
                    SandboxBindingRow.run_id == attempt.run_id,
                    SandboxBindingRow.branch_id == attempt.branch_id,
                )
            )
            if existing is not None:
                existing.state = "active"
                existing.released_at = None
                existing.worktree_path = str(worktree)
                existing.base_commit_sha = base_commit_sha
                return
            session.add(
                SandboxBindingRow(
                    id=new_id("sandbox_binding"),
                    run_id=attempt.run_id,
                    branch_id=attempt.branch_id,
                    conv_id=conv_id,
                    workspace_id=workspace_id,
                    agent_id=agent_id,
                    sandbox_kind="worktree",
                    root_path=str(ws_root),
                    worktree_path=str(worktree),
                    git_branch=branch,
                    base_commit_sha=base_commit_sha,
                    state="active",
                )
            )

        await _op(fn)
    except Exception:
        logger.debug("sandbox binding observe failed for turn %s", turn_id, exc_info=True)


async def freeze_turn_binding(turn_id: str) -> None:
    """Turn end: the binding's execution stops; the worktree is preserved."""
    if not _enabled():
        return
    try:
        attempt = await COORDINATOR.get_attempt_by_turn(turn_id)
        if attempt is None:
            return

        async def fn(session: AsyncSession) -> None:
            row = await session.scalar(
                select(SandboxBindingRow).where(
                    SandboxBindingRow.run_id == attempt.run_id,
                    SandboxBindingRow.branch_id == attempt.branch_id,
                    SandboxBindingRow.state == "active",
                )
            )
            if row is not None:
                row.state = "frozen"

        await _op(fn)
    except Exception:
        logger.debug("sandbox binding freeze failed for turn %s", turn_id, exc_info=True)


async def release_conv_bindings(conv_id: str) -> None:
    """Conversation deletion: every binding's target is gone."""
    if not _enabled():
        return
    try:

        async def fn(session: AsyncSession) -> None:
            rows = await session.scalars(
                select(SandboxBindingRow).where(
                    SandboxBindingRow.conv_id == conv_id,
                    SandboxBindingRow.state != "released",
                )
            )
            for row in rows:
                row.state = "released"
                row.released_at = _now()

        await _op(fn)
    except Exception:
        logger.debug("sandbox binding release failed for conv %s", conv_id, exc_info=True)