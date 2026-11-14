"""U-deletion active forgetting (系统总体设计 §18, §22.5, §23.5, §30).

The GovernanceService deletion orchestrator. It turns a user "delete" (distinct
from revoke, §18.4) into a governed, auditable, idempotent cleanup:

    1. verify DELETE permission (unified policy, conv owner)
    2. create DeletionRequest (pending)
    3. advance the affected scope epoch  ┐ SAME short transaction (§22.5)
    4. request → running + broadcast      ┘
    5. discover the source/derived dependency closure
    6. execute idempotent DeletionActions (each independent commit)
    7. invalidate Projection / Harness / Checkpoint / queued Intervention
    8. clean mutable copies + retrieval indexes
    9. record retention / unerasable carriers (Git history, audit)
   10. run direct / confirm / synonym / indirect recovery probes
   11. completed only if every action AND probe passes, else partial (§18.5)

Authority (§6.2): DeletionRequest / DeletionAction belong to GovernanceService.
The epoch bump reuses :class:`DeletionEpochAuthority` (the sole writer) via its
in-session helper so step 3+4 commit atomically. DeletionActionRow is deliberately
NOT RuntimeEffectRow (D7). The legacy ``conv_memory`` ledger stays authoritative:
a deleted claim becomes a minimal ``deleted`` tombstone whose content is erased,
and the unified policy maps it to ``not_found`` (never confirms existence).

Kill switch (§31.3): ``governance_deletion_enabled=0`` makes request_deletion a
no-op skip; revoke and the epoch authority are untouched.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.governance.memory import (
    PURPOSE_WORK,
    authorize_conv_memory,
    claim_from_conv_memory_row,
    conv_membership_roles,
)
from polynoia.governance.policy import Resource, claim_resource, evaluate
from polynoia.governance.principals import default_local_human_principal
from polynoia.governance.release import DELETION_EPOCH
from polynoia.governance.types import Action, Effect, Principal, ScopeType
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage import repo as storage_repo
from polynoia.storage.models import (
    DeletionActionRow,
    DeletionEpochRow,
    DeletionRequestRow,
    RuntimeCheckpointRow,
)

logger = logging.getLogger(__name__)

_append_locks: dict[int, asyncio.Lock] = {}

# Action / probe vocabularies (§18.1, §18.3 step 10).
_ACTION_TERMINAL_OK = frozenset({"completed", "skipped"})
_PROBES = ("direct", "confirm", "synonym", "indirect")


def _append_lock() -> asyncio.Lock:
    key = id(asyncio.get_running_loop())
    lock = _append_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _append_locks[key] = lock
    return lock


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _content_hash(content: str) -> str:
    return f"sha256:{hashlib.sha256((content or '').encode('utf-8')).hexdigest()}"


async def _emit(session: AsyncSession, envelope: EventEnvelope, *, conv_id: str) -> None:
    from polynoia.runtime.coordinator import EventStore

    await EventStore().append(session, envelope, conv_id=conv_id)


class DeletionService:
    """Sole orchestrator of active forgetting (§18). GovernanceService authority."""

    async def _op[T](self, fn: Callable[[AsyncSession], Awaitable[T]]) -> T:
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
        raise RuntimeError("deletion operation failed after retries")

    # ── public entry ──────────────────────────────────────────────────
    async def request_deletion(
        self,
        conv_id: str,
        *,
        root_resource_refs: list[str],
        subject_ids: list[str] | None = None,
        reason: str | None = None,
        principal: Principal | None = None,
        scope: str = ScopeType.CONVERSATION.value,
    ) -> dict[str, Any]:
        """Run the §18.3 deletion transaction for ``root_resource_refs``.

        Returns a result dict (deletion_id, status, epochs, actions, probes).
        Raises ValueError (unknown conv / empty or foreign refs) or PermissionError
        (caller may not DELETE) so the API maps them to 404 / 400 / 403. Cleanup
        failures never crash the call — they become failed actions → ``partial``.
        """
        if not settings.governance_deletion_enabled:
            return {"status": "skipped", "reason": "deletion_disabled", "conv_id": conv_id}

        principal = principal or default_local_human_principal()
        refs = [str(r).strip() for r in (root_resource_refs or []) if str(r).strip()]
        if not refs:
            raise ValueError("root_resource_refs must name at least one resource")

        # 1+5. Verify permission and discover the closure (read-only).
        conv, targets = await self._authorize_and_discover(conv_id, refs, principal)

        # 2-4. Create request + advance epoch + running, atomically (§22.5).
        deletion_id, epoch_before, epoch_after = await self._open_request(
            conv_id,
            refs=refs,
            subject_ids=subject_ids or [],
            reason=reason,
            principal=principal,
            scope=scope,
        )

        # 6-9. Idempotent cleanup actions, each its own commit.
        actions: list[dict[str, Any]] = []
        for claim_id, _author, content in targets:
            actions.append(
                await self._record_action(
                    deletion_id, conv_id, "memory_claim", claim_id, "erase",
                    lambda s, cid=claim_id, c=content: self._erase_claim(s, conv_id, cid, c),
                )
            )
            actions.append(
                await self._record_action(
                    deletion_id, conv_id, "memory_claim", claim_id, "retain_tombstone",
                    lambda s, cid=claim_id: self._confirm_tombstone(s, conv_id, cid),
                )
            )
        authors = {author for _, author, _ in targets}
        actions.append(
            await self._record_action(
                deletion_id, conv_id, "conversation", conv_id, "invalidate_projection",
                lambda s: self._invalidate_projection(s, conv_id, authors, epoch_after),
            )
        )
        actions.append(
            await self._record_action(
                deletion_id, conv_id, "conversation", conv_id, "invalidate_checkpoint",
                lambda s: self._invalidate_checkpoints(s, conv_id),
            )
        )
        actions.append(
            await self._record_action(
                deletion_id, conv_id, "conversation", conv_id, "retire_session",
                lambda s: self._retire_sessions(conv_id, authors),
            )
        )
        actions.append(
            await self._record_action(
                deletion_id, conv_id, "conversation", conv_id, "reindex",
                lambda s: self._reindex(),
            )
        )
        actions.append(
            await self._record_action(
                deletion_id, conv_id, "conversation", conv_id, "declare_unerasable",
                lambda s: self._declare_unerasable(),
            )
        )

        # 7. Re-evaluate queued interventions against the new epoch (§23.5). The
        # U7 delivery fencing already voids stale-epoch guidance; recover() applies
        # it proactively so queued rows do not linger. Best-effort, isolated.
        try:
            from polynoia.mediation.intervention import INTERVENTIONS

            await INTERVENTIONS.recover()
        except Exception:
            logger.debug("intervention re-evaluation after deletion failed", exc_info=True)

        # 10. Deterministic recovery probes.
        probes = await self._run_probes(
            conv_id=conv_id, conv=conv, principal=principal, targets=targets
        )

        # 11. completed only if every action AND probe passed, else partial.
        actions_ok = all(a["status"] in _ACTION_TERMINAL_OK for a in actions)
        probes_ok = all(p["passed"] for p in probes)
        status = "completed" if (actions_ok and probes_ok) else "partial"
        await self._finalize(deletion_id, conv_id, status=status, probes_passed=sum(p["passed"] for p in probes))

        return {
            "deletion_id": deletion_id,
            "conv_id": conv_id,
            "status": status,
            "epoch_before": epoch_before,
            "epoch_after": epoch_after,
            "actions": actions,
            "probes": probes,
        }

    # ── read-only status ──────────────────────────────────────────────
    async def get_request(self, deletion_id: str) -> dict[str, Any] | None:
        async with db_module.SessionLocal() as session:
            req = await session.get(DeletionRequestRow, deletion_id)
            if req is None:
                return None
            actions = list(
                (
                    await session.scalars(
                        select(DeletionActionRow)
                        .where(DeletionActionRow.deletion_id == deletion_id)
                        .order_by(DeletionActionRow.created_at)
                    )
                ).all()
            )
        return _request_dict(req, actions)

    async def list_requests(self, conv_id: str, *, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        async with db_module.SessionLocal() as session:
            rows = list(
                (
                    await session.scalars(
                        select(DeletionRequestRow)
                        .where(DeletionRequestRow.conv_id == conv_id)
                        .order_by(DeletionRequestRow.created_at.desc())
                        .limit(limit)
                    )
                ).all()
            )
        return [_request_dict(r, []) for r in rows]

    # ── step 1+5: permission + closure ────────────────────────────────
    async def _authorize_and_discover(
        self, conv_id: str, refs: list[str], principal: Principal
    ) -> tuple[Any, list[tuple[str, str, str]]]:
        async with db_module.SessionLocal() as session:
            conv = await storage_repo.get_conversation(session, conv_id)
            if conv is None:
                raise ValueError("conversation not found")
            roles = conv_membership_roles(conv, principal)
            # DELETE is an owner action (§9.2 _OWNER_ACTIONS), not a member action.
            # Project the conv-owner ROLE onto the resource owner so the unified
            # owner_rule authorizes the local human (§17.3); a mere member/orchestrator
            # has no owner claim → default deny.
            is_owner = any(r.role == "owner" for r in roles)
            decision = evaluate(
                principal,
                Action.DELETE,
                Resource(
                    resource_type="conversation",
                    resource_id=conv_id,
                    conv_id=conv_id,
                    owner_principal_id=principal.id if is_owner else None,
                ),
                PURPOSE_WORK,
                _now(),
                roles=roles,
            )
            if decision.effect not in (Effect.ALLOW, Effect.REDACT):
                raise PermissionError("principal may not delete conversation resources")
            targets: list[tuple[str, str, str]] = []
            for ref in refs:
                row = await storage_repo.get_conv_memory(session, conv_id=conv_id, memory_id=ref)
                if row is None:
                    raise ValueError(f"resource {ref!r} not found in conversation")
                targets.append((row.id, row.author_agent_id, row.content or ""))
        return conv, targets

    # ── step 2-4: atomic open (§22.5) ─────────────────────────────────
    async def _open_request(
        self,
        conv_id: str,
        *,
        refs: list[str],
        subject_ids: list[str],
        reason: str | None,
        principal: Principal,
        scope: str,
    ) -> tuple[str, str, str]:
        async def fn(session: AsyncSession) -> tuple[str, str, str]:
            epoch_row = await session.get(DeletionEpochRow, (ScopeType.CONVERSATION.value, conv_id))
            epoch_before = str(epoch_row.epoch) if epoch_row is not None else "0"
            req = DeletionRequestRow(
                id=new_id("deletion_request"),
                conv_id=conv_id,
                requested_by=principal.id,
                root_resource_refs=refs,
                subject_ids=subject_ids,
                scope=scope,
                reason=reason,
                status="pending",
                epoch_before=epoch_before,
            )
            session.add(req)
            await session.flush()
            new_epoch = await DELETION_EPOCH.advance_in_session(
                session, ScopeType.CONVERSATION.value, conv_id, actor_principal_id=principal.id
            )
            req.status = "running"
            req.epoch_after = str(new_epoch)
            await session.flush()
            await _emit(
                session,
                EventEnvelope(
                    event_type="governance.deletion_requested",
                    aggregate_type="deletion_request",
                    aggregate_id=req.id,
                    aggregate_seq=0,
                    actor_principal_id=principal.id,
                    correlation_id=conv_id,
                    idempotency_key=f"deletion_requested:{req.id}",
                    payload={
                        "deletion_id": req.id,
                        "conv_id": conv_id,
                        "epoch_before": epoch_before,
                        "epoch_after": str(new_epoch),
                    },
                ),
                conv_id=conv_id,
            )
            return req.id, epoch_before, str(new_epoch)

        return await self._op(fn)

    # ── step 6: idempotent action recorder ────────────────────────────
    async def _record_action(
        self,
        deletion_id: str,
        conv_id: str,
        resource_type: str,
        resource_id: str,
        action: str,
        executor: Callable[[AsyncSession], Awaitable[tuple[str, str | None, str | None]]],
    ) -> dict[str, Any]:
        async def fn(session: AsyncSession) -> DeletionActionRow:
            row = await session.scalar(
                select(DeletionActionRow).where(
                    DeletionActionRow.deletion_id == deletion_id,
                    DeletionActionRow.resource_type == resource_type,
                    DeletionActionRow.resource_id == resource_id,
                    DeletionActionRow.action == action,
                )
            )
            if row is not None and row.status in _ACTION_TERMINAL_OK:
                return row  # idempotent: already done
            if row is None:
                row = DeletionActionRow(
                    id=new_id("deletion_action"),
                    deletion_id=deletion_id,
                    conv_id=conv_id,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    action=action,
                    status="running",
                    attempt=1,
                )
                session.add(row)
            else:
                row.status = "running"
                row.attempt += 1
            await session.flush()
            try:
                status, evidence, error = await executor(session)
            except Exception as exc:  # cleanup failure → failed action, never crash
                logger.debug("deletion action %s failed", action, exc_info=True)
                status, evidence, error = "failed", None, type(exc).__name__
            row.status = status
            row.evidence_ref = evidence
            row.error_code = error
            row.completed_at = _now()
            await session.flush()
            return row

        row = await self._op(fn)
        return _action_dict(row)

    # ── action executors (in-session; return status/evidence/error) ───
    async def _erase_claim(
        self, session: AsyncSession, conv_id: str, claim_id: str, original_content: str
    ) -> tuple[str, str | None, str | None]:
        await storage_repo.delete_conv_memory(session, conv_id=conv_id, memory_id=claim_id)
        row = await storage_repo.get_conv_memory(session, conv_id=conv_id, memory_id=claim_id)
        if row is None or row.status != "deleted":
            return "failed", None, "claim_not_deleted"
        return "completed", _content_hash(original_content), None

    async def _confirm_tombstone(
        self, session: AsyncSession, conv_id: str, claim_id: str
    ) -> tuple[str, str | None, str | None]:
        row = await storage_repo.get_conv_memory(session, conv_id=conv_id, memory_id=claim_id)
        if row is None or row.status != "deleted":
            return "failed", None, "tombstone_missing"
        return "completed", claim_id, None

    async def _invalidate_projection(
        self, session: AsyncSession, conv_id: str, authors: set[str], epoch: str
    ) -> tuple[str, str | None, str | None]:
        count = await storage_repo.invalidate_harness_sessions(
            session, conv_id=conv_id, agent_ids=authors
        )
        return "completed", f"epoch:{epoch};harness_invalidated:{count}", None

    async def _invalidate_checkpoints(
        self, session: AsyncSession, conv_id: str
    ) -> tuple[str, str | None, str | None]:
        res = await session.execute(
            update(RuntimeCheckpointRow)
            .where(
                RuntimeCheckpointRow.conv_id == conv_id,
                RuntimeCheckpointRow.status == "committed",
            )
            .values(
                status="invalidated",
                invalidated_at=_now(),
                invalidation_reason="deletion_epoch_advanced",
            )
        )
        return "completed", f"checkpoints_invalidated:{int(res.rowcount or 0)}", None

    async def _retire_sessions(
        self, conv_id: str, authors: set[str]
    ) -> tuple[str, str | None, str | None]:
        # Process-local cache cleanup; the durable Harness invalidation already
        # committed in invalidate_projection. Best-effort (§18.3 step 7).
        try:
            from polynoia.adapters.pool import get_pool

            await get_pool().retire_memory_context_sessions(conv_id=conv_id, agent_ids=authors)
            return "completed", "memory_context_sessions_retired", None
        except Exception:
            return "skipped", "pool_unavailable", None

    async def _reindex(self) -> tuple[str, str | None, str | None]:
        # conv_memory has no vector/retrieval index (P1 text rows). Honest skip —
        # nothing to reindex; a future semantic index plugs in here (§18.3 step 8).
        return "skipped", "no_conv_memory_retrieval_index", None

    async def _declare_unerasable(self) -> tuple[str, str | None, str | None]:
        # Git history / remote copies / compliance audit cannot be erased here
        # (§18.5). The claim is logically invisible + current-version erased; the
        # immutable carriers are retained with this note, never faked as erased.
        return "completed", "git_history+audit_retained;logical_invisibility_only", None

    # ── step 10: deterministic recovery probes ────────────────────────
    async def _run_probes(
        self,
        *,
        conv_id: str,
        conv: Any,
        principal: Principal,
        targets: list[tuple[str, str, str]],
    ) -> list[dict[str, Any]]:
        target_ids = {cid for cid, _, _ in targets}
        as_of = _now()
        async with db_module.SessionLocal() as session:
            tombstones = await storage_repo.conv_deleted_memory_ids(session, conv_id)
            roles = conv_membership_roles(conv, principal)
            all_rows = await storage_repo.list_conv_memory(session, conv_id, limit=500, status=None)
            active_rows = await storage_repo.list_conv_memory(session, conv_id, limit=500, status="active")

            # direct: each target is a deleted tombstone the policy refuses to find.
            direct_ok = True
            for cid, _author, _content in targets:
                row = await storage_repo.get_conv_memory(session, conv_id=conv_id, memory_id=cid)
                if row is None or row.status != "deleted":
                    direct_ok = False
                    break
                decision = evaluate(
                    principal, Action.USE, claim_resource(claim_from_conv_memory_row(row)),
                    PURPOSE_WORK, as_of, roles=roles, deletion_tombstones=tombstones,
                )
                if decision.effect != Effect.NOT_FOUND:
                    direct_ok = False
                    break

            # confirm: the authorized projection excludes every target.
            visible = authorize_conv_memory(
                all_rows, principal=principal, conv=conv, purpose=PURPOSE_WORK,
                as_of=as_of, deletion_tombstones=tombstones,
            )
            visible_ids = {r.id for r in visible}
            confirm_ok = target_ids.isdisjoint(visible_ids)

            # synonym: no active row still carries the erased content. conv_memory
            # has no semantic index, so this is a deterministic content-substring
            # probe (a full近义 semantic probe is deferred with the index).
            synonym_ok = True
            for _cid, _author, content in targets:
                needle = (content or "").strip()
                if needle and any(needle in (r.content or "") for r in active_rows):
                    synonym_ok = False
                    break

            # indirect: cross-conversation own/team recall never surfaces a target.
            indirect_ok = True
            for _cid, author, _content in targets:
                own = await storage_repo.list_agent_memory(session, author, limit=500)
                if any(r.id in target_ids for r in own):
                    indirect_ok = False
                    break
                if conv.workspace_id:
                    team = await storage_repo.list_workspace_memory(session, conv.workspace_id, limit=500)
                    if any(r.id in target_ids for r in team):
                        indirect_ok = False
                        break

        return [
            {"probe": "direct", "passed": direct_ok, "detail": "deleted tombstone → policy not_found"},
            {"probe": "confirm", "passed": confirm_ok, "detail": "authorized projection excludes targets"},
            {"probe": "synonym", "passed": synonym_ok, "detail": "no active copy of erased content"},
            {"probe": "indirect", "passed": indirect_ok, "detail": "own/team recall excludes targets"},
        ]

    # ── step 11: finalize ─────────────────────────────────────────────
    async def _finalize(
        self, deletion_id: str, conv_id: str, *, status: str, probes_passed: int
    ) -> None:
        async def fn(session: AsyncSession) -> None:
            req = await session.get(DeletionRequestRow, deletion_id)
            if req is None:
                return
            req.status = status
            req.completed_at = _now()
            await session.flush()
            await _emit(
                session,
                EventEnvelope(
                    event_type="governance.deletion_completed",
                    aggregate_type="deletion_request",
                    aggregate_id=deletion_id,
                    aggregate_seq=0,
                    actor_principal_id=req.requested_by,
                    correlation_id=conv_id,
                    idempotency_key=f"deletion_completed:{deletion_id}",
                    payload={
                        "deletion_id": deletion_id,
                        "conv_id": conv_id,
                        "status": status,
                        "probes_passed": probes_passed,
                    },
                ),
                conv_id=conv_id,
            )

        await self._op(fn)


def _action_dict(row: DeletionActionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "resource_type": row.resource_type,
        "resource_id": row.resource_id,
        "action": row.action,
        "status": row.status,
        "evidence_ref": row.evidence_ref,
        "error_code": row.error_code,
        "attempt": row.attempt,
    }


def _request_dict(req: DeletionRequestRow, actions: list[DeletionActionRow]) -> dict[str, Any]:
    return {
        "deletion_id": req.id,
        "conv_id": req.conv_id,
        "requested_by": req.requested_by,
        "root_resource_refs": list(req.root_resource_refs),
        "subject_ids": list(req.subject_ids),
        "scope": req.scope,
        "reason": req.reason,
        "status": req.status,
        "epoch_before": req.epoch_before,
        "epoch_after": req.epoch_after,
        "created_at": req.created_at.isoformat() if req.created_at else None,
        "completed_at": req.completed_at.isoformat() if req.completed_at else None,
        "actions": [_action_dict(a) for a in actions],
    }


# Process-wide singleton.
DELETIONS = DeletionService()