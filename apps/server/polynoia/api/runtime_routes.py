"""U2 read-only Runtime Ledger / Run Inspector API (系统总体设计 §20.3, §30 U2).

Observe-only endpoints over the bypass Runtime Ledger: run lineage, run detail
(branches → attempts → envelopes), event timeline reconstruction, and legacy
reconciliation. No write path here — the ledger is populated by the bypass
recorder, never by a client (§4.2 事实与展示分离, §20.3 Runtime reads).
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException

from polynoia.runtime import inspector

router = APIRouter()


@router.get("/api/conversations/{conv_id}/runs")
async def list_conversation_runs(conv_id: str):
    """List the Run lineages observed for a conversation."""
    return {"runs": await inspector.list_runs(conv_id)}


@router.get("/api/runtime/runs/{run_id}")
async def get_run(run_id: str):
    """Run detail: branches, their attempts and immutable envelopes."""
    detail = await inspector.get_run_detail(run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="run not found")
    return detail


@router.get("/api/runtime/runs/{run_id}/timeline")
async def get_run_timeline(run_id: str, after: int = 0):
    """Reconstruct one Run's timeline from events ordered by global_seq."""
    return {"events": await inspector.timeline(run_id=run_id, after=after)}


@router.get("/api/conversations/{conv_id}/runtime/timeline")
async def get_conversation_runtime_timeline(conv_id: str, after: int = 0):
    """All runtime events for a conversation, ordered by global_seq."""
    return {"events": await inspector.timeline(conv_id=conv_id, after=after)}


@router.get("/api/conversations/{conv_id}/runtime/reconcile")
async def reconcile_conversation_runtime(conv_id: str):
    """Reconcile the ledger against legacy turns / messages / dispatch facts."""
    return await inspector.reconcile(conv_id)


# ── U3 observe-only reads: Wait / Checkpoint / Effect / Lease (§20.3, §21) ──


@router.get("/api/runtime/runs/{run_id}/waits")
async def get_run_waits(run_id: str, status: str | None = None):
    """Durable WaitStates for a Run (ask_user / approval / mediator checkpoint)."""
    return {"waits": await inspector.list_wait_states(run_id, status=status)}


@router.get("/api/runtime/runs/{run_id}/checkpoints")
async def get_run_checkpoints(run_id: str, status: str | None = None):
    """Two-phase checkpoints for a Run (preparing / committed / invalidated)."""
    return {"checkpoints": await inspector.list_checkpoints(run_id, status=status)}


@router.get("/api/runtime/runs/{run_id}/recovery-point")
async def get_run_recovery_point(run_id: str):
    """The latest committed checkpoint — the only valid recovery start (INV-07)."""
    return {"checkpoint": await inspector.get_recovery_point(run_id)}


@router.get("/api/runtime/runs/{run_id}/effects")
async def get_run_effects(run_id: str, status: str | None = None):
    """Effect Ledger entries for a Run (tool / shell / git / api side-effects)."""
    return {"effects": await inspector.list_effects(run_id, status=status)}


@router.get("/api/runtime/runs/{run_id}/lease")
async def get_run_lease(run_id: str):
    """The Run's commit-owner lease (epoch/status; fencing_token is never exposed)."""
    return {"lease": await inspector.get_lease(run_id)}