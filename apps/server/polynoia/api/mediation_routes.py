"""Mediation HTTP API: U4-c read-only Trace Inspector + U6 checkpoint/session writes
(系统总体设计 §20.4, §30 U4/U6; Jarvis §23).

The observe-only Inspector exposes the shadow mediation records (sessions, the
authorized Trace, frozen EvidenceBundles, detected InteractionCheckpoints, shadow
utterances); every U4 utterance is shadow (never user-visible, §15.5) and reading
never triggers the pipeline (§4.2 事实与展示分离).

U6 adds the canonical §20.4 write surface: mediator-session pause/resume/close/mute
and InteractionCheckpoint answer/dismiss/snooze. Presentation is NOT a client write
(§23.5: a user cannot construct arbitrary guidance) — the mediator pipeline presents
cards; clients only resolve them. 已回答 ≠ 已应用: responding queues a typed
Intervention (U7); ``applied`` flips only when the worker actually receives it.
U7 adds intervention targeting/withdrawal (§16.4/§16.7).
There is no global user auth (local single-user); the principal is the local human
and MCP callback identities are rejected on these UI-only routes.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation import inspector
from polynoia.mediation.guidance import (
    GUIDANCE,
    GuidanceConflictError,
    GuidancePermissionError,
)
from polynoia.mediation.intervention import (
    INTERVENTIONS,
    InterventionConflictError,
    intervention_summary,
)
from polynoia.mediation.observe import OBSERVE
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR, ProjectionResult
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import MediatorSessionRow, MediatorUtteranceRow

router = APIRouter()


@router.get("/api/conversations/{conv_id}/mediator/sessions")
async def list_conversation_mediator_sessions(conv_id: str):
    """Shadow mediator sessions observed for a conversation."""
    return {"sessions": await inspector.list_sessions(conv_id)}


@router.get("/api/conversations/{conv_id}/cost-signal")
async def get_conversation_cost_signal(conv_id: str):
    """Read-only cost-deviation hint for a conversation (CogitoAgent P0-3).

    Recomputed live from the budget daily buckets; ``signal`` is null when there
    is no deviation or insufficient history. Never gates — a hint, not a verdict.
    """
    from polynoia.mediation.cost_signal import observe_cost_signal

    return {"signal": await observe_cost_signal(conv_id)}


@router.get("/api/conversations/{conv_id}/run-warnings")
async def get_conversation_run_warnings(conv_id: str):
    """Read-only long-run warnings for a conversation's latest Run (NodeVerdict P1-3).

    Replayed live from the ledger lifecycle stream; ``report`` is null when shadow
    is off, there is no Run, or evidence is insufficient. Warnings are INFERENCES
    (band=inferred, capped 0.95), never facts, and never gate — a hint, not a verdict.
    """
    from polynoia.mediation.run_warnings import observe_run_warnings

    return {"report": await observe_run_warnings(conv_id)}


@router.get("/api/mediation/runs/{run_id}/trace")
async def get_run_trace(run_id: str, branch_id: str | None = None, through_seq: int | None = None):
    """Authorized Trace projections + frames for a Run (read-only)."""
    return await inspector.get_trace(run_id, branch_id=branch_id, through_seq=through_seq)


@router.get("/api/mediation/runs/{run_id}/evidence")
async def get_run_evidence(run_id: str):
    """Frozen EvidenceBundles (cursor-pinned source refs + redaction manifest)."""
    return {"evidence": await inspector.list_evidence(run_id)}


@router.get("/api/mediation/runs/{run_id}/checkpoints")
async def get_run_interaction_checkpoints(run_id: str, status: str | None = None):
    """Detected / suppressed InteractionCheckpoints (never presented in U4)."""
    return {"checkpoints": await inspector.list_checkpoints(run_id, status=status)}


@router.get("/api/mediation/sessions/{session_id}/utterances")
async def get_session_utterances(session_id: str):
    """Shadow mediator utterances (release_action=shadow; never user-visible)."""
    return {"utterances": await inspector.list_utterances(session_id)}


@router.get("/api/mediation/runs/{run_id}/overview")
async def get_run_mediation_overview(run_id: str):
    """One Run's full shadow mediation picture (read-only)."""
    return await inspector.get_overview(run_id)


# ── P0-1: execution-level waterfall + causal DAG over the governed Trace ──


async def _ensure_trace_projection(
    conv_id: str, run_id: str, *, level: str | None, branch_id: str | None
) -> ProjectionResult | None:
    """Read-or-create an authorized projection for the local human (P0-1).

    Mirrors the shadow orchestrator: open the idempotent assist session, then
    project the Run with the local single-user owner role. POLICY decides the
    ceiling; ``level`` only requests a narrower view (monotonic narrowing). Returns
    the ProjectionResult whose ``frame_ids`` window scopes the waterfall read, or
    None when mediation is disabled or the Run is unknown — never fabricates data.
    """
    run = await COORDINATOR.get_run(run_id)
    if run is None:
        return None
    sess = await SESSIONS.open(
        conv_id=conv_id,
        root_run_lineage_id=run.root_run_id or run_id,
        active_run_id=run_id,
        mode="assist",
    )
    if sess is None:
        return None
    return await PROJECTOR.project_run(
        sess.id,
        run_id,
        branch_id=branch_id,
        roles=[
            Role(
                principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                scope_type=ScopeType.CONVERSATION,
                scope_id=conv_id,
                role="owner",
            )
        ],
        requested_level=level or LEVEL_GOVERNED_DETAIL,
    )


@router.get("/api/mediation/runs/{run_id}/waterfall")
async def get_run_waterfall(
    run_id: str,
    branch_id: str | None = None,
    through_seq: int | None = None,
    level: str | None = None,
):
    """Execution-level waterfall + causal DAG for a Run (P0-1, read-or-create).

    Ensures an authorized projection, then maps the GOVERNED frames into spans +
    edges. ``projection_level`` caps every visible field; causation-missing edges
    are gap-healed (dashed, low), never drawn as solid declared edges.
    """
    run = await COORDINATOR.get_run(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    result = await _ensure_trace_projection(
        run.conv_id, run_id, level=level, branch_id=branch_id
    )
    if result is None:
        return {
            "run_id": run_id,
            "conv_id": run.conv_id,
            "mediation_enabled": settings.mediator_shadow_enabled,
            "spans": [],
            "edges": [],
            "lanes": [],
            "stats": {"frame_count": 0, "span_count": 0},
        }
    return await inspector.get_trace_view(
        run_id, frame_ids=result.frame_ids, branch_id=branch_id, through_seq=through_seq
    )


@router.get("/api/conversations/{conv_id}/trace-view")
async def get_conversation_trace_view(
    conv_id: str, branch_id: str | None = None, level: str | None = None
):
    """The conv's latest Run waterfall + causal DAG for the UI panel (P0-1).

    The frontend tracks conv ids, not run ids, so this resolves the latest Run
    server-side (like the mediation picture) and idempotently ensures a projection.
    Empty view when there is no Run yet or mediation is disabled — never fabricated.
    """
    base: dict[str, Any] = {
        "conv_id": conv_id,
        "run_id": None,
        "mediation_enabled": settings.mediator_shadow_enabled,
        "spans": [],
        "edges": [],
        "lanes": [],
        "stats": {"frame_count": 0, "span_count": 0},
    }
    runs = await COORDINATOR.list_runs(conv_id)
    if not runs:
        return base
    run_id = runs[-1].id  # list_runs is ordered by created_at ascending
    result = await _ensure_trace_projection(conv_id, run_id, level=level, branch_id=branch_id)
    if result is None:
        return {**base, "run_id": run_id}
    return await inspector.get_trace_view(run_id, frame_ids=result.frame_ids, branch_id=branch_id)


# ── U6 writes: mediator-session lifecycle + mute (§20.4, §21.6, §30 U6) ──


def _user_action(request: Request) -> None:
    # UI-only routes: a controlled MCP callback identity must not pause/mute the
    # mediator or resolve checkpoints. Not authentication (local single-user).
    if any(key in request.headers for key in (
        "X-Polynoia-Internal-Token", "X-Polynoia-Agent-ID", "X-Polynoia-Conv-ID",
    )):
        raise HTTPException(403, "tool callbacks cannot control the mediator")


async def _session_view(session_id: str) -> dict[str, Any]:
    row = await SESSIONS.get(session_id)
    if row is None:
        raise HTTPException(404, "mediator session not found")
    return inspector.session_summary(row)


class SessionPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    muted: bool | None = None
    expected_version: int | None = None


@router.post("/api/mediator-sessions/{session_id}/pause")
async def pause_mediator_session(session_id: str, request: Request):
    """Pause mediation observation only — never changes the RuntimeRun (§20.4)."""
    _user_action(request)
    await _session_view(session_id)  # 404 when unknown
    try:
        await SESSIONS.pause(session_id)
    except ValueError as exc:  # closed session
        raise HTTPException(409, str(exc)) from exc
    return await _session_view(session_id)


@router.post("/api/mediator-sessions/{session_id}/resume")
async def resume_mediator_session(session_id: str, request: Request):
    _user_action(request)
    await _session_view(session_id)
    try:
        await SESSIONS.resume(session_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return await _session_view(session_id)


@router.post("/api/mediator-sessions/{session_id}/close")
async def close_mediator_session(session_id: str, request: Request):
    _user_action(request)
    await _session_view(session_id)
    await SESSIONS.close(session_id)
    return await _session_view(session_id)


@router.patch("/api/mediator-sessions/{session_id}")
async def patch_mediator_session(session_id: str, body: SessionPatch, request: Request):
    """Mute/unmute the mediator (§21.6). Muted keeps mandatory hard-governance gates
    but suppresses proactive soft checkpoints (user_muted)."""
    _user_action(request)
    row = await SESSIONS.get(session_id)
    if row is None:
        raise HTTPException(404, "mediator session not found")
    if body.expected_version is not None and body.expected_version != row.version:
        raise HTTPException(409, "session version mismatch")
    if body.muted is not None:
        await SESSIONS.mute(session_id, muted=body.muted)
    return await _session_view(session_id)


# ── U6 writes: InteractionCheckpoint resolution (§20.4, §23.4, §30 U6) ──


class CheckpointResponseBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    client_request_id: str | None = Field(default=None, max_length=80)
    request_id: str | None = Field(default=None, max_length=40)
    response: dict[str, Any]
    expected_checkpoint_version: int | None = None


@router.get("/api/runs/{run_id}/interaction-checkpoints")
async def list_run_interaction_checkpoints(run_id: str, status: str | None = None):
    """InteractionCheckpoints for a Run (any status; presented cards in U6)."""
    return {"checkpoints": await inspector.list_checkpoints(run_id, status=status)}


@router.get("/api/interaction-checkpoints/{checkpoint_id}")
async def get_interaction_checkpoint(checkpoint_id: str):
    """The checkpoint card. ``answered`` reflects the checkpoint state; ``applied``
    is True only once a U7 Intervention was injected/acknowledged (§16.3/§21.5)."""
    card = await GUIDANCE.get_checkpoint_card(checkpoint_id)
    if card is None:
        raise HTTPException(404, "interaction checkpoint not found")
    return card


@router.post("/api/interaction-checkpoints/{checkpoint_id}/responses")
async def respond_interaction_checkpoint(
    checkpoint_id: str, body: CheckpointResponseBody, request: Request,
):
    """Answer a presented checkpoint. Idempotent by client_request_id (§23.6);
    resolves the durable wait but NEVER marks guidance applied (§16.3)."""
    _user_action(request)
    req = await GUIDANCE.get_request_for_checkpoint(checkpoint_id)
    if req is None:
        raise HTTPException(404, "no guidance request for checkpoint")
    if body.request_id is not None and body.request_id != req.id:
        raise HTTPException(409, "request_id does not match checkpoint")
    try:
        result = await GUIDANCE.respond(
            req.id,
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            response=body.response,
            client_request_id=body.client_request_id,
            expected_version=body.expected_checkpoint_version,
        )
    except GuidanceConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except GuidancePermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "checkpoint_id": result.checkpoint_id,
        "request_id": result.request_id,
        "response_id": result.response_id,
        "status": result.status,
        "response": result.response,
        "wait_id": result.wait_id,
        "answered": result.status == "answered",
        # 已回答 ≠ 已应用: responding only QUEUES the intervention; applied flips
        # on the checkpoint card once the worker actually receives it (§16.3).
        "applied": False,
        "already_responded": result.already_responded,
        "receipt": result.receipt,
        "intervention_id": result.intervention_id,
        "injection_mode": result.injection_mode,
    }


async def _resolve_checkpoint(checkpoint_id: str, resolve) -> dict[str, Any]:
    if await GUIDANCE.get_checkpoint_card(checkpoint_id) is None:
        raise HTTPException(404, "interaction checkpoint not found")
    try:
        out = await resolve(checkpoint_id, principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID)
    except GuidanceConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except GuidancePermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {
        "checkpoint_id": out.checkpoint_id,
        "status": out.status,
        "wait_id": out.wait_id,
        "already_resolved": out.already_resolved,
        "applied": False,
    }


@router.post("/api/interaction-checkpoints/{checkpoint_id}/dismiss")
async def dismiss_interaction_checkpoint(checkpoint_id: str, request: Request):
    _user_action(request)
    return await _resolve_checkpoint(checkpoint_id, GUIDANCE.dismiss)


@router.post("/api/interaction-checkpoints/{checkpoint_id}/snooze")
async def snooze_interaction_checkpoint(checkpoint_id: str, request: Request):
    _user_action(request)
    return await _resolve_checkpoint(checkpoint_id, GUIDANCE.snooze)


# ── U7 writes: Intervention targeting / withdrawal (§16, §20.4, §30 U7) ──


class InterventionTargetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    target_branch_id: str = Field(min_length=1, max_length=40)


@router.get("/api/runs/{run_id}/interventions")
async def list_run_interventions(run_id: str, status: str | None = None):
    """Typed Interventions for a Run (queued → injected → acknowledged)."""
    rows = await INTERVENTIONS.list_for_run(run_id, status=status)
    return {"interventions": [intervention_summary(iv) for iv in rows]}


@router.get("/api/interventions/{intervention_id}")
async def get_intervention(intervention_id: str):
    iv = await INTERVENTIONS.get(intervention_id)
    if iv is None:
        raise HTTPException(404, "intervention not found")
    return intervention_summary(iv)


@router.post("/api/guidance-responses/{response_id}/interventions")
async def queue_intervention_for_response(
    response_id: str, body: InterventionTargetBody, request: Request,
):
    """Explicitly target a branch when the auto-resolver found no unique lane
    (§16.4: ambiguous target → the user selects; never broadcast)."""
    _user_action(request)
    try:
        iv = await INTERVENTIONS.queue_for_response(
            response_id,
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            target_branch_id=body.target_branch_id,
        )
    except InterventionConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return intervention_summary(iv)


@router.post("/api/interventions/{intervention_id}/cancel")
async def cancel_intervention(intervention_id: str, request: Request):
    """Withdraw guidance BEFORE injection (§16.7). Injected/acknowledged guidance
    cannot be withdrawn — it already reached the worker."""
    _user_action(request)
    try:
        iv = await INTERVENTIONS.cancel(
            intervention_id, principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
        )
    except InterventionConflictError as exc:
        raise HTTPException(409, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return intervention_summary(iv)


# ── U8: session create/current + trace + observe progress Q&A (§20.4, §30 U8) ──


class SessionCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str = Field(min_length=1, max_length=40)  # root_run_lineage_id
    mode: str = Field(default="shadow", max_length=16)
    active_run_id: str | None = Field(default=None, max_length=40)
    deletion_epoch_snapshot_id: str | None = Field(default=None, max_length=40)


@router.post("/api/conversations/{conv_id}/mediator-sessions")
async def create_mediator_session(conv_id: str, body: SessionCreateBody, request: Request):
    """Open (or return the existing) mediator session for a Run lineage (§20.4).

    Idempotent by (principal, lineage): a repeated create returns the same active
    session. Each user-visible mode is gated by its own kill switch — observe/voice
    require their flag (§15.5, §31.3).
    """
    _user_action(request)
    try:
        sess = await SESSIONS.open(
            conv_id=conv_id,
            root_run_lineage_id=body.run_id,
            active_run_id=body.active_run_id or body.run_id,
            mode=body.mode,
            deletion_epoch_snapshot_id=body.deletion_epoch_snapshot_id,
        )
    except ValueError as exc:  # invalid / disabled mode
        raise HTTPException(400, str(exc)) from exc
    if sess is None:
        raise HTTPException(409, "mediation is disabled (POLYNOIA_MEDIATOR_SHADOW_ENABLED=0)")
    return inspector.session_summary(sess)


@router.get("/api/conversations/{conv_id}/mediator-sessions/current")
async def get_current_mediator_session(conv_id: str, run_id: str | None = None):
    """The active mediator session for a conv (optionally a specific Run lineage)."""
    if run_id is not None:
        sess = await SESSIONS.get_active(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID, root_run_lineage_id=run_id
        )
    else:
        async with db_module.SessionLocal() as s:
            sess = await s.scalar(
                select(MediatorSessionRow)
                .where(
                    MediatorSessionRow.conv_id == conv_id,
                    MediatorSessionRow.principal_id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                    MediatorSessionRow.status == "active",
                )
                .order_by(MediatorSessionRow.started_at.desc())
            )
    if sess is None:
        raise HTTPException(404, "no active mediator session")
    return inspector.session_summary(sess)


@router.get("/api/mediator-sessions/{session_id}/trace")
async def get_mediator_session_trace(
    session_id: str, branch_id: str | None = None, through_seq: int | None = None
):
    """Authorized Trace for the session's Run (read-only, §20.4)."""
    row = await SESSIONS.get(session_id)
    if row is None:
        raise HTTPException(404, "mediator session not found")
    run_id = row.active_run_id or row.root_run_lineage_id
    return await inspector.get_trace(run_id, branch_id=branch_id, through_seq=through_seq)


class UtteranceCreateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str | None = Field(default=None, max_length=2000)
    kind: str = Field(default="progress_query", max_length=24)
    run_id: str | None = Field(default=None, max_length=40)
    trace_cursor: int | None = None
    branch_id: str | None = Field(default=None, max_length=40)
    user_utterance_id: str | None = Field(default=None, max_length=40)


@router.post("/api/mediator-sessions/{session_id}/utterances")
async def create_mediator_utterance(
    session_id: str, body: UtteranceCreateBody, request: Request
):
    """Ask the mediator a progress question (§20.4). The answer is composed from
    frozen evidence and released ONLY through the Output ReleaseGate (§17): an
    observe/assist session returns content; a shadow session records but returns
    none. Idempotent by evidence+question hash (same → already_answered, §23.6)."""
    _user_action(request)
    row = await SESSIONS.get(session_id)
    if row is None:
        raise HTTPException(404, "mediator session not found")
    run_id = body.run_id or row.active_run_id or row.root_run_lineage_id
    try:
        ans = await OBSERVE.answer(
            session_id,
            run_id,
            question=body.question,
            kind=body.kind,
            trace_cursor=body.trace_cursor,
            branch_id=body.branch_id,
            user_utterance_id=body.user_utterance_id,
        )
    except ValueError as exc:  # session not active
        raise HTTPException(409, str(exc)) from exc
    if ans is None:
        raise HTTPException(409, "mediation is disabled (POLYNOIA_MEDIATOR_SHADOW_ENABLED=0)")
    return {
        "accepted": True,
        "utterance_id": ans.utterance_id,
        "session_id": ans.session_id,
        "run_id": ans.run_id,
        "evidence_bundle_id": ans.evidence_bundle_id,
        "trace_cursor": ans.trace_cursor,
        "status": ans.status,
        "release_action": ans.release_action,
        "released": ans.released,
        "content": ans.content,  # None when shadow or denied (§15.5, §17)
        "confidence": ans.confidence,
        "coverage": ans.coverage,
        "unsupported": ans.unsupported,
        "model_id": ans.model_id,
        "live_llm": ans.live_llm,
        "fallback_reason": ans.fallback_reason,
        "already_answered": ans.already_answered,
    }


@router.get("/api/mediator-sessions/{session_id}/utterances")
async def list_mediator_session_utterances(
    session_id: str, after: str | None = None, released_only: bool = True
):
    """Poll mediator utterances for the UI (§21). By default only gate-released
    (allow/redact) answers are returned — shadow candidates stay audit-only and are
    NEVER exposed here (the Inspector route serves the audit view). ``after`` is a
    created_at ISO cursor for incremental polling."""
    if await SESSIONS.get(session_id) is None:
        raise HTTPException(404, "mediator session not found")
    async with db_module.SessionLocal() as s:
        q = select(MediatorUtteranceRow).where(MediatorUtteranceRow.session_id == session_id)
        if released_only:
            q = q.where(MediatorUtteranceRow.release_action.in_(("allow", "redact")))
        rows = list((await s.scalars(q.order_by(MediatorUtteranceRow.created_at))).all())
    out = [inspector.utterance_summary(u) for u in rows]
    if after is not None:
        out = [u for u in out if u["created_at"] > after]
    return {"utterances": out}


# ── U8 UI: conv-level mediation picture for the panel (§21.2, §30 U8) ──


@router.get("/api/conversations/{conv_id}/mediation")
async def get_conversation_mediation(conv_id: str):
    """One conversation's mediation picture for the UI panel (§21.2).

    The frontend does not track run ids, so this resolves the conv's latest Run
    server-side and idempotently ensures an ``assist`` MediatorSession (progress
    Q&A + checkpoint capable). It aggregates the session, full checkpoint cards
    (answered ≠ applied made explicit), interventions and gate-released utterances.

    Read-or-create: one session per (principal, lineage). A user-paused or
    user-closed session is returned as-is (§21.6 user controls) — ensure must
    never mint a fresh active session over it; a new session opens only when the
    lineage has none (a new user turn starts a new lineage). When there is no Run
    yet, or mediation is disabled, it returns an empty picture — it never
    fabricates data. Shadow utterances stay audit-only and are excluded.
    """
    base: dict[str, Any] = {
        "conv_id": conv_id,
        "run_id": None,
        "session": None,
        "mediation_enabled": settings.mediator_shadow_enabled,
        "observe_enabled": settings.mediator_observe_enabled,
        "checkpoints": [],
        "interventions": [],
        "utterances": [],
    }
    if not settings.mediator_shadow_enabled:
        return base
    runs = await COORDINATOR.list_runs(conv_id)
    if not runs:
        return base
    latest = runs[-1]  # list_runs is ordered by created_at ascending
    run_id = latest.id
    lineage = latest.root_run_id or run_id
    async with db_module.SessionLocal() as s:
        sess = await s.scalar(
            select(MediatorSessionRow)
            .where(
                MediatorSessionRow.principal_id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
                MediatorSessionRow.root_run_lineage_id == lineage,
            )
            .order_by(MediatorSessionRow.started_at.desc(), MediatorSessionRow.id.desc())
        )
    if sess is None:
        sess = await SESSIONS.open(
            conv_id=conv_id, root_run_lineage_id=lineage, active_run_id=run_id, mode="assist"
        )
    if sess is None:
        return base
    cards = []
    for c in await inspector.list_checkpoints(run_id):
        card = await GUIDANCE.get_checkpoint_card(c["id"])
        if card is not None:
            cards.append(card)
    ivs = await INTERVENTIONS.list_for_run(run_id)
    async with db_module.SessionLocal() as s:
        urows = list(
            (
                await s.scalars(
                    select(MediatorUtteranceRow)
                    .where(
                        MediatorUtteranceRow.session_id == sess.id,
                        MediatorUtteranceRow.release_action.in_(("allow", "redact")),
                    )
                    .order_by(MediatorUtteranceRow.created_at)
                )
            ).all()
        )
    return {
        **base,
        "run_id": run_id,
        "session": inspector.session_summary(sess),
        "checkpoints": cards,
        "interventions": [intervention_summary(iv) for iv in ivs],
        "utterances": [inspector.utterance_summary(u) for u in urows],
    }
