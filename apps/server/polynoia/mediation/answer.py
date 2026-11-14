"""U4 deterministic shadow progress answer (§15.3, §15.5, Jarvis §10.8, §30 U4).

Shadow-only: the answer is recorded as a MediatorUtterance with ``release_action``
``shadow`` and NEVER shown to the user — observe needs the Output Gate (U5). It is
deterministic and evidence-grounded: every factual claim cites TraceFrames inside
the frozen EvidenceBundle whose ``trace_seq`` <= the bundle cursor (§15.3). No live
LLM and no inference disguised as fact — with no evidence it returns an explicit
"unknown" rather than guessing. The structured claims are returned so the offline
groundedness eval (U4-c) can measure evidence coverage / unsupported claims.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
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
from polynoia.storage.models import EvidenceBundleRow, MediatorSessionRow, MediatorUtteranceRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

MODEL_ID = "deterministic-shadow"
RELEASE_SHADOW = "shadow"
UNKNOWN_ANSWER = "No execution evidence is available yet."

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


@dataclass(frozen=True)
class Claim:
    """One factual statement grounded in specific TraceFrames (§15.3)."""

    statement: str
    kind: str
    frame_ids: list[str]
    source_refs: list[dict[str, Any]]
    confidence: float = 1.0


@dataclass(frozen=True)
class ShadowAnswer:
    """A recorded shadow progress answer + its grounding (for offline eval)."""

    utterance_id: str
    session_id: str
    run_id: str
    evidence_bundle_id: str | None
    trace_cursor: int
    content: str
    claims: list[Claim]
    confidence: float
    coverage: float
    unsupported: int
    model_id: str
    prompt_hash: str
    latency_ms: int
    release_action: str = RELEASE_SHADOW


def build_claims(frames: list[dict[str, Any]]) -> list[Claim]:
    """Pure, deterministic: turn whitelisted frames into grounded factual claims.

    Each claim states ONLY what its frames directly show (counts, statuses) and
    cites those frames. No claim is emitted without supporting frames, so an empty
    evidence set yields zero claims (the honest "unknown"), never a guess.
    """
    by_kind: dict[str, list[dict[str, Any]]] = {}
    for f in frames:
        by_kind.setdefault(f["kind"], []).append(f)

    claims: list[Claim] = []

    def add(kind: str, statement: str, group: list[dict[str, Any]]) -> None:
        if not group:
            return
        claims.append(
            Claim(
                statement=statement,
                kind=kind,
                frame_ids=[f["id"] for f in group],
                source_refs=[ref for f in group for ref in f["source_refs"]],
            )
        )

    add("run_started", "Run started.", by_kind.get("run_started", []))
    dispatched = by_kind.get("task_dispatched", [])
    add("task_dispatched", f"{len(dispatched)} task(s) dispatched.", dispatched)
    progress = by_kind.get("progress", [])
    add("progress", f"{len(progress)} execution progress step(s) recorded.", progress)
    completed = by_kind.get("effect_completed", [])
    add("effect_completed", f"{len(completed)} external call(s) completed.", completed)
    failed = by_kind.get("tool_failed", [])
    add("tool_failed", f"{len(failed)} external call(s) failed.", failed)
    unknown = by_kind.get("effect_unknown", [])
    add(
        "effect_unknown",
        f"{len(unknown)} external call(s) with unknown outcome (lost contact).",
        unknown,
    )
    waiting = by_kind.get("waiting_user", []) + by_kind.get("waiting_permission", [])
    add("waiting", "Waiting for user input or permission.", waiting)
    add("stalled", "Run stalled / recovering.", by_kind.get("stalled", []))
    add(
        "risk_detected",
        "A risk was detected (checkpoint invalidated).",
        by_kind.get("risk_detected", []),
    )
    add("run_failed", "Run failed.", by_kind.get("run_failed", []))
    add("final_candidate", "Final candidate produced.", by_kind.get("final_candidate", []))
    return claims


def compose_answer(claims: list[Claim]) -> str:
    if not claims:
        return UNKNOWN_ANSWER
    return " ".join(c.statement for c in claims)


class ShadowAnswerEngine:
    """Authoritative MediatorUtterance writer (§6.2). Shadow-only in U4."""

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
        raise RuntimeError("shadow answer operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def answer(
        self,
        session_id: str,
        run_id: str,
        *,
        trace_cursor: int | None = None,
        branch_id: str | None = None,
        user_utterance_id: str | None = None,
    ) -> ShadowAnswer | None:
        """Compose + record a shadow progress answer bound to frozen evidence.

        Returns None when the shadow kill switch is off. The answer is NEVER
        user-visible (release_action=shadow); it exists for offline evaluation.
        """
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

        started = time.monotonic()
        claims = build_claims(frames)
        content = compose_answer(claims)
        bundle_refs = {ref.get("id") for ref in (bundle.source_refs if bundle else [])}
        supported = sum(
            1
            for c in claims
            if c.source_refs and {ref.get("id") for ref in c.source_refs} <= bundle_refs
        )
        coverage = supported / len(claims) if claims else 1.0
        unsupported = len(claims) - supported
        confidence = coverage if claims else 0.0
        prompt_hash = payload_hash(
            {
                "run_id": run_id,
                "trace_cursor": cursor,
                "frame_ids": [f["id"] for f in frames],
            }
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        utterance_id = await self._record(
            sess,
            run_id,
            bundle,
            content=content,
            confidence=confidence,
            prompt_hash=prompt_hash,
            latency_ms=latency_ms,
            user_utterance_id=user_utterance_id,
        )
        return ShadowAnswer(
            utterance_id=utterance_id,
            session_id=session_id,
            run_id=run_id,
            evidence_bundle_id=bundle.id if bundle is not None else None,
            trace_cursor=cursor,
            content=content,
            claims=claims,
            confidence=confidence,
            coverage=coverage,
            unsupported=unsupported,
            model_id=MODEL_ID,
            prompt_hash=prompt_hash,
            latency_ms=latency_ms,
        )

    async def _record(
        self,
        sess: MediatorSessionRow,
        run_id: str,
        bundle: EvidenceBundleRow | None,
        *,
        content: str,
        confidence: float,
        prompt_hash: str,
        latency_ms: int,
        user_utterance_id: str | None,
    ) -> str:
        async def fn(session: AsyncSession) -> tuple[str, bool]:
            existing = await session.scalar(
                select(MediatorUtteranceRow).where(
                    MediatorUtteranceRow.session_id == sess.id,
                    MediatorUtteranceRow.prompt_hash == prompt_hash,
                    MediatorUtteranceRow.kind == "progress_answer",
                )
            )
            if existing is not None:
                return existing.id, False  # same evidence -> same shadow observation
            row = MediatorUtteranceRow(
                id=new_id("mediator_utterance"),
                session_id=sess.id,
                principal_id=sess.principal_id,
                kind="progress_answer",
                user_utterance_id=user_utterance_id,
                evidence_bundle_id=bundle.id if bundle is not None else None,
                content=content,
                release_action=RELEASE_SHADOW,
                confidence=confidence,
                model_id=MODEL_ID,
                prompt_hash=prompt_hash,
                latency_ms=latency_ms,
            )
            session.add(row)
            await session.flush()
            await self._emit(
                session,
                EventEnvelope(
                    event_type="mediation.utterance_recorded",
                    aggregate_type="mediator_utterance",
                    aggregate_id=row.id,
                    aggregate_seq=0,
                    actor_principal_id=sess.principal_id,
                    correlation_id=sess.root_run_lineage_id,
                    idempotency_key=f"utterance_recorded:{row.id}",
                    payload={
                        "utterance_id": row.id,
                        "session_id": sess.id,
                        "run_id": run_id,
                        "kind": "progress_answer",
                        "release_action": RELEASE_SHADOW,
                    },
                ),
                conv_id=sess.conv_id,
            )
            return row.id, True

        utterance_id, is_new = await self._op(fn)
        # U5 ReleaseGate (§17): observe-only grayscale. The shadow utterance is
        # NEVER released (release_action=shadow); the gate records the decision it
        # WOULD make so the mediator can be promoted under gate control in U6+.
        # Runs AFTER the utterance commit in its own transaction: a nested write
        # here would deadlock on SQLite's single-writer lock (the outer flush still
        # holds it). Best-effort — nothing is released either way, so this never
        # fail-opens (§31.3) nor breaks the shadow. Only new utterances are gated,
        # so replay stays idempotent.
        if is_new:
            with contextlib.suppress(Exception):
                from types import SimpleNamespace

                from polynoia.governance.memory import PURPOSE_WORK, conv_membership_roles
                from polynoia.governance.policy import Resource
                from polynoia.governance.principals import default_local_human_principal
                from polynoia.governance.release import RELEASE_GATE

                _recipient = default_local_human_principal()
                await RELEASE_GATE.evaluate(
                    channel="mediator_utterance",
                    principal=_recipient,
                    purpose=PURPOSE_WORK,
                    candidate_ref=utterance_id,
                    resource=Resource(
                        resource_type="message",
                        resource_id=utterance_id,
                        conv_id=sess.conv_id,
                        owner_principal_id=sess.principal_id,
                    ),
                    conv_id=sess.conv_id,
                    candidate_content=content,
                    roles=conv_membership_roles(SimpleNamespace(id=sess.conv_id), _recipient),
                    evidence=[bundle.id] if bundle is not None else [],
                )
        return utterance_id

    async def get_utterance(self, utterance_id: str) -> MediatorUtteranceRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(MediatorUtteranceRow, utterance_id)


# Process-wide shadow answer engine singleton.
ANSWER = ShadowAnswerEngine()
