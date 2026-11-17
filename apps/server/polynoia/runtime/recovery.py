"""U3 recovery scanner + unknown reconciliation (系统总体设计 §13.4-13.5, §23.4).

When a worker dies mid-turn its lease expires. The scanner detects the abandoned
Run and decides — from the durable ledgers, never from a stale Harness guess —
whether a safe recovery point exists:

    expired lease -> mark recovering -> latest COMMITTED checkpoint (INV-07)
      -> verify manifest hash -> re-check deletion epoch -> verify workspace
      -> reconcile unknown Effects (evidence only, NEVER auto-retry, INV-09)
      -> acquire a HIGHER lease epoch (fence out the dead worker, INV-08)
      -> emit run_recovered (or run_unrecoverable with an explicit reason).

§13.5 fail-closed: a hash mismatch, a missing base/artifact, an advanced deletion
epoch, an unreconcilable ``unknown`` Effect or an unverifiable sandbox each yield
an explicit ``run_unrecoverable`` reason — the scanner never guesses a resume.

Bypass boundary (§30 U3): this establishes the recoverable STATE + fencing and
reconciles Effects; it does not itself re-drive the legacy Harness. The external
checks (deletion epoch, workspace verify, Effect reconciliation, resume) are
injectable hooks with conservative defaults so the decision logic is testable and
fault-injectable without changing business behavior.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.principals import agent_principal_id
from polynoia.runtime import snapshots
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.events import EventEnvelope, payload_hash
from polynoia.runtime.leases import LEASES
from polynoia.runtime.state_machine import TransitionOutcome, suppresses_recovery
from polynoia.runtime.wait_states import WAITS
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    RuntimeCheckpointRow,
    RuntimeEffectRow,
    RuntimeRunRow,
    SandboxBindingRow,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_append_locks: dict[int, asyncio.Lock] = {}

# A Run still executing (not terminal) is a recovery candidate once its lease lapses.
RUN_TERMINAL = frozenset({"completed", "failed", "cancelled", "superseded"})
_RECONCILE_TARGETS = frozenset({"completed", "failed", "compensating"})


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
        getattr(settings, "runtime_u3_enabled", True)
        and getattr(settings, "runtime_ledger_enabled", True)
        and getattr(settings, "runtime_recovery_enabled", True)
    )


@dataclass(frozen=True)
class RecoveryDecision:
    """The auditable outcome of scanning one abandoned Run (§13.5 explicit reason)."""

    run_id: str
    outcome: str  # recovered | unrecoverable | skipped
    reason: str | None = None
    checkpoint_id: str | None = None
    new_epoch: int | None = None
    reconciled: tuple[str, ...] = ()
    blocked_effects: tuple[str, ...] = ()


# ── Injectable external checks (conservative defaults; tests fault-inject) ──
DeletionEpochHook = Callable[[RuntimeRunRow, RuntimeCheckpointRow], Awaitable[str | None]]
VerifyWorkspaceHook = Callable[[RuntimeRunRow, RuntimeCheckpointRow], Awaitable[None]]
ReconcileEffectHook = Callable[[RuntimeEffectRow], Awaitable[str | None]]
ResumeHook = Callable[[RuntimeRunRow, RuntimeCheckpointRow, int], Awaitable[None]]


async def _default_deletion_epoch(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow
) -> str | None:
    # U1 deletion authority is still the static epoch; no live tombstone store is
    # wired yet, so the frozen epoch is unchanged. A later phase injects the real
    # current epoch here; an advance then fails recovery closed (§13.5).
    return ckpt.deletion_epoch


async def live_deletion_epoch(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow
) -> str | None:
    """Read the CURRENT conversation deletion epoch (§18.2, active forgetting).

    Injected at startup so an epoch advanced by a DeletionRequest no longer
    matches the checkpoint's frozen epoch — recovery then fails closed with
    ``deletion_epoch_advanced`` (§13.5) instead of resuming into deleted context.
    Falls back to the frozen epoch when the authority is disabled.
    """
    from polynoia.governance.release import DELETION_EPOCH
    from polynoia.settings import settings

    if not settings.governance_deletion_epoch_enabled:
        return ckpt.deletion_epoch
    return await DELETION_EPOCH.current("conversation", run.conv_id)


async def _default_verify_workspace(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow
) -> None:
    """Verify the frozen workspace snapshot's base SHA + integrity (§13.4/§13.5).

    Raises a Snapshot*Error (mapped to an explicit reason) when the base moved, the
    manifest was tampered with, or the artifact/binding is missing. A checkpoint
    with no workspace channel has nothing to verify.
    """
    if not ckpt.workspace_snapshot_id:
        return
    snap = await snapshots.get_snapshot(ckpt.workspace_snapshot_id)
    if snap is None:
        raise snapshots.SnapshotRestoreError("workspace snapshot artifact missing")
    async with db_module.SessionLocal() as session:
        binding = await session.scalar(
            select(SandboxBindingRow)
            .where(SandboxBindingRow.run_id == run.id)
            .order_by(SandboxBindingRow.allocated_at.desc())
            .limit(1)
        )
    root = (binding.worktree_path or binding.root_path) if binding is not None else None
    if root is None:
        raise snapshots.SnapshotRestoreError("sandbox binding missing; cannot verify base")
    await snapshots.verify_snapshot(ckpt.workspace_snapshot_id, root)


async def _default_reconcile_effect(effect: RuntimeEffectRow) -> str | None:
    # Reconciliation needs provider evidence (§14.5): a provider query, a remote
    # ref, or human confirmation. No provider is wired in the bypass phase, so an
    # unknown Effect stays unknown and BLOCKS recovery (fail-closed, INV-09). The
    # scanner must never invent a terminal status to force a resume.
    return None


async def _default_resume(
    run: RuntimeRunRow, ckpt: RuntimeCheckpointRow, new_epoch: int
) -> None:
    # Bypass boundary: the execution engine drives the actual Harness resume. The
    # scanner has established the fenced recovery point; a real driver is injected
    # here in a later integration phase.
    return None


class RecoveryScanner:
    """Detects abandoned Runs and establishes a safe, fenced recovery point (§13.4)."""

    def __init__(
        self,
        *,
        deletion_epoch: DeletionEpochHook | None = None,
        verify_workspace: VerifyWorkspaceHook | None = None,
        reconcile_effect: ReconcileEffectHook | None = None,
        resume: ResumeHook | None = None,
        worker_id: str = "recovery-scanner",
    ) -> None:
        self._deletion_epoch = deletion_epoch or _default_deletion_epoch
        self._verify_workspace = verify_workspace or _default_verify_workspace
        self._reconcile_effect = reconcile_effect or _default_reconcile_effect
        self._resume = resume or _default_resume
        self._worker_id = worker_id

    def set_resume_hook(self, hook: ResumeHook) -> None:
        """Wire the real execution re-drive (live integration phase, §13.4)."""
        self._resume = hook

    def set_deletion_epoch_hook(self, hook: DeletionEpochHook) -> None:
        """Wire the live deletion-epoch read (active forgetting, §18.2/§13.5).

        With the live hook an advanced epoch fails recovery closed instead of
        comparing against the frozen checkpoint epoch.
        """
        self._deletion_epoch = hook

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
        raise RuntimeError("recovery operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def _mark_recovering(self, run: RuntimeRunRow, *, reason: str) -> None:
        async def fn(session: AsyncSession) -> None:
            from polynoia.runtime.coordinator import apply_status_transition

            row = await session.get(RuntimeRunRow, run.id)
            if row is None or row.status == "recovering":
                return  # idempotent: already recovering
            trans = await apply_status_transition(
                session, row, aggregate_type="runtime_run", target="recovering",
                actor_principal_id=agent_principal_id(self._worker_id), conv_id=row.conv_id,
                correlation_id=row.root_run_id, reason=reason,
            )
            if trans is not TransitionOutcome.OK:
                return  # suppressed: cancel intent / terminal / version conflict
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type="runtime.run_recovering",
                    aggregate_type="runtime_run",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(self._worker_id),
                    correlation_id=row.root_run_id,
                    idempotency_key=f"run_recovering:{row.id}:{row.version}",
                    payload={"run_id": row.id, "reason": reason},
                ),
                conv_id=row.conv_id,
            )

        await self._op(fn)

    async def _finalize(
        self,
        run: RuntimeRunRow,
        *,
        outcome: str,
        reason: str | None,
        checkpoint_id: str | None,
        new_epoch: int | None,
        resume_status: str = "running",
    ) -> None:
        async def fn(session: AsyncSession) -> None:
            from polynoia.runtime.coordinator import apply_status_transition

            row = await session.get(RuntimeRunRow, run.id)
            if row is None:
                return
            # recovering -> running | waiting (§13.2): a Run still blocked on a
            # durable WaitState resumes into waiting, never falsely running. The
            # transition table suppresses the write if a cancel intent took over.
            target = resume_status if outcome == "recovered" else "failed"
            trans = await apply_status_transition(
                session, row, aggregate_type="runtime_run", target=target,
                actor_principal_id=agent_principal_id(self._worker_id), conv_id=row.conv_id,
                correlation_id=row.root_run_id, reason=outcome,
            )
            if trans is not TransitionOutcome.OK:
                return  # cancel intent owns the terminal; do not overwrite it
            if outcome == "recovered":
                event_type = "runtime.run_recovered"
                payload = {
                    "run_id": row.id,
                    "checkpoint_id": checkpoint_id or "",
                    "new_epoch": new_epoch or 0,
                }
            else:
                row.outcome = "failed"
                row.finished_at = _now()
                event_type = "runtime.run_unrecoverable"
                payload = {"run_id": row.id, "reason": reason or "unrecoverable"}
            row.version += 1
            await self._emit(
                session,
                EventEnvelope(
                    event_type=event_type,
                    aggregate_type="runtime_run",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(self._worker_id),
                    correlation_id=row.root_run_id,
                    idempotency_key=f"{event_type}:{row.id}:{row.version}",
                    payload=payload,
                ),
                conv_id=row.conv_id,
            )

        await self._op(fn)

    async def _reconcile_unknown(self, run: RuntimeRunRow) -> tuple[list[str], list[str]]:
        """Reconcile the run's lost-contact Effects with evidence only (INV-09).

        A ``dispatched`` Effect whose worker died is the §22.2 crash window: the
        request may have landed but the response is lost, so it is first marked
        ``unknown`` (never blindly re-dispatched). Each unknown is then offered to
        the reconciliation hook; only an evidence-backed terminal status clears it.
        Returns (reconciled_ids, still_blocked_ids).
        """
        reconciled: list[str] = []
        blocked: list[str] = []
        in_flight = [e for e in await EFFECTS.list_in_flight(run.conv_id) if e.run_id == run.id]
        for eff in in_flight:
            await EFFECTS.mark_unknown(eff.id, risk=eff.risk_level)
        unknown = [e for e in await EFFECTS.list_unknown(run.conv_id) if e.run_id == run.id]
        for eff in unknown:
            status = await self._reconcile_effect(eff)
            if status in _RECONCILE_TARGETS and await EFFECTS.reconcile(eff.id, status=status):
                reconciled.append(eff.id)
                continue
            blocked.append(eff.id)
        return reconciled, blocked

    async def recover_run(self, run_id: str) -> RecoveryDecision:
        """Decide and establish recovery for one abandoned Run (§13.4/§13.5)."""
        run = await _get_run(run_id)
        if run is None:
            return RecoveryDecision(run_id, "skipped", reason="unknown_run")
        if run.status in RUN_TERMINAL:
            return RecoveryDecision(run_id, "skipped", reason="run_terminal")
        # LingFrame P0-3: a cancel in progress is intent-locked — recovery must not
        # overwrite it with a "recovered/running" success (意图态压制事实好转).
        if suppresses_recovery(run.status):
            return RecoveryDecision(run_id, "skipped", reason="run_cancel_intent")

        await self._mark_recovering(run, reason="lease_expired")

        # 1. Only a COMMITTED checkpoint is a recovery start point (INV-07).
        ckpt = await CHECKPOINTS.get_latest_committed(run_id)
        if ckpt is None:
            return await self._unrecoverable(run, "no_committed_checkpoint")
        # 2. Manifest integrity (§13.5 hash mismatch).
        if ckpt.manifest_hash and payload_hash(ckpt.manifest_json) != ckpt.manifest_hash:
            return await self._unrecoverable(run, "checkpoint_hash_mismatch", ckpt.id)
        # 3. Deletion epoch re-evaluation (§13.5 deleted content can't re-project).
        current_epoch = await self._deletion_epoch(run, ckpt)
        if (
            current_epoch is not None
            and ckpt.deletion_epoch is not None
            and current_epoch != ckpt.deletion_epoch
        ):
            return await self._unrecoverable(run, "deletion_epoch_advanced", ckpt.id)
        # 4. Workspace base/artifact verification (§13.4 never apply to unknown base).
        try:
            await self._verify_workspace(run, ckpt)
        except snapshots.SnapshotBaseMismatchError:
            return await self._unrecoverable(run, "workspace_base_mismatch", ckpt.id)
        except snapshots.SnapshotIntegrityError:
            return await self._unrecoverable(run, "workspace_integrity", ckpt.id)
        except snapshots.SnapshotRestoreError as exc:
            return await self._unrecoverable(run, f"workspace_unverifiable:{exc}", ckpt.id)
        # 5. Reconcile unknown Effects with evidence; an unreconcilable one blocks.
        reconciled, blocked = await self._reconcile_unknown(run)
        if blocked:
            return await self._unrecoverable(
                run, "unknown_effect", ckpt.id, reconciled=reconciled, blocked=blocked
            )
        # 6. Fence out the dead worker with a HIGHER epoch (INV-08), then resume.
        grant = await LEASES.acquire(
            run_id=run_id, conv_id=run.conv_id, worker_id=self._worker_id
        )
        # A Run still blocked on a durable WaitState resumes into waiting (§12.4):
        # the wait — not the dead worker — owns the blocking, so recovery must not
        # falsely mark it running nor resolve the wait.
        pending = await WAITS.list_for_run(run_id, status="pending")
        await self._finalize(
            run,
            outcome="recovered",
            reason=None,
            checkpoint_id=ckpt.id,
            new_epoch=grant.epoch,
            resume_status="waiting" if pending else "running",
        )
        await self._resume(run, ckpt, grant.epoch)
        return RecoveryDecision(
            run_id,
            "recovered",
            checkpoint_id=ckpt.id,
            new_epoch=grant.epoch,
            reconciled=tuple(reconciled),
        )

    async def _unrecoverable(
        self,
        run: RuntimeRunRow,
        reason: str,
        checkpoint_id: str | None = None,
        *,
        reconciled: list[str] | None = None,
        blocked: list[str] | None = None,
    ) -> RecoveryDecision:
        await self._finalize(
            run,
            outcome="unrecoverable",
            reason=reason,
            checkpoint_id=checkpoint_id,
            new_epoch=None,
        )
        return RecoveryDecision(
            run.id,
            "unrecoverable",
            reason=reason,
            checkpoint_id=checkpoint_id,
            reconciled=tuple(reconciled or ()),
            blocked_effects=tuple(blocked or ()),
        )

    async def scan_once(self, *, now: datetime | None = None) -> list[RecoveryDecision]:
        """Scan all expired-lease Runs once; isolate per-Run failures (§13.4)."""
        if not _enabled():
            return []
        decisions: list[RecoveryDecision] = []
        for lease in await LEASES.list_expired(now=now):
            try:
                decisions.append(await self.recover_run(lease.run_id))
            except Exception:
                logger.exception("recovery scan failed for run %s", lease.run_id)
                decisions.append(
                    RecoveryDecision(lease.run_id, "unrecoverable", reason="scanner_error")
                )
        return decisions


async def _get_run(run_id: str) -> RuntimeRunRow | None:
    async with db_module.SessionLocal() as session:
        return await session.get(RuntimeRunRow, run_id)


# Process-wide recovery scanner singleton (startup scan + periodic sweeper share it).
RECOVERY = RecoveryScanner()


async def recovery_sweep_once() -> None:
    """One resident sweep pass (§28): expired-lease recovery + intervention upkeep.

    Each half is exception-isolated so a failure in one never skips the other,
    and both are internally flag-gated — the resident loop can call this
    unconditionally. The loop itself lives in the app lifespan (main.py).
    """
    try:
        decisions = await RECOVERY.scan_once()
        if decisions:
            logger.info("recovery sweep processed %d abandoned run(s)", len(decisions))
    except Exception:
        logger.exception("recovery sweep failed")
    try:
        from polynoia.mediation.intervention import INTERVENTIONS

        await INTERVENTIONS.recover()
    except Exception:
        logger.exception("intervention recovery sweep failed")