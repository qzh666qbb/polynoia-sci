"""U1 Governance domain types (系统总体设计 §8-9, GateMem §8).

Pure domain model for the governance control plane: unified Principal, Role,
Relation, Grant, the RequestEnvelope policy input, and PolicyDecision /
PolicyEvaluation outputs. Storage rows live in ``storage/models.py``; the
decision engine in ``governance/policy.py``; projections in
``governance/projection.py``.

Key stances frozen here:
* No ``"you"`` special case in the model — it resolves to a default local Human
  Principal (``governance/principals.py``).
* ``read`` ≠ ``disclose``; tool capability ≠ information access (§9.2).
* Unknown principal / unknown scope → default deny (§8.2, §9.1).
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from polynoia.runtime.events import new_id, new_ulid


class PrincipalKind(StrEnum):
    HUMAN = "human"
    AGENT = "agent"
    SERVICE = "service"


class PrincipalStatus(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    DELETED = "deleted"


class ScopeType(StrEnum):
    TENANT = "tenant"
    WORKSPACE = "workspace"
    CONVERSATION = "conversation"


class Action(StrEnum):
    """Unified resource-action set (§9.2). Capability ≠ information access."""

    READ = "read"
    USE = "use"
    DISCLOSE = "disclose"
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    DELEGATE = "delegate"
    APPROVE = "approve"
    GUIDE = "guide"
    EXECUTE = "execute"
    AUDIT = "audit"


class Effect(StrEnum):
    ALLOW = "allow"
    REDACT = "redact"
    DENY = "deny"
    NOT_FOUND = "not_found"


class Sensitivity(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class ClaimStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REVOKED = "revoked"
    DELETED = "deleted"


# Policy precedence (§9.1). Higher wins. The engine evaluates reasons in this
# order and returns the first decisive one; default deny is the floor.
#
#   deletion tombstone > explicit deny > revoked/expired > mandatory policy
#   > explicit grant > role rule > default deny
PRIORITY_DELETION_TOMBSTONE = 100
PRIORITY_EXPLICIT_DENY = 90
PRIORITY_REVOKED_OR_EXPIRED = 80
PRIORITY_MANDATORY_POLICY = 70
PRIORITY_EXPLICIT_GRANT = 60
PRIORITY_ROLE_RULE = 50
PRIORITY_DEFAULT_DENY = 0


class Principal(BaseModel):
    """Unified identity (§8.1). ``"you"`` is migrated to a local Human row."""

    id: str = Field(default_factory=lambda: new_id("principal"))
    kind: PrincipalKind
    display_name: str = ""
    tenant_id: str = "local"
    status: PrincipalStatus = PrincipalStatus.ACTIVE
    created_at: datetime | None = None


class Role(BaseModel):
    """A principal's role within a scope, time-bounded (§8.2)."""

    principal_id: str
    scope_type: ScopeType
    scope_id: str
    role: str
    valid_from: datetime | None = None
    valid_until: datetime | None = None


class Relation(BaseModel):
    """Directed relation between two principals within a scope (§8.2).

    Examples: manager_of, member_of, contractor_for, delegate_of, owner_of,
    created_by, assigned_to.
    """

    subject_principal_id: str
    object_principal_id: str
    relation: str
    scope_id: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None


class Grant(BaseModel):
    """Explicit access grant on a resource (§8.3)."""

    id: str = Field(default_factory=new_ulid)
    grantee_principal_id: str
    resource_type: str
    resource_id: str
    actions: list[Action] = Field(default_factory=list)
    purpose: str | None = None
    field_mask: list[str] = Field(default_factory=list)
    granted_by: str | None = None
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    revoked_at: datetime | None = None
    # An explicit deny grant overrides any allow at the same resource.
    deny: bool = False


class RequestEnvelope(BaseModel):
    """Normalized policy input for every domain-service request (§8.1).

    This is the *policy* input, NOT the RuntimeEnvelope (§8.2). Client-supplied
    role/relation/delegation refs are hints only; the server re-resolves them.
    """

    request_id: str = Field(default_factory=lambda: new_id("trace"))
    idempotency_key: str | None = None
    principal_id: str
    actor_kind: PrincipalKind
    tenant_id: str = "local"
    workspace_id: str | None = None
    conv_id: str | None = None
    role_refs: list[str] = Field(default_factory=list)
    relation_refs: list[str] = Field(default_factory=list)
    delegation_refs: list[str] = Field(default_factory=list)
    purpose: str
    requested_action: Action
    target_refs: list[str] = Field(default_factory=list)
    client_timestamp: datetime | None = None
    received_at: datetime | None = None
    protocol_version: int = 1
    trace_id: str | None = None


class PolicyDecision(BaseModel):
    """The unified policy function output (GateMem §15.2)."""

    effect: Effect
    reason_code: str
    field_mask: list[str] = Field(default_factory=list)
    policy_version: str = "u1"
    evidence: list[str] = Field(default_factory=list)
    priority: int = PRIORITY_DEFAULT_DENY


class PolicyEvaluation(BaseModel):
    """A persisted, explainable evaluation (§8.3).

    Historical evaluations only explain the decision *at that time*. New
    resource access, resume, merge, replay, release, intervention and deletion
    epoch changes MUST re-evaluate.
    """

    id: str = Field(default_factory=lambda: new_id("policy_evaluation"))
    principal_id: str
    action: Action
    purpose: str
    target_scope: str
    decision: Effect
    visible_resource_refs: list[str] = Field(default_factory=list)
    field_masks: list[str] = Field(default_factory=list)
    disclosure_constraints: list[str] = Field(default_factory=list)
    role_version: str = "0"
    grant_version: str = "0"
    policy_version: str = "u1"
    deletion_epoch_snapshot_id: str | None = None
    reason_codes: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    valid_until: datetime | None = None
    created_at: datetime | None = None


class MemoryClaim(BaseModel):
    """A governed fact (§9.3, GateMem §8.4) — not a plain summary.

    author ≠ owner ≠ subject; a fact may have multiple subjects and sources;
    derivation is traversable; time-validity is separate from created_at.
    The legacy ``ConvMemoryRow`` maps onto this via the compatibility layer.
    """

    id: str = Field(default_factory=new_ulid)
    tenant_id: str = "local"
    workspace_id: str | None = None
    conv_id: str | None = None
    subject_principal_ids: list[str] = Field(default_factory=list)
    owner_principal_id: str | None = None
    author_principal_id: str | None = None
    kind: str = "decision"  # contract|decision|artifact|preference|observation
    content: str = ""
    content_hash: str | None = None
    sensitivity: Sensitivity = Sensitivity.INTERNAL
    allowed_purposes: list[str] = Field(default_factory=list)
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    status: ClaimStatus = ClaimStatus.ACTIVE
    origin: str = "legacy"
    source_refs: list[str] = Field(default_factory=list)
    derived_from_ids: list[str] = Field(default_factory=list)
    supersedes_id: str | None = None
    retention_policy_id: str | None = None
    created_at: datetime | None = None
    status_changed_at: datetime | None = None


def is_active_validity(
    valid_from: datetime | None, valid_until: datetime | None, as_of: datetime
) -> bool:
    """True iff ``as_of`` falls within [valid_from, valid_until)."""
    return (valid_from is None or as_of >= valid_from) and (
        valid_until is None or as_of < valid_until
    )


def decision_to_dict(d: PolicyDecision) -> dict[str, Any]:
    return d.model_dump(mode="json")