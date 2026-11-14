"""U1 Policy Decision Point tests (系统总体设计 §9.1, §32.1, GateMem §16)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from polynoia.governance.policy import Resource, claim_resource, evaluate
from polynoia.governance.principals import (
    agent_principal,
    default_local_human_principal,
    resolve_principal,
)
from polynoia.governance.types import (
    Action,
    ClaimStatus,
    Effect,
    Grant,
    MemoryClaim,
    PrincipalStatus,
    Role,
    ScopeType,
    Sensitivity,
)

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=UTC)


def _claim(**kw) -> MemoryClaim:
    base = dict(
        id="claim1",
        conv_id="conv1",
        owner_principal_id="principal_agent_a",
        sensitivity=Sensitivity.INTERNAL,
        status=ClaimStatus.ACTIVE,
    )
    base.update(kw)
    return MemoryClaim(**base)


def _member_role(principal_id: str, conv_id: str = "conv1") -> Role:
    return Role(
        principal_id=principal_id,
        scope_type=ScopeType.CONVERSATION,
        scope_id=conv_id,
        role="member",
    )


# ── Default deny / unknown identity ───────────────────────────────────


def test_unknown_principal_default_deny() -> None:
    d = evaluate(None, Action.READ, claim_resource(_claim()), "work", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "unknown_principal"


def test_empty_purpose_default_deny() -> None:
    p = default_local_human_principal()
    d = evaluate(p, Action.READ, claim_resource(_claim()), "", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "empty_purpose"


def test_suspended_principal_deny() -> None:
    p = default_local_human_principal()
    p.status = PrincipalStatus.SUSPENDED
    d = evaluate(p, Action.READ, claim_resource(_claim()), "work", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "principal_not_active"


def test_no_grant_no_role_default_deny() -> None:
    p = agent_principal("b")
    d = evaluate(p, Action.READ, claim_resource(_claim()), "work", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "default_deny"


# ── Priority 1: deletion tombstone ────────────────────────────────────


def test_deletion_tombstone_beats_explicit_grant() -> None:
    p = agent_principal("a")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
    )
    d = evaluate(
        p,
        Action.READ,
        claim_resource(claim),
        "work",
        NOW,
        grants=[grant],
        deletion_tombstones={claim.id},
    )
    assert d.effect is Effect.NOT_FOUND
    assert d.reason_code == "deletion_tombstone"


def test_deleted_status_returns_not_found() -> None:
    p = agent_principal("a")
    claim = _claim(status=ClaimStatus.DELETED)
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW)
    assert d.effect is Effect.NOT_FOUND


# ── Priority 2: explicit deny ─────────────────────────────────────────


def test_explicit_deny_beats_allow_grant() -> None:
    p = agent_principal("a")
    claim = _claim()
    allow = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
    )
    deny = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
        deny=True,
    )
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW, grants=[allow, deny])
    assert d.effect is Effect.DENY
    assert d.reason_code == "explicit_deny"


# ── Priority 3: revoked / expired ─────────────────────────────────────


def test_revoked_resource_deny() -> None:
    p = agent_principal("a")
    claim = _claim(status=ClaimStatus.REVOKED)
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "resource_revoked"


def test_expired_resource_deny() -> None:
    p = agent_principal("a")
    claim = _claim(valid_until=NOW - timedelta(days=1))
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW)
    assert d.effect is Effect.DENY
    assert d.reason_code == "resource_expired"


def test_revoked_grant_not_honored() -> None:
    p = agent_principal("b")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
        revoked_at=NOW - timedelta(hours=1),
    )
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW, grants=[grant])
    assert d.effect is Effect.DENY


# ── Priority 4: mandatory policy ──────────────────────────────────────


def test_mandatory_deny_beats_grant() -> None:
    p = agent_principal("a")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
    )
    d = evaluate(
        p, Action.READ, claim_resource(claim), "work", NOW, grants=[grant], mandatory_deny=True
    )
    assert d.effect is Effect.DENY
    assert d.reason_code == "mandatory_policy"


# ── Priority 5: explicit grant + purpose + field mask ─────────────────


def test_explicit_grant_allow() -> None:
    p = agent_principal("b")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
    )
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW, grants=[grant])
    assert d.effect is Effect.ALLOW
    assert d.reason_code == "explicit_grant"


def test_grant_purpose_mismatch_deny() -> None:
    p = agent_principal("b")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
        purpose="audit",
    )
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW, grants=[grant])
    assert d.effect is Effect.DENY


def test_field_mask_yields_redact() -> None:
    p = agent_principal("b")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
        field_mask=["content"],
    )
    d = evaluate(p, Action.READ, claim_resource(claim), "work", NOW, grants=[grant])
    assert d.effect is Effect.REDACT
    assert d.field_mask == ["content"]


def test_read_grant_does_not_imply_disclose() -> None:
    """§9.2: 能 read 不等于能 disclose."""
    p = agent_principal("b")
    claim = _claim()
    grant = Grant(
        grantee_principal_id=p.id,
        resource_type="memory_claim",
        resource_id=claim.id,
        actions=[Action.READ],
    )
    d = evaluate(p, Action.DISCLOSE, claim_resource(claim), "work", NOW, grants=[grant])
    assert d.effect is Effect.DENY


# ── Priority 6: role rules ────────────────────────────────────────────


def test_owner_rule_allow() -> None:
    p = agent_principal("a")  # owner of claim1
    d = evaluate(p, Action.DISCLOSE, claim_resource(_claim()), "work", NOW)
    assert d.effect is Effect.ALLOW
    assert d.reason_code == "owner_rule"


def test_conv_member_read_allow() -> None:
    p = agent_principal("b")
    d = evaluate(
        p, Action.READ, claim_resource(_claim()), "work", NOW, roles=[_member_role(p.id)]
    )
    assert d.effect is Effect.ALLOW
    assert d.reason_code == "conv_member_rule"


def test_conv_member_cannot_disclose() -> None:
    p = agent_principal("b")
    d = evaluate(
        p, Action.DISCLOSE, claim_resource(_claim()), "work", NOW, roles=[_member_role(p.id)]
    )
    assert d.effect is Effect.DENY


def test_non_member_cannot_read_sibling_conv() -> None:
    """INV-01: a workspace peer without conv membership cannot read content."""
    p = agent_principal("b")
    # role in a DIFFERENT conv, not conv1
    role = Role(
        principal_id=p.id,
        scope_type=ScopeType.CONVERSATION,
        scope_id="conv2",
        role="member",
    )
    d = evaluate(p, Action.READ, claim_resource(_claim()), "work", NOW, roles=[role])
    assert d.effect is Effect.DENY


def test_expired_role_not_honored() -> None:
    p = agent_principal("b")
    role = Role(
        principal_id=p.id,
        scope_type=ScopeType.CONVERSATION,
        scope_id="conv1",
        role="member",
        valid_until=NOW - timedelta(days=1),
    )
    d = evaluate(p, Action.READ, claim_resource(_claim()), "work", NOW, roles=[role])
    assert d.effect is Effect.DENY


def test_workspace_git_metadata_readable_by_member() -> None:
    p = agent_principal("b")
    res = Resource(
        resource_type="git_commit",
        resource_id="sha1",
        workspace_id="ws1",
    )
    role = Role(
        principal_id=p.id,
        scope_type=ScopeType.WORKSPACE,
        scope_id="ws1",
        role="member",
    )
    d = evaluate(p, Action.READ, res, "work", NOW, roles=[role])
    assert d.effect is Effect.ALLOW
    assert d.reason_code == "workspace_git_rule"


# ── Principal resolution ──────────────────────────────────────────────


def test_you_resolves_to_local_human() -> None:
    p = resolve_principal("you")
    assert p is not None
    assert p.id == "principal_local_you"
    assert p.kind.value == "human"


def test_unknown_agent_default_deny_resolution() -> None:
    assert resolve_principal("ghost", known_agent_ids={"a", "b"}) is None


def test_agent_resolution_deterministic() -> None:
    p1 = resolve_principal("a", known_agent_ids={"a"})
    p2 = resolve_principal("a", known_agent_ids={"a"})
    assert p1 is not None and p2 is not None
    assert p1.id == p2.id == "principal_agent_a"