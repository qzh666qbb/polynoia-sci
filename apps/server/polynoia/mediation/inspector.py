"""U4-c read-only Trace / Mediation Inspector (系统总体设计 §20.3, §30 U4).

Pure read projections over the shadow mediation records: MediatorSession,
TraceProjection, TraceFrame, EvidenceBundle, InteractionCheckpoint and
MediatorUtterance. Nothing here writes and nothing here releases — every utterance
is ``shadow`` (never user-visible, §15.5) and every frame carries only whitelisted,
redacted fields (§11.4). The Inspector observes the shadow pipeline's recorded
facts; it never triggers projection, answering or detection (§4.2 事实与展示分离).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select

from polynoia.mediation.adapter import ADAPTER
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.projector import PROJECTOR
from polynoia.runtime.trace_view import build_trace_view
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    EvidenceBundleRow,
    MediatorSessionRow,
    MediatorUtteranceRow,
    TraceProjectionRow,
)


def session_summary(s: MediatorSessionRow) -> dict[str, Any]:
    return {
        "id": s.id,
        "conv_id": s.conv_id,
        "root_run_lineage_id": s.root_run_lineage_id,
        "active_run_id": s.active_run_id,
        "principal_id": s.principal_id,
        "mode": s.mode,
        "status": s.status,
        "muted": s.muted,
        "trace_cursor": s.trace_cursor,
        "dialogue_cursor": s.dialogue_cursor,
        "policy_evaluation_id": s.policy_evaluation_id,
        "deletion_epoch_snapshot_id": s.deletion_epoch_snapshot_id,
        "version": s.version,
        "started_at": s.started_at.isoformat() + "Z",
        "paused_at": s.paused_at.isoformat() + "Z" if s.paused_at else None,
        "closed_at": s.closed_at.isoformat() + "Z" if s.closed_at else None,
    }


def projection_summary(p: TraceProjectionRow) -> dict[str, Any]:
    return {
        "id": p.id,
        "session_id": p.session_id,
        "run_id": p.run_id,
        "branch_id": p.branch_id,
        "conv_id": p.conv_id,
        "from_runtime_seq": p.from_runtime_seq,
        "through_runtime_seq": p.through_runtime_seq,
        "projection_level": p.projection_level,
        "source_manifest": p.source_manifest,
        "policy_evaluation_id": p.policy_evaluation_id,
        "policy_version": p.policy_version,
        "deletion_epoch": p.deletion_epoch,
        "projection_hash": p.projection_hash,
        "schema_version": p.schema_version,
        "created_at": p.created_at.isoformat() + "Z",
    }


def bundle_summary(b: EvidenceBundleRow) -> dict[str, Any]:
    return {
        "id": b.id,
        "session_id": b.session_id,
        "run_id": b.run_id,
        "conv_id": b.conv_id,
        "trace_cursor": b.trace_cursor,
        "source_refs": b.source_refs,
        "redaction_manifest": b.redaction_manifest,
        "policy_evaluation_id": b.policy_evaluation_id,
        "projection_hash": b.projection_hash,
        "bundle_hash": b.bundle_hash,
        "created_at": b.created_at.isoformat() + "Z",
    }


def utterance_summary(u: MediatorUtteranceRow) -> dict[str, Any]:
    """A shadow mediator statement. ``release_action`` is always shadow in U4."""
    return {
        "id": u.id,
        "session_id": u.session_id,
        "principal_id": u.principal_id,
        "kind": u.kind,
        "user_utterance_id": u.user_utterance_id,
        "evidence_bundle_id": u.evidence_bundle_id,
        "content": u.content,
        "release_action": u.release_action,
        "confidence": u.confidence,
        "model_id": u.model_id,
        "prompt_hash": u.prompt_hash,
        "latency_ms": u.latency_ms,
        "created_at": u.created_at.isoformat() + "Z",
    }


async def list_sessions(conv_id: str) -> list[dict[str, Any]]:
    async with db_module.SessionLocal() as session:
        rows = list(
            (
                await session.scalars(
                    select(MediatorSessionRow)
                    .where(MediatorSessionRow.conv_id == conv_id)
                    .order_by(MediatorSessionRow.started_at)
                )
            ).all()
        )
    return [session_summary(s) for s in rows]


async def list_projections(run_id: str) -> list[dict[str, Any]]:
    async with db_module.SessionLocal() as session:
        rows = list(
            (
                await session.scalars(
                    select(TraceProjectionRow)
                    .where(TraceProjectionRow.run_id == run_id)
                    .order_by(TraceProjectionRow.created_at)
                )
            ).all()
        )
    return [projection_summary(p) for p in rows]


async def get_trace(
    run_id: str, *, branch_id: str | None = None, through_seq: int | None = None
) -> dict[str, Any]:
    """Authorized projections + their frames for a Run (read-only)."""
    return {
        "run_id": run_id,
        "projections": await list_projections(run_id),
        "frames": await PROJECTOR.list_frames(run_id, branch_id=branch_id, through_seq=through_seq),
    }


async def get_trace_view(
    run_id: str,
    *,
    frame_ids: list[str] | None = None,
    branch_id: str | None = None,
    through_seq: int | None = None,
) -> dict[str, Any]:
    """Execution-level waterfall + causal DAG over the GOVERNED frames (P0-1).

    Read-only: consumes the level-narrowed TraceFrames (never the raw ledger) and
    a content-free structural causation map, then maps them via the pure
    ``runtime.trace_view``. The projection_level decided by policy caps every
    visible field — at ``status`` level labels/refs are stripped, so no causal edge
    resolves and nothing governed leaks. Does NOT trigger projection; the route
    ensures an authorized projection first (§4.2 事实与展示分离).

    A projection's window (``frame_ids``) is the coherent view. Re-projecting reuses
    earlier frames by hash, so one level's frames can span several projection rows
    while the raw ledger holds every level ever projected. Scope to the window the
    route just ensured — never the union — so lifecycle pairs stay intact and no
    other level leaks in. With no window (a direct read of a single-projection Run)
    the ledger is already that one projection.
    """
    frames = await PROJECTOR.list_frames(run_id, branch_id=branch_id, through_seq=through_seq)
    if frame_ids is not None:
        window = set(frame_ids)
        frames = [f for f in frames if f.get("id") in window]
    causation = await ADAPTER.causation_map(run_id)
    return build_trace_view(frames, causation=causation)


async def list_evidence(run_id: str) -> list[dict[str, Any]]:
    async with db_module.SessionLocal() as session:
        rows = list(
            (
                await session.scalars(
                    select(EvidenceBundleRow)
                    .where(EvidenceBundleRow.run_id == run_id)
                    .order_by(EvidenceBundleRow.created_at)
                )
            ).all()
        )
    return [bundle_summary(b) for b in rows]


async def list_checkpoints(run_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
    return await DETECTOR.list_checkpoints(run_id, status=status)


async def list_utterances(session_id: str) -> list[dict[str, Any]]:
    async with db_module.SessionLocal() as session:
        rows = list(
            (
                await session.scalars(
                    select(MediatorUtteranceRow)
                    .where(MediatorUtteranceRow.session_id == session_id)
                    .order_by(MediatorUtteranceRow.created_at)
                )
            ).all()
        )
    return [utterance_summary(u) for u in rows]


async def get_overview(run_id: str) -> dict[str, Any]:
    """One Run's full shadow mediation picture: session, trace, evidence,
    checkpoints and utterances. Read-only; never triggers the pipeline."""
    projections = await list_projections(run_id)
    session_id = projections[0]["session_id"] if projections else None
    sessions: list[dict[str, Any]] = []
    utterances: list[dict[str, Any]] = []
    if session_id is not None:
        async with db_module.SessionLocal() as s:
            sess = await s.get(MediatorSessionRow, session_id)
        if sess is not None:
            sessions = [session_summary(sess)]
            utterances = await list_utterances(session_id)
    return {
        "run_id": run_id,
        "sessions": sessions,
        "projections": projections,
        "frames": await PROJECTOR.list_frames(run_id),
        "evidence": await list_evidence(run_id),
        "checkpoints": await list_checkpoints(run_id),
        "utterances": utterances,
    }
