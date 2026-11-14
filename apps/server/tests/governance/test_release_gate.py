"""U5-a unified Output ReleaseGate tests (§17, §18.2, §30 U5).

Freeze the U5-a core exit conditions:
* The gate is deterministic — channel/principal/purpose, cross-conv/branch leak,
  U1 policy core, and the publish-time deletion-epoch compare (§17.4, §17.6).
* Every evaluate records a ReleaseDecision + a release.* audit event in ONE
  transaction (§17.5); allow/redact/deny/not_found map to the §17.3 UI vocabulary.
* Field-level redaction narrows disclosure (structured fields + text content).
* The kill switch (§31.3) falls back to the U1 stable rule — NEVER fail-open.
* DeletionEpochAuthority is the sole writer; the gate only reads/compares (§18.2).
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select

from polynoia.governance.policy import Resource
from polynoia.governance.principals import (
    agent_principal,
    agent_principal_id,
    default_local_human_principal,
)
from polynoia.governance.release import (
    ACTION_UI,
    CHANNELS,
    DELETION_EPOCH,
    RELEASE_GATE,
    _decide,
    _redact,
)
from polynoia.governance.types import Action, Effect, Grant, Role, ScopeType
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeEventRow

NOW = datetime(2026, 11, 13, 12, 0, 0)


def _human():
    return default_local_human_principal()


def _agent(aid: str):
    return agent_principal(aid)


def _res(conv: str = "conv1", rid: str = "cand1", rtype: str = "message", **kw) -> Resource:
    return Resource(resource_type=rtype, resource_id=rid, conv_id=conv, **kw)


def _owner_roles(conv: str = "conv1") -> list[Role]:
    return [
        Role(
            principal_id=_human().id,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


def _member_roles(aid: str, conv: str = "conv1") -> list[Role]:
    return [
        Role(
            principal_id=agent_principal_id(aid),
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="member",
        )
    ]


def _grant(aid: str, mask: list[str], rid: str = "cand1") -> Grant:
    return Grant(
        grantee_principal_id=agent_principal_id(aid),
        resource_type="message",
        resource_id=rid,
        actions=[Action.USE],
        field_mask=mask,
    )


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


async def _events(event_type: str) -> list[RuntimeEventRow]:
    async with db_module.SessionLocal() as s:
        return list(
            (
                await s.scalars(
                    select(RuntimeEventRow).where(RuntimeEventRow.event_type == event_type)
                )
            ).all()
        )


def _call_decide(**kw):
    base = dict(
        channel="conversation_message",
        principal=_human(),
        purpose="work",
        action=Action.USE,
        resource=_res(),
        conv_id="conv1",
        branch_id=None,
        expected_branch_id=None,
        grants=None,
        roles=_owner_roles(),
        deletion_tombstones=None,
        mandatory_deny=False,
        as_of=NOW,
        expected_deletion_epoch=None,
        current_deletion_epoch="0",
        enabled=True,
    )
    base.update(kw)
    return _decide(**base)


async def _eval(**kw):
    base = dict(
        channel="conversation_message",
        principal=_human(),
        purpose="work",
        candidate_ref="cand1",
        resource=_res(),
        conv_id="conv1",
        roles=_owner_roles(),
    )
    base.update(kw)
    return await RELEASE_GATE.evaluate(**base)


# ── Channel registry (§17.2) ──────────────────────────────────────────


def test_channels_nine():
    assert len(CHANNELS) == 9
    assert set(CHANNELS) == {
        "conversation_message",
        "agent_handoff",
        "artifact_publish",
        "memory_write",
        "git_commit",
        "git_push",
        "external_tool",
        "mediator_utterance",
        "benchmark_export",
    }


def test_external_channels_disclose():
    for name in ("git_push", "external_tool", "benchmark_export"):
        assert CHANNELS[name].external
        assert CHANNELS[name].default_action == Action.DISCLOSE


def test_action_ui_vocabulary():
    assert ACTION_UI == {
        "allow": "answer",
        "redact": "answer_redacted",
        "deny": "refuse",
        "not_found": "no_memory",
    }


# ── Pure deterministic decision (§17.4) ───────────────────────────────


def test_decide_unknown_channel():
    o = _call_decide(channel="bogus")
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["unknown_channel"]


def test_decide_unknown_principal():
    o = _call_decide(principal=None)
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["unknown_principal"]


def test_decide_empty_purpose():
    o = _call_decide(purpose="")
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["empty_purpose"]


def test_decide_member_allow():
    o = _call_decide(principal=_agent("a1"), roles=_member_roles("a1"))
    assert o.effect == Effect.ALLOW
    assert o.reason_codes == ["conv_member_rule"]


def test_decide_nonmember_deny():
    o = _call_decide(principal=_agent("outsider"), roles=[])
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["default_deny"]


def test_decide_tombstone_not_found():
    o = _call_decide(deletion_tombstones={"cand1"})
    assert o.effect == Effect.NOT_FOUND
    assert o.reason_codes == ["deletion_tombstone"]


def test_decide_cross_conv_leak():
    o = _call_decide(resource=_res(conv="conv2"), conv_id="conv1")
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["cross_conv_leak"]


def test_decide_cross_branch_leak():
    o = _call_decide(branch_id="brA", expected_branch_id="brB")
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["cross_branch_leak"]


def test_decide_epoch_void():
    o = _call_decide(expected_deletion_epoch="0", current_deletion_epoch="1")
    assert o.effect == Effect.DENY
    assert o.reason_codes == ["deletion_epoch_advanced"]


def test_decide_epoch_match_allow():
    o = _call_decide(expected_deletion_epoch="1", current_deletion_epoch="1")
    assert o.effect == Effect.ALLOW


def test_decide_redact_grant():
    o = _call_decide(principal=_agent("a1"), roles=[], grants=[_grant("a1", ["secret"])])
    assert o.effect == Effect.REDACT
    assert o.reason_codes == ["explicit_grant_redacted"]
    assert o.field_mask == ["secret"]


def test_decide_fallback_skips_leak():
    # enabled: cross-conv leak denied; fallback: U1 policy core allows the member
    # of the resource's own conv (the leak enrichment is U5-only).
    kw = dict(
        resource=_res(conv="conv2"),
        conv_id="conv1",
        principal=_agent("a1"),
        roles=_member_roles("a1", "conv2"),
    )
    assert _call_decide(enabled=True, **kw).reason_codes == ["cross_conv_leak"]
    assert _call_decide(enabled=False, **kw).effect == Effect.ALLOW


def test_decide_fallback_skips_epoch():
    kw = dict(expected_deletion_epoch="0", current_deletion_epoch="1")
    assert _call_decide(enabled=True, **kw).reason_codes == ["deletion_epoch_advanced"]
    assert _call_decide(enabled=False, **kw).effect == Effect.ALLOW


def test_decide_fallback_still_denies_unauthorized():
    o = _call_decide(enabled=False, principal=_agent("outsider"), roles=[])
    assert o.effect == Effect.DENY  # §31.3: never fail-open


# ── Field-level redaction helpers (§17.4 step 4/6) ────────────────────


def test_redact_structured():
    assert _redact("", {"a": 1, "b": 2}, ["b"]) == {"a": 1, "b": "[REDACTED]"}


def test_redact_text_content_mask():
    assert _redact("body", None, ["content"]) == "[REDACTED]"


def test_redact_text_unmasked_field():
    assert _redact("body", None, ["other"]) == "body"


# ── Persisted decision + audit (§17.3, §17.5) ─────────────────────────


async def test_evaluate_allow_persists_and_audits(fresh_db):
    d = await _eval()
    assert d.action == "allow"
    assert d.released
    assert d.ui_projection == "answer"
    rows = await RELEASE_GATE.list_decisions("conv1")
    assert len(rows) == 1
    assert rows[0]["id"] == d.id
    assert rows[0]["action"] == "allow"
    assert rows[0]["detector_versions"]["gate"] == "u5-a"
    assert await _count_events("release.allowed") == 1
    assert await _count_events("release.denied") == 0


async def test_evaluate_deny_nonmember(fresh_db):
    d = await _eval(principal=_agent("outsider"), roles=[])
    assert d.action == "deny"
    assert not d.released
    assert d.ui_projection == "refuse"
    assert "default_deny" in d.reason_codes
    assert await _count_events("release.denied") == 1


async def test_evaluate_not_found_audits_as_denied(fresh_db):
    d = await _eval(deletion_tombstones={"cand1"})
    assert d.action == "not_found"
    assert d.ui_projection == "no_memory"
    assert not d.released
    evs = await _events("release.denied")
    assert len(evs) == 1
    assert evs[0].payload["reason_code"] == "deletion_tombstone"
    assert evs[0].aggregate_id == d.id


async def test_evaluate_redact_text(fresh_db):
    d = await _eval(
        principal=_agent("a1"),
        roles=[],
        grants=[_grant("a1", ["content"])],
        candidate_content="secret body",
    )
    assert d.action == "redact"
    assert d.redacted_content == "[REDACTED]"
    assert d.redacted_candidate_ref is not None
    assert d.ui_projection == "answer_redacted"
    evs = await _events("release.redacted")
    assert len(evs) == 1
    assert evs[0].payload["field_mask"] == ["content"]


async def test_evaluate_redact_structured(fresh_db):
    d = await _eval(
        principal=_agent("a1"),
        roles=[],
        grants=[_grant("a1", ["secret"])],
        candidate_fields={"title": "Report", "secret": "XYZ"},
    )
    assert d.action == "redact"
    assert d.redacted_content == {"title": "Report", "secret": "[REDACTED]"}


async def test_evaluate_epoch_void_live(fresh_db):
    await DELETION_EPOCH.advance("conversation", "conv1")
    d = await _eval(expected_deletion_epoch="0")
    assert d.action == "deny"
    assert "deletion_epoch_advanced" in d.reason_codes
    d2 = await _eval(expected_deletion_epoch="1")
    assert d2.action == "allow"
    assert d2.deletion_epoch_snapshot_id == "1"


async def test_evaluate_list_decisions_filters(fresh_db):
    await _eval(channel="conversation_message")
    await _eval(channel="artifact_publish", candidate_ref="art1")
    assert len(await RELEASE_GATE.list_decisions("conv1")) == 2
    assert len(await RELEASE_GATE.list_decisions("conv1", channel="artifact_publish")) == 1
    assert len(await RELEASE_GATE.list_decisions("conv1", action="allow")) == 2
    assert len(await RELEASE_GATE.list_decisions("conv1", candidate_ref="art1")) == 1


async def test_evaluate_atomic_rollback(fresh_db, monkeypatch):
    async def boom(*a, **k):
        raise RuntimeError("emit failed")

    monkeypatch.setattr(RELEASE_GATE, "_emit_decision_event", boom)
    with pytest.raises(RuntimeError):
        await _eval()
    # §17.5: the decision row shares the audit event's transaction — both roll back.
    assert await RELEASE_GATE.list_decisions("conv1") == []


async def test_fallback_still_denies_unauthorized(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_gate_enabled", False)
    d = await _eval(principal=_agent("outsider"), roles=[])
    assert d.action == "deny"  # §31.3: never fail-open
    assert d.detector_versions["gate"] == "fallback-u1"
    assert d.deletion_epoch_snapshot_id is None
    assert await _count_events("release.denied") == 1


async def test_fallback_skips_leak_enrichment(fresh_db, monkeypatch):
    kw = dict(
        resource=_res(conv="conv2"),
        conv_id="conv1",
        principal=_agent("a1"),
        roles=_member_roles("a1", "conv2"),
    )
    d1 = await _eval(**kw)
    assert d1.action == "deny"
    assert "cross_conv_leak" in d1.reason_codes
    monkeypatch.setattr(settings, "release_gate_enabled", False)
    d2 = await _eval(**kw)
    assert d2.action == "allow"


# ── DeletionEpochAuthority (§18.2) ────────────────────────────────────


async def test_epoch_default_zero(fresh_db):
    assert await DELETION_EPOCH.current("conversation", "conv1") == "0"


async def test_epoch_advance_monotonic(fresh_db):
    assert await DELETION_EPOCH.advance("conversation", "conv1") == 1
    assert await DELETION_EPOCH.current("conversation", "conv1") == "1"
    assert await DELETION_EPOCH.advance("conversation", "conv1") == 2
    assert await DELETION_EPOCH.current("conversation", "conv1") == "2"
    assert await _count_events("governance.deletion_epoch_advanced") == 2


async def test_epoch_disabled_returns_zero(fresh_db, monkeypatch):
    await DELETION_EPOCH.advance("conversation", "conv1")
    monkeypatch.setattr(settings, "governance_deletion_epoch_enabled", False)
    assert await DELETION_EPOCH.current("conversation", "conv1") == "0"


async def test_epoch_snapshot_ordered_hash(fresh_db):
    await DELETION_EPOCH.advance("conversation", "conv1")
    snap = await DELETION_EPOCH.snapshot(
        [("conversation", "conv2"), ("conversation", "conv1")]
    )
    assert [s["scope_id"] for s in snap.scopes] == ["conv1", "conv2"]
    assert snap.scopes[0]["epoch"] == 1
    assert snap.scopes[1]["epoch"] == 0
    assert snap.snapshot_hash.startswith("sha256:")
