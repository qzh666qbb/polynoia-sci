"""U1 Authorized MemoryProjection tests (系统总体设计 §10.2, §10.5-10.6).

These lock the three U1 exit conditions that live in the projection layer:
* recall and the Context Composer consume ONE authorized projection (同口径);
* monotonic narrowing R_M ⊆ R_P (§10.5);
* any fingerprint change (policy/grant/role/deletion/membership/delegation/
  purpose/schema) marks the projection stale (§10.6).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from polynoia.governance.principals import agent_principal
from polynoia.governance.projection import (
    ProjectionFingerprint,
    build_memory_projection,
    narrows,
    projection_is_stale,
)
from polynoia.governance.types import (
    Action,
    ClaimStatus,
    Grant,
    MemoryClaim,
    Role,
    ScopeType,
    Sensitivity,
)

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=UTC)


def _claim(cid: str, **kw) -> MemoryClaim:
    base = dict(
        id=cid,
        conv_id="conv1",
        owner_principal_id="principal_agent_a",
        sensitivity=Sensitivity.INTERNAL,
        status=ClaimStatus.ACTIVE,
    )
    base.update(kw)
    return MemoryClaim(**base)


def _member(pid: str, conv_id: str = "conv1") -> Role:
    return Role(
        principal_id=pid,
        scope_type=ScopeType.CONVERSATION,
        scope_id=conv_id,
        role="member",
    )


# ── Filtering: only allow / redact survive ────────────────────────────


def test_projection_keeps_only_authorized_claims() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2"), _claim("c3")]
    # b is a conv member → may read/use all three; no grant needed.
    proj = build_memory_projection(
        p, claims, purpose="work", as_of=NOW, roles=[_member(p.id)]
    )
    assert set(proj.visible_claim_ids) == {"c1", "c2", "c3"}


def test_projection_drops_non_member_claims() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2")]
    # No membership, no grant → default deny → nothing visible.
    proj = build_memory_projection(p, claims, purpose="work", as_of=NOW)
    assert proj.visible_claim_ids == []


def test_projection_drops_deleted_and_revoked() -> None:
    p = agent_principal("b")
    claims = [
        _claim("live"),
        _claim("gone", status=ClaimStatus.DELETED),
        _claim("revoked", status=ClaimStatus.REVOKED),
    ]
    proj = build_memory_projection(
        p, claims, purpose="work", as_of=NOW, roles=[_member(p.id)]
    )
    assert proj.visible_claim_ids == ["live"]


def test_projection_honors_deletion_tombstone() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2")]
    proj = build_memory_projection(
        p,
        claims,
        purpose="work",
        as_of=NOW,
        roles=[_member(p.id)],
        deletion_tombstones={"c2"},
    )
    assert proj.visible_claim_ids == ["c1"]


def test_redacted_claim_carries_field_mask() -> None:
    p = agent_principal("b")
    claim = _claim("c1")
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id="c1",
        actions=[Action.USE],
        field_mask=["content"],
    )
    proj = build_memory_projection(
        p, [claim], purpose="work", as_of=NOW, grants=[grant]
    )
    assert proj.visible_claim_ids == ["c1"]
    assert proj.redaction_masks == {"c1": ["content"]}


# ── 同口径: same inputs → identical projection (recall == Composer) ────


def test_same_inputs_yield_identical_hash() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2")]
    roles = [_member(p.id)]
    a = build_memory_projection(p, claims, purpose="work", as_of=NOW, roles=roles)
    b = build_memory_projection(p, claims, purpose="work", as_of=NOW, roles=roles)
    assert a.projection_hash == b.projection_hash
    assert a.visible_claim_ids == b.visible_claim_ids


def test_hash_is_order_independent() -> None:
    p = agent_principal("b")
    roles = [_member(p.id)]
    a = build_memory_projection(
        p, [_claim("c1"), _claim("c2")], purpose="work", as_of=NOW, roles=roles
    )
    b = build_memory_projection(
        p, [_claim("c2"), _claim("c1")], purpose="work", as_of=NOW, roles=roles
    )
    assert a.projection_hash == b.projection_hash


# ── Monotonic narrowing (§10.5) ───────────────────────────────────────


def test_narrows_subset_holds() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2")]
    proj = build_memory_projection(
        p, claims, purpose="work", as_of=NOW, roles=[_member(p.id)]
    )
    upstream = {"c1", "c2", "c3"}  # policy-authorized superset
    assert narrows(upstream, proj)


def test_narrows_detects_expansion() -> None:
    p = agent_principal("b")
    claims = [_claim("c1"), _claim("c2")]
    proj = build_memory_projection(
        p, claims, purpose="work", as_of=NOW, roles=[_member(p.id)]
    )
    upstream = {"c1"}  # missing c2 → projection would expand → violation
    assert not narrows(upstream, proj)


# ── Staleness (§10.6) ─────────────────────────────────────────────────


def test_projection_not_stale_with_same_fingerprint() -> None:
    p = agent_principal("b")
    fp = ProjectionFingerprint(purpose="work")
    proj = build_memory_projection(
        p, [_claim("c1")], purpose="work", as_of=NOW, roles=[_member(p.id)], fingerprint=fp
    )
    assert not projection_is_stale(proj, ProjectionFingerprint(purpose="work"))


def test_membership_change_marks_stale() -> None:
    p = agent_principal("b")
    fp = ProjectionFingerprint(purpose="work", membership_version="1")
    proj = build_memory_projection(
        p, [_claim("c1")], purpose="work", as_of=NOW, fingerprint=fp
    )
    bumped = ProjectionFingerprint(purpose="work", membership_version="2")
    assert projection_is_stale(proj, bumped)


def test_deletion_epoch_change_marks_stale() -> None:
    p = agent_principal("b")
    fp = ProjectionFingerprint(purpose="work", deletion_epoch="1")
    proj = build_memory_projection(
        p, [_claim("c1")], purpose="work", as_of=NOW, fingerprint=fp
    )
    bumped = ProjectionFingerprint(purpose="work", deletion_epoch="2")
    assert projection_is_stale(proj, bumped)
    assert proj.deletion_epoch_snapshot_id == "1"


def test_purpose_change_marks_stale() -> None:
    p = agent_principal("b")
    fp = ProjectionFingerprint(purpose="work")
    proj = build_memory_projection(
        p, [_claim("c1")], purpose="work", as_of=NOW, fingerprint=fp
    )
    assert projection_is_stale(proj, ProjectionFingerprint(purpose="audit"))


def test_grant_version_change_marks_stale() -> None:
    p = agent_principal("b")
    fp = ProjectionFingerprint(purpose="work", grant_version="1")
    proj = build_memory_projection(
        p, [_claim("c1")], purpose="work", as_of=NOW, fingerprint=fp
    )
    assert projection_is_stale(
        proj, ProjectionFingerprint(purpose="work", grant_version="2")
    )


def test_unknown_principal_yields_empty_projection() -> None:
    claims = [_claim("c1"), _claim("c2")]
    proj = build_memory_projection(None, claims, purpose="work", as_of=NOW)
    assert proj.visible_claim_ids == []
    assert proj.principal_id == ""


def test_expired_claim_excluded() -> None:
    p = agent_principal("b")
    claims = [_claim("c1", valid_until=NOW - timedelta(days=1)), _claim("c2")]
    proj = build_memory_projection(
        p, claims, purpose="work", as_of=NOW, roles=[_member(p.id)]
    )
    assert proj.visible_claim_ids == ["c2"]