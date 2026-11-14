"""U7 Intervention manager (系统总体设计 §16, §22.6, §30 U7; Jarvis §10.7).

The ONLY path from 已回答 (GuidanceResponse accepted) to 已应用 (the worker actually
received the user's decision). Authority (§6.2): this module is the sole writer of
InterventionRow.

Lifecycle (§16.2)::

    GuidanceResponse accepted
      → resolve ONE target Run/Branch (ambiguous → user must select, never broadcast)
      → ReleaseGate guide-permission check (agent_handoff channel)
      → normalize + hash guidance → authorized → queued   [ONE transaction, §22.6]
      → worker reaches its next safe point (first phase: next_turn)
      → validate identity + lease epoch + deletion epoch + TTL
      → injected + new Envelope(accepted_intervention_ids)
      → worker acknowledges → acknowledged

Two-phase receipt (kill point 8): a crash between queued and injected loses
nothing (the row is durable and delivered at the next safe point); a crash
between injected and acknowledged is resolved by :meth:`recover` as ``failed``
after the receipt timeout — never auto-retried, never silently re-injected.

Fencing (§16.5): run/branch identity, lease epoch and deletion epoch are checked
at delivery. ``next_turn`` deliberately does NOT require strict run.version
equality — lifecycle CAS bumps (wait resolve, attempt start) advance the version
between queue and the next turn; identity + lease + epoch fence the target.
``safe_point`` / ``pre_effect`` modes DO require strict equality.

Kill switch (§31.3): ``mediator_intervention_enabled=0`` makes queueing and
delivery no-ops — U6 semantics (answered, never applied) are preserved.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.memory import PURPOSE_WORK, conv_membership_roles
from polynoia.governance.policy import Resource
from polynoia.governance.principals import agent_principal, agent_principal_id
from polynoia.governance.release import RELEASE_GATE
from polynoia.governance.types import ScopeType
from polynoia.runtime.coordinator import COORDINATOR
from polynoia.runtime.events import EventEnvelope, new_id, payload_hash
from polynoia.runtime.wait_states import RUN_TERMINAL
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    ConversationRow,
    DeletionEpochRow,
    GuidanceRequestRow,
    GuidanceResponseRow,
    InteractionCheckpointRow,
    InterventionRow,
    MediatorSessionRow,
    RuntimeBranchRow,
    RuntimeRunRow,
)

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

# A queued intervention expires if no safe point arrives within this window.
_QUEUE_TTL_SECONDS = 3600
# injected → acknowledged receipt window. Past it, recovery marks failed (§16.2).
_RECEIPT_TIMEOUT_SECONDS = 600
INTERVENTION_TERMINAL = frozenset({"acknowledged", "expired", "canceled", "failed"})
_BRANCH_STALE = frozenset({"failed", "cancelled", "merged", "detached"})
_INJECTION_MODES = frozenset({"next_turn", "safe_point", "pre_effect"})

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


def _enabled() -> bool:
    return bool(
        getattr(settings, "mediator_intervention_enabled", True)
        and getattr(settings, "runtime_ledger_enabled", True)
    )


class InterventionConflictError(RuntimeError):
    """Stale/ambiguous target or an illegal transition (maps to HTTP 409)."""


@dataclass(frozen=True)
class Delivery:
    """One injected guidance block handed to the worker for its next prompt."""

    intervention_id: str
    guidance_text: str


def render_guidance(request: GuidanceRequestRow, response: dict[str, Any]) -> str:
    """Deterministic worker-facing rendering of the user's normalized decision.

    Carries ONLY the user decision + the question it answers (§16.6: the worker
    receives the decision, its source and scope — never mediator reasoning).
    """
    options = {o.get("id"): o for o in (request.options or [])}
    lines = ["[用户指导 · 来自交互检查点]"]
    if request.question:
        lines.append(f"问题：{request.question}")

    def _label(oid: str) -> str:
        opt = options.get(oid) or {}
        label = opt.get("label") or oid
        desc = opt.get("description") or ""
        return f"{label}（{desc}）" if desc else label

    if "decision" in response:
        lines.append(f"用户决定：{_label(response['decision'])}")
    elif "decisions" in response:
        lines.append("用户决定：" + "；".join(_label(d) for d in response["decisions"]))
    elif response.get("free_text"):
        lines.append(f"用户指示：{response['free_text']}")
    if "decision" in response or "decisions" in response:
        note = response.get("free_text") or ""
        if note:
            lines.append(f"补充说明：{note}")
    for constraint in response.get("constraints") or []:
        lines.append(f"约束：{constraint}")
    lines.append("请在接下来的工作中遵循以上用户决定；如与当前执行状态冲突，先向用户说明再继续。")
    return "\n".join(lines)


class InterventionManager:
    """Authoritative Intervention writer (§16)."""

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
        raise RuntimeError("intervention operation failed after retries")

    @staticmethod
    async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
        from polynoia.runtime.coordinator import EventStore

        await EventStore().append(session, envelope, conv_id=conv_id)

    async def _emit_status(
        self,
        session: AsyncSession,
        iv: InterventionRow,
        event_type: str,
        *,
        actor_principal_id: str,
        extra: dict[str, Any] | None = None,
    ) -> None:
        await self._emit(
            session,
            EventEnvelope(
                event_type=event_type,
                aggregate_type="intervention",
                aggregate_id=iv.id,
                aggregate_seq=0,
                actor_principal_id=actor_principal_id,
                correlation_id=iv.root_run_lineage_id,
                idempotency_key=f"{event_type.split('.', 1)[1]}:{iv.id}",
                payload={
                    "intervention_id": iv.id,
                    "run_id": iv.target_run_id,
                    "branch_id": iv.target_branch_id,
                    **(extra or {}),
                },
            ),
            conv_id=iv.conv_id,
        )

    # ── target resolution (§16.4: ONE target, never broadcast) ────────
    @staticmethod
    async def _resolve_target(
        session: AsyncSession, cp: InteractionCheckpointRow, target_branch_id: str | None
    ) -> RuntimeBranchRow | None:
        if target_branch_id is not None:
            branch = await session.get(RuntimeBranchRow, target_branch_id)
            if branch is None or branch.run_id != cp.run_id:
                raise InterventionConflictError(
                    "target branch does not belong to the checkpoint's run"
                )
            return branch
        if cp.branch_id is not None:
            return await session.get(RuntimeBranchRow, cp.branch_id)
        candidates = list(
            (
                await session.scalars(
                    select(RuntimeBranchRow).where(
                        RuntimeBranchRow.run_id == cp.run_id,
                        RuntimeBranchRow.status.not_in(sorted(_BRANCH_STALE)),
                    )
                )
            ).all()
        )
        # Exactly one live lane → unambiguous. Zero or many → the user must select.
        return candidates[0] if len(candidates) == 1 else None

    # ── queue (joins the respond transaction — §22.6) ─────────────────
    async def queue_in_session(
        self,
        session: AsyncSession,
        *,
        resp: GuidanceResponseRow,
        req: GuidanceRequestRow,
        cp: InteractionCheckpointRow,
        sess: MediatorSessionRow,
        target_branch_id: str | None = None,
        strict: bool = False,
    ) -> InterventionRow | None:
        """Authorize + queue an Intervention inside the CALLER's transaction.

        ``strict=False`` (the respond path): an unresolvable/stale target or a
        denied gate returns None — the answer still stands (已回答), nothing is
        queued. ``strict=True`` (explicit user targeting): the same conditions
        raise InterventionConflictError so the user learns why.
        """
        if not _enabled():
            return None

        def _reject(reason: str) -> None:
            if strict:
                raise InterventionConflictError(reason)
            return None

        run = await session.get(RuntimeRunRow, cp.run_id)
        if run is None or run.status in RUN_TERMINAL:
            return _reject("run is terminal; guidance cannot be applied")
        branch = await self._resolve_target(session, cp, target_branch_id)
        if branch is None:
            return _reject("target branch is ambiguous; select one explicitly")
        if branch.status in _BRANCH_STALE:
            return _reject("target branch is stale; guidance cannot be applied")

        # INV-14 idempotency: one response injects at most once per target version.
        idem_key = f"intervention:{resp.id}:{run.id}:{branch.id}:{run.version}"
        existing = await session.scalar(
            select(InterventionRow).where(InterventionRow.idempotency_key == idem_key)
        )
        if existing is not None:
            return existing

        guidance_text = render_guidance(req, resp.response)
        guidance_hash = payload_hash({"text": guidance_text, "response": resp.response})

        # §16.2 guide permission: the decision is released to the worker agent on
        # the agent_handoff channel. The decision + audit join THIS transaction
        # (§17.5). A non-member agent has no role → default deny → never queued.
        conv = await session.get(ConversationRow, sess.conv_id)
        recipient = agent_principal(branch.agent_id)
        decision = await RELEASE_GATE.evaluate(
            channel="agent_handoff",
            principal=recipient,
            purpose=PURPOSE_WORK,
            candidate_ref=resp.id,
            resource=Resource(
                resource_type="message",
                resource_id=resp.id,
                conv_id=sess.conv_id,
                owner_principal_id=sess.principal_id,
            ),
            conv_id=sess.conv_id,
            candidate_content=guidance_text,
            roles=conv_membership_roles(conv, recipient),
            evidence=[cp.evidence_bundle_id] if cp.evidence_bundle_id else [],
            session=session,
        )
        if not decision.released:
            return _reject("guide permission denied by release gate")
        if decision.action == "redact" and isinstance(decision.redacted_content, str):
            guidance_text = decision.redacted_content
            guidance_hash = payload_hash({"text": guidance_text, "response": resp.response})

        expected_epoch: str | None = None
        if settings.governance_deletion_epoch_enabled:
            epoch_row = await session.get(
                DeletionEpochRow, (ScopeType.CONVERSATION.value, sess.conv_id)
            )
            expected_epoch = str(epoch_row.epoch) if epoch_row is not None else "0"

        iv = InterventionRow(
            id=new_id("intervention"),
            response_id=resp.id,
            checkpoint_id=cp.id,
            session_id=sess.id,
            conv_id=sess.conv_id,
            root_run_lineage_id=sess.root_run_lineage_id,
            target_run_id=run.id,
            target_branch_id=branch.id,
            target_agent_id=branch.agent_id,
            expected_runtime_version=run.version,
            expected_lease_epoch=run.lease_epoch,
            expected_deletion_epoch=expected_epoch,
            target_trace_cursor=sess.trace_cursor,
            guidance_text=guidance_text,
            guidance_hash=guidance_hash,
            evidence_bundle_id=cp.evidence_bundle_id,
            policy_evaluation_id=decision.policy_evaluation_id,
            release_decision_id=decision.id,
            injection_mode="next_turn",
            status="queued",
            idempotency_key=idem_key,
            expires_at=_now() + timedelta(seconds=_QUEUE_TTL_SECONDS),
        )
        session.add(iv)
        await session.flush()
        # proposed → authorized → queued collapses into this one atomic accept;
        # both transitions are still recorded as distinct ledger events.
        await self._emit_status(
            session,
            iv,
            "mediation.intervention_authorized",
            actor_principal_id=resp.principal_id,
            extra={"response_id": resp.id},
        )
        await self._emit_status(
            session, iv, "mediation.intervention_queued", actor_principal_id=resp.principal_id
        )
        return iv

    async def queue_for_response(
        self, response_id: str, *, principal_id: str, target_branch_id: str
    ) -> InterventionRow:
        """Explicit user targeting when the auto-resolver found no unique lane."""

        async def fn(session: AsyncSession) -> InterventionRow:
            resp = await session.get(GuidanceResponseRow, response_id)
            if resp is None:
                raise ValueError(f"unknown guidance response {response_id!r}")
            req = await session.get(GuidanceRequestRow, resp.request_id)
            cp = await session.get(InteractionCheckpointRow, resp.checkpoint_id)
            sess = await session.get(MediatorSessionRow, cp.session_id) if cp else None
            if req is None or cp is None or sess is None:
                raise ValueError(f"guidance response {response_id!r} has no checkpoint lineage")
            if principal_id != sess.principal_id:
                raise PermissionError(
                    f"principal {principal_id!r} is not the mediator owner of session {sess.id!r}"
                )
            if resp.status != "accepted":
                raise InterventionConflictError(f"response {response_id!r} is {resp.status!r}")
            iv = await self.queue_in_session(
                session,
                resp=resp,
                req=req,
                cp=cp,
                sess=sess,
                target_branch_id=target_branch_id,
                strict=True,
            )
            if iv is None:
                raise InterventionConflictError("interventions are disabled")
            return iv

        return await self._op(fn)

    # ── delivery fencing (§16.5) ──────────────────────────────────────
    @staticmethod
    def _delivery_verdict(
        iv: InterventionRow,
        run: RuntimeRunRow | None,
        branch: RuntimeBranchRow | None,
        *,
        now: datetime,
        current_epoch: str | None,
    ) -> tuple[str, str] | None:
        """Return (terminal_status, reason) when delivery is forbidden, else None."""
        if run is None or run.status in RUN_TERMINAL:
            return "expired", "run_terminal"
        if branch is None or branch.run_id != run.id or branch.status in _BRANCH_STALE:
            return "expired", "branch_stale"
        if iv.expires_at is not None and iv.expires_at <= now:
            return "expired", "ttl_expired"
        if iv.expected_lease_epoch is not None and run.lease_epoch != iv.expected_lease_epoch:
            return "failed", "stale_lease_epoch"
        if (
            settings.governance_deletion_epoch_enabled
            and iv.expected_deletion_epoch is not None
            and current_epoch != iv.expected_deletion_epoch
        ):
            # §16.4: an advanced deletion epoch voids the authorization — the
            # guidance must be re-confirmed, never silently injected.
            return "failed", "deletion_epoch_advanced"
        if iv.injection_mode != "next_turn" and run.version != iv.expected_runtime_version:
            return "failed", "stale_runtime_version"
        return None

    async def _current_epoch(self, session: AsyncSession, conv_id: str) -> str | None:
        if not settings.governance_deletion_epoch_enabled:
            return None
        row = await session.get(DeletionEpochRow, (ScopeType.CONVERSATION.value, conv_id))
        return str(row.epoch) if row is not None else "0"

    # ── deliver at the next safe point (worker prompt boundary) ───────
    async def deliver_next_turn(
        self, conv_id: str, agent_id: str, turn_id: str
    ) -> list[Delivery]:
        """Inject queued guidance for THIS agent's next prompt (§16.3 next_turn).

        Fully isolated: any failure returns [] so the legacy turn is never broken
        by the intervention path. Each injected row commits a new Envelope whose
        ``accepted_intervention_ids`` names it; the worker acknowledges separately
        (two-phase receipt). Cross-Branch delivery is impossible: rows are matched
        on target_agent_id and the branch identity is re-validated in-tx.
        """
        if not _enabled():
            return []

        async def fn(session: AsyncSession) -> list[Delivery]:
            rows = list(
                (
                    await session.scalars(
                        select(InterventionRow)
                        .where(
                            InterventionRow.conv_id == conv_id,
                            InterventionRow.target_agent_id == agent_id,
                            InterventionRow.status == "queued",
                            InterventionRow.injection_mode == "next_turn",
                        )
                        .order_by(InterventionRow.queued_at)
                    )
                ).all()
            )
            if not rows:
                return []
            now = _now()
            epoch = await self._current_epoch(session, conv_id)
            out: list[Delivery] = []
            for iv in rows:
                run = await session.get(RuntimeRunRow, iv.target_run_id)
                branch = await session.get(RuntimeBranchRow, iv.target_branch_id)
                verdict = self._delivery_verdict(iv, run, branch, now=now, current_epoch=epoch)
                if verdict is not None:
                    status, reason = verdict
                    iv.status = status
                    iv.failure_reason = reason
                    iv.version += 1
                    await session.flush()
                    await self._emit_status(
                        session,
                        iv,
                        f"mediation.intervention_{status}",
                        actor_principal_id=agent_principal_id(agent_id),
                        extra={"reason": reason},
                    )
                    continue
                iv.status = "injected"
                iv.injected_at = now
                iv.target_turn_id = turn_id
                iv.version += 1
                await session.flush()
                envelope = await COORDINATOR._commit_envelope(
                    session,
                    run=run,
                    branch=branch,
                    attempt=None,
                    turn_id=turn_id,
                    phase="intervention_injected",
                    actor_principal_id=agent_principal_id(agent_id),
                    accepted_intervention_ids=[iv.id],
                )
                await self._emit_status(
                    session,
                    iv,
                    "mediation.intervention_injected",
                    actor_principal_id=agent_principal_id(agent_id),
                    extra={"turn_id": turn_id, "envelope_id": envelope.id},
                )
                out.append(Delivery(iv.id, iv.guidance_text))
            return out

        try:
            return await self._op(fn)
        except Exception:
            logger.debug("intervention delivery failed", exc_info=True)
            return []

    # ── receipt (injected → acknowledged; kill point 8 phase 2) ───────
    async def acknowledge(self, intervention_id: str, *, turn_id: str | None = None) -> bool:
        """The worker confirms it received the guidance. Idempotent."""

        async def fn(session: AsyncSession) -> bool:
            iv = await session.get(InterventionRow, intervention_id)
            if iv is None:
                return False
            if iv.status == "acknowledged":
                return True
            if iv.status != "injected":
                return False
            if turn_id is not None and iv.target_turn_id != turn_id:
                return False
            iv.status = "acknowledged"
            iv.acknowledged_at = _now()
            iv.version += 1
            await session.flush()
            await self._emit_status(
                session,
                iv,
                "mediation.intervention_acknowledged",
                actor_principal_id=agent_principal_id(iv.target_agent_id),
                extra={"turn_id": iv.target_turn_id or ""},
            )
            return True

        try:
            return await self._op(fn)
        except Exception:
            logger.debug("intervention acknowledge failed", exc_info=True)
            return False

    # ── withdrawal (§16.7: only BEFORE injection) ─────────────────────
    async def cancel(self, intervention_id: str, *, principal_id: str) -> InterventionRow:
        async def fn(session: AsyncSession) -> InterventionRow:
            iv = await session.get(InterventionRow, intervention_id)
            if iv is None:
                raise ValueError(f"unknown intervention {intervention_id!r}")
            sess = await session.get(MediatorSessionRow, iv.session_id)
            if sess is None or principal_id != sess.principal_id:
                raise PermissionError("principal is not the mediator owner")
            if iv.status == "canceled":
                return iv
            if iv.status != "queued":
                raise InterventionConflictError(
                    f"intervention {intervention_id!r} is {iv.status!r}; "
                    "only queued guidance can be withdrawn"
                )
            iv.status = "canceled"
            iv.version += 1
            await session.flush()
            await self._emit_status(
                session, iv, "mediation.intervention_canceled", actor_principal_id=principal_id
            )
            return iv

        return await self._op(fn)

    # ── restart recovery (§23.4: queued survives; NEVER auto-inject) ──
    async def recover(self) -> dict[str, list[str]]:
        """Re-validate durable interventions after a restart.

        queued: terminal run/stale branch/TTL → expired; stale lease/epoch →
        failed (re-confirm required); otherwise KEPT — the next safe point
        delivers it. injected without a receipt past the timeout → failed
        (kill point 8); a recent injection is kept so a live worker can still
        acknowledge. This method never injects anything itself.
        """
        if not _enabled():
            return {"expired": [], "failed": [], "kept_queued": [], "kept_injected": []}

        async def fn(session: AsyncSession) -> dict[str, list[str]]:
            out: dict[str, list[str]] = {
                "expired": [], "failed": [], "kept_queued": [], "kept_injected": []
            }
            now = _now()
            rows = list(
                (
                    await session.scalars(
                        select(InterventionRow).where(
                            InterventionRow.status.in_(["queued", "injected"])
                        )
                    )
                ).all()
            )
            for iv in rows:
                if iv.status == "injected":
                    if (
                        iv.injected_at is not None
                        and now - iv.injected_at > timedelta(seconds=_RECEIPT_TIMEOUT_SECONDS)
                    ):
                        iv.status = "failed"
                        iv.failure_reason = "receipt_timeout"
                        iv.version += 1
                        await session.flush()
                        await self._emit_status(
                            session,
                            iv,
                            "mediation.intervention_failed",
                            actor_principal_id=agent_principal_id(iv.target_agent_id),
                            extra={"reason": "receipt_timeout"},
                        )
                        out["failed"].append(iv.id)
                    else:
                        out["kept_injected"].append(iv.id)
                    continue
                run = await session.get(RuntimeRunRow, iv.target_run_id)
                branch = await session.get(RuntimeBranchRow, iv.target_branch_id)
                epoch = await self._current_epoch(session, iv.conv_id)
                verdict = self._delivery_verdict(iv, run, branch, now=now, current_epoch=epoch)
                if verdict is None:
                    out["kept_queued"].append(iv.id)
                    continue
                status, reason = verdict
                iv.status = status
                iv.failure_reason = reason
                iv.version += 1
                await session.flush()
                await self._emit_status(
                    session,
                    iv,
                    f"mediation.intervention_{status}",
                    actor_principal_id=agent_principal_id(iv.target_agent_id),
                    extra={"reason": reason},
                )
                out[status].append(iv.id)
            return out

        return await self._op(fn)

    # ── read-only projections ─────────────────────────────────────────
    async def get(self, intervention_id: str) -> InterventionRow | None:
        async with db_module.SessionLocal() as session:
            return await session.get(InterventionRow, intervention_id)

    async def list_for_run(
        self, run_id: str, *, status: str | None = None
    ) -> list[InterventionRow]:
        async with db_module.SessionLocal() as session:
            stmt = select(InterventionRow).where(InterventionRow.target_run_id == run_id)
            if status is not None:
                stmt = stmt.where(InterventionRow.status == status)
            return list((await session.scalars(stmt.order_by(InterventionRow.created_at))).all())

    async def list_for_response(self, response_id: str) -> list[InterventionRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(InterventionRow)
                        .where(InterventionRow.response_id == response_id)
                        .order_by(InterventionRow.created_at)
                    )
                ).all()
            )

    async def list_for_checkpoint(self, checkpoint_id: str) -> list[InterventionRow]:
        async with db_module.SessionLocal() as session:
            return list(
                (
                    await session.scalars(
                        select(InterventionRow)
                        .where(InterventionRow.checkpoint_id == checkpoint_id)
                        .order_by(InterventionRow.created_at)
                    )
                ).all()
            )


def intervention_summary(iv: InterventionRow) -> dict[str, Any]:
    """UI/API projection of one intervention (§20.4)."""
    return {
        "id": iv.id,
        "response_id": iv.response_id,
        "checkpoint_id": iv.checkpoint_id,
        "conv_id": iv.conv_id,
        "run_id": iv.target_run_id,
        "branch_id": iv.target_branch_id,
        "agent_id": iv.target_agent_id,
        "turn_id": iv.target_turn_id,
        "injection_mode": iv.injection_mode,
        "status": iv.status,
        "applied": iv.status in ("injected", "acknowledged"),
        "failure_reason": iv.failure_reason,
        "guidance_hash": iv.guidance_hash,
        "expected_runtime_version": iv.expected_runtime_version,
        "expected_lease_epoch": iv.expected_lease_epoch,
        "queued_at": iv.queued_at.isoformat() + "Z",
        "injected_at": iv.injected_at.isoformat() + "Z" if iv.injected_at else None,
        "acknowledged_at": (
            iv.acknowledged_at.isoformat() + "Z" if iv.acknowledged_at else None
        ),
        "expires_at": iv.expires_at.isoformat() + "Z" if iv.expires_at else None,
    }


# Process-wide intervention manager singleton (guidance + worker delivery share it).
INTERVENTIONS = InterventionManager()