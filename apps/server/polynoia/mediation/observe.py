"""U8 observe-mode progress answering (系统总体设计 §15.2-15.5, §17, §20.4, §30 U8).

The live, user-facing counterpart of the shadow answer engine. It composes an
evidence-bound answer from the frozen EvidenceBundle (reusing the deterministic
claims) and releases it ONLY through the Output ReleaseGate on the
``mediator_utterance`` channel (§17). Mode + kill switch decide eligibility:

* ``shadow`` session, or ``mediator_observe_enabled=0`` → the answer is recorded
  ``release_action=shadow`` and NEVER returned to the user (U4 semantics intact).
* ``observe`` / ``assist`` / ``voice`` session with observe enabled → the gate
  decides: allow/redact releases the (possibly redacted) content; deny records the
  candidate for audit but returns nothing (refuse, never fail-open, §31.3).

observe carries progress Q&A only — it never presents a checkpoint or queues an
intervention (§15.5); those remain assist-only (U6/U7). Every factual claim cites
TraceFrames at or before the bundle cursor; with no evidence the answer is the
explicit "unknown", never a guess (INV-16). Composition is pluggable (deterministic
by default; opt-in live LLM with fallback, see ``composer``).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.memory import PURPOSE_WORK, conv_membership_roles
from polynoia.governance.policy import Resource
from polynoia.governance.principals import resolve_principal
from polynoia.governance.release import RELEASE_GATE
from polynoia.mediation.answer import Claim, build_claims
from polynoia.mediation.composer import (
    AnswerComposer,
    grounding_metrics,
    select_composer,
)
from polynoia.mediation.projector import PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import EvidenceBundleRow, MediatorSessionRow, MediatorUtteranceRow

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

_RELEASED_ACTIONS = frozenset({"allow", "redact"})
_USER_VISIBLE_MODES = frozenset({"observe", "assist", "voice"})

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
class ObserveAnswer:
    utterance_id: str
    session_id: str
    run_id: str
    evidence_bundle_id: str | None
    trace_cursor: int
    content: str | None  # released content; None when shadow or denied
    release_action: str  # shadow | allow | redact | deny
    released: bool
    status: str  # released | shadow | denied
    claims: list[Claim]
    confidence: float
    coverage: float
    unsupported: int
    model_id: str
    live_llm: bool
    fallback_reason: str | None
    prompt_hash: str
    latency_ms: int
    already_answered: bool = False


class ObserveGateway:
    """Authoritative user-visible MediatorUtterance writer for observe (§6.2, §17)."""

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
        raise RuntimeError("observe answer operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def answer(
        self,
        session_id: str,
        run_id: str,
        *,
        question: str | None = None,
        kind: str = "progress_query",
        trace_cursor: int | None = None,
        branch_id: str | None = None,
        user_utterance_id: str | None = None,
        composer: AnswerComposer | None = None,
    ) -> ObserveAnswer | None:
        """Compose + gate + record a progress answer. None when shadow is disabled.

        Released only for a user-visible mode with observe enabled AND a gate
        allow/redact; otherwise recorded shadow (never returned to the user).
        """
        if not settings.mediator_shadow_enabled:
            return None
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")
        if sess.status != "active":
            raise ValueError(f"mediator session {session_id!r} is not active")

        can_release = settings.mediator_observe_enabled and sess.mode in _USER_VISIBLE_MODES

        bundle = await PROJECTOR.freeze_evidence(
            session_id, run_id, trace_cursor=trace_cursor, branch_id=branch_id
        )
        cursor = bundle.trace_cursor if bundle is not None else 0
        frames = await PROJECTOR.list_frames(run_id, branch_id=branch_id, through_seq=cursor)
        frames = [f for f in frames if f["conv_id"] == sess.conv_id]
        claims = build_claims(frames)

        comp = composer or select_composer()
        started = time.monotonic()
        composed = await comp.compose(claims=claims, question=question)
        latency_ms = int((time.monotonic() - started) * 1000)
        coverage, unsupported = grounding_metrics(claims, bundle)
        confidence = coverage if claims else 0.0
        prompt_hash = payload_hash(
            {
                "run_id": run_id,
                "trace_cursor": cursor,
                "frame_ids": [f["id"] for f in frames],
                "question": question,
                "model_id": comp.model_id,
                "kind": kind,
            }
        )
        return await self._record(
            sess,
            run_id,
            bundle,
            claims=claims,
            content=composed.content,
            model_id=composed.model_id,
            live_llm=composed.live_llm,
            fallback_reason=composed.fallback_reason,
            confidence=confidence,
            coverage=coverage,
            unsupported=unsupported,
            prompt_hash=prompt_hash,
            latency_ms=latency_ms,
            user_utterance_id=user_utterance_id,
            can_release=can_release,
        )

    async def _record(
        self,
        sess: MediatorSessionRow,
        run_id: str,
        bundle: EvidenceBundleRow | None,
        *,
        claims: list[Claim],
        content: str,
        model_id: str,
        live_llm: bool,
        fallback_reason: str | None,
        confidence: float,
        coverage: float,
        unsupported: int,
        prompt_hash: str,
        latency_ms: int,
        user_utterance_id: str | None,
        can_release: bool,
    ) -> ObserveAnswer:
        async def fn(session: AsyncSession) -> ObserveAnswer:
            existing = await session.scalar(
                select(MediatorUtteranceRow).where(
                    MediatorUtteranceRow.session_id == sess.id,
                    MediatorUtteranceRow.prompt_hash == prompt_hash,
                    MediatorUtteranceRow.kind == "progress_answer",
                )
            )
            if existing is not None:
                released = existing.release_action in _RELEASED_ACTIONS
                return self._view(
                    existing, sess, run_id, bundle, claims, coverage, unsupported,
                    confidence, live_llm, fallback_reason, prompt_hash, latency_ms,
                    released=released, already_answered=True,
                )

            utterance_id = new_id("mediator_utterance")
            if can_release:
                recipient = resolve_principal(sess.principal_id)
                decision = await RELEASE_GATE.evaluate(
                    channel="mediator_utterance",
                    principal=recipient,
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
                    roles=conv_membership_roles(SimpleNamespace(id=sess.conv_id), recipient),
                    evidence=[bundle.id] if bundle is not None else [],
                    session=session,
                )
                release_action = decision.action
                released = decision.released
                stored = (
                    decision.redacted_content
                    if decision.action == "redact" and decision.redacted_content is not None
                    else content
                )
            else:
                release_action = "shadow"
                released = False
                stored = content

            row = MediatorUtteranceRow(
                id=utterance_id,
                session_id=sess.id,
                principal_id=sess.principal_id,
                kind="progress_answer",
                user_utterance_id=user_utterance_id,
                evidence_bundle_id=bundle.id if bundle is not None else None,
                content=stored,
                release_action=release_action,
                confidence=confidence,
                model_id=model_id,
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
                        "release_action": release_action,
                    },
                ),
                conv_id=sess.conv_id,
            )
            return self._view(
                row, sess, run_id, bundle, claims, coverage, unsupported,
                confidence, live_llm, fallback_reason, prompt_hash, latency_ms,
                released=released, already_answered=False,
            )

        return await self._op(fn)

    @staticmethod
    def _view(
        row: MediatorUtteranceRow,
        sess: MediatorSessionRow,
        run_id: str,
        bundle: EvidenceBundleRow | None,
        claims: list[Claim],
        coverage: float,
        unsupported: int,
        confidence: float,
        live_llm: bool,
        fallback_reason: str | None,
        prompt_hash: str,
        latency_ms: int,
        *,
        released: bool,
        already_answered: bool,
    ) -> ObserveAnswer:
        if released:
            status = "released"
        elif row.release_action == "shadow":
            status = "shadow"
        else:
            status = "denied"
        return ObserveAnswer(
            utterance_id=row.id,
            session_id=sess.id,
            run_id=run_id,
            evidence_bundle_id=row.evidence_bundle_id,
            trace_cursor=bundle.trace_cursor if bundle is not None else 0,
            content=row.content if released else None,
            release_action=row.release_action,
            released=released,
            status=status,
            claims=claims,
            confidence=confidence,
            coverage=coverage,
            unsupported=unsupported,
            model_id=row.model_id or "",
            live_llm=live_llm,
            fallback_reason=fallback_reason,
            prompt_hash=prompt_hash,
            latency_ms=latency_ms,
            already_answered=already_answered,
        )

    async def get_utterance(self, utterance_id: str) -> MediatorUtteranceRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(MediatorUtteranceRow, utterance_id)


# Process-wide observe gateway singleton.
OBSERVE = ObserveGateway()