"""U1 Authorized MemoryProjection (系统总体设计 §10.2, §10.5-10.6).

Builds the authorized memory projection by running EVERY candidate claim through
the unified :func:`polynoia.governance.policy.evaluate`. This is what makes
``recall`` and the Context Composer share one口径: both consume this projection
instead of re-filtering raw rows.

Invariants:
* Monotonic narrowing (§10.5): the projection's visible set is a subset of the
  policy-authorized set — it never expands upstream resources.
* Staleness (§10.6): any change to policy/grant/role/deletion-epoch/membership/
  delegation/purpose/schema invalidates the projection.
"""

from __future__ import annotations

import hashlib
from datetime import datetime

from pydantic import BaseModel, Field

from polynoia.governance.policy import claim_resource, evaluate
from polynoia.governance.types import (
    Action,
    Effect,
    Grant,
    MemoryClaim,
    Principal,
    Role,
)
from polynoia.runtime.events import canonical_json, new_id


class ProjectionFingerprint(BaseModel):
    """The staleness inputs (§10.6). Any difference → projection is stale."""

    policy_version: str = "u1"
    grant_version: str = "0"
    role_version: str = "0"
    deletion_epoch: str = "0"
    membership_version: str = "0"
    delegation_version: str = "0"
    purpose: str = ""
    schema_version: int = 1


class MemoryProjection(BaseModel):
    """Authorized memory projection (§10.2)."""

    id: str = Field(default_factory=lambda: new_id("projection"))
    principal_id: str
    purpose: str
    target_scope: str
    policy_evaluation_id: str | None = None
    deletion_epoch_snapshot_id: str | None = None
    visible_claim_ids: list[str] = Field(default_factory=list)
    redaction_masks: dict[str, list[str]] = Field(default_factory=dict)
    source_manifest: list[str] = Field(default_factory=list)
    projection_hash: str = ""
    schema_version: int = 1
    fingerprint: ProjectionFingerprint = Field(default_factory=ProjectionFingerprint)
    created_at: datetime | None = None
    expires_at: datetime | None = None


def _compute_hash(visible_claim_ids: list[str], redaction_masks: dict[str, list[str]]) -> str:
    blob = canonical_json(
        {"visible": sorted(visible_claim_ids), "masks": redaction_masks}
    )
    return f"sha256:{hashlib.sha256(blob.encode('utf-8')).hexdigest()}"


def build_memory_projection(
    principal: Principal | None,
    claims: list[MemoryClaim],
    *,
    purpose: str,
    as_of: datetime,
    target_scope: str = "conversation",
    grants: list[Grant] | None = None,
    roles: list[Role] | None = None,
    deletion_tombstones: set[str] | None = None,
    fingerprint: ProjectionFingerprint | None = None,
    action: Action = Action.USE,
    expires_at: datetime | None = None,
) -> MemoryProjection:
    """Filter ``claims`` through the unified policy into an authorized projection.

    Only ``allow`` / ``redact`` claims become visible; ``deny`` / ``not_found``
    are dropped. Redacted claims carry their field mask. The visible set is a
    subset of the policy-authorized set (monotonic narrowing).
    """
    fp = fingerprint or ProjectionFingerprint(purpose=purpose)
    visible: list[str] = []
    masks: dict[str, list[str]] = {}
    manifest: list[str] = []
    for claim in claims:
        decision = evaluate(
            principal,
            action,
            claim_resource(claim),
            purpose,
            as_of,
            grants=grants,
            roles=roles,
            deletion_tombstones=deletion_tombstones,
            policy_version=fp.policy_version,
        )
        if decision.effect in (Effect.ALLOW, Effect.REDACT):
            visible.append(claim.id)
            manifest.append(claim.id)
            if decision.effect == Effect.REDACT and decision.field_mask:
                masks[claim.id] = list(decision.field_mask)

    return MemoryProjection(
        principal_id=principal.id if principal else "",
        purpose=purpose,
        target_scope=target_scope,
        deletion_epoch_snapshot_id=fp.deletion_epoch,
        visible_claim_ids=visible,
        redaction_masks=masks,
        source_manifest=manifest,
        projection_hash=_compute_hash(visible, masks),
        schema_version=fp.schema_version,
        fingerprint=fp,
        created_at=as_of,
        expires_at=expires_at,
    )


def projection_is_stale(
    projection: MemoryProjection, current: ProjectionFingerprint
) -> bool:
    """True iff any staleness input (§10.6) changed since the projection."""
    return projection.fingerprint != current


def narrows(upstream_ids: set[str], projection: MemoryProjection) -> bool:
    """Monotonic-narrowing check (§10.5): visible ⊆ upstream authorized set."""
    return set(projection.visible_claim_ids).issubset(upstream_ids)