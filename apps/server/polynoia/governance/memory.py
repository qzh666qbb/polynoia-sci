"""U1 MemoryClaim compatibility + the single memory authorization口径.

Bridges the legacy ``ConvMemoryRow`` ledger onto the governed ``MemoryClaim``
model (系统总体设计 §9.3, GateMem §8.4) and exposes ONE authorization function
that both ``recall`` and the Context Composer call (§15.2: recall 和 Context
Composer 必须都调用 evaluate). No module re-implements membership checks —
conversation membership is projected into governance Roles here exactly once.

The old ledger stays authoritative; no new table is required for U1 (GateMem
§8.4 兼容旧表, 不立即删除旧 API). Principals/roles are derived from existing
agent + conversation structure for the local single-user deployment (§17.3).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from polynoia.governance.policy import claim_resource, evaluate
from polynoia.governance.principals import (
    DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    resolve_principal,
)
from polynoia.governance.types import (
    Action,
    ClaimStatus,
    Effect,
    Grant,
    MemoryClaim,
    Principal,
    Role,
    ScopeType,
    Sensitivity,
)

# Controlled purposes (§8.2). Legacy claims carry no allowed_purposes restriction
# (empty == any), so these only need to be non-empty to pass the purpose gate.
PURPOSE_WORK = "work"  # agent working context / mid-task recall
PURPOSE_INSPECT = "inspect"  # user-facing Memory Inspector

_AGENT_PREFIX = "principal_agent_"

_LEGACY_STATUS = {
    "active": ClaimStatus.ACTIVE,
    "superseded": ClaimStatus.SUPERSEDED,
    "revoked": ClaimStatus.REVOKED,
    "deleted": ClaimStatus.DELETED,
}


def claim_from_conv_memory_row(row: Any) -> MemoryClaim:
    """Compatibility layer: legacy ``ConvMemoryRow`` → governed ``MemoryClaim``.

    author == owner (the recorder owns its fact); legacy rows have no explicit
    subjects, so ``subject_principal_ids`` is empty. Sensitivity defaults to
    internal; ``allowed_purposes`` empty == any purpose. Lifecycle status maps
    1:1 so revoked/superseded/deleted rows are governed, not silently shown.
    """
    author = resolve_principal(row.author_agent_id)
    owner_id = author.id if author else None
    status = _LEGACY_STATUS.get(row.status, ClaimStatus.ACTIVE)
    evidence = getattr(row, "evidence", None) or {}
    source_refs = ([row.source_ref] if row.source_ref else []) + [
        str(p) for p in (evidence.get("evidence_paths") or [])
    ]
    return MemoryClaim(
        id=row.id,
        conv_id=row.conv_id,
        owner_principal_id=owner_id,
        author_principal_id=owner_id,
        kind=row.kind,
        content=row.content,
        sensitivity=Sensitivity.INTERNAL,
        status=status,
        origin=row.origin,
        source_refs=source_refs,
        supersedes_id=row.supersedes_id,
        created_at=row.created_at,
        status_changed_at=row.status_changed_at,
    )


def conv_membership_roles(conv: Any, principal: Principal | None) -> list[Role]:
    """Project conversation structure into governance Roles for ``principal``.

    * local human → CONVERSATION owner. The local single-user owns every local
      conv (§17.3); this is a real Principal holding a real role, NOT a ``"you"``
      special case inside the engine.
    * agent member → CONVERSATION member (``orchestrator`` when designated).
    * non-member / unknown → no role → the engine default-denies.
    """
    if conv is None or principal is None:
        return []
    conv_id = getattr(conv, "id", None)
    if conv_id is None:
        return []
    if principal.id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID:
        return [
            Role(
                principal_id=principal.id,
                scope_type=ScopeType.CONVERSATION,
                scope_id=conv_id,
                role="owner",
            )
        ]
    if not principal.id.startswith(_AGENT_PREFIX):
        return []
    agent_id = principal.id[len(_AGENT_PREFIX) :]
    members = getattr(conv, "members", None) or []
    if agent_id not in members:
        return []
    role = (
        "orchestrator"
        if getattr(conv, "orchestrator_member_id", None) == agent_id
        else "member"
    )
    return [
        Role(
            principal_id=principal.id,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv_id,
            role=role,
        )
    ]


def authorize_memory_rows(
    rows: list[Any],
    *,
    principal: Principal | None,
    roles: list[Role] | None = None,
    purpose: str,
    as_of: datetime,
    action: Action = Action.USE,
    grants: list[Grant] | None = None,
    deletion_tombstones: set[str] | None = None,
) -> list[Any]:
    """The single memory authorization口径: keep only allow/redact rows.

    Input order is preserved (callers rely on the established chronological /
    priority rendering). ``deny`` / ``not_found`` rows are dropped. This is the
    function BOTH recall and the Composer call so retrieval and automatic
    injection can never diverge (§15.2).
    """
    visible: list[Any] = []
    for row in rows:
        claim = claim_from_conv_memory_row(row)
        decision = evaluate(
            principal,
            action,
            claim_resource(claim),
            purpose,
            as_of,
            grants=grants,
            roles=roles,
            deletion_tombstones=deletion_tombstones,
        )
        if decision.effect in (Effect.ALLOW, Effect.REDACT):
            visible.append(row)
    return visible


def authorize_conv_memory(
    rows: list[Any],
    *,
    principal: Principal | None,
    conv: Any,
    purpose: str,
    as_of: datetime,
    action: Action = Action.USE,
    grants: list[Grant] | None = None,
    deletion_tombstones: set[str] | None = None,
) -> list[Any]:
    """Authorize conv-scoped memory for ``principal`` using conv membership.

    Convenience wrapper: derives the principal's conversation Roles from
    ``conv`` then runs the unified口径. Used for the shared conv board.
    """
    roles = conv_membership_roles(conv, principal)
    return authorize_memory_rows(
        rows,
        principal=principal,
        roles=roles,
        purpose=purpose,
        as_of=as_of,
        action=action,
        grants=grants,
        deletion_tombstones=deletion_tombstones,
    )