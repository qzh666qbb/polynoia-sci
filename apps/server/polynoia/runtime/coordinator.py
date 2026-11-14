"""U2 Runtime Coordinator + EventStore (系统总体设计 §11, §19, §22.1).

The authoritative writer of the Runtime Ledger. It appends typed domain events
with a monotonic per-aggregate sequence and a table-wide total order, hashes
envelopes canonically, and writes a transactional outbox row in the SAME
transaction as each event (§22.1.7). Run / Branch / Attempt heads advance by CAS
on a version column so a stale writer never overwrites a newer head (§11.3.8).

U2 is a *minimal* ledger driven by the bypass recorder (``runtime.recorder``):
the legacy ``polynoia_turns`` / ``conversation_events`` streams stay the
authoritative business facts and this coordinator only observes them. Leases /
fencing, durable WaitStates, two-phase checkpoints and the Effect Ledger land in
U3; the state machines here are the §11.4 / §11.5 skeletons those phases extend.

Concurrency: a local single-user deployment. All ledger writes are serialized by
a per-event-loop lock (mirroring ``storage.repo.domain_events``) and retried on
``IntegrityError`` so the ``max(seq)+1`` assignment and the unique constraints
stay correct under concurrent burst turns.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import new_ulid
from polynoia.governance.principals import (
    DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    agent_principal_id,
)
from polynoia.runtime.events import (
    REGISTRY,
    EventEnvelope,
    new_id,
    payload_hash,
)
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    RuntimeAttemptRow,
    RuntimeBranchRow,
    RuntimeEnvelopeRow,
    RuntimeEventRow,
    RuntimeOutboxRow,
    RuntimeRunRow,
)

logger = logging.getLogger(__name__)

# Terminal states (§11.4 Run, §11.5 Branch). A terminal Run never returns to
# running; continuation creates a child Run instead.
RUN_TERMINAL = frozenset({"completed", "failed", "cancelled", "superseded"})
BRANCH_TERMINAL = frozenset({"failed", "cancelled", "merged", "detached"})
ATTEMPT_TERMINAL = frozenset({"completed", "failed", "cancelled"})

# Legacy turn status → Attempt status. The legacy stream uses "aborted"; the
# runtime vocabulary calls it "cancelled".
_TURN_STATUS_MAP = {"completed": "completed", "failed": "failed", "aborted": "cancelled"}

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


def _iso() -> str:
    return datetime.now(UTC).isoformat()


class EventStore:
    """Append-only typed event store (§6.1 EventStore, §19).

    ``append`` runs inside the caller's session/transaction so the event and its
    outbox row commit atomically. Unknown event types are *ignorable but
    recordable* (§19.3): they are still appended, never rejected.
    """

    async def append(
        self,
        session: AsyncSession,
        envelope: EventEnvelope,
        *,
        conv_id: str,
    ) -> RuntimeEventRow:
        # Idempotency: a re-observed signal must not duplicate the event.
        if envelope.idempotency_key:
            existing = await session.scalar(
                select(RuntimeEventRow).where(
                    RuntimeEventRow.idempotency_key == envelope.idempotency_key
                )
            )
            if existing is not None:
                return existing

        # Forward-compatible payload upgrade for known types (§19.3).
        spec = REGISTRY.get(envelope.event_type)
        payload = REGISTRY.upgrade_payload(
            envelope.event_type, dict(envelope.payload), envelope.schema_version
        )
        schema_version = spec.schema_version if spec is not None else envelope.schema_version

        aggregate_seq = (
            await session.scalar(
                select(func.max(RuntimeEventRow.aggregate_seq)).where(
                    RuntimeEventRow.aggregate_id == envelope.aggregate_id
                )
            )
            or 0
        ) + 1
        global_seq = (
            await session.scalar(select(func.max(RuntimeEventRow.global_seq))) or 0
        ) + 1

        row = RuntimeEventRow(
            id=envelope.event_id,
            event_type=envelope.event_type,
            schema_version=schema_version,
            aggregate_type=envelope.aggregate_type,
            aggregate_id=envelope.aggregate_id,
            aggregate_seq=aggregate_seq,
            global_seq=global_seq,
            conv_id=conv_id,
            actor_principal_id=envelope.actor_principal_id,
            causation_event_id=envelope.causation_event_id,
            correlation_id=envelope.correlation_id,
            idempotency_key=envelope.idempotency_key,
            payload_ref=envelope.payload_ref,
            payload_hash=envelope.payload_hash or payload_hash(payload),
            payload=payload,
            occurred_at=envelope.occurred_at,
            recorded_at=_iso(),
        )
        session.add(row)
        # Transactional outbox: same session, same commit (§22.1.7). A consumer
        # may only ever read committed outbox rows.
        session.add(
            RuntimeOutboxRow(
                id=new_ulid(),
                event_id=row.id,
                conv_id=conv_id,
                aggregate_type=row.aggregate_type,
                aggregate_id=row.aggregate_id,
                event_type=row.event_type,
                payload=payload,
                status="pending",
            )
        )
        await session.flush()
        return row


class RuntimeCoordinator:
    """Authoritative Run / Branch / Attempt / Envelope writer (§11)."""

    def __init__(self) -> None:
        self.events = EventStore()

    # ── serialized, atomic, retrying operation wrapper ────────────────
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
        raise RuntimeError("runtime ledger operation failed after retries")

    # ── envelope helper (§11.2 reference-only body) ───────────────────
    @staticmethod
    def _envelope_body(
        *,
        run: RuntimeRunRow,
        branch: RuntimeBranchRow,
        attempt: RuntimeAttemptRow | None,
        turn_id: str | None,
        phase: str,
        git_base_sha: str | None,
        git_head_sha: str | None,
        accepted_intervention_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "identity": {
                "run_id": run.id,
                "root_run_id": run.root_run_id,
                "branch_id": branch.id,
                "turn_id": turn_id,
                "attempt_id": attempt.id if attempt is not None else None,
            },
            "lineage": {
                "parent_envelope_id": branch.head_envelope_id,
                "phase": phase,
            },
            "governance": {
                "policy_evaluation_id": None,
                "deletion_epoch_snapshot_id": None,
                "purpose": run.purpose,
                "policy_subject_id": run.policy_subject_id,
            },
            "context": {
                "execution_context_projection_id": None,
                "message_head_id": run.trigger_message_id,
                "memory_projection_id": None,
            },
            "workspace": {
                "sandbox_binding_id": None,
                "workspace_snapshot_id": None,
                "git_base_sha": git_base_sha,
                "git_head_sha": git_head_sha,
            },
            "execution": {
                "harness_binding_id": None,
                "accepted_intervention_ids": list(accepted_intervention_ids or []),
                "effect_cursor": None,
                "event_cursor": None,
            },
            "integrity": {"schema_version": 1},
        }

    async def _commit_envelope(
        self,
        session: AsyncSession,
        *,
        run: RuntimeRunRow,
        branch: RuntimeBranchRow,
        attempt: RuntimeAttemptRow | None,
        turn_id: str | None,
        phase: str,
        git_base_sha: str | None = None,
        git_head_sha: str | None = None,
        actor_principal_id: str | None = None,
        fencing_token: str | None = None,
        accepted_intervention_ids: list[str] | None = None,
    ) -> RuntimeEnvelopeRow:
        """Create an immutable Envelope, append its event, CAS the branch head.

        When ``fencing_token`` is provided (U3) it is validated in THIS
        transaction before the head CAS: a stale token raises StaleFencingError
        and the newer head is left untouched (§11.3.2/8, INV-08). U2 bypass
        callers pass no token and are unaffected.
        """
        if fencing_token is not None:
            from polynoia.runtime.leases import StaleFencingError, check_fencing

            if not await check_fencing(session, run.id, fencing_token):
                raise StaleFencingError(
                    f"stale fencing token for run {run.id!r}; head not advanced"
                )
        body = self._envelope_body(
            run=run,
            branch=branch,
            attempt=attempt,
            turn_id=turn_id,
            phase=phase,
            git_base_sha=git_base_sha,
            git_head_sha=git_head_sha,
            accepted_intervention_ids=accepted_intervention_ids,
        )
        seq = (
            await session.scalar(
                select(func.max(RuntimeEnvelopeRow.seq)).where(
                    RuntimeEnvelopeRow.branch_id == branch.id
                )
            )
            or 0
        ) + 1
        envelope = RuntimeEnvelopeRow(
            id=new_ulid(),
            run_id=run.id,
            branch_id=branch.id,
            attempt_id=attempt.id if attempt is not None else None,
            root_run_id=run.root_run_id,
            conv_id=run.conv_id,
            turn_id=turn_id,
            seq=seq,
            parent_envelope_id=branch.head_envelope_id,
            envelope_hash=payload_hash(body),
            schema_version=1,
            body=body,
        )
        session.add(envelope)
        await session.flush()
        # CAS branch head (§11.3.6): advance only from the head we read.
        branch.head_envelope_id = envelope.id
        branch.version += 1
        run.head_envelope_id = envelope.id
        await self.events.append(
            session,
            EventEnvelope(
                event_type="runtime.envelope_committed",
                aggregate_type="runtime_branch",
                aggregate_id=branch.id,
                aggregate_seq=0,  # assigned by the store
                actor_principal_id=actor_principal_id,
                correlation_id=run.root_run_id,
                idempotency_key=f"envelope:{envelope.id}",
                payload={
                    "envelope_id": envelope.id,
                    "branch_id": branch.id,
                    "run_id": run.id,
                    "seq": seq,
                    "envelope_hash": envelope.envelope_hash,
                },
            ),
            conv_id=run.conv_id,
        )
        return envelope

    # ── Run (§22.1 create root Run) ───────────────────────────────────
    async def create_root_run(
        self,
        *,
        conv_id: str,
        root_turn_id: str,
        trigger_message_id: str | None = None,
        purpose: str = "work",
        policy_subject_id: str | None = None,
        parent_run_id: str | None = None,
        continuation_reason: str | None = None,
        replay_of_run_id: str | None = None,
    ) -> str:
        """Idempotently create a Run for a user goal; return its run_id.

        A root Run has ``root_run_id == id``. When ``parent_run_id`` is given the
        new Run is a child sharing the parent's stable ``root_run_id`` (§7.3).
        """

        async def fn(session: AsyncSession) -> str:
            existing = await session.scalar(
                select(RuntimeRunRow).where(
                    RuntimeRunRow.conv_id == conv_id,
                    RuntimeRunRow.root_turn_id == root_turn_id,
                )
            )
            if existing is not None:
                return existing.id
            run_id = new_id("run")
            # root_run_id = id for a root Run (§7.3.2); a child inherits the
            # parent's stable root_run_id (§7.3.4).
            root_run_id = run_id
            if parent_run_id:
                parent = await session.get(RuntimeRunRow, parent_run_id)
                if parent is not None:
                    root_run_id = parent.root_run_id
            run = RuntimeRunRow(
                id=run_id,
                conv_id=conv_id,
                root_turn_id=root_turn_id,
                trigger_message_id=trigger_message_id,
                root_run_id=root_run_id,
                parent_run_id=parent_run_id,
                replay_of_run_id=replay_of_run_id,
                continuation_reason=continuation_reason,
                status="created",
                purpose=purpose,
                policy_subject_id=policy_subject_id,
                version=0,
            )
            session.add(run)
            await session.flush()
            await self.events.append(
                session,
                EventEnvelope(
                    event_type="runtime.run_created",
                    aggregate_type="runtime_run",
                    aggregate_id=run.id,
                    aggregate_seq=0,
                    actor_principal_id=policy_subject_id or DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    correlation_id=run.root_run_id,
                    idempotency_key=f"run_created:{run.id}",
                    payload={
                        "run_id": run.id,
                        "root_run_id": run.root_run_id,
                        "conv_id": conv_id,
                        "root_turn_id": root_turn_id,
                        "trigger_message_id": trigger_message_id,
                        "parent_run_id": parent_run_id,
                    },
                ),
                conv_id=conv_id,
            )
            return run.id

        return await self._op(fn)

    # ── Branch (§7.3.5 dispatch creates a Branch within the Run) ──────
    async def create_branch(
        self,
        *,
        run_id: str,
        conv_id: str,
        agent_id: str,
        lane_key: str,
        task_id: str | None = None,
        parent_branch_id: str | None = None,
    ) -> str:
        """Idempotently create a lane within a Run; return its branch_id."""

        async def fn(session: AsyncSession) -> str:
            existing = await session.scalar(
                select(RuntimeBranchRow).where(
                    RuntimeBranchRow.run_id == run_id,
                    RuntimeBranchRow.lane_key == lane_key,
                )
            )
            if existing is not None:
                return existing.id
            run = await session.get(RuntimeRunRow, run_id)
            if run is None:
                raise ValueError(f"unknown run {run_id!r}")
            branch = RuntimeBranchRow(
                id=new_id("branch"),
                run_id=run_id,
                root_run_id=run.root_run_id,
                conv_id=conv_id,
                agent_id=agent_id,
                task_id=task_id,
                lane_key=lane_key,
                parent_branch_id=parent_branch_id,
                status="active",
                version=0,
            )
            session.add(branch)
            await session.flush()
            run.active_branch_id = branch.id
            run.version += 1
            await self.events.append(
                session,
                EventEnvelope(
                    event_type="runtime.branch_created",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(agent_id),
                    correlation_id=run.root_run_id,
                    idempotency_key=f"branch_created:{branch.id}",
                    payload={
                        "branch_id": branch.id,
                        "run_id": run_id,
                        "agent_id": agent_id,
                        "task_id": task_id,
                        "parent_branch_id": parent_branch_id,
                        "lane_key": lane_key,
                    },
                ),
                conv_id=conv_id,
            )
            return branch.id

        return await self._op(fn)

    # ── Attempt (§7.3.6 worker retry creates an Attempt) ──────────────
    async def start_attempt(
        self,
        *,
        run_id: str,
        branch_id: str,
        conv_id: str,
        turn_id: str,
        agent_id: str,
        attempt_no: int = 1,
        retry_of_turn_id: str | None = None,
        start_commit_sha: str | None = None,
        fencing_token: str | None = None,
    ) -> str:
        """Idempotently record an Attempt + its initial Envelope; return id."""

        async def fn(session: AsyncSession) -> str:
            existing = await session.scalar(
                select(RuntimeAttemptRow).where(RuntimeAttemptRow.turn_id == turn_id)
            )
            if existing is not None:
                return existing.id
            run = await session.get(RuntimeRunRow, run_id)
            branch = await session.get(RuntimeBranchRow, branch_id)
            if run is None or branch is None:
                raise ValueError(f"unknown run/branch {run_id!r}/{branch_id!r}")
            attempt = RuntimeAttemptRow(
                id=new_id("attempt"),
                run_id=run_id,
                branch_id=branch_id,
                root_run_id=run.root_run_id,
                conv_id=conv_id,
                turn_id=turn_id,
                agent_id=agent_id,
                attempt_no=attempt_no,
                retry_of_turn_id=retry_of_turn_id,
                status="running",
                start_commit_sha=start_commit_sha,
            )
            session.add(attempt)
            await session.flush()
            # A (re)activated lane is active again while an attempt runs.
            branch.status = "active"
            envelope = await self._commit_envelope(
                session,
                run=run,
                branch=branch,
                attempt=attempt,
                turn_id=turn_id,
                phase="attempt_started",
                git_base_sha=start_commit_sha,
                actor_principal_id=agent_principal_id(agent_id),
                fencing_token=fencing_token,
            )
            attempt.head_envelope_id = envelope.id
            if run.status not in RUN_TERMINAL:
                run.status = "running"
                if run.started_at is None:
                    run.started_at = _now()
                run.active_branch_id = branch_id
                run.version += 1
            await self.events.append(
                session,
                EventEnvelope(
                    event_type="runtime.attempt_started",
                    aggregate_type="runtime_run",
                    aggregate_id=run_id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(agent_id),
                    correlation_id=run.root_run_id,
                    idempotency_key=f"attempt_started:{turn_id}",
                    payload={
                        "attempt_id": attempt.id,
                        "branch_id": branch_id,
                        "run_id": run_id,
                        "turn_id": turn_id,
                        "attempt_no": attempt_no,
                        "retry_of_turn_id": retry_of_turn_id,
                    },
                ),
                conv_id=conv_id,
            )
            return attempt.id

        return await self._op(fn)

    async def finish_attempt(
        self,
        *,
        turn_id: str,
        status: str,
        end_commit_sha: str | None = None,
        fencing_token: str | None = None,
        advance_run: bool = True,
    ) -> None:
        """Terminalize an Attempt + Envelope; advance Branch / Run heads.

        No-op when the turn was never ledgered or is already terminal (idempotent
        re-observation). The legacy turn status vocabulary is mapped to runtime.
        ``advance_run=False`` abandons a dead worker's attempt WITHOUT the run
        terminalization heuristic — recovery owns the Run's status then (§13.4).
        """
        mapped = _TURN_STATUS_MAP.get(status, status)
        if mapped not in ATTEMPT_TERMINAL:
            raise ValueError(f"invalid terminal attempt status: {status!r}")

        async def fn(session: AsyncSession) -> None:
            attempt = await session.scalar(
                select(RuntimeAttemptRow).where(RuntimeAttemptRow.turn_id == turn_id)
            )
            if attempt is None or attempt.status in ATTEMPT_TERMINAL:
                return
            run = await session.get(RuntimeRunRow, attempt.run_id)
            branch = await session.get(RuntimeBranchRow, attempt.branch_id)
            if run is None or branch is None:
                return
            attempt.status = mapped
            attempt.end_commit_sha = end_commit_sha
            attempt.ended_at = _now()
            envelope = await self._commit_envelope(
                session,
                run=run,
                branch=branch,
                attempt=attempt,
                turn_id=turn_id,
                phase="attempt_finished",
                git_base_sha=attempt.start_commit_sha,
                git_head_sha=end_commit_sha,
                actor_principal_id=agent_principal_id(attempt.agent_id),
                fencing_token=fencing_token,
            )
            attempt.head_envelope_id = envelope.id
            branch.status = mapped
            branch.finished_at = _now()
            await self.events.append(
                session,
                EventEnvelope(
                    event_type="runtime.attempt_finished",
                    aggregate_type="runtime_run",
                    aggregate_id=run.id,
                    aggregate_seq=0,
                    actor_principal_id=agent_principal_id(attempt.agent_id),
                    correlation_id=run.root_run_id,
                    idempotency_key=f"attempt_finished:{turn_id}",
                    payload={
                        "attempt_id": attempt.id,
                        "branch_id": branch.id,
                        "run_id": run.id,
                        "turn_id": turn_id,
                        "status": mapped,
                    },
                ),
                conv_id=run.conv_id,
            )
            # Run terminalizes once no attempt is still running (§11.4). U2
            # heuristic: failed if any attempt failed, else completed. U3 leases
            # / recovery refine this with the root-lane outcome.
            if not advance_run:
                return
            running = await session.scalar(
                select(func.count(RuntimeAttemptRow.id)).where(
                    RuntimeAttemptRow.run_id == run.id,
                    RuntimeAttemptRow.status == "running",
                )
            )
            if not running and run.status not in RUN_TERMINAL:
                any_failed = await session.scalar(
                    select(func.count(RuntimeAttemptRow.id)).where(
                        RuntimeAttemptRow.run_id == run.id,
                        RuntimeAttemptRow.status == "failed",
                    )
                )
                run.status = "failed" if any_failed else "completed"
                run.outcome = run.status
                run.finished_at = _now()
                run.version += 1

        await self._op(fn)

    # ── read-only queries (recorder resolution + Run Inspector) ───────
    async def get_run(self, run_id: str) -> RuntimeRunRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(RuntimeRunRow, run_id)

    async def get_run_by_root_turn(self, conv_id: str, root_turn_id: str) -> RuntimeRunRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeRunRow).where(
                    RuntimeRunRow.conv_id == conv_id,
                    RuntimeRunRow.root_turn_id == root_turn_id,
                )
            )

    async def get_branch(self, branch_id: str) -> RuntimeBranchRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(RuntimeBranchRow, branch_id)

    async def get_branch_by_lane(self, run_id: str, lane_key: str) -> RuntimeBranchRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeBranchRow).where(
                    RuntimeBranchRow.run_id == run_id,
                    RuntimeBranchRow.lane_key == lane_key,
                )
            )

    async def get_branch_by_lane_key(self, conv_id: str, lane_key: str) -> RuntimeBranchRow | None:
        """Resolve a lane by its opening turn id across the conversation.

        ``lane_key`` is a turn id (globally unique), so this finds a worker lane
        pre-created by ``task/dispatched`` before its attempt starts.
        """
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeBranchRow).where(
                    RuntimeBranchRow.conv_id == conv_id,
                    RuntimeBranchRow.lane_key == lane_key,
                )
            )

    async def get_attempt_by_turn(self, turn_id: str) -> RuntimeAttemptRow | None:
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeAttemptRow).where(RuntimeAttemptRow.turn_id == turn_id)
            )

    async def get_active_branch_for_agent(
        self, conv_id: str, agent_id: str
    ) -> RuntimeBranchRow | None:
        """Best-effort resolve a worker's current lane (§14 Effect attribution).

        The MCP subprocess knows (conv_id, worker agent id) but not the turn id, so
        the Effect bypass finds the most recent still-open lane for that worker.
        Returns None when no live lane exists — the caller then skips recording
        (the bypass never gates execution).
        """
        async with db_module.SessionLocal() as session:
            return await session.scalar(
                select(RuntimeBranchRow)
                .where(
                    RuntimeBranchRow.conv_id == conv_id,
                    RuntimeBranchRow.agent_id == agent_id,
                    RuntimeBranchRow.status.in_(("active", "waiting")),
                )
                .order_by(RuntimeBranchRow.created_at.desc())
                .limit(1)
            )

    async def list_runs(self, conv_id: str) -> list[RuntimeRunRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeRunRow)
                        .where(RuntimeRunRow.conv_id == conv_id)
                        .order_by(RuntimeRunRow.created_at)
                    )
                ).all()
            )

    async def list_branches(self, run_id: str) -> list[RuntimeBranchRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeBranchRow)
                        .where(RuntimeBranchRow.run_id == run_id)
                        .order_by(RuntimeBranchRow.created_at)
                    )
                ).all()
            )

    async def list_attempts(self, run_id: str) -> list[RuntimeAttemptRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeAttemptRow)
                        .where(RuntimeAttemptRow.run_id == run_id)
                        .order_by(RuntimeAttemptRow.started_at)
                    )
                ).all()
            )

    async def list_envelopes(self, branch_id: str) -> list[RuntimeEnvelopeRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(RuntimeEnvelopeRow)
                        .where(RuntimeEnvelopeRow.branch_id == branch_id)
                        .order_by(RuntimeEnvelopeRow.seq)
                    )
                ).all()
            )

    async def list_events(
        self, *, conv_id: str | None = None, aggregate_id: str | None = None, after: int = 0
    ) -> list[RuntimeEventRow]:
        async with db_module.SessionLocal() as session:
            stmt = select(RuntimeEventRow).where(RuntimeEventRow.global_seq > after)
            if conv_id is not None:
                stmt = stmt.where(RuntimeEventRow.conv_id == conv_id)
            if aggregate_id is not None:
                stmt = stmt.where(RuntimeEventRow.aggregate_id == aggregate_id)
            return list((await session.scalars(stmt.order_by(RuntimeEventRow.global_seq))).all())


# Process-wide coordinator singleton (the bypass recorder + inspector share it).
COORDINATOR = RuntimeCoordinator()