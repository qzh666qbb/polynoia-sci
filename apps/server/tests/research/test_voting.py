"""Unit tests for the structured voting skeleton (CogitoAgent P0-2).

Pins the anti-regex structured validation and the honest deterministic tally:
no fabricated majority on tie / abstain-dominance / insufficient quorum, missing
voters surfaced, minority + abstentions archived, consensus-signal labeling.
"""

from __future__ import annotations

from polynoia.research.voting import (
    CONSENSUS_LABEL,
    Ballot,
    format_result_markdown,
    normalize_ballot,
    tally,
)


def _b(voter: str, verdict: str, reason: str = "r", confidence=None) -> Ballot:
    return Ballot(voter_id=voter, verdict=verdict, reason=reason, confidence=confidence)


# ── normalize_ballot: structured validation (not regex) ──────────────


def test_normalize_valid_verdicts():
    for v in ("support", "oppose", "abstain"):
        b = normalize_ballot("ag-A", {"verdict": v, "reason": "because"})
        assert b is not None and b.verdict == v and b.reason == "because"


def test_normalize_verdict_case_and_whitespace():
    b = normalize_ballot("ag-A", {"verdict": "  Support ", "reason": "x"})
    assert b is not None and b.verdict == "support"


def test_normalize_invalid_verdict_returns_none():
    assert normalize_ballot("ag-A", {"verdict": "maybe", "reason": "x"}) is None
    assert normalize_ballot("ag-A", {"verdict": "", "reason": "x"}) is None
    assert normalize_ballot("ag-A", {"reason": "x"}) is None


def test_normalize_missing_or_empty_reason_returns_none():
    assert normalize_ballot("ag-A", {"verdict": "support"}) is None
    assert normalize_ballot("ag-A", {"verdict": "support", "reason": "   "}) is None
    assert normalize_ballot("ag-A", {"verdict": "support", "reason": 42}) is None


def test_normalize_non_dict_returns_none():
    assert normalize_ballot("ag-A", None) is None
    assert normalize_ballot("ag-A", "support") is None


def test_normalize_confidence_clamped():
    assert normalize_ballot("a", {"verdict": "support", "reason": "x", "confidence": 1.7}).confidence == 1.0
    assert normalize_ballot("a", {"verdict": "support", "reason": "x", "confidence": -3}).confidence == 0.0
    assert normalize_ballot("a", {"verdict": "support", "reason": "x", "confidence": 0.4}).confidence == 0.4


def test_normalize_confidence_auxiliary_never_invalidates_ballot():
    # Non-numeric / bool / NaN confidence → None, but the verdict+reason still stand.
    for bad in ("high", True, None, float("nan"), float("inf")):
        b = normalize_ballot("a", {"verdict": "oppose", "reason": "x", "confidence": bad})
        assert b is not None and b.verdict == "oppose" and b.confidence is None


def test_normalize_reason_truncated():
    b = normalize_ballot("a", {"verdict": "support", "reason": "x" * 5000})
    assert b is not None and len(b.reason) == 2000


# ── tally: deterministic majority + honest edge cases ────────────────


def test_tally_support_majority():
    res = tally(
        [_b("a", "support"), _b("b", "support"), _b("c", "oppose", "dissent")],
        question="证据是否充分?",
        panel_voters=["a", "b", "c"],
    )
    assert res["decided"] is True
    assert res["majority"] == "support"
    assert res["counts"] == {"support": 2, "oppose": 1, "abstain": 0}
    assert [m["voter_id"] for m in res["minority"]] == ["c"]
    assert res["minority"][0]["reason"] == "dissent"  # minority opinion archived
    assert res["consensus_label"] == CONSENSUS_LABEL


def test_tally_oppose_majority():
    res = tally(
        [_b("a", "oppose"), _b("b", "oppose"), _b("c", "support")],
        question="q",
        panel_voters=["a", "b", "c"],
    )
    assert res["majority"] == "oppose" and res["decided"] is True
    assert [m["voter_id"] for m in res["minority"]] == ["c"]


def test_tally_tie_never_forces_majority():
    res = tally(
        [_b("a", "support"), _b("b", "oppose")],
        question="q",
        panel_voters=["a", "b"],
    )
    assert res["tie"] is True
    assert res["majority"] is None
    assert res["decided"] is False
    assert "平票" in res["note"]


def test_tally_all_abstain_no_decision():
    res = tally(
        [_b("a", "abstain"), _b("b", "abstain")],
        question="q",
        panel_voters=["a", "b"],
    )
    assert res["decided"] is False and res["majority"] is None
    assert res["counts"]["abstain"] == 2
    assert len(res["abstentions"]) == 2


def test_tally_abstentions_do_not_tip_majority():
    res = tally(
        [_b("a", "support"), _b("b", "support"), _b("c", "oppose"),
         _b("d", "abstain"), _b("e", "abstain")],
        question="q",
        panel_voters=["a", "b", "c", "d", "e"],
    )
    assert res["majority"] == "support" and res["decided"] is True
    assert res["counts"] == {"support": 2, "oppose": 1, "abstain": 2}
    assert len(res["abstentions"]) == 2


def test_tally_missing_voters_surfaced():
    res = tally(
        [_b("a", "support"), _b("b", "support")],
        question="q",
        panel_voters=["a", "b", "c", "d"],
    )
    assert res["panel_size"] == 4 and res["valid_count"] == 2
    assert res["missing"] == ["c", "d"]  # not coerced, not hidden


def test_tally_insufficient_quorum_no_decision():
    # A single valid ballot is a majority of itself but NOT a panel consensus.
    res = tally(
        [_b("a", "support")],
        question="q",
        panel_voters=["a", "b", "c"],
    )
    assert res["majority"] == "support"
    assert res["decided"] is False  # < MIN_PANEL valid ballots
    assert res["missing"] == ["b", "c"]


def test_tally_duplicate_voter_dedup_last_wins():
    res = tally(
        [_b("a", "support"), _b("a", "oppose"), _b("b", "oppose")],
        question="q",
        panel_voters=["a", "b"],
    )
    assert res["valid_count"] == 2  # a counted once
    assert res["counts"] == {"support": 0, "oppose": 2, "abstain": 0}
    assert res["majority"] == "oppose"


def test_tally_empty_panel():
    res = tally([], question="q", panel_voters=["a", "b"])
    assert res["decided"] is False and res["majority"] is None
    assert res["valid_count"] == 0 and res["missing"] == ["a", "b"]
    assert res["consensus_label"] == CONSENSUS_LABEL


# ── presentation: honest Markdown card body ──────────────────────────


def test_format_majority_surfaces_minority_and_missing():
    res = tally(
        [_b("a", "support"), _b("b", "support"), _b("c", "oppose", "metric gap")],
        question="指标是否达标",
        panel_voters=["a", "b", "c", "d"],
    )
    md = format_result_markdown(res)
    assert "评审表决结果" in md and "指标是否达标" in md
    assert "多数支持" in md
    assert "少数意见" in md and "metric gap" in md  # minority reason verbatim
    assert "缺席" in md and "d" in md  # missing voter surfaced
    assert CONSENSUS_LABEL in md  # never a correctness proof


def test_format_tie_no_forced_majority():
    res = tally([_b("a", "support"), _b("b", "oppose")], question="q", panel_voters=["a", "b"])
    md = format_result_markdown(res)
    assert "平票" in md and "未形成多数" in md
    assert "多数支持" not in md and "多数反对" not in md


def test_format_abstain_dominance_explicit():
    res = tally(
        [_b("a", "abstain", "no evidence"), _b("b", "abstain", "unsure")],
        question="q",
        panel_voters=["a", "b"],
    )
    md = format_result_markdown(res)
    assert "未形成共识" in md and "弃权" in md and "no evidence" in md


# ── convener directive: consensus signal → action, not authorization ──


def test_directive_decided_still_requires_human_approval():
    from polynoia.context.orchestrator import build_vote_result_directive

    res = tally(
        [_b("a", "support"), _b("b", "support"), _b("c", "oppose")],
        question="q",
        panel_voters=["a", "b", "c"],
    )
    d = build_vote_result_directive(res)
    assert "共识信号" in d and "人工审批" in d and "ask_user" in d
    assert "多数判定" in d


def test_directive_undecided_escalates_not_forces():
    from polynoia.context.orchestrator import build_vote_result_directive

    res = tally([_b("a", "support"), _b("b", "oppose")], question="q", panel_voters=["a", "b"])
    d = build_vote_result_directive(res)
    assert "未形成多数" in d and "不要硬凑结论" in d and "ask_user" in d