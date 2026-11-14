"""#7c detection-layer integration into the ReleaseGate (§17.4 step 4/6/7).

Freeze the #7c exit conditions:
* OFF by default → the legacy decision is byte-for-byte unchanged (detector_versions
  stays "none", no entity reason codes, no extra masking).
* Enabled → the pure detector adds reason codes / masks and upgrades ALLOW→REDACT;
  it merges additively on top of a policy REDACT and NEVER weakens a DENY/NOT_FOUND.
* The opt-in LLM judge supplements (additive) and falls back to a no-op on failure
  (never fail-open); it is never the sole defense.
* The §31.3 gate kill switch drops the detection enrichment too (fallback-u1).
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select

from polynoia.governance.entity_detector import ENTITY_DETECTOR_VERSION
from polynoia.governance.llm_judge import JUDGE_REASON_CODE
from polynoia.governance.policy import Resource
from polynoia.governance.principals import (
    agent_principal,
    agent_principal_id,
    default_local_human_principal,
)
from polynoia.governance.release import RELEASE_GATE
from polynoia.governance.types import Action, Grant, Role, ScopeType
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeEventRow

NOW = datetime(2026, 11, 13, 12, 0, 0)


def _human():
    return default_local_human_principal()


def _agent(aid: str):
    return agent_principal(aid)


def _res(conv: str = "conv1", rid: str = "cand1") -> Resource:
    return Resource(resource_type="message", resource_id=rid, conv_id=conv)


def _owner_roles(conv: str = "conv1") -> list[Role]:
    return [
        Role(
            principal_id=_human().id,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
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


async def _eval(**kw):
    base = dict(
        channel="conversation_message",
        principal=_human(),
        purpose="work",
        candidate_ref="cand1",
        resource=_res(),
        conv_id="conv1",
        roles=_owner_roles(),
        as_of=NOW,
    )
    base.update(kw)
    return await RELEASE_GATE.evaluate(**base)


async def _redacted_events() -> list[RuntimeEventRow]:
    async with db_module.SessionLocal() as s:
        return list(
            (
                await s.scalars(
                    select(RuntimeEventRow).where(RuntimeEventRow.event_type == "release.redacted")
                )
            ).all()
        )


def _enable_detector(monkeypatch) -> None:
    monkeypatch.setattr(settings, "release_entity_detector_enabled", True)
    monkeypatch.setattr(settings, "release_llm_judge_enabled", False)


# ── OFF by default: legacy unchanged ───────────────────────────────────


async def test_default_off_secret_still_allow(fresh_db):
    d = await _eval(candidate_content="key sk-abcdefgh12345678")
    assert d.action == "allow"  # legacy: no detection
    assert d.detector_versions["entity_detector"] == "none"
    assert d.detector_versions["llm_judge"] == "none"
    assert not any(rc.startswith("entity_") for rc in d.reason_codes)
    assert d.redacted_content is None


async def test_default_off_versions_none(fresh_db):
    d = await _eval(candidate_content="benign prose")
    assert d.detector_versions["entity_detector"] == "none"
    assert d.detector_versions["llm_judge"] == "none"


# ── Enabled: detector supplements ──────────────────────────────────────


async def test_enabled_benign_allow_records_detector_version(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(candidate_content="The task finished. 3 of 5 done.")
    assert d.action == "allow"
    assert d.detector_versions["entity_detector"] == ENTITY_DETECTOR_VERSION
    assert d.detector_versions["llm_judge"] == "none"  # judge opt-in, off
    assert d.reason_codes == ["conv_member_rule"]


async def test_enabled_secret_body_redacts(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(candidate_content="key sk-abcdefgh12345678")
    assert d.action == "redact"
    assert d.redacted_content == "[REDACTED]"
    assert "entity_secret" in d.reason_codes
    assert d.detector_versions["entity_detector"] == ENTITY_DETECTOR_VERSION
    evs = await _redacted_events()
    assert len(evs) == 1
    assert evs[0].payload["field_mask"] == ["content"]


async def test_enabled_structured_field_redacts_only_offender(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(
        candidate_fields={"title": "Report", "token": "token=abc123456", "note": "plain"}
    )
    assert d.action == "redact"
    assert d.redacted_content == {"title": "Report", "token": "[REDACTED]", "note": "plain"}
    assert "entity_secret" in d.reason_codes


async def test_enabled_path_and_pii_reason_codes(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(candidate_content="open /Users/alice/x.txt mail a@b.com")
    assert d.action == "redact"
    assert "entity_path" in d.reason_codes
    assert "entity_pii" in d.reason_codes


# ── Additive merge on top of a policy REDACT ───────────────────────────


async def test_enabled_merges_with_policy_redact(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(
        principal=_agent("a1"),
        roles=[],
        grants=[_grant("a1", ["secret"])],
        candidate_fields={"secret": "XYZ", "token": "token=abc123456"},
    )
    assert d.action == "redact"
    # policy mask (secret) + detector mask (token) both applied
    assert d.redacted_content == {"secret": "[REDACTED]", "token": "[REDACTED]"}
    assert "explicit_grant_redacted" in d.reason_codes
    assert "entity_secret" in d.reason_codes


# ── Never weakens a DENY / NOT_FOUND ───────────────────────────────────


async def test_enabled_deny_unchanged(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(principal=_agent("outsider"), roles=[], candidate_content="sk-abcdefgh12345678")
    assert d.action == "deny"
    assert d.reason_codes == ["default_deny"]  # detection skipped on deny
    assert d.detector_versions["entity_detector"] == "none"


async def test_enabled_not_found_unchanged(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    d = await _eval(deletion_tombstones={"cand1"}, candidate_content="sk-abcdefgh12345678")
    assert d.action == "not_found"
    assert d.reason_codes == ["deletion_tombstone"]


# ── Opt-in LLM judge supplement ────────────────────────────────────────


async def test_judge_supplements_additive(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    monkeypatch.setattr(settings, "release_llm_judge_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")
    monkeypatch.setattr(settings, "release_llm_judge_model", "judge-model")

    async def fake_transport(payload):
        # flags a confidential field the regex detector would miss
        return '{"sensitive": true, "body": false, "fields": ["note"]}'

    monkeypatch.setattr("polynoia.governance.llm_judge._default_transport", fake_transport)
    d = await _eval(candidate_fields={"note": "project codename Phoenix"})
    assert d.action == "redact"
    assert d.redacted_content == {"note": "[REDACTED]"}
    assert JUDGE_REASON_CODE in d.reason_codes
    assert d.detector_versions["llm_judge"] == "judge-model"
    assert d.detector_versions["entity_detector"] == ENTITY_DETECTOR_VERSION


async def test_judge_disabled_is_noop(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)  # judge off
    d = await _eval(candidate_fields={"note": "project codename Phoenix"})
    assert d.action == "allow"  # regex misses it, judge off → no supplement
    assert d.detector_versions["llm_judge"] == "none"


async def test_judge_failure_falls_back_never_fail_open(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    monkeypatch.setattr(settings, "release_llm_judge_enabled", True)
    monkeypatch.setattr(settings, "openai_api_key", "sk-test")

    async def fake_transport(payload):
        return None  # provider unavailable

    monkeypatch.setattr("polynoia.governance.llm_judge._default_transport", fake_transport)
    d = await _eval(candidate_fields={"note": "project codename Phoenix"})
    assert d.action == "allow"  # fallback adds nothing; detector found nothing
    assert d.detector_versions["llm_judge"] == "none"
    assert JUDGE_REASON_CODE not in d.reason_codes


# ── Gate kill switch drops the detection enrichment too (§31.3) ────────


async def test_gate_fallback_skips_detection(fresh_db, monkeypatch):
    _enable_detector(monkeypatch)
    monkeypatch.setattr(settings, "release_gate_enabled", False)
    d = await _eval(candidate_content="key sk-abcdefgh12345678")
    assert d.action == "allow"  # fallback-u1: detection enrichment dropped
    assert d.detector_versions["gate"] == "fallback-u1"
    assert d.detector_versions["entity_detector"] == "none"
