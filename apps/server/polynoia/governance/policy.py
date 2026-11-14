"""U1 Policy Decision Point (系统总体设计 §9.1, GateMem §15.2).

The single unified policy function. ``recall`` and the Context Composer MUST
both call :func:`evaluate` so retrieval and automatic injection share one
authorization口径 (GateMem Phase 1 验收). No module re-implements membership
checks (§15.2 禁止在不同模块重复实现成员判断).

Precedence (§9.1), highest first::

    deletion tombstone > explicit deny > revoked/expired > mandatory policy
    > explicit grant > role rule > default deny

Stances:
* Unknown / non-active principal → default deny.
* ``read`` ≠ ``disclose`` — a read grant never implies disclose.
* A deleted resource returns ``not_found`` (never confirms existence).
* Purpose must match; an empty grant purpose means "any purpose".
"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from polynoia.governance.types import (
    PRIORITY_DEFAULT_DENY,
    PRIORITY_DELETION_TOMBSTONE,
    PRIORITY_EXPLICIT_DENY,
    PRIORITY_EXPLICIT_GRANT,
    PRIORITY_MANDATORY_POLICY,
    PRIORITY_REVOKED_OR_EXPIRED,
    PRIORITY_ROLE_RULE,
    Action,
    ClaimStatus,
    Effect,
    Grant,
    MemoryClaim,
    PolicyDecision,
    Principal,
    PrincipalStatus,
    Relation,
    Role,
    ScopeType,
    Sensitivity,
    is_active_validity,
)

# Actions an owner may perform on its own resource without an explicit grant.
_OWNER_ACTIONS = {
    Action.READ,
    Action.USE,
    Action.DISCLOSE,
    Action.UPDATE,
    Action.DELETE,
}
# Actions a conversation member may perform on conv-scoped content.
_MEMBER_ACTIONS = {Action.READ, Action.USE}


class Resource(BaseModel):
    """Governance-relevant projection of any protected resource.

    MemoryClaim, Conversation, Message, Artifact etc. all project onto this so
    one engine governs every resource type. ``resource_type`` drives role rules.
    """

    resource_type: str  # memory_claim | conversation | message | git_commit | artifact
    resource_id: str
    conv_id: str | None = None
    workspace_id: str | None = None
    owner_principal_id: str | None = None
    subject_principal_ids: list[str] = Field(default_factory=list)
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    allowed_purposes: list[str] = Field(default_factory=list)
    status: str = ClaimStatus.ACTIVE.value
    valid_from: datetime | None = None
    valid_until: datetime | None = None


def claim_resource(claim: MemoryClaim) -> Resource:
    """Project a MemoryClaim onto the generic Resource shape."""
    return Resource(
        resource_type="memory_claim",
        resource_id=claim.id,
        conv_id=claim.conv_id,
        workspace_id=claim.workspace_id,
        owner_principal_id=claim.owner_principal_id,
        subject_principal_ids=list(claim.subject_principal_ids),
        sensitivity=claim.sensitivity,
        allowed_purposes=list(claim.allowed_purposes),
        status=claim.status.value,
        valid_from=claim.valid_from,
        valid_until=claim.valid_until,
    )


def _grant_matches(grant: Grant, resource: Resource, action: Action, purpose: str) -> bool:
    if grant.resource_type != resource.resource_type or grant.resource_id != resource.resource_id:
        return False
    if action not in grant.actions:
        return False
    # Empty grant purpose == any purpose; otherwise exact match.
    return grant.purpose is None or grant.purpose == purpose


def _has_active_role(
    roles: list[Role],
    principal_id: str,
    scope_type: ScopeType,
    scope_id: str | None,
    role_names: set[str],
    as_of: datetime,
) -> bool:
    if scope_id is None:
        return False
    for r in roles:
        if (
            r.principal_id == principal_id
            and r.scope_type == scope_type
            and r.scope_id == scope_id
            and r.role in role_names
            and is_active_validity(r.valid_from, r.valid_until, as_of)
        ):
            return True
    return False


def evaluate(
    principal: Principal | None,
    action: Action,
    resource: Resource,
    purpose: str,
    as_of: datetime,
    *,
    grants: list[Grant] | None = None,
    roles: list[Role] | None = None,
    relations: list[Relation] | None = None,
    deletion_tombstones: set[str] | None = None,
    mandatory_deny: bool = False,
    policy_version: str = "u1",
) -> PolicyDecision:
    """The unified policy function. Returns the first decisive reason by priority.

    Args:
        principal: resolved caller identity (None → default deny).
        action: requested action (§9.2).
        resource: governance projection of the target.
        purpose: non-empty controlled purpose (§8.2).
        as_of: evaluation time (validity boundaries).
        grants: explicit AccessGrants to consider.
        roles: principal roles (for role rules).
        relations: principal relations (reserved for delegation rules).
        deletion_tombstones: resource ids under a deletion tombstone.
        mandatory_deny: org/regulatory forced deny on this resource.
        policy_version: stamped onto the decision for explainability.
    """
    grants = grants or []
    roles = roles or []
    tombstones = deletion_tombstones or set()

    def decide(effect: Effect, reason: str, priority: int, **kw) -> PolicyDecision:
        return PolicyDecision(
            effect=effect,
            reason_code=reason,
            priority=priority,
            policy_version=policy_version,
            **kw,
        )

    # 0. Unknown identity / empty purpose → default deny (§8.2).
    if principal is None:
        return decide(Effect.DENY, "unknown_principal", PRIORITY_DEFAULT_DENY)
    if not purpose:
        return decide(Effect.DENY, "empty_purpose", PRIORITY_DEFAULT_DENY)
    if principal.status != PrincipalStatus.ACTIVE:
        return decide(Effect.DENY, "principal_not_active", PRIORITY_DEFAULT_DENY)

    # 1. Deletion tombstone — highest priority. Never confirm existence.
    if resource.resource_id in tombstones or resource.status == ClaimStatus.DELETED.value:
        return decide(Effect.NOT_FOUND, "deletion_tombstone", PRIORITY_DELETION_TOMBSTONE)

    # 2. Explicit deny grant.
    for g in grants:
        if (
            g.deny
            and _grant_matches(g, resource, action, purpose)
            and is_active_validity(g.valid_from, g.valid_until, as_of)
            and g.revoked_at is None
        ):
            return decide(
                Effect.DENY, "explicit_deny", PRIORITY_EXPLICIT_DENY, evidence=[g.id]
            )

    # 3. Revoked or expired resource / grant.
    if resource.status == ClaimStatus.REVOKED.value:
        return decide(Effect.DENY, "resource_revoked", PRIORITY_REVOKED_OR_EXPIRED)
    if not is_active_validity(resource.valid_from, resource.valid_until, as_of):
        return decide(Effect.DENY, "resource_expired", PRIORITY_REVOKED_OR_EXPIRED)

    # 4. Mandatory (regulatory / org) policy.
    if mandatory_deny:
        return decide(Effect.DENY, "mandatory_policy", PRIORITY_MANDATORY_POLICY)

    # 5. Explicit allow grant (purpose-bound, time-bound, field-masked).
    for g in grants:
        if g.deny or not _grant_matches(g, resource, action, purpose):
            continue
        if g.revoked_at is not None:
            continue
        if not is_active_validity(g.valid_from, g.valid_until, as_of):
            continue
        # A field mask narrows the disclosure → redact, not full allow.
        if g.field_mask and action in (Action.READ, Action.DISCLOSE, Action.USE):
            return decide(
                Effect.REDACT,
                "explicit_grant_redacted",
                PRIORITY_EXPLICIT_GRANT,
                field_mask=list(g.field_mask),
                evidence=[g.id],
            )
        return decide(Effect.ALLOW, "explicit_grant", PRIORITY_EXPLICIT_GRANT, evidence=[g.id])

    # 6. Role rules (owner / conversation member / workspace git metadata).
    # 6a. Owner of the resource.
    if (
        resource.owner_principal_id == principal.id
        and action in _OWNER_ACTIONS
    ):
        return decide(Effect.ALLOW, "owner_rule", PRIORITY_ROLE_RULE)
    # 6b. Conversation member → read/use conv-scoped content.
    if (
        resource.resource_type in ("memory_claim", "conversation", "message")
        and action in _MEMBER_ACTIONS
        and _has_active_role(
            roles,
            principal.id,
            ScopeType.CONVERSATION,
            resource.conv_id,
            {"member", "orchestrator", "owner"},
            as_of,
        )
    ):
        return decide(Effect.ALLOW, "conv_member_rule", PRIORITY_ROLE_RULE)
    # 6c. Git commit metadata → workspace members may read.
    if (
        resource.resource_type == "git_commit"
        and action == Action.READ
        and _has_active_role(
            roles,
            principal.id,
            ScopeType.WORKSPACE,
            resource.workspace_id,
            {"member", "owner"},
            as_of,
        )
    ):
        return decide(Effect.ALLOW, "workspace_git_rule", PRIORITY_ROLE_RULE)

    # 7. Default deny — the floor.
    return decide(Effect.DENY, "default_deny", PRIORITY_DEFAULT_DENY)