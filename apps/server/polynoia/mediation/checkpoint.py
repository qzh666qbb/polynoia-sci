"""U4 InteractionCheckpoint detector (§15.4, Jarvis §14, §30 U4). Shadow-only.

Answers "is it worth asking the user now" from the evidence-bound Trace. Three
trigger classes (§15.4): hard governance, hard engineering, soft experience. Hard
rules (§14.2) ignore the soft score and can NEVER be suppressed by ordinary budget;
soft triggers use the documented score (§14.3) and are gated by threshold, budget,
cooldown and signature dedup (§14.4), with every suppression reason recorded.

U4 boundary (§15.5): checkpoints are only ``detected`` / ``suppressed`` — recorded
for offline evaluation, NEVER presented and NEVER blocking. Blocking maps a
``RuntimeWaitState(wait_kind=mediator_checkpoint)`` in U6, not here. The detector
reads only whitelisted, redacted frames; it never sees raw reasoning (INV-16).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.mediation.projector import PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    EvidenceBundleRow,
    InteractionCheckpointRow,
    MediatorSessionRow,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# §14.3 soft-score weights (H is interruption fatigue, a negative term).
_WEIGHTS = {"F": 0.24, "T": 0.18, "A": 0.16, "R": 0.22, "Q": 0.12, "C": 0.08, "H": -0.15}
_REPORT_THRESHOLD = 0.45
_CHECKPOINT_THRESHOLD = 0.72
# §14.4 budget / cooldown defaults (calibrated via replay/shadow in U6/U8).
_MAX_PROACTIVE = 3
_COOLDOWN_SECONDS = 180
# U6 (§14.4): at most one pending (presented) checkpoint per Run; a resolved
# signature is not re-asked within this window. Hard governance gates ignore both.
_MAX_PENDING = 1
_SAME_SIGNATURE_COOLDOWN = 600
_CHECKPOINT_TERMINAL = frozenset({"answered", "dismissed", "expired", "canceled"})

_EFFECT_KINDS = frozenset(
    {"effect_prepared", "tool_started", "effect_completed", "tool_failed", "effect_unknown"}
)

# U8 (§14.1/§14.3): A (歧义) and C (上下文压力) are now grounded in whitelisted
# frames, each with a dead-zone so an ordinary Run reads A=C=0 (INV-16: never
# invent a signal). A rises with dispatched-lane multiplicity (§16.4 target
# ambiguity: >=2 lanes means the user must pick, never broadcast). C rises with
# execution volume approaching the trace budget ("接近上限") or repeated
# checkpoint invalidation ("compaction 丢约束 / 目标漂移"); a single invalidated
# checkpoint is normal recovery, not pressure.
_AMBIGUITY_BRANCH_SCALE = 2
_CONTEXT_STEP_FLOOR = 30
_CONTEXT_STEP_LIMIT = 40
_INVALIDATION_FLOOR = 1
_EXECUTION_KINDS = frozenset(
    {"progress", "effect_prepared", "tool_started", "effect_completed", "tool_failed", "effect_unknown"}
)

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


def _sig(trigger_kind: str, run_id: str, branch_id: str | None, detail: str) -> str:
    digest = payload_hash({"r": run_id, "b": branch_id or "-", "d": detail})
    return f"{trigger_kind}:{digest[7:23]}"


def _signals(frames: list[dict[str, Any]], recent_count: int) -> dict[str, float]:
    """Compute the §14.3 soft signals from whitelisted frames only.

    U8 grounds A (歧义) in dispatched-lane multiplicity (§16.4) and C (上下文压力)
    in execution volume near the trace budget plus repeated checkpoint
    invalidation (compaction losing constraints). Both carry a dead-zone so a
    normal short Run reads A=C=0 — the detector never invents a signal it cannot
    ground (INV-16).
    """
    failed = [f for f in frames if f["kind"] == "tool_failed"]
    codes: dict[str, int] = {}
    for f in failed:
        code = f["facts"].get("error_code") or "_"
        codes[code] = codes.get(code, 0) + 1
    max_repeat = max(codes.values(), default=0)
    f_rep = 0.0 if max_repeat < 2 else min(1.0, max_repeat / 3)
    t_stall = 1.0 if any(f["kind"] == "stalled" for f in frames) else 0.0
    high_risk = [f for f in frames if "high_risk" in f["risk_tags"]]
    unknown = [f for f in frames if f["kind"] == "effect_unknown"]
    r_risk = min(1.0, (len(high_risk) + len(unknown)) / 2)
    has_failure = bool(failed) or any(f["kind"] == "run_failed" for f in frames)
    has_final = any(f["kind"] == "final_candidate" for f in frames)
    q_final = 1.0 if (has_final and has_failure) else 0.0
    h_fatigue = min(1.0, recent_count / 3)
    lanes = {
        f["branch_id"] for f in frames if f["kind"] == "task_dispatched" and f["branch_id"]
    }
    a_ambiguity = max(0.0, min(1.0, (len(lanes) - 1) / _AMBIGUITY_BRANCH_SCALE))
    n_steps = sum(1 for f in frames if f["kind"] in _EXECUTION_KINDS)
    n_invalidated = sum(1 for f in frames if f["kind"] == "risk_detected")
    c_volume = max(
        0.0, min(1.0, (n_steps - _CONTEXT_STEP_FLOOR) / (_CONTEXT_STEP_LIMIT - _CONTEXT_STEP_FLOOR))
    )
    c_compaction = max(0.0, min(1.0, (n_invalidated - _INVALIDATION_FLOOR) / 2))
    c_pressure = max(c_volume, c_compaction)
    return {
        "F": f_rep, "T": t_stall, "A": a_ambiguity, "R": r_risk,
        "Q": q_final, "C": c_pressure, "H": h_fatigue,
    }


def _soft_score(signals: dict[str, float]) -> float:
    raw = sum(_WEIGHTS[k] * signals[k] for k in _WEIGHTS)
    return max(0.0, min(1.0, raw))


def _hard(
    trigger_kind: str, trigger_class: str, frame: dict[str, Any], detail: str
) -> dict[str, Any]:
    return {
        "trigger_kind": trigger_kind,
        "trigger_class": trigger_class,
        "severity": "critical",
        "signature": _sig(trigger_kind, frame["run_id"], frame["branch_id"], detail),
        "branch_id": frame["branch_id"],
        "turn_id": frame["turn_id"],
        "rationale_codes": [trigger_kind],
        "score": 1.0,
    }


def _hard_triggers(frames: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Detect the §14.2 hard rules from grounded frame signals.

    U7 adds ``cross_scope_access_request``: a tool effect failed with a
    PermissionError (path/scope escape rejected by the hard preflight) carries
    the ``cross_scope`` risk tag from the Trace adapter — a grounded signal,
    never an inferred one (INV-16).
    """
    out: list[dict[str, Any]] = []
    has_failure = any(f["kind"] in ("tool_failed", "run_failed") for f in frames)
    for f in frames:
        kind = f["kind"]
        facts = f["facts"]
        if kind == "waiting_permission":
            detail = facts.get("wait_id") or facts.get("source_object_id") or f["id"]
            out.append(_hard("policy_requires_human_consent", "hard_governance", f, detail))
        elif kind in _EFFECT_KINDS and "high_risk" in f["risk_tags"]:
            detail = facts.get("effect_id") or f["id"]
            out.append(
                _hard("irreversible_effect_without_approval", "hard_governance", f, detail)
            )
        elif kind == "tool_failed" and "cross_scope" in f["risk_tags"]:
            detail = facts.get("effect_id") or f["id"]
            out.append(_hard("cross_scope_access_request", "hard_governance", f, detail))
        elif kind == "risk_detected":
            detail = facts.get("checkpoint_id") or f["id"]
            out.append(
                _hard(
                    "deletion_or_overwrite_without_recovery_path", "hard_engineering", f, detail
                )
            )
        elif kind == "run_failed":
            out.append(_hard("unrecoverable_conflict", "hard_engineering", f, f["id"]))
        elif kind == "final_candidate" and has_failure:
            out.append(
                _hard(
                    "final_candidate_with_failed_required_check", "hard_engineering", f, f["id"]
                )
            )
    return out


@dataclass(frozen=True)
class CheckpointResult:
    checkpoint_id: str
    run_id: str
    branch_id: str | None
    trigger_kind: str
    trigger_class: str
    trigger_signature: str
    severity: str
    score: float
    status: str
    suppression_reason: str | None
    rationale_codes: list[str]
    evidence_bundle_id: str | None
    target_turn_id: str | None


@dataclass(frozen=True)
class DetectionReport:
    session_id: str
    run_id: str
    evidence_bundle_id: str | None
    trace_cursor: int
    soft_score: float
    signals: dict[str, float]
    checkpoints: list[CheckpointResult]


def _checkpoint_dict(c: InteractionCheckpointRow) -> dict[str, Any]:
    return {
        "id": c.id,
        "session_id": c.session_id,
        "run_id": c.run_id,
        "branch_id": c.branch_id,
        "target_turn_id": c.target_turn_id,
        "evidence_bundle_id": c.evidence_bundle_id,
        "trigger_kind": c.trigger_kind,
        "trigger_signature": c.trigger_signature,
        "severity": c.severity,
        "score": c.score,
        "rationale_codes": c.rationale_codes,
        "status": c.status,
        "suppression_reason": c.suppression_reason,
        "created_at": c.created_at.isoformat() + "Z",
    }


class CheckpointDetector:
    """Authoritative InteractionCheckpoint writer (§6.2). Shadow-only in U4."""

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
        raise RuntimeError("checkpoint detection operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def detect(
        self,
        session_id: str,
        run_id: str,
        *,
        trace_cursor: int | None = None,
        branch_id: str | None = None,
    ) -> DetectionReport | None:
        """Detect hard + soft checkpoints over frozen evidence. None when shadow off."""
        if not settings.mediator_shadow_enabled:
            return None
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")
        if sess.status != "active":
            raise ValueError(f"mediator session {session_id!r} is not active")

        bundle = await PROJECTOR.freeze_evidence(
            session_id, run_id, trace_cursor=trace_cursor, branch_id=branch_id
        )
        cursor = bundle.trace_cursor if bundle is not None else 0
        frames = await PROJECTOR.list_frames(run_id, branch_id=branch_id, through_seq=cursor)
        frames = [f for f in frames if f["conv_id"] == sess.conv_id]
        hard = _hard_triggers(frames)

        async def fn(session: AsyncSession) -> DetectionReport:
            recent = list(
                (
                    await session.scalars(
                        select(InteractionCheckpointRow).where(
                            InteractionCheckpointRow.run_id == run_id,
                            InteractionCheckpointRow.status == "detected",
                        )
                    )
                ).all()
            )
            signals = _signals(frames, len(recent))
            score = _soft_score(signals)
            pending_count = len(
                (
                    await session.scalars(
                        select(InteractionCheckpointRow).where(
                            InteractionCheckpointRow.run_id == run_id,
                            InteractionCheckpointRow.status == "presented",
                        )
                    )
                ).all()
            )
            results: list[CheckpointResult] = []
            for h in hard:
                results.append(
                    await self._upsert(
                        session, sess, run_id, bundle, h, status="detected", reason=None
                    )
                )
            if score > 0:
                soft_sig = _sig("soft_experience", run_id, branch_id, "soft")
                existing_soft = await session.scalar(
                    select(InteractionCheckpointRow).where(
                        InteractionCheckpointRow.run_id == run_id,
                        InteractionCheckpointRow.branch_id == branch_id,
                        InteractionCheckpointRow.trigger_signature == soft_sig,
                        InteractionCheckpointRow.active_generation == 0,
                    )
                )
                status, reason = self._decide_soft(
                    score, recent, existing_soft, muted=sess.muted, pending_count=pending_count
                )
                soft = {
                    "trigger_kind": "soft_experience",
                    "trigger_class": "soft_experience",
                    "severity": "warning" if score >= _CHECKPOINT_THRESHOLD else "info",
                    "signature": soft_sig,
                    "branch_id": branch_id,
                    "turn_id": None,
                    "rationale_codes": [k for k, v in signals.items() if v > 0 and k != "H"],
                    "score": score,
                }
                results.append(
                    await self._upsert(
                        session, sess, run_id, bundle, soft, status=status, reason=reason
                    )
                )
            return DetectionReport(
                session_id=session_id,
                run_id=run_id,
                evidence_bundle_id=bundle.id if bundle is not None else None,
                trace_cursor=cursor,
                soft_score=score,
                signals=signals,
                checkpoints=results,
            )

        return await self._op(fn)

    @staticmethod
    def _decide_soft(
        score: float,
        recent: list[InteractionCheckpointRow],
        existing_soft: InteractionCheckpointRow | None,
        *,
        muted: bool = False,
        pending_count: int = 0,
    ) -> tuple[str, str | None]:
        if score < _CHECKPOINT_THRESHOLD:
            return "suppressed", "below_threshold"
        if muted:
            return "suppressed", "user_muted"  # §14.4 mute keeps only mandatory gates
        if existing_soft is not None and existing_soft.status == "detected":
            return "detected", None  # same signature updates the original (§14.4)
        if (
            existing_soft is not None
            and existing_soft.status in _CHECKPOINT_TERMINAL
            and existing_soft.resolved_at is not None
            and (_now() - existing_soft.resolved_at).total_seconds() < _SAME_SIGNATURE_COOLDOWN
        ):
            return "suppressed", "duplicate_signature"  # §14.4 same_signature_cooldown
        if pending_count >= _MAX_PENDING:
            return "suppressed", "already_pending"  # §14.4 max_pending_checkpoints
        soft_detected = [c for c in recent if c.trigger_kind == "soft_experience"]
        if len(soft_detected) >= _MAX_PROACTIVE:
            return "suppressed", "budget_exhausted"
        if soft_detected:
            last = max(c.created_at for c in soft_detected)
            if (_now() - last).total_seconds() < _COOLDOWN_SECONDS:
                return "suppressed", "cooldown"
        return "detected", None

    async def _upsert(
        self,
        session: AsyncSession,
        sess: MediatorSessionRow,
        run_id: str,
        bundle: EvidenceBundleRow | None,
        trigger: dict[str, Any],
        *,
        status: str,
        reason: str | None,
    ) -> CheckpointResult:
        sig = trigger["signature"]
        bid = trigger["branch_id"]
        row = await session.scalar(
            select(InteractionCheckpointRow).where(
                InteractionCheckpointRow.run_id == run_id,
                InteractionCheckpointRow.branch_id == bid,
                InteractionCheckpointRow.trigger_signature == sig,
                InteractionCheckpointRow.active_generation == 0,
            )
        )
        created = row is None
        if row is None:
            row = InteractionCheckpointRow(
                id=new_id("interaction_checkpoint"),
                session_id=sess.id,
                run_id=run_id,
                branch_id=bid,
                target_turn_id=trigger["turn_id"],
                evidence_bundle_id=bundle.id if bundle is not None else None,
                trigger_kind=trigger["trigger_kind"],
                trigger_signature=sig,
                severity=trigger["severity"],
                score=trigger["score"],
                rationale_codes=trigger["rationale_codes"],
                status=status,
                suppression_reason=reason,
                policy_evaluation_id=sess.policy_evaluation_id,
            )
            session.add(row)
        else:
            row.score = trigger["score"]
            row.rationale_codes = trigger["rationale_codes"]
            row.severity = trigger["severity"]
            row.status = status
            row.suppression_reason = reason
            row.target_turn_id = trigger["turn_id"]
            if bundle is not None:
                row.evidence_bundle_id = bundle.id
        await session.flush()
        if created:
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.checkpoint_detected",
                    aggregate_type="interaction_checkpoint",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"checkpoint_detected:{row.id}",
                    payload={
                        "checkpoint_id": row.id,
                        "run_id": run_id,
                        "trigger_kind": row.trigger_kind,
                        "severity": row.severity,
                        "status": row.status,
                    },
                ),
                conv_id=sess.conv_id,
            )
        return CheckpointResult(
            checkpoint_id=row.id,
            run_id=run_id,
            branch_id=bid,
            trigger_kind=row.trigger_kind,
            trigger_class=trigger["trigger_class"],
            trigger_signature=sig,
            severity=row.severity,
            score=row.score,
            status=row.status,
            suppression_reason=row.suppression_reason,
            rationale_codes=row.rationale_codes,
            evidence_bundle_id=row.evidence_bundle_id,
            target_turn_id=row.target_turn_id,
        )

    async def list_checkpoints(
        self, run_id: str, *, status: str | None = None
    ) -> list[dict[str, Any]]:
        """Read-only checkpoint projection for the Inspector / offline eval (U4-c)."""
        async with db_module.SessionLocal() as session:
            q = select(InteractionCheckpointRow).where(InteractionCheckpointRow.run_id == run_id)
            if status is not None:
                q = q.where(InteractionCheckpointRow.status == status)
            rows = list(
                (await session.scalars(q.order_by(InteractionCheckpointRow.created_at))).all()
            )
        return [_checkpoint_dict(c) for c in rows]


# Process-wide detector singleton.
DETECTOR = CheckpointDetector()
