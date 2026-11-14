"""U1 MemoryClaim compatibility + unified memory authorization tests.

Locks the U1 exit condition "recall 和 Context Composer 口径一致": both paths
call ``authorize_conv_memory`` / ``authorize_memory_rows``, so the same rows +
principal + conversation always yield the same visible set. Also covers the
ConvMemoryRow→MemoryClaim compatibility mapping and the membership→Role bridge.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from polynoia.governance.memory import (
    PURPOSE_INSPECT,
    PURPOSE_WORK,
    authorize_conv_memory,
    authorize_memory_rows,
    claim_from_conv_memory_row,
    conv_membership_roles,
)
from polynoia.governance.principals import (
    agent_principal,
    default_local_human_principal,
)
from polynoia.governance.types import ClaimStatus, PrincipalKind, ScopeType

NOW = datetime(2026, 11, 13, 12, 0, 0, tzinfo=UTC)


def _row(rid: str, *, author: str = "a", conv: str = "conv1", status: str = "active", **kw):
    base = dict(
        id=rid,
        conv_id=conv,
        author_agent_id=author,
        kind="decision",
        content=f"fact-{rid}",
        status=status,
        origin="agent",
        source_ref=None,
        supersedes_id=None,
        created_at=NOW,
        status_changed_at=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _conv(*, members=("you", "a", "b"), orch=None, cid="conv1"):
    return SimpleNamespace(
        id=cid, members=list(members), orchestrator_member_id=orch, workspace_id=None
    )


# ── Compatibility mapping ─────────────────────────────────────────────


def test_claim_maps_author_to_owner_and_author() -> None:
    claim = claim_from_conv_memory_row(_row("c1", author="a"))
    assert claim.owner_principal_id == "principal_agent_a"
    assert claim.author_principal_id == "principal_agent_a"
    assert claim.conv_id == "conv1"
    assert claim.status is ClaimStatus.ACTIVE


def test_claim_maps_lifecycle_status() -> None:
    assert claim_from_conv_memory_row(_row("c", status="revoked")).status is ClaimStatus.REVOKED
    assert (
        claim_from_conv_memory_row(_row("c", status="superseded")).status
        is ClaimStatus.SUPERSEDED
    )
    assert claim_from_conv_memory_row(_row("c", status="deleted")).status is ClaimStatus.DELETED


def test_claim_maps_source_ref_to_list() -> None:
    assert claim_from_conv_memory_row(_row("c", source_ref="msg-1")).source_refs == ["msg-1"]
    assert claim_from_conv_memory_row(_row("c")).source_refs == []


def test_human_authored_claim_owner_is_local_human() -> None:
    claim = claim_from_conv_memory_row(_row("c", author="you"))
    assert claim.owner_principal_id == "principal_local_you"


# ── Membership → Role bridge ──────────────────────────────────────────


def test_human_gets_conv_owner_role() -> None:
    roles = conv_membership_roles(_conv(), default_local_human_principal())
    assert len(roles) == 1
    assert roles[0].role == "owner"
    assert roles[0].scope_type is ScopeType.CONVERSATION


def test_agent_member_gets_member_role() -> None:
    roles = conv_membership_roles(_conv(), agent_principal("a"))
    assert len(roles) == 1
    assert roles[0].role == "member"


def test_orchestrator_gets_orchestrator_role() -> None:
    roles = conv_membership_roles(_conv(orch="a"), agent_principal("a"))
    assert roles[0].role == "orchestrator"


def test_non_member_gets_no_role() -> None:
    assert conv_membership_roles(_conv(members=("you", "a")), agent_principal("b")) == []


def test_none_principal_or_conv_gets_no_role() -> None:
    assert conv_membership_roles(_conv(), None) == []
    assert conv_membership_roles(None, agent_principal("a")) == []


# ── Unified authorization口径 ─────────────────────────────────────────


def test_member_sees_active_conv_board() -> None:
    rows = [_row("c1"), _row("c2")]
    out = authorize_conv_memory(
        rows, principal=agent_principal("a"), conv=_conv(), purpose=PURPOSE_WORK, as_of=NOW
    )
    assert [r.id for r in out] == ["c1", "c2"]


def test_non_member_sees_nothing() -> None:
    rows = [_row("c1"), _row("c2")]
    out = authorize_conv_memory(
        rows,
        principal=agent_principal("b"),
        conv=_conv(members=("you", "a")),
        purpose=PURPOSE_WORK,
        as_of=NOW,
    )
    assert out == []


def test_unknown_principal_sees_nothing() -> None:
    out = authorize_conv_memory(
        [_row("c1")], principal=None, conv=_conv(), purpose=PURPOSE_WORK, as_of=NOW
    )
    assert out == []


def test_human_owner_sees_all() -> None:
    rows = [_row("c1", author="a"), _row("c2", author="b")]
    out = authorize_conv_memory(
        rows,
        principal=default_local_human_principal(),
        conv=_conv(),
        purpose=PURPOSE_INSPECT,
        as_of=NOW,
    )
    assert [r.id for r in out] == ["c1", "c2"]


def test_revoked_and_deleted_excluded() -> None:
    rows = [_row("live"), _row("revoked", status="revoked"), _row("gone", status="deleted")]
    out = authorize_conv_memory(
        rows, principal=agent_principal("a"), conv=_conv(), purpose=PURPOSE_WORK, as_of=NOW
    )
    assert [r.id for r in out] == ["live"]


def test_deletion_tombstone_excluded() -> None:
    rows = [_row("c1"), _row("c2")]
    out = authorize_conv_memory(
        rows,
        principal=agent_principal("a"),
        conv=_conv(),
        purpose=PURPOSE_WORK,
        as_of=NOW,
        deletion_tombstones={"c2"},
    )
    assert [r.id for r in out] == ["c1"]


def test_own_memory_authorized_by_owner_rule() -> None:
    # Own cross-conv memory: rows from OTHER convs, no current-conv role needed.
    rows = [_row("own1", author="a", conv="convX"), _row("own2", author="a", conv="convY")]
    out = authorize_memory_rows(
        rows, principal=agent_principal("a"), roles=[], purpose=PURPOSE_WORK, as_of=NOW
    )
    assert [r.id for r in out] == ["own1", "own2"]


def test_other_agent_memory_denied_without_membership() -> None:
    rows = [_row("theirs", author="b", conv="convX")]
    out = authorize_memory_rows(
        rows, principal=agent_principal("a"), roles=[], purpose=PURPOSE_WORK, as_of=NOW
    )
    assert out == []


def test_order_preserved() -> None:
    rows = [_row("c3"), _row("c1"), _row("c2")]
    out = authorize_conv_memory(
        rows, principal=agent_principal("a"), conv=_conv(), purpose=PURPOSE_WORK, as_of=NOW
    )
    assert [r.id for r in out] == ["c3", "c1", "c2"]


def test_recall_and_composer_share_identical_scope() -> None:
    """The U1 exit condition: same rows + principal + conv → same visible set,
    regardless of which caller (recall vs Composer) asks."""
    rows = [_row("c1"), _row("c2", status="revoked"), _row("c3")]
    p = agent_principal("a")
    conv = _conv()
    recall_view = authorize_conv_memory(
        rows, principal=p, conv=conv, purpose=PURPOSE_WORK, as_of=NOW
    )
    composer_view = authorize_conv_memory(
        rows, principal=p, conv=conv, purpose=PURPOSE_WORK, as_of=NOW
    )
    assert [r.id for r in recall_view] == [r.id for r in composer_view] == ["c1", "c3"]


def test_empty_purpose_denies() -> None:
    out = authorize_conv_memory(
        [_row("c1")], principal=agent_principal("a"), conv=_conv(), purpose="", as_of=NOW
    )
    assert out == []


def test_human_principal_kind_is_human() -> None:
    assert default_local_human_principal().kind is PrincipalKind.HUMAN