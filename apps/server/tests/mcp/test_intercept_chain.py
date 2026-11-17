"""LingFrame P1-2: the tool-invocation interception order contract.

Pins the declarative semantic-phase table (structural consistency) AND the one
safety-critical behavioral invariant: the L3 high-risk floor fires before the
full_access short-circuit. The contract only organizes/asserts order — it changes
no decision logic. Negative tests prove the assertions are meaningful (a
mis-ordered table or a reordered classifier fails fast), not tautological.
"""
from __future__ import annotations

import pytest

from polynoia.approval_policy import ApprovalDecision, classify_tool
from polynoia.mcp import intercept_chain as ic
from polynoia.settings import settings

# ── Structural contract ───────────────────────────────────────────────


def test_contract_passes() -> None:
    ic.verify_order_contract()
    ic.assert_intercept_contract()  # structural + behavioral, no raise


def test_every_phase_has_a_declared_site() -> None:
    assert set(ic.PHASE_SITES) == set(ic.InterceptPhase)


def test_chain_is_the_top_level_spine() -> None:
    # The spine excludes the classifier-internal sub-phases.
    assert ic.InterceptPhase.L3_FLOOR not in ic.CHAIN
    assert ic.InterceptPhase.FULL_ACCESS_SHORTCIRCUIT not in ic.CHAIN
    assert ic.CHAIN[0] is ic.InterceptPhase.ROLE_GATE
    assert ic.CHAIN[-1] is ic.InterceptPhase.AUDIT
    assert ic.InterceptPhase.EXECUTION in ic.CHAIN


def test_invariants_reference_known_phases() -> None:
    known = set(ic.InterceptPhase)
    for earlier, later in ic.ORDER_INVARIANTS:
        assert earlier in known and later in known


def test_l3_before_full_access_is_declared() -> None:
    pair = (ic.InterceptPhase.L3_FLOOR, ic.InterceptPhase.FULL_ACCESS_SHORTCIRCUIT)
    assert pair in ic.ORDER_INVARIANTS
    assert ic.APPROVAL_SUBPHASES.index(pair[0]) < ic.APPROVAL_SUBPHASES.index(pair[1])


# ── Structural negatives (the check is not tautological) ──────────────


def test_reversed_subphases_fail(monkeypatch) -> None:
    monkeypatch.setattr(ic, "APPROVAL_SUBPHASES", tuple(reversed(ic.APPROVAL_SUBPHASES)))
    with pytest.raises(ic.InterceptOrderError, match="APPROVAL_SUBPHASES"):
        ic.verify_order_contract()


def test_cyclic_invariants_fail(monkeypatch) -> None:
    cyclic = ic.ORDER_INVARIANTS | {
        (ic.InterceptPhase.FULL_ACCESS_SHORTCIRCUIT, ic.InterceptPhase.L3_FLOOR)
    }
    monkeypatch.setattr(ic, "ORDER_INVARIANTS", cyclic)
    with pytest.raises(ic.InterceptOrderError, match="cycle"):
        ic.verify_order_contract()


def test_duplicate_chain_fails(monkeypatch) -> None:
    monkeypatch.setattr(ic, "CHAIN", (*ic.CHAIN, ic.CHAIN[0]))
    with pytest.raises(ic.InterceptOrderError, match="duplicate"):
        ic.verify_order_contract()


def test_missing_site_fails(monkeypatch) -> None:
    sites = dict(ic.PHASE_SITES)
    sites.pop(ic.InterceptPhase.PREFLIGHT)
    monkeypatch.setattr(ic, "PHASE_SITES", sites)
    with pytest.raises(ic.InterceptOrderError, match="PHASE_SITES"):
        ic.verify_order_contract()


def test_chain_order_violation_fails(monkeypatch) -> None:
    broken = (ic.InterceptPhase.ROLE_GATE, ic.InterceptPhase.EXECUTION, ic.InterceptPhase.APPROVAL)
    monkeypatch.setattr(ic, "CHAIN", broken)
    with pytest.raises(ic.InterceptOrderError, match="CHAIN violates"):
        ic.verify_order_contract()


# ── Behavioral invariant: L3 floor before full_access ─────────────────


def test_l3_floor_fires_in_full_access(monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_effect_guard_enabled", True)
    for command in ("rm -rf /", "git push origin main", "sudo shutdown -h now"):
        assert classify_tool("full_access", "bash", {"command": command}).ask is True
    ic.assert_l3_floor_before_full_access()  # the startup probe agrees


def test_probe_is_noop_when_guard_disabled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_effect_guard_enabled", False)
    # Documented kill switch: the floor is deliberately removed, so full_access
    # no longer asks — and the order probe must not fail boot in that config.
    assert classify_tool("full_access", "bash", {"command": "rm -rf /"}).ask is False
    ic.assert_l3_floor_before_full_access()  # no raise


def test_probe_fails_if_classifier_reordered(monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_effect_guard_enabled", True)
    # Simulate a regression where full_access short-circuits BEFORE the L3 floor.
    monkeypatch.setattr(
        "polynoia.approval_policy.classify_tool",
        lambda *a, **k: ApprovalDecision(False, "unrestricted"),
    )
    with pytest.raises(ic.InterceptOrderError, match="L3 floor did not fire"):
        ic.assert_l3_floor_before_full_access()


def test_startup_contract_fails_if_classifier_reordered(monkeypatch) -> None:
    monkeypatch.setattr(settings, "runtime_effect_guard_enabled", True)
    monkeypatch.setattr(
        "polynoia.approval_policy.classify_tool",
        lambda *a, **k: ApprovalDecision(False, "unrestricted"),
    )
    with pytest.raises(ic.InterceptOrderError):
        ic.assert_intercept_contract()