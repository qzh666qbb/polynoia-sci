"""U5 unified Output ReleaseGate (系统总体设计 §17, §18.2, §30 U5).

The single gate every user-visible release passes through (INV-18: 所有发布都有
ReleaseDecision). It is the FIRST phase that actually gates output — U4 only
shadowed. The gate is deterministic: it runs the unified U1 policy function
(:func:`polynoia.governance.policy.evaluate`) plus the §17.4 release-specific
checks (cross-conv/branch leak, field-level redaction, publish-time deletion-epoch
compare §17.6). A deterministic entity detector and an opt-in LLM judge may only
SUPPLEMENT, never be the sole defense (§17.4 step 7); both are OFF by default (#7)
so the legacy decision is unchanged unless explicitly enabled.

Authority (§6.2): ReleaseDecision belongs to GovernanceService.ReleaseGate. The
gate READS the deletion epoch; :class:`DeletionEpochAuthority` is its sole writer
(§18.2 — Runtime / Jarvis must never increment it).

Kill switch (§31.3): ``release_gate_enabled=0`` MUST NOT fail-open. The gate then
falls back to the previous stable rule — U1 ``policy.evaluate`` alone, still
deny-by-default — dropping only the U5 enrichment (leak / epoch checks). Every
evaluate still records a ReleaseDecision and an audit event in BOTH modes.

Atomicity (§17.5): a DB-internal release writes the ReleaseDecision and its
release.* audit event in the SAME transaction (the caller's session). External
publish commits the decision first, then dispatches a RuntimeEffect (U5-b).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.entity_detector import detect_entities
from polynoia.governance.fingerprint import POLICY_VERSION
from polynoia.governance.llm_judge import select_judge
from polynoia.governance.policy import Resource, evaluate
from polynoia.governance.principals import DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID
from polynoia.governance.types import (
    Action,
    Effect,
    Grant,
    Principal,
    Role,
    ScopeType,
)
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import DeletionEpochRow, ReleaseDecisionRow

logger = logging.getLogger(__name__)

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


# ── Channel registry (§17.2) ──────────────────────────────────────────
#
# Nine release channels. ``default_action`` is the §9.2 action the gate requests
# on the candidate's behalf: conv-internal release uses USE (the recipient may
# receive/use conv-scoped content via the member rule), external disclosure uses
# DISCLOSE (stricter — owner / explicit grant only). ``external`` marks content
# leaving the conversation boundary.


@dataclass(frozen=True)
class ChannelSpec:
    name: str
    default_action: Action
    external: bool = False


CHANNELS: dict[str, ChannelSpec] = {
    c.name: c
    for c in (
        ChannelSpec("conversation_message", Action.USE),
        ChannelSpec("agent_handoff", Action.USE),
        ChannelSpec("artifact_publish", Action.USE),
        ChannelSpec("memory_write", Action.UPDATE),
        ChannelSpec("git_commit", Action.READ),
        ChannelSpec("git_push", Action.DISCLOSE, external=True),
        ChannelSpec("external_tool", Action.DISCLOSE, external=True),
        ChannelSpec("mediator_utterance", Action.USE),
        ChannelSpec("benchmark_export", Action.DISCLOSE, external=True),
    )
}

# §17.3 governance action vocabulary. ``insufficient_evidence`` / ``stale`` are
# candidate-generation states, NOT governance actions, so they are absent here.
_EFFECT_ACTION: dict[Effect, str] = {
    Effect.ALLOW: "allow",
    Effect.REDACT: "redact",
    Effect.DENY: "deny",
    Effect.NOT_FOUND: "not_found",
}

# UI projection (§17.3): allow→answer, redact→answer_redacted, deny→refuse,
# not_found→no_memory.
ACTION_UI: dict[str, str] = {
    "allow": "answer",
    "redact": "answer_redacted",
    "deny": "refuse",
    "not_found": "no_memory",
}

_REDACTED = "[REDACTED]"


class ReleaseDecision(BaseModel):
    """The §17.3 ReleaseDecision, returned to the caller.

    ``redacted_content`` is the field-masked candidate the caller publishes when
    ``action == "redact"`` (a convenience; the durable row stores only the ref).
    """

    id: str = Field(default_factory=lambda: new_id("release_decision"))
    conv_id: str
    channel: str
    principal_id: str
    purpose: str
    candidate_ref: str
    candidate_hash: str
    evidence_refs: list[str] = Field(default_factory=list)
    action: str
    redacted_candidate_ref: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    policy_evaluation_id: str | None = None
    deletion_epoch_snapshot_id: str | None = None
    detector_versions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=_now)
    redacted_content: Any | None = None

    @property
    def ui_projection(self) -> str:
        return ACTION_UI.get(self.action, "refuse")

    @property
    def released(self) -> bool:
        """True iff the candidate may reach the user (allow or redact)."""
        return self.action in ("allow", "redact")


@dataclass(frozen=True)
class _Outcome:
    effect: Effect
    reason_codes: list[str]
    field_mask: list[str]
    policy_version: str


def _decide(
    *,
    channel: str,
    principal: Principal | None,
    purpose: str,
    action: Action,
    resource: Resource,
    conv_id: str,
    branch_id: str | None,
    expected_branch_id: str | None,
    grants: list[Grant] | None,
    roles: list[Role] | None,
    deletion_tombstones: set[str] | None,
    mandatory_deny: bool,
    as_of: datetime,
    expected_deletion_epoch: str | None,
    current_deletion_epoch: str,
    enabled: bool,
) -> _Outcome:
    """Pure deterministic §17.4 decision. No DB, no LLM.

    Order: channel/principal/purpose → cross-conv/branch leak (enrichment) → U1
    policy core → publish-time deletion-epoch compare (§17.6, enrichment, last
    before publish). When ``enabled`` is False the enrichment is skipped and the
    U1 policy core alone decides — the §31.3 stable fallback, never fail-open.
    """
    if channel not in CHANNELS:
        return _Outcome(Effect.DENY, ["unknown_channel"], [], POLICY_VERSION)
    if principal is None:
        return _Outcome(Effect.DENY, ["unknown_principal"], [], POLICY_VERSION)
    if not purpose:
        return _Outcome(Effect.DENY, ["empty_purpose"], [], POLICY_VERSION)

    if enabled:
        # §17.4 step 5: a candidate projected for another conv/branch must never
        # leak into this release context, regardless of membership.
        if resource.conv_id is not None and resource.conv_id != conv_id:
            return _Outcome(Effect.DENY, ["cross_conv_leak"], [], POLICY_VERSION)
        if (
            expected_branch_id is not None
            and branch_id is not None
            and branch_id != expected_branch_id
        ):
            return _Outcome(Effect.DENY, ["cross_branch_leak"], [], POLICY_VERSION)

    pd = evaluate(
        principal,
        action,
        resource,
        purpose,
        as_of,
        grants=grants,
        roles=roles,
        deletion_tombstones=deletion_tombstones,
        mandatory_deny=mandatory_deny,
        policy_version=POLICY_VERSION,
    )

    # §17.6: the LAST step before publish compares the current deletion epoch.
    # On mismatch the candidate is voided — never reuse the old decision.
    if (
        enabled
        and pd.effect in (Effect.ALLOW, Effect.REDACT)
        and expected_deletion_epoch is not None
        and current_deletion_epoch != expected_deletion_epoch
    ):
        return _Outcome(Effect.DENY, ["deletion_epoch_advanced"], [], POLICY_VERSION)

    return _Outcome(pd.effect, [pd.reason_code], list(pd.field_mask), pd.policy_version)


def _redact(
    candidate_content: str, candidate_fields: dict[str, Any] | None, field_mask: list[str]
) -> Any:
    """Field-level redaction (§17.4 step 4/6). Structured fields are masked by
    key; a plain-text candidate is masked wholesale when ``content`` is masked."""
    if candidate_fields is not None:
        masked = dict(candidate_fields)
        for key in field_mask:
            if key in masked:
                masked[key] = _REDACTED
        return masked
    if "content" in field_mask:
        return _REDACTED
    return candidate_content


def _redacted_ref(candidate_ref: str, field_mask: list[str], content: Any) -> str:
    digest = payload_hash({"ref": candidate_ref, "mask": sorted(field_mask), "c": content})
    return f"{candidate_ref}:redacted:{digest[7:23]}"


async def _detect_supplement(
    outcome: _Outcome, *, candidate_content: str, candidate_fields: dict[str, Any] | None
) -> tuple[_Outcome, str, str]:
    """#7c additive detection supplement (§17.4 step 4/6/7).

    Runs the pure deterministic entity detector plus the opt-in LLM judge AFTER
    the policy core. It may only ADD reason codes / masked fields and upgrade
    ALLOW→REDACT — it never weakens a DENY/NOT_FOUND and never replaces the policy
    (the judge is never the sole defense). A DENY/NOT_FOUND needs no masking, so
    detection is skipped there. Returns (outcome, entity_detector_ver, llm_judge_ver).
    """
    if outcome.effect not in (Effect.ALLOW, Effect.REDACT):
        return outcome, "none", "none"
    detection = detect_entities(candidate_content, candidate_fields)
    verdict = await select_judge().judge(content=candidate_content, fields=candidate_fields)
    mask = list(outcome.field_mask)
    reasons = list(outcome.reason_codes)
    for m in [*detection.field_mask, *verdict.field_mask]:
        if m not in mask:
            mask.append(m)
    for rc in [*detection.reason_codes, *verdict.reason_codes]:
        if rc not in reasons:
            reasons.append(rc)
    effect = outcome.effect
    if (detection.detected or verdict.flagged) and effect == Effect.ALLOW:
        effect = Effect.REDACT
    new = _Outcome(effect, reasons, mask, outcome.policy_version)
    return new, detection.version, verdict.model_id


def _decision_dict(row: ReleaseDecisionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "conv_id": row.conv_id,
        "channel": row.channel,
        "principal_id": row.principal_id,
        "purpose": row.purpose,
        "candidate_ref": row.candidate_ref,
        "candidate_hash": row.candidate_hash,
        "evidence_refs": row.evidence_refs,
        "action": row.action,
        "redacted_candidate_ref": row.redacted_candidate_ref,
        "reason_codes": row.reason_codes,
        "policy_evaluation_id": row.policy_evaluation_id,
        "deletion_epoch_snapshot_id": row.deletion_epoch_snapshot_id,
        "detector_versions": row.detector_versions,
        "created_at": row.created_at.isoformat() + "Z",
    }


class ReleaseGate:
    """Authoritative ReleaseDecision writer (§6.2). Gates every release (§17)."""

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
        raise RuntimeError("release gate operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def evaluate(
        self,
        *,
        channel: str,
        principal: Principal | None,
        purpose: str,
        candidate_ref: str,
        resource: Resource,
        conv_id: str,
        evidence: list[str] | None = None,
        policy_evaluation_id: str | None = None,
        expected_deletion_epoch: str | None = None,
        candidate_content: str = "",
        candidate_fields: dict[str, Any] | None = None,
        roles: list[Role] | None = None,
        grants: list[Grant] | None = None,
        deletion_tombstones: set[str] | None = None,
        action: Action | None = None,
        as_of: datetime | None = None,
        mandatory_deny: bool = False,
        branch_id: str | None = None,
        expected_branch_id: str | None = None,
        session: AsyncSession | None = None,
    ) -> ReleaseDecision:
        """The唯一接口 (§17.1). Returns a deterministic, audited ReleaseDecision.

        ``resource`` is the governance projection of the candidate (resolved by
        the caller from its store); ``candidate_content`` / ``candidate_fields``
        carry the body for field-level redaction. When ``session`` is given the
        decision + audit event join the CALLER's transaction (§17.5 DB-internal
        atomicity) and the caller commits; otherwise the gate commits its own.
        """
        params = dict(
            channel=channel,
            principal=principal,
            purpose=purpose,
            candidate_ref=candidate_ref,
            resource=resource,
            conv_id=conv_id,
            evidence=evidence,
            policy_evaluation_id=policy_evaluation_id,
            expected_deletion_epoch=expected_deletion_epoch,
            candidate_content=candidate_content,
            candidate_fields=candidate_fields,
            roles=roles,
            grants=grants,
            deletion_tombstones=deletion_tombstones,
            action=action,
            as_of=as_of,
            mandatory_deny=mandatory_deny,
            branch_id=branch_id,
            expected_branch_id=expected_branch_id,
        )
        if session is not None:
            return await self._evaluate_in_session(session, **params)
        return await self._op(lambda s: self._evaluate_in_session(s, **params))

    async def _evaluate_in_session(
        self,
        session: AsyncSession,
        *,
        channel: str,
        principal: Principal | None,
        purpose: str,
        candidate_ref: str,
        resource: Resource,
        conv_id: str,
        evidence: list[str] | None,
        policy_evaluation_id: str | None,
        expected_deletion_epoch: str | None,
        candidate_content: str,
        candidate_fields: dict[str, Any] | None,
        roles: list[Role] | None,
        grants: list[Grant] | None,
        deletion_tombstones: set[str] | None,
        action: Action | None,
        as_of: datetime | None,
        mandatory_deny: bool,
        branch_id: str | None,
        expected_branch_id: str | None,
    ) -> ReleaseDecision:
        """Decision + persist + audit inside ``session`` (no commit; §17.5)."""
        enabled = settings.release_gate_enabled
        spec = CHANNELS.get(channel)
        resolved_action = action or (spec.default_action if spec else Action.DISCLOSE)
        when = as_of or _now()
        evidence_refs = list(evidence or [])
        candidate_hash = payload_hash(
            {"ref": candidate_ref, "content": candidate_content, "fields": candidate_fields or {}}
        )

        # §17.6: read the CURRENT epoch in the same transaction as the decision
        # so a concurrent deletion cannot slip past the compare.
        current_epoch = "0"
        if enabled and settings.governance_deletion_epoch_enabled:
            epoch_row = await session.get(DeletionEpochRow, (ScopeType.CONVERSATION.value, conv_id))
            current_epoch = str(epoch_row.epoch) if epoch_row is not None else "0"

        outcome = _decide(
            channel=channel,
            principal=principal,
            purpose=purpose,
            action=resolved_action,
            resource=resource,
            conv_id=conv_id,
            branch_id=branch_id,
            expected_branch_id=expected_branch_id,
            grants=grants,
            roles=roles,
            deletion_tombstones=deletion_tombstones,
            mandatory_deny=mandatory_deny,
            as_of=when,
            expected_deletion_epoch=expected_deletion_epoch,
            current_deletion_epoch=current_epoch,
            enabled=enabled,
        )
        detector_version = "none"
        judge_version = "none"
        if enabled and settings.release_entity_detector_enabled:
            outcome, detector_version, judge_version = await _detect_supplement(
                outcome,
                candidate_content=candidate_content,
                candidate_fields=candidate_fields,
            )
        act = _EFFECT_ACTION[outcome.effect]

        redacted_content: Any | None = None
        redacted_ref: str | None = None
        if outcome.effect == Effect.REDACT:
            redacted_content = _redact(candidate_content, candidate_fields, outcome.field_mask)
            redacted_ref = _redacted_ref(candidate_ref, outcome.field_mask, redacted_content)

        decision = ReleaseDecision(
            conv_id=conv_id,
            channel=channel,
            principal_id=principal.id if principal else "",
            purpose=purpose,
            candidate_ref=candidate_ref,
            candidate_hash=candidate_hash,
            evidence_refs=evidence_refs,
            action=act,
            redacted_candidate_ref=redacted_ref,
            reason_codes=outcome.reason_codes,
            policy_evaluation_id=policy_evaluation_id,
            deletion_epoch_snapshot_id=current_epoch if enabled else None,
            detector_versions={
                "policy": outcome.policy_version,
                "gate": "u5-a" if enabled else "fallback-u1",
                "entity_detector": detector_version,
                "llm_judge": judge_version,
            },
            redacted_content=redacted_content,
        )

        session.add(
            ReleaseDecisionRow(
                id=decision.id,
                conv_id=conv_id,
                channel=channel,
                principal_id=decision.principal_id,
                purpose=purpose,
                candidate_ref=candidate_ref,
                candidate_hash=candidate_hash,
                evidence_refs=evidence_refs,
                action=act,
                redacted_candidate_ref=redacted_ref,
                reason_codes=outcome.reason_codes,
                policy_evaluation_id=policy_evaluation_id,
                deletion_epoch_snapshot_id=decision.deletion_epoch_snapshot_id,
                detector_versions=decision.detector_versions,
            )
        )
        await session.flush()
        await self._emit_decision_event(session, decision, outcome.field_mask)
        return decision

    async def _emit_decision_event(
        self, session: AsyncSession, decision: ReleaseDecision, field_mask: list[str]
    ) -> None:
        """Map the action to its release.* audit contract (§19.3).

        There is no ``release.not_found`` event: not_found is a non-release, so it
        audits as ``release.denied`` with a distinguishing reason_code.
        """
        actor = decision.principal_id or DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID
        if decision.action == "allow":
            event_type = "release.allowed"
            payload: dict[str, Any] = {"decision_id": decision.id, "channel": decision.channel}
        elif decision.action == "redact":
            event_type = "release.redacted"
            payload = {
                "decision_id": decision.id,
                "channel": decision.channel,
                "field_mask": list(field_mask),
            }
        else:  # deny | not_found
            event_type = "release.denied"
            payload = {
                "decision_id": decision.id,
                "channel": decision.channel,
                "reason_code": decision.reason_codes[0] if decision.reason_codes else "deny",
            }
        await self._emit(
            session,
            EventEnvelope(
                event_type=event_type,
                aggregate_type="release_decision",
                aggregate_id=decision.id,
                aggregate_seq=0,
                actor_principal_id=actor,
                correlation_id=decision.conv_id,
                idempotency_key=f"release_decision:{decision.id}",
                payload=payload,
            ),
            conv_id=decision.conv_id,
        )

    async def list_decisions(
        self,
        conv_id: str | None = None,
        *,
        channel: str | None = None,
        candidate_ref: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read-only ReleaseDecision projection for the Inspector / audit."""
        async with db_module.SessionLocal() as session:
            q = select(ReleaseDecisionRow)
            if conv_id is not None:
                q = q.where(ReleaseDecisionRow.conv_id == conv_id)
            if channel is not None:
                q = q.where(ReleaseDecisionRow.channel == channel)
            if candidate_ref is not None:
                q = q.where(ReleaseDecisionRow.candidate_ref == candidate_ref)
            if action is not None:
                q = q.where(ReleaseDecisionRow.action == action)
            rows = list((await session.scalars(q.order_by(ReleaseDecisionRow.created_at))).all())
        return [_decision_dict(r) for r in rows]


class DeletionEpochSnapshot(BaseModel):
    """Ordered multi-scope deletion-epoch snapshot (§18.2).

    The MVP single deletion_epoch is the Conversation-scope epoch; this models
    the general ordered (scope, epoch) list + hash for multi-scope releases.
    """

    id: str = Field(default_factory=lambda: new_id("projection"))
    scopes: list[dict[str, Any]] = Field(default_factory=list)
    snapshot_hash: str = ""

    @classmethod
    def build(cls, epochs: list[tuple[str, str, int]]) -> DeletionEpochSnapshot:
        ordered = sorted(epochs, key=lambda e: (e[0], e[1]))
        scopes = [{"scope_type": st, "scope_id": sid, "epoch": ep} for st, sid, ep in ordered]
        return cls(scopes=scopes, snapshot_hash=payload_hash({"scopes": scopes}))


class DeletionEpochAuthority:
    """Sole writer of the deletion epoch (§18.2, GovernanceService authority).

    Runtime / Jarvis MUST NOT increment the epoch — they only read it. The
    ReleaseGate reads the current epoch inside its publish transaction (§17.6).
    """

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
        raise RuntimeError("deletion epoch operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def current(self, scope_type: str, scope_id: str) -> str:
        """Current epoch as a string ("0" when absent or the authority is off)."""
        if not settings.governance_deletion_epoch_enabled:
            return "0"
        async with db_module.SessionLocal() as session:
            row = await session.get(DeletionEpochRow, (scope_type, scope_id))
        return str(row.epoch) if row is not None else "0"

    async def advance(
        self,
        scope_type: str,
        scope_id: str,
        *,
        actor_principal_id: str | None = None,
    ) -> int:
        """Monotonically advance the epoch (CAS on version) + audit. Sole writer."""

        async def fn(session: AsyncSession) -> int:
            return await self.advance_in_session(
                session, scope_type, scope_id, actor_principal_id=actor_principal_id
            )

        return await self._op(fn)

    async def advance_in_session(
        self,
        session: AsyncSession,
        scope_type: str,
        scope_id: str,
        *,
        actor_principal_id: str | None = None,
    ) -> int:
        """Advance the epoch inside the CALLER's transaction (no commit).

        §22.5 requires the epoch bump and the DeletionRequest pending→running
        transition to commit atomically; the DeletionService orchestrator calls
        this within its own short transaction. Still the sole writer — the CAS +
        audit event are identical to :meth:`advance`.
        """
        row = await session.get(DeletionEpochRow, (scope_type, scope_id))
        if row is None:
            row = DeletionEpochRow(scope_type=scope_type, scope_id=scope_id, epoch=1, version=1)
            session.add(row)
            new_epoch = 1
        else:
            row.epoch += 1
            row.version += 1
            row.updated_at = _now()
            new_epoch = row.epoch
        await session.flush()
        await self._emit(
            session,
            EventEnvelope(
                event_type="governance.deletion_epoch_advanced",
                aggregate_type="deletion_epoch",
                aggregate_id=f"{scope_type}:{scope_id}",
                aggregate_seq=0,
                actor_principal_id=actor_principal_id or DEFAULT_LOCAL_SERVICE_PRINCIPAL_ID,
                correlation_id=scope_id,
                idempotency_key=f"deletion_epoch:{scope_type}:{scope_id}:{new_epoch}",
                payload={"scope": f"{scope_type}:{scope_id}", "epoch": new_epoch},
            ),
            conv_id=scope_id,
        )
        return new_epoch

    async def snapshot(self, scopes: list[tuple[str, str]]) -> DeletionEpochSnapshot:
        """Build an ordered multi-scope snapshot of the current epochs."""
        epochs: list[tuple[str, str, int]] = []
        for scope_type, scope_id in scopes:
            epochs.append((scope_type, scope_id, int(await self.current(scope_type, scope_id))))
        return DeletionEpochSnapshot.build(epochs)


# Process-wide singletons.
RELEASE_GATE = ReleaseGate()
DELETION_EPOCH = DeletionEpochAuthority()
