"""U2 read-only Run Inspector + legacy reconciliation (系统总体设计 §30 U2).

Pure read projections over the Runtime Ledger, plus a reconciliation report that
checks the ledger against the authoritative legacy facts (``polynoia_turns`` with
their Git commit shas, ``conversation_events`` user/message + task/dispatched).
Nothing here writes — the Inspector is observe-only (§4.2 事实与展示分离).

Reconciliation threshold (U2): every legacy turn has a matching ledger Attempt
(same turn id, mapped status, same end commit sha), every user/message has a root
Run, and every task/dispatched has a Branch. Tool-level Effect reconciliation is
deferred to U3 (Effect Ledger); U2 covers Message trigger / Turn / Git / dispatch.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.runtime.effects import EFFECTS
from polynoia.runtime.leases import LEASES
from polynoia.runtime.wait_states import WAITS
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    ConversationEventRow,
    PolynoiaTurnRow,
    RuntimeAttemptRow,
    RuntimeBranchRow,
    RuntimeCheckpointRow,
    RuntimeEffectRow,
    RuntimeEnvelopeRow,
    RuntimeEventRow,
    RuntimeLeaseRow,
    RuntimeRunRow,
    RuntimeWaitStateRow,
)

# legacy turn status → runtime attempt status (aborted → cancelled).
_STATUS_MAP = {"completed": "completed", "failed": "failed", "aborted": "cancelled", "running": "running"}


def run_summary(run: RuntimeRunRow) -> dict[str, Any]:
    return {
        "id": run.id,
        "conv_id": run.conv_id,
        "root_turn_id": run.root_turn_id,
        "trigger_message_id": run.trigger_message_id,
        "root_run_id": run.root_run_id,
        "parent_run_id": run.parent_run_id,
        "status": run.status,
        "outcome": run.outcome,
        "active_branch_id": run.active_branch_id,
        "head_envelope_id": run.head_envelope_id,
        "lease_epoch": run.lease_epoch,
        "purpose": run.purpose,
        "policy_subject_id": run.policy_subject_id,
        "version": run.version,
        "created_at": run.created_at.isoformat() + "Z",
        "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
        "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
    }


def branch_summary(branch: RuntimeBranchRow) -> dict[str, Any]:
    return {
        "id": branch.id,
        "run_id": branch.run_id,
        "agent_id": branch.agent_id,
        "task_id": branch.task_id,
        "lane_key": branch.lane_key,
        "parent_branch_id": branch.parent_branch_id,
        "status": branch.status,
        "head_envelope_id": branch.head_envelope_id,
        "version": branch.version,
        "created_at": branch.created_at.isoformat() + "Z",
        "finished_at": branch.finished_at.isoformat() + "Z" if branch.finished_at else None,
    }


def attempt_summary(attempt: RuntimeAttemptRow) -> dict[str, Any]:
    return {
        "id": attempt.id,
        "run_id": attempt.run_id,
        "branch_id": attempt.branch_id,
        "turn_id": attempt.turn_id,
        "agent_id": attempt.agent_id,
        "attempt_no": attempt.attempt_no,
        "retry_of_turn_id": attempt.retry_of_turn_id,
        "status": attempt.status,
        "start_commit_sha": attempt.start_commit_sha,
        "end_commit_sha": attempt.end_commit_sha,
        "started_at": attempt.started_at.isoformat() + "Z",
        "ended_at": attempt.ended_at.isoformat() + "Z" if attempt.ended_at else None,
    }


def envelope_summary(env: RuntimeEnvelopeRow) -> dict[str, Any]:
    return {
        "id": env.id,
        "run_id": env.run_id,
        "branch_id": env.branch_id,
        "attempt_id": env.attempt_id,
        "turn_id": env.turn_id,
        "seq": env.seq,
        "parent_envelope_id": env.parent_envelope_id,
        "envelope_hash": env.envelope_hash,
        "schema_version": env.schema_version,
        "body": env.body,
        "created_at": env.created_at.isoformat() + "Z",
    }


def event_summary(event: RuntimeEventRow) -> dict[str, Any]:
    """The EventEnvelope wire shape (§19.1), ordered by global_seq."""
    return {
        "event_id": event.id,
        "event_type": event.event_type,
        "schema_version": event.schema_version,
        "aggregate_type": event.aggregate_type,
        "aggregate_id": event.aggregate_id,
        "aggregate_seq": event.aggregate_seq,
        "global_seq": event.global_seq,
        "conv_id": event.conv_id,
        "actor_principal_id": event.actor_principal_id,
        "causation_event_id": event.causation_event_id,
        "correlation_id": event.correlation_id,
        "idempotency_key": event.idempotency_key,
        "payload_hash": event.payload_hash,
        "payload": event.payload,
        "occurred_at": event.occurred_at,
        "recorded_at": event.recorded_at,
    }


async def list_runs(conv_id: str) -> list[dict[str, Any]]:
    return [run_summary(r) for r in await COORDINATOR.list_runs(conv_id)]


async def get_run_detail(run_id: str) -> dict[str, Any] | None:
    run = await COORDINATOR.get_run(run_id)
    if run is None:
        return None
    branches = await COORDINATOR.list_branches(run_id)
    attempts = await COORDINATOR.list_attempts(run_id)
    by_branch: dict[str, list[dict[str, Any]]] = {}
    for att in attempts:
        by_branch.setdefault(att.branch_id, []).append(attempt_summary(att))
    branch_views = []
    for br in branches:
        view = branch_summary(br)
        view["attempts"] = by_branch.get(br.id, [])
        view["envelopes"] = [
            envelope_summary(e) for e in await COORDINATOR.list_envelopes(br.id)
        ]
        branch_views.append(view)
    return {"run": run_summary(run), "branches": branch_views}


async def timeline(
    *, run_id: str | None = None, conv_id: str | None = None, after: int = 0
) -> list[dict[str, Any]]:
    """Reconstruct an execution timeline from events ordered by global_seq."""
    aggregate_id = run_id
    if run_id is not None:
        # Include the run's branch-scoped envelope events too, so the timeline is
        # complete: gather all aggregate ids belonging to this run.
        run = await COORDINATOR.get_run(run_id)
        if run is None:
            return []
        events = await COORDINATOR.list_events(conv_id=run.conv_id, after=after)
        branch_ids = {b.id for b in await COORDINATOR.list_branches(run_id)}
        keep = {run_id, *branch_ids}
        return [
            event_summary(e)
            for e in events
            if e.aggregate_id in keep and e.correlation_id == run.root_run_id
        ]
    events = await COORDINATOR.list_events(conv_id=conv_id, aggregate_id=aggregate_id, after=after)
    return [event_summary(e) for e in events]


async def reconcile(conv_id: str) -> dict[str, Any]:
    """Compare the ledger against the authoritative legacy facts for a conv.

    Returns counts + mismatch details and a ``threshold_met`` flag (U2: zero
    missing / mismatched turns, full run + branch coverage).
    """
    async with db_module.SessionLocal() as session:
        legacy_turns = list(
            (
                await session.scalars(
                    select(PolynoiaTurnRow).where(PolynoiaTurnRow.conv_id == conv_id)
                )
            ).all()
        )
        legacy_events = list(
            (
                await session.scalars(
                    select(ConversationEventRow)
                    .where(ConversationEventRow.conv_id == conv_id)
                    .order_by(ConversationEventRow.seq)
                )
            ).all()
        )

    runs = await COORDINATOR.list_runs(conv_id)
    attempts: list[RuntimeAttemptRow] = []
    branches: list[RuntimeBranchRow] = []
    for run in runs:
        attempts.extend(await COORDINATOR.list_attempts(run.id))
        branches.extend(await COORDINATOR.list_branches(run.id))
    attempt_by_turn = {a.turn_id: a for a in attempts}
    run_by_root_turn = {r.root_turn_id: r for r in runs}
    branch_by_task = {b.task_id: b for b in branches if b.task_id}

    missing: list[str] = []
    mismatched: list[dict[str, Any]] = []
    for turn in legacy_turns:
        att = attempt_by_turn.get(turn.id)
        if att is None:
            missing.append(turn.id)
            continue
        problems = {}
        if att.status != _STATUS_MAP.get(turn.status, turn.status):
            problems["status"] = {"legacy": turn.status, "ledger": att.status}
        if (att.end_commit_sha or None) != (turn.end_commit_sha or None):
            problems["end_commit_sha"] = {
                "legacy": turn.end_commit_sha,
                "ledger": att.end_commit_sha,
            }
        if att.agent_id != turn.agent_id:
            problems["agent_id"] = {"legacy": turn.agent_id, "ledger": att.agent_id}
        if problems:
            mismatched.append({"turn_id": turn.id, "problems": problems})

    user_messages = [e for e in legacy_events if e.event_type == "user/message"]
    dispatches = [e for e in legacy_events if e.event_type == "task/dispatched"]
    runs_missing = [e.turn_id for e in user_messages if e.turn_id not in run_by_root_turn]
    branches_missing = [e.task_id for e in dispatches if e.task_id not in branch_by_task]

    matched = len(legacy_turns) - len(missing) - len(mismatched)
    threshold_met = (
        not missing
        and not mismatched
        and not runs_missing
        and not branches_missing
    )
    return {
        "conv_id": conv_id,
        "turns": {
            "legacy": len(legacy_turns),
            "ledger": len(attempts),
            "matched": matched,
            "missing": missing,
            "mismatched": mismatched,
        },
        "runs": {
            "legacy_user_messages": len(user_messages),
            "ledger_runs": len(runs),
            "missing_root_turns": runs_missing,
        },
        "branches": {
            "legacy_dispatches": len(dispatches),
            "ledger_branches": len(branches),
            "missing_task_ids": branches_missing,
        },
        "threshold_met": threshold_met,
        "note": "tool-level Effect reconciliation deferred to U3 (Effect Ledger)",
    }


# ── U3 read projections: Wait / Checkpoint / Effect / Lease (§20.3, §21) ──
# Observe-only. The lease summary deliberately OMITS fencing_token: it is a commit
# capability, and exposing it via a read API would let any client forge a commit
# (INV-08). The checkpoint summary omits the bulky manifest_json, keeping the hash.


def wait_summary(wait: RuntimeWaitStateRow) -> dict[str, Any]:
    return {
        "id": wait.id,
        "run_id": wait.run_id,
        "branch_id": wait.branch_id,
        "conv_id": wait.conv_id,
        "wait_kind": wait.wait_kind,
        "source_object_type": wait.source_object_type,
        "source_object_id": wait.source_object_id,
        "status": wait.status,
        "resume_strategy": wait.resume_strategy,
        "expected_run_version": wait.expected_run_version,
        "expected_lease_epoch": wait.expected_lease_epoch,
        "payload": wait.payload,
        "response": wait.response,
        "version": wait.version,
        "created_at": wait.created_at.isoformat() + "Z",
        "expires_at": wait.expires_at.isoformat() + "Z" if wait.expires_at else None,
        "resolved_at": wait.resolved_at.isoformat() + "Z" if wait.resolved_at else None,
    }


def checkpoint_summary(ckpt: RuntimeCheckpointRow) -> dict[str, Any]:
    return {
        "id": ckpt.id,
        "run_id": ckpt.run_id,
        "branch_id": ckpt.branch_id,
        "conv_id": ckpt.conv_id,
        "parent_checkpoint_id": ckpt.parent_checkpoint_id,
        "status": ckpt.status,
        "envelope_id": ckpt.envelope_id,
        "message_head_id": ckpt.message_head_id,
        "memory_projection_id": ckpt.memory_projection_id,
        "workspace_snapshot_id": ckpt.workspace_snapshot_id,
        "git_base_sha": ckpt.git_base_sha,
        "git_head_sha": ckpt.git_head_sha,
        "effect_cursor": ckpt.effect_cursor,
        "event_cursor": ckpt.event_cursor,
        "policy_version": ckpt.policy_version,
        "deletion_epoch": ckpt.deletion_epoch,
        "manifest_hash": ckpt.manifest_hash,
        "invalidation_reason": ckpt.invalidation_reason,
        "prepared_at": ckpt.prepared_at.isoformat() + "Z" if ckpt.prepared_at else None,
        "committed_at": ckpt.committed_at.isoformat() + "Z" if ckpt.committed_at else None,
        "invalidated_at": ckpt.invalidated_at.isoformat() + "Z" if ckpt.invalidated_at else None,
        "created_at": ckpt.created_at.isoformat() + "Z",
    }


def effect_summary(eff: RuntimeEffectRow) -> dict[str, Any]:
    return {
        "id": eff.id,
        "run_id": eff.run_id,
        "branch_id": eff.branch_id,
        "conv_id": eff.conv_id,
        "effect_kind": eff.effect_kind,
        "target_system": eff.target_system,
        "operation": eff.operation,
        "idempotency_key": eff.idempotency_key,
        "status": eff.status,
        "attempt": eff.attempt,
        "provider_operation_id": eff.provider_operation_id,
        "request_hash": eff.request_hash,
        "response_hash": eff.response_hash,
        "result_summary": eff.result_summary,
        "retry_policy": eff.retry_policy,
        "risk_level": eff.risk_level,
        "error_code": eff.error_code,
        "prepared_at": eff.prepared_at.isoformat() + "Z",
        "dispatched_at": eff.dispatched_at.isoformat() + "Z" if eff.dispatched_at else None,
        "completed_at": eff.completed_at.isoformat() + "Z" if eff.completed_at else None,
        "reconciled_at": eff.reconciled_at.isoformat() + "Z" if eff.reconciled_at else None,
    }


def lease_summary(lease: RuntimeLeaseRow) -> dict[str, Any]:
    return {
        "id": lease.id,
        "run_id": lease.run_id,
        "conv_id": lease.conv_id,
        "worker_id": lease.worker_id,
        "epoch": lease.epoch,
        "status": lease.status,
        "acquired_at": lease.acquired_at.isoformat() + "Z",
        "expires_at": lease.expires_at.isoformat() + "Z",
        "renewed_at": lease.renewed_at.isoformat() + "Z" if lease.renewed_at else None,
        "released_at": lease.released_at.isoformat() + "Z" if lease.released_at else None,
    }


async def list_wait_states(run_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    return [wait_summary(w) for w in await WAITS.list_for_run(run_id, status=status)]


async def list_checkpoints(run_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    return [checkpoint_summary(c) for c in await CHECKPOINTS.list_for_run(run_id, status=status)]


async def list_effects(run_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    return [effect_summary(e) for e in await EFFECTS.list_for_run(run_id, status=status)]


async def get_lease(run_id: str) -> dict[str, Any] | None:
    lease = await LEASES.get(run_id)
    return lease_summary(lease) if lease is not None else None


async def get_recovery_point(run_id: str) -> dict[str, Any] | None:
    """The latest COMMITTED checkpoint — the only valid recovery start (INV-07)."""
    ckpt = await CHECKPOINTS.get_latest_committed(run_id)
    return checkpoint_summary(ckpt) if ckpt is not None else None