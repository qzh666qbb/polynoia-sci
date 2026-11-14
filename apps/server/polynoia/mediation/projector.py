"""U4 Authorized Trace projection + EvidenceBundle freezing (系统总体设计 §10.4-10.5, §11.5-11.7, §15.3, §30 U4).

The projector is the "policy evaluation -> redaction -> TraceFrame append" tail of
the §11.6 pipeline (the adapter is the normalization head). Every projection runs
the conversation resource through the unified :func:`policy.evaluate`; the visible
level is decided by POLICY, never by a mediator prompt (§11.5), and narrows
monotonically (§10.5) — a downstream Trace can never expand what policy authorized.

Invariants:
* Fail-closed: DENY / NOT_FOUND -> empty projection, zero frames, no leak.
* No cross-Conversation / cross-Branch leak: facts are scoped to the session's
  conv_id, the run_id and (when set) the branch_id before any frame is built.
* Replay idempotent (§11.7): deterministic frame_hash / projection_hash; the same
  source digest never regenerates the same frame. trace_seq is monotonic per Run.
* Shadow-only (U4): nothing here is user-visible; observe waits for the Output
  Gate (U5, §15.5). EvidenceBundle pins trace_cursor so offline evaluation can
  never cite a future event (§15.3).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.policy import Resource, evaluate
from polynoia.governance.principals import resolve_principal
from polynoia.governance.types import (
    Action,
    Effect,
    Grant,
    PolicyEvaluation,
    Relation,
    Role,
)
from polynoia.mediation.adapter import ADAPTER, TraceFact
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    EvidenceBundleRow,
    MediatorSessionRow,
    TraceFrameRow,
    TraceProjectionRow,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# §11.5 three disclosure levels, ordered least -> most. The policy ceiling caps
# the requested level; the effective level is the narrower of the two (§10.5).
LEVEL_STATUS = "status"
LEVEL_SUMMARY = "summary"
LEVEL_GOVERNED_DETAIL = "governed_detail"
_LEVEL_ORDER = {LEVEL_STATUS: 0, LEVEL_SUMMARY: 1, LEVEL_GOVERNED_DETAIL: 2}
_ORDER_LEVEL = {v: k for k, v in _LEVEL_ORDER.items()}

# Controlled purpose for mediation observe (§8.2). Non-empty so it passes the
# purpose gate; no grant in the local path restricts it.
PURPOSE_MEDIATE = "mediation_observe"

_REDACTED = "[REDACTED]"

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


def _narrow_level(requested: str, ceiling: str) -> str:
    """Monotonic narrowing (§10.5): effective = min(requested, policy ceiling)."""
    r = _LEVEL_ORDER.get(requested, _LEVEL_ORDER[LEVEL_SUMMARY])
    c = _LEVEL_ORDER.get(ceiling, _LEVEL_ORDER[LEVEL_SUMMARY])
    return _ORDER_LEVEL[min(r, c)]


def _frame_body(fact: TraceFact, level: str) -> dict[str, Any]:
    """The canonical, level-scoped frame body (§11.5).

    Higher levels are a superset: ``status`` carries only signals (no summary,
    facts or source refs); ``summary`` adds the redacted summary + source refs;
    ``governed_detail`` adds the whitelisted, redacted facts. The body excludes
    volatile fields (trace_seq / projection_id / observed_at / id) so its hash is
    replay-stable, and includes the level so a re-projection at a different level
    is a distinct frame rather than a silent mutation.
    """
    order = _LEVEL_ORDER[level]
    body: dict[str, Any] = {
        "run_id": fact.run_id,
        "branch_id": fact.branch_id,
        "conv_id": fact.conv_id,
        "turn_id": fact.turn_id,
        "actor_id": fact.actor_id,
        "kind": fact.kind,
        "phase": fact.phase,
        "status": fact.status,
        "risk_tags": list(fact.risk_tags),
        "confidence": fact.confidence,
        "occurred_at": fact.occurred_at,
        "projection_level": level,
        "summary": fact.summary if order >= _LEVEL_ORDER[LEVEL_SUMMARY] else "",
        "source_refs": fact.source_refs if order >= _LEVEL_ORDER[LEVEL_SUMMARY] else [],
        "facts": fact.facts if order >= _LEVEL_ORDER[LEVEL_GOVERNED_DETAIL] else {},
    }
    return body


def _frame_dict(f: TraceFrameRow) -> dict[str, Any]:
    return {
        "id": f.id,
        "projection_id": f.projection_id,
        "trace_seq": f.trace_seq,
        "run_id": f.run_id,
        "branch_id": f.branch_id,
        "conv_id": f.conv_id,
        "turn_id": f.turn_id,
        "actor_id": f.actor_id,
        "kind": f.kind,
        "phase": f.phase,
        "summary": f.summary,
        "status": f.status,
        "confidence": f.confidence,
        "risk_tags": f.risk_tags,
        "source_refs": f.source_refs,
        "facts": f.facts,
        "governance": f.governance,
        "frame_hash": f.frame_hash,
        "occurred_at": f.occurred_at,
        "observed_at": f.observed_at,
    }


def _has_redaction(f: TraceFrameRow) -> bool:
    if _REDACTED in (f.summary or ""):
        return True
    return any(_REDACTED in v for v in (f.facts or {}).values() if isinstance(v, str))


@dataclass(frozen=True)
class ProjectionResult:
    """The outcome of one authorized projection (explainable, replay-stable)."""

    projection_id: str
    session_id: str
    run_id: str
    branch_id: str | None
    conv_id: str
    projection_level: str
    decision: str
    reason_code: str
    from_runtime_seq: int
    through_runtime_seq: int
    projection_hash: str
    new_frames: int
    total_frames: int
    frame_ids: list[str] = field(default_factory=list)


class TraceProjector:
    """Authoritative TraceProjection / TraceFrame / EvidenceBundle writer (§6.2)."""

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
        raise RuntimeError("trace projection operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    @staticmethod
    def _scope(
        facts: list[TraceFact], *, conv_id: str, run_id: str, branch_id: str | None
    ) -> list[TraceFact]:
        """Leak guard: keep only this conv + run (+ branch when set), ordered."""
        out = [
            f
            for f in facts
            if f.conv_id == conv_id
            and f.run_id == run_id
            and (branch_id is None or f.branch_id == branch_id)
        ]
        out.sort(key=lambda f: (f.runtime_seq, f.kind, f.branch_id or ""))
        return out

    async def project(
        self,
        session_id: str,
        facts: list[TraceFact],
        *,
        run_id: str,
        branch_id: str | None = None,
        purpose: str = PURPOSE_MEDIATE,
        as_of: datetime | None = None,
        requested_level: str | None = None,
        grants: list[Grant] | None = None,
        roles: list[Role] | None = None,
        relations: list[Relation] | None = None,
        deletion_tombstones: set[str] | None = None,
        policy_version: str = "u1",
    ) -> ProjectionResult | None:
        """Project normalized facts into an authorized, replay-idempotent Trace.

        Returns None when the shadow kill switch is off. DENY / NOT_FOUND yields
        an empty projection (zero frames) — fail-closed, never a partial leak.
        """
        if not settings.mediator_shadow_enabled:
            return None
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")
        if sess.status != "active":
            raise ValueError(f"mediator session {session_id!r} is not active")

        as_of = as_of or _now()
        principal = resolve_principal(sess.principal_id)
        resource = Resource(
            resource_type="conversation",
            resource_id=sess.conv_id,
            conv_id=sess.conv_id,
        )
        decision = evaluate(
            principal,
            Action.READ,
            resource,
            purpose,
            as_of,
            grants=grants,
            roles=roles,
            relations=relations,
            deletion_tombstones=deletion_tombstones,
            policy_version=policy_version,
        )
        evaluation = PolicyEvaluation(
            principal_id=sess.principal_id,
            action=Action.READ,
            purpose=purpose,
            target_scope=f"conversation:{sess.conv_id}",
            decision=decision.effect,
            policy_version=decision.policy_version,
            reason_codes=[decision.reason_code],
            evidence_refs=list(decision.evidence),
            field_masks=list(decision.field_mask),
            deletion_epoch_snapshot_id=sess.deletion_epoch_snapshot_id,
            created_at=as_of,
        )
        if decision.effect in (Effect.DENY, Effect.NOT_FOUND):
            ceiling = LEVEL_STATUS
            scoped: list[TraceFact] = []
        else:
            ceiling = (
                LEVEL_GOVERNED_DETAIL if decision.effect == Effect.ALLOW else LEVEL_SUMMARY
            )
            scoped = self._scope(
                facts, conv_id=sess.conv_id, run_id=run_id, branch_id=branch_id
            )
        level = _narrow_level(requested_level or LEVEL_SUMMARY, ceiling)
        governance = {
            "policy_evaluation_id": evaluation.id,
            "policy_version": decision.policy_version,
            "decision": decision.effect.value,
            "reason_code": decision.reason_code,
            "projection_level": level,
            "field_mask": list(decision.field_mask),
        }
        return await self._persist(
            sess,
            scoped,
            run_id=run_id,
            branch_id=branch_id,
            level=level,
            ceiling=ceiling,
            decision=decision,
            governance=governance,
        )

    async def _persist(
        self,
        sess: MediatorSessionRow,
        scoped: list[TraceFact],
        *,
        run_id: str,
        branch_id: str | None,
        level: str,
        ceiling: str,
        decision: Any,
        governance: dict[str, Any],
    ) -> ProjectionResult:
        session_id = sess.id
        candidates = [(f, _frame_body(f, level)) for f in scoped]
        hashed = [(f, body, payload_hash(body)) for f, body in candidates]
        all_hashes = sorted(h for _, _, h in hashed)
        from_seq = min((f.runtime_seq for f in scoped), default=0)
        through_seq = max((f.runtime_seq for f in scoped), default=0)
        phash = payload_hash(
            {
                "run_id": run_id,
                "branch_id": branch_id,
                "level": level,
                "frame_hashes": all_hashes,
                "from_seq": from_seq,
                "through_seq": through_seq,
            }
        )
        digests = sorted(
            {
                ref.get("digest")
                for f in scoped
                for ref in f.source_refs
                if ref.get("digest")
            }
        )
        manifest = {
            "decision": decision.effect.value,
            "reason_code": decision.reason_code,
            "level_ceiling": ceiling,
            "frame_count": len(scoped),
            "source_digests": digests,
        }

        async def fn(session: AsyncSession) -> ProjectionResult:
            existing = list(
                (
                    await session.scalars(
                        select(TraceFrameRow).where(TraceFrameRow.run_id == run_id)
                    )
                ).all()
            )
            by_hash = {f.frame_hash: f for f in existing}
            next_seq = max((f.trace_seq for f in existing), default=0) + 1

            proj = await session.scalar(
                select(TraceProjectionRow).where(
                    TraceProjectionRow.session_id == session_id,
                    TraceProjectionRow.run_id == run_id,
                    TraceProjectionRow.projection_hash == phash,
                )
            )
            created_proj = proj is None
            if proj is None:
                proj = TraceProjectionRow(
                    id=new_id("projection"),
                    session_id=session_id,
                    run_id=run_id,
                    branch_id=branch_id,
                    conv_id=sess.conv_id,
                    from_runtime_seq=from_seq,
                    through_runtime_seq=through_seq,
                    projection_level=level,
                    source_manifest=manifest,
                    policy_evaluation_id=governance["policy_evaluation_id"],
                    policy_version=decision.policy_version,
                    deletion_epoch=sess.deletion_epoch_snapshot_id,
                    projection_hash=phash,
                )
                session.add(proj)
                await session.flush()

            new_frames = 0
            window_ids: list[str] = []
            observed = _now().isoformat() + "Z"
            for fact, body, fhash in hashed:
                row = by_hash.get(fhash)
                if row is None:
                    row = TraceFrameRow(
                        id=new_id("trace"),
                        projection_id=proj.id,
                        trace_seq=next_seq,
                        run_id=run_id,
                        branch_id=fact.branch_id,
                        conv_id=fact.conv_id,
                        turn_id=fact.turn_id,
                        actor_id=fact.actor_id,
                        kind=fact.kind,
                        phase=fact.phase,
                        summary=body["summary"],
                        status=fact.status,
                        confidence=fact.confidence,
                        risk_tags=body["risk_tags"],
                        source_refs=body["source_refs"],
                        facts=body["facts"],
                        governance=governance,
                        frame_hash=fhash,
                        occurred_at=fact.occurred_at,
                        observed_at=observed,
                    )
                    session.add(row)
                    by_hash[fhash] = row
                    next_seq += 1
                    new_frames += 1
                window_ids.append(row.id)
            await session.flush()

            if created_proj:
                await self._emit(
                    session,
                    EventEnvelope(
                        event_type="mediation.trace_projected",
                        aggregate_type="trace_projection",
                        aggregate_id=proj.id,
                        aggregate_seq=0,
                        actor_principal_id=sess.principal_id,
                        correlation_id=sess.root_run_lineage_id,
                        idempotency_key=f"trace_projected:{proj.id}",
                        payload={
                            "projection_id": proj.id,
                            "run_id": run_id,
                            "through_runtime_seq": through_seq,
                            "projection_level": level,
                        },
                    ),
                    conv_id=sess.conv_id,
                )
            return ProjectionResult(
                projection_id=proj.id,
                session_id=session_id,
                run_id=run_id,
                branch_id=branch_id,
                conv_id=sess.conv_id,
                projection_level=level,
                decision=decision.effect.value,
                reason_code=decision.reason_code,
                from_runtime_seq=from_seq,
                through_runtime_seq=through_seq,
                projection_hash=phash,
                new_frames=new_frames,
                total_frames=len(by_hash),
                frame_ids=window_ids,
            )

        return await self._op(fn)

    async def project_run(
        self,
        session_id: str,
        run_id: str,
        *,
        branch_id: str | None = None,
        **kw: Any,
    ) -> ProjectionResult | None:
        """Rebuild + project a Run's Trace from the Runtime Ledger (primary)."""
        facts = await ADAPTER.collect_run(run_id)
        return await self.project(
            session_id, facts, run_id=run_id, branch_id=branch_id, **kw
        )

    async def project_legacy(
        self,
        session_id: str,
        conv_id: str,
        *,
        branch_id: str | None = None,
        **kw: Any,
    ) -> ProjectionResult | None:
        """Fallback projection for a conv with no Runtime Ledger Run (§11.6)."""
        facts = await ADAPTER.collect_legacy(conv_id)
        run_id = facts[0].run_id if facts else conv_id
        return await self.project(
            session_id, facts, run_id=run_id, branch_id=branch_id, **kw
        )

    async def freeze_evidence(
        self,
        session_id: str,
        run_id: str,
        *,
        trace_cursor: int | None = None,
        projection_id: str | None = None,
        branch_id: str | None = None,
    ) -> EvidenceBundleRow | None:
        """Freeze the evidence visible at a trace cursor (§15.3, §10.4).

        Pins ``trace_cursor`` (frame scale) so offline evaluation can never cite a
        future event. Idempotent by bundle_hash. Returns None when shadow is off.
        """
        if not settings.mediator_shadow_enabled:
            return None
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")

        async def fn(session: AsyncSession) -> EvidenceBundleRow:
            if trace_cursor is None:
                cursor = (
                    await session.scalar(
                        select(func.max(TraceFrameRow.trace_seq)).where(
                            TraceFrameRow.run_id == run_id
                        )
                    )
                ) or 0
            else:
                cursor = trace_cursor
            q = (
                select(TraceFrameRow)
                .where(
                    TraceFrameRow.run_id == run_id,
                    TraceFrameRow.conv_id == sess.conv_id,
                    TraceFrameRow.trace_seq <= cursor,
                )
                .order_by(TraceFrameRow.trace_seq)
            )
            if branch_id is not None:
                q = q.where(TraceFrameRow.branch_id == branch_id)
            frames = list((await session.scalars(q)).all())

            source_refs: list[dict[str, Any]] = []
            for f in frames:
                source_refs.extend(f.source_refs)
            redaction_manifest = {
                "redacted_frame_ids": [f.id for f in frames if _has_redaction(f)],
                "masked_fields": sorted(
                    {m for f in frames for m in (f.governance or {}).get("field_mask", [])}
                ),
                "frame_count": len(frames),
            }
            bundle_hash = payload_hash(
                {
                    "run_id": run_id,
                    "trace_cursor": cursor,
                    "source_refs": source_refs,
                    "redaction_manifest": redaction_manifest,
                }
            )
            existing = await session.scalar(
                select(EvidenceBundleRow).where(
                    EvidenceBundleRow.session_id == session_id,
                    EvidenceBundleRow.run_id == run_id,
                    EvidenceBundleRow.bundle_hash == bundle_hash,
                )
            )
            if existing is not None:
                return existing  # idempotent freeze

            proj = None
            if projection_id is not None:
                proj = await session.get(TraceProjectionRow, projection_id)
            if proj is None:
                proj = await session.scalar(
                    select(TraceProjectionRow)
                    .where(
                        TraceProjectionRow.session_id == session_id,
                        TraceProjectionRow.run_id == run_id,
                    )
                    .order_by(TraceProjectionRow.created_at.desc())
                )
            bundle = EvidenceBundleRow(
                id=new_id("evidence"),
                session_id=session_id,
                run_id=run_id,
                conv_id=sess.conv_id,
                trace_cursor=cursor,
                source_refs=source_refs,
                redaction_manifest=redaction_manifest,
                policy_evaluation_id=(
                    proj.policy_evaluation_id if proj else sess.policy_evaluation_id
                ),
                projection_hash=proj.projection_hash if proj else None,
                bundle_hash=bundle_hash,
            )
            session.add(bundle)
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.evidence_frozen",
                    aggregate_type="evidence_bundle",
                    aggregate_id=bundle.id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"evidence_frozen:{bundle.id}",
                    payload={
                        "bundle_id": bundle.id,
                        "run_id": run_id,
                        "trace_cursor": cursor,
                    },
                ),
                conv_id=sess.conv_id,
            )
            return bundle

        return await self._op(fn)

    async def list_frames(
        self, run_id: str, *, branch_id: str | None = None, through_seq: int | None = None
    ) -> list[dict[str, Any]]:
        """Read-only frame projection for the Inspector / offline eval (U4-c)."""
        async with db_module.SessionLocal() as session:
            q = select(TraceFrameRow).where(TraceFrameRow.run_id == run_id)
            if branch_id is not None:
                q = q.where(TraceFrameRow.branch_id == branch_id)
            if through_seq is not None:
                q = q.where(TraceFrameRow.trace_seq <= through_seq)
            rows = list((await session.scalars(q.order_by(TraceFrameRow.trace_seq))).all())
        return [_frame_dict(f) for f in rows]

    async def get_projection(self, projection_id: str) -> TraceProjectionRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(TraceProjectionRow, projection_id)


# Process-wide projector singleton (shadow engine + eval harness share it).
PROJECTOR = TraceProjector()
