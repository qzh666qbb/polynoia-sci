"""U1 Harness governance fingerprint tests (系统总体设计 §36.2, §10.6).

The fingerprint must change whenever a governance input changes so a stale
provider context cannot resume across membership / policy / deletion changes.
"""

from __future__ import annotations

from types import SimpleNamespace

from polynoia.governance.fingerprint import (
    POLICY_VERSION,
    governance_fingerprint_fields,
    membership_version,
)


def _conv(*, members=("you", "a", "b"), orch=None):
    return SimpleNamespace(id="conv1", members=list(members), orchestrator_member_id=orch)


def test_fields_present() -> None:
    f = governance_fingerprint_fields(agent_id="a", conv=_conv())
    assert set(f) == {
        "principal_id",
        "policy_version",
        "grant_version",
        "membership_version",
        "deletion_epoch",
    }
    assert f["principal_id"] == "principal_agent_a"
    assert f["policy_version"] == POLICY_VERSION


def test_principal_id_deterministic() -> None:
    a = governance_fingerprint_fields(agent_id="a", conv=_conv())
    b = governance_fingerprint_fields(agent_id="a", conv=_conv())
    assert a == b


def test_membership_change_bumps_version() -> None:
    v1 = membership_version(_conv(members=("you", "a", "b")))
    v2 = membership_version(_conv(members=("you", "a", "b", "c")))
    assert v1 != v2


def test_membership_order_independent() -> None:
    assert membership_version(_conv(members=("you", "a", "b"))) == membership_version(
        _conv(members=("b", "a", "you"))
    )


def test_orchestrator_change_bumps_version() -> None:
    assert membership_version(_conv(orch="a")) != membership_version(_conv(orch="b"))


def test_conv_none_yields_zero_membership() -> None:
    f = governance_fingerprint_fields(agent_id="a", conv=None)
    assert f["membership_version"] == "0"


def test_policy_version_change_bumps_fingerprint() -> None:
    base = governance_fingerprint_fields(agent_id="a", conv=_conv())
    bumped = governance_fingerprint_fields(agent_id="a", conv=_conv(), policy_version="u2")
    assert base != bumped


def test_deletion_epoch_change_bumps_fingerprint() -> None:
    base = governance_fingerprint_fields(agent_id="a", conv=_conv())
    bumped = governance_fingerprint_fields(agent_id="a", conv=_conv(), deletion_epoch="1")
    assert base != bumped


def test_grant_version_change_bumps_fingerprint() -> None:
    base = governance_fingerprint_fields(agent_id="a", conv=_conv())
    bumped = governance_fingerprint_fields(agent_id="a", conv=_conv(), grant_version="1")
    assert base != bumped