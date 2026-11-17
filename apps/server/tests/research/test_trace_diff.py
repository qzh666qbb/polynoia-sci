"""Event-level trace differential (NodeVerdict P0-2).

Pins the load-bearing honest boundaries: run-specific keys + sub-precision numbers
never change a fingerprint; structure and value signatures are split so value-only
jitter is SUB_VALUE not SUB_STRUCTURE; the banded aligner matches the unbanded
reference oracle on cost and degrades the overflow tail to gaps (named lossy);
noise (LLM retry / poll / approval wait / idle gap after a CLOSED event) never
becomes a divergence; value jitter is NOT a regression by default; cause/effect/
AMBIGUOUS is an honest three-state never forced; blame confidence is capped at the
0.95 inferred ceiling. severity = confidence x impact pinned to hand-computed values.
A self-built BENCH_DIFF-gated perf test (default CI skips it) measures the aligner.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from polynoia.domain.errors import ErrorCode
from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research import trace_diff as td


def ev(kind: str, payload: dict | None = None, **kw) -> dict:
    e = {"kind": kind, "payload": payload or {}}
    e.update(kw)
    return e


# ── Stage 1: fingerprint ──────────────────────────────────────────────────────
def test_ignore_keys_never_change_fingerprint():
    a = ev("a", {"run_id": "r1", "conv_id": "c1", "seed": 1, "x": 5})
    b = ev("a", {"run_id": "r2", "conv_id": "c9", "seed": 999, "x": 5})
    assert td.fingerprint(a) == td.fingerprint(b)


def test_timestamp_keys_ignored():
    a = ev("a", {"occurred_at": "2026-01-01T00:00:00Z", "x": 1})
    b = ev("a", {"occurred_at": "2026-12-31T23:59:59Z", "x": 1})
    assert td.value_key(a) == td.value_key(b)


def test_number_quantization_is_lossy_below_precision():
    # Both quantize to 1.0 at 1e-4 precision -> identical value signature (named lossy).
    assert td.value_key(ev("a", {"x": 1.00001})) == td.value_key(ev("a", {"x": 1.00002}))
    # A difference at the 1e-4 scale survives.
    assert td.value_key(ev("a", {"x": 1.0001})) != td.value_key(ev("a", {"x": 1.0002}))


def test_value_key_is_key_order_independent():
    assert td.value_key(ev("a", {"x": 1, "y": 2})) == td.value_key(ev("a", {"y": 2, "x": 1}))


def test_depth_cap_truncates_deep_payload():
    deep: dict = {"v": 1}
    for _ in range(12):
        deep = {"n": deep}
    assert "[depth]" in td.value_key(ev("a", deep))


def test_structure_and_value_signatures_are_split():
    a, b = ev("a", {"x": 1}), ev("a", {"x": 2})
    assert td.structure_key(a) == td.structure_key(b)  # same structure
    assert td.value_key(a) != td.value_key(b)  # different value -> SUB_VALUE


def test_error_changes_structure_signature():
    assert td.structure_key(ev("a", status="completed")) != td.structure_key(ev("a", status="error"))


def test_custom_ignore_keys_honored():
    a = ev("a", {"secret": "s1", "x": 1})
    b = ev("a", {"secret": "s2", "x": 1})
    assert td.value_key(a, frozenset({"secret"})) == td.value_key(b, frozenset({"secret"}))
    assert td.value_key(a) != td.value_key(b)  # default ignore does not drop "secret"


# ── Stage 3: noise mask ───────────────────────────────────────────────────────
def test_noise_prefix_kinds_masked():
    events = [ev("llm.retry"), ev("tool.poll"), ev("approval.wait"), ev("runtime.effect_prepared")]
    mask = td.noise_mask(events)
    assert mask == [True, True, True, False]


def test_idle_gap_after_closed_event_is_noise():
    events = [ev("a", t_ms=0.0, status="completed"), ev("b", t_ms=100.0)]
    assert td.noise_mask(events) == [False, True]  # 100ms gap > 50ms, prev closed


def test_idle_gap_after_open_event_is_not_noise():
    events = [ev("a", t_ms=0.0, status="running"), ev("b", t_ms=100.0)]
    assert td.noise_mask(events) == [False, False]  # prev not closed -> the gap is real work


def test_short_gap_is_not_noise():
    events = [ev("a", t_ms=0.0, status="completed"), ev("b", t_ms=10.0)]
    assert td.noise_mask(events) == [False, False]


def test_noise_disabled_masks_nothing():
    events = [ev("llm.retry"), ev("a", t_ms=0.0, status="completed"), ev("b", t_ms=999.0)]
    assert td.noise_mask(events, td.NoiseConfig(enabled=False)) == [False, False, False]


def test_first_event_never_idle_masked():
    assert td.noise_mask([ev("b", t_ms=1000.0)]) == [False]


# ── Stage 2: banded align ─────────────────────────────────────────────────────
def test_identical_traces_all_match_zero_cost():
    seq = [ev("a"), ev("b"), ev("c")]
    al = td.align(seq, seq)
    assert al.cost == 0 and al.overflow is False
    assert all(op == "match" for _, _, op in al.ops)
    assert td._similarity(al.cost, 3, 3) == 1.0


def test_banded_align_matches_exact_oracle_on_cost():
    cases = [
        ([ev("a"), ev("b")], [ev("a"), ev("x"), ev("b")]),
        ([ev("a", {"x": 1})], [ev("a", {"x": 2})]),
        ([ev("a")], [ev("b")]),
        ([ev("a"), ev("b"), ev("c")], [ev("c"), ev("b"), ev("a")]),
        ([], [ev("a"), ev("b")]),
        ([ev("a"), ev("b")], []),
    ]
    for a, b in cases:
        wide = td.align(a, b, band=max(len(a), len(b), 1))
        exact = td.align_exact(a, b)
        assert wide.cost == exact.cost, (a, b)


def test_inserted_event_is_gap_a_cost_gap():
    al = td.align([ev("a"), ev("b")], [ev("a"), ev("x"), ev("b")])
    assert al.cost == td.GAP
    assert any(op == "gap_a" for _, _, op in al.ops)


def test_missing_event_is_gap_b_cost_gap():
    al = td.align([ev("a"), ev("x"), ev("b")], [ev("a"), ev("b")])
    assert al.cost == td.GAP
    assert any(op == "gap_b" for _, _, op in al.ops)


def test_value_change_costs_sub_value():
    al = td.align([ev("a", {"x": 1})], [ev("a", {"x": 2})])
    assert al.cost == td.SUB_VALUE
    assert al.ops[0][2] == "sub_value"


def test_structure_change_aligns_as_gap_pair_cheaper_than_substitution():
    # SUB_STRUCTURE(5) > 2*GAP(4): a lone structural change is realized as delete+insert.
    al = td.align([ev("a")], [ev("b")])
    assert al.cost == 2 * td.GAP
    assert {op for _, _, op in al.ops} == {"gap_a", "gap_b"}
    # The differ reconstructs the pair into ONE channel-sequence divergence.
    ds = td.semantic_diff([ev("a")], [ev("b")], al)
    assert len(ds) == 1 and ds[0].change_type == "channel-sequence"


def test_sub_structure_op_only_at_band_zero():
    # At band 0 gaps leave the band, so the diagonal structural substitution is used.
    al = td.align([ev("a")], [ev("b")], band=0)
    assert al.ops[0][2] == "sub_structure" and al.cost == td.SUB_STRUCTURE


def test_prefix_suffix_trim_preserves_original_indices():
    a = [ev("p"), ev("a"), ev("q")]
    b = [ev("p"), ev("b"), ev("q")]
    al = td.align(a, b)
    # 0 and 2 are trimmed matches with original indices; the middle is a gap pair at 1.
    assert (0, 0, "match") in al.ops and (2, 2, "match") in al.ops
    assert (1, -1, "gap_b") in al.ops and (-1, 1, "gap_a") in al.ops


def test_gap_indices_stay_minus_one_after_trim():
    a = [ev("p"), ev("a")]
    b = [ev("p"), ev("a"), ev("x")]
    al = td.align(a, b)
    gaps = [(i, j) for i, j, op in al.ops if op == "gap_a"]
    assert gaps == [(-1, 2)]  # candidate index 2, baseline gap stays -1 (not offset)


def test_largest_feasible_band_respects_budget():
    for n, m in [(100, 100), (100000, 100000), (5000, 20000)]:
        band = td.largest_feasible_band(n, m)
        assert 0 <= band <= td.MAX_BAND
        assert (n + 1) * min(m + 1, 2 * band + 1) <= td.MAX_CELLS


def test_overflow_tail_becomes_gaps_named_lossy():
    # Length gap far exceeds the forced band: the tail degrades to gaps, flagged.
    a = [ev("a")] * 5
    b = [ev("a")] * 100
    al = td.align(a, b, band=2)
    assert al.overflow is True
    assert sum(1 for _, _, op in al.ops if op == "gap_a") == 95
    assert al.cost == td.GAP * 95


def test_empty_traces_align_clean():
    al = td.align([], [])
    assert al.ops == () and al.cost == 0 and al.overflow is False


# ── Stage 4: semantic differ ──────────────────────────────────────────────────
def _diff(a, b, **kw):
    al = td.align(a, b)
    return td.semantic_diff(a, b, al, **kw)


def test_error_introduced_detected():
    ds = _diff([ev("a", status="completed")], [ev("a", status="error")])
    assert len(ds) == 1 and ds[0].change_type == "error-introduced"


def test_channel_sequence_detected():
    ds = _diff([ev("a")], [ev("b")])
    assert ds[0].change_type == "channel-sequence"


def test_stack_change_detected():
    ds = _diff([ev("a")], [ev("a", causation_event_id="parent")])
    assert ds[0].change_type == "stack-change"


def test_event_inserted_and_missing_detected():
    ins = _diff([ev("a")], [ev("a"), ev("b")])
    assert ins[0].change_type == "event-inserted" and ins[0].baseline_index == -1
    mis = _diff([ev("a"), ev("b")], [ev("a")])
    assert mis[0].change_type == "event-missing" and mis[0].candidate_index == -1


def test_value_jitter_is_not_a_regression_by_default():
    # Named lossy/default: a value-only change reports NOTHING under structural_only.
    assert _diff([ev("a", {"x": 1})], [ev("a", {"x": 2})]) == []


def test_value_jitter_reported_when_structural_only_off():
    ds = _diff([ev("a", {"x": 1})], [ev("a", {"x": 2})], structural_only=False)
    assert len(ds) == 1 and ds[0].change_type == "value-jitter"
    assert ds[0].significance == pytest.approx(1.0)


def test_small_value_jitter_dropped_below_significance():
    ds = _diff([ev("a", {"x": 1.0})], [ev("a", {"x": 1.05})], structural_only=False)
    assert ds == []  # 0.05 relative < SIG_DROP 0.6


def test_masked_events_never_become_divergences():
    a = [ev("a"), ev("llm.retry"), ev("b")]
    b = [ev("a"), ev("b")]
    al = td.align(a, b)
    mask_a = td.noise_mask(a)
    ds = td.semantic_diff(a, b, al, mask_a=mask_a)
    assert ds == []  # the dropped retry is noise, not a missing-event regression


def test_noise_pipeline_off_reports_the_missing_retry():
    a = [ev("a"), ev("llm.retry"), ev("b")]
    b = [ev("a"), ev("b")]
    al = td.align(a, b)
    ds = td.semantic_diff(a, b, al, mask_a=[False, False, False])
    assert len(ds) == 1 and ds[0].change_type == "event-missing"


# ── Stage 6: causal classification ────────────────────────────────────────────
def test_first_region_is_cause_later_different_channel_is_ambiguous():
    a = [ev("k1"), ev("k2"), ev("k3"), ev("k4"), ev("k5")]
    b = [ev("k1", status="error"), ev("k2"), ev("k3"), ev("k4"), ev("k9")]
    ds = td.classify_causes(_diff(a, b))
    assert ds[0].cause_class == "cause" and ds[0].region_id == 0
    assert ds[1].cause_class == "ambiguous" and ds[1].region_id == 1


def test_later_same_channel_or_error_is_effect():
    a = [ev("k1"), ev("k2"), ev("k3"), ev("k4"), ev("k5")]
    b = [ev("k1", status="error"), ev("k2"), ev("k3"), ev("k4"), ev("k1", status="error")]
    ds = td.classify_causes(_diff(a, b))
    assert ds[0].cause_class == "cause"
    assert ds[1].cause_class == "effect"


def test_ambiguous_stays_ambiguous_never_forced():
    a = [ev("k1"), ev("k2"), ev("k3"), ev("k4"), ev("k5")]
    b = [ev("k1", status="error"), ev("k2"), ev("k3"), ev("k4"), ev("k9")]
    ds = td.classify_causes(_diff(a, b))
    # The unrelated channel change is NOT promoted to cause or effect.
    assert ds[1].cause_class == "ambiguous"


def test_blame_confidence_capped_at_inferred_ceiling():
    a = [ev("k1"), ev("k2"), ev("k3"), ev("k4"), ev("k5")]
    b = [ev("k1", status="error"), ev("k2"), ev("k3"), ev("k4"), ev("k9")]
    ds = td.classify_causes(_diff(a, b))
    assert all(td.INFERRED_FLOOR <= d.confidence <= td.INFERRED_CEILING for d in ds)
    assert ds[0].confidence == pytest.approx(0.9)  # error-introduced base, region 0


def test_classify_empty_is_empty():
    assert td.classify_causes([]) == []


# ── Stage 5: regression scoring ───────────────────────────────────────────────
def test_no_divergences_scores_zero():
    s = td.regression_score([], compared_events=10)
    assert (s.severity, s.confidence, s.impact, s.breadth, s.structural_ratio) == (0, 0, 0, 0, 0)


def test_severity_formula_pinned_to_hand_computed_values():
    ds = [
        td.Divergence("error-introduced", 0, 0, "k1", "k1", 0.9),
        td.Divergence("channel-sequence", 4, 4, "k5", "k9", 0.6),
    ]
    s = td.regression_score(ds, compared_events=10)
    # ratio 2/10=0.2 -> confidence max(0.2,0.2)=0.2; meanSig 0.75; breadth 2/3.
    assert s.structural_ratio == pytest.approx(0.2)
    assert s.confidence == pytest.approx(0.2)
    assert s.breadth == pytest.approx(2 / 3)
    assert s.impact == pytest.approx(0.75 * (0.6 + 0.4 * (2 / 3)))
    assert s.severity == pytest.approx(s.confidence * s.impact)


def test_confidence_floor_is_02():
    ds = [td.Divergence("event-inserted", -1, 0, "", "k", 0.7)]
    s = td.regression_score(ds, compared_events=1000)  # ratio 0.001 -> floored to 0.2
    assert s.confidence == pytest.approx(0.2)


def test_breadth_saturates_at_three_channels():
    ds = [td.Divergence("channel-sequence", i, i, f"k{i}", f"k{i}", 0.6) for i in range(5)]
    s = td.regression_score(ds, compared_events=10)
    assert s.breadth == 1.0  # 5 channels / 3 -> capped at 1


# ── Entry: diff_traces ────────────────────────────────────────────────────────
def test_diff_traces_rejects_non_list():
    res = td.diff_traces("nope", [])
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_diff_traces_rejects_non_event_element():
    res = td.diff_traces(["notdict"], [])
    assert res.is_err and res.error.code == ErrorCode.EINVALID


def test_diff_traces_overflow_guard():
    res = td.diff_traces([{}] * (td.MAX_EVENTS + 1), [])
    assert res.is_err and res.error.code == ErrorCode.EOVERFLOW


def test_identical_traces_clean_diff():
    seq = [ev("a", {"x": 1}), ev("b", {"y": 2})]
    res = td.diff_traces(seq, seq)
    assert res.is_ok
    d = res.unwrap()
    assert d.similarity == 1.0 and d.divergences == () and d.score.severity == 0.0
    assert d.overflow is False


def test_end_to_end_error_and_insertion():
    # Insertion and error at SEPARATED loci (a match between them) so positional
    # gap-pairing does not merge the insert into the substitution's gap run.
    a = [ev("run.start"), ev("step.mid"), ev("run.end", status="completed")]
    b = [ev("run.start"), ev("extra.step"), ev("step.mid"), ev("run.end", status="error")]
    d = td.diff_traces(a, b).unwrap()
    types = {x.change_type for x in d.divergences}
    assert "event-inserted" in types and "error-introduced" in types
    assert d.score.severity > 0
    assert d.regions >= 1


def test_regression_toggle_controls_noise_pipeline():
    a = [ev("llm.retry"), ev("a")]
    b = [ev("a")]
    on = td.diff_traces(a, b, regression=True).unwrap()
    off = td.diff_traces(a, b, regression=False).unwrap()
    assert on.n_masked_a == 1 and on.divergences == ()  # retry masked -> no divergence
    assert off.n_masked_a == 0 and len(off.divergences) == 1  # noise off -> missing event


def test_to_dict_shape():
    d = td.diff_traces([ev("a")], [ev("b")]).unwrap().to_dict()
    assert d["kind"] == "trace_diff"
    assert {"similarity", "divergences", "score", "regions", "structural_only", "labels"} <= set(d)
    assert d["score"]["severity"] >= 0
    assert isinstance(d["divergences"], list) and d["divergences"][0]["cause_class"] in {
        "cause", "effect", "ambiguous"
    }


def test_overflow_label_present_when_degraded():
    # A length gap beyond the largest feasible band degrades the tail to gaps and
    # the entry surfaces the honest overflow label (named lossy, never silent).
    d = td.diff_traces([], [ev("a")] * td.MAX_EVENTS).unwrap()
    assert d.overflow is True
    assert td.OVERFLOW_LABEL in d.labels
    assert d.n_candidate == td.MAX_EVENTS


def test_near_identical_length_gap_does_not_overflow_under_default_budget():
    d = td.diff_traces([ev("a")] * 5, [ev("a")] * 100).unwrap()
    assert d.overflow is False and td.OVERFLOW_LABEL not in d.labels


def test_structural_only_default_drops_value_jitter_end_to_end():
    a = [ev("a", {"latency_ms": 100})]
    b = [ev("a", {"latency_ms": 200})]  # sig 1.0 >= SIG_DROP, so reported when off
    assert td.diff_traces(a, b).unwrap().divergences == ()
    assert len(td.diff_traces(a, b, structural_only=False).unwrap().divergences) == 1


# ── tool surface (inline-only, read-only) ─────────────────────────────────────
@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_tool_diff_traces_basic(ctx):
    a = [ev("run.start"), ev("step.mid"), ev("run.end", status="completed")]
    b = [ev("run.start"), ev("extra.step"), ev("step.mid"), ev("run.end", status="error")]
    res = await TOOL_REGISTRY["diff_traces"].execute(ctx, {"baseline": a, "candidate": b})
    assert res["kind"] == "trace_diff"
    types = {d["change_type"] for d in res["divergences"]}
    assert "event-inserted" in types and "error-introduced" in types
    assert res["score"]["severity"] > 0 and td.DIFF_LABEL in res["labels"]


@pytest.mark.asyncio
async def test_tool_diff_traces_structural_only_default(ctx):
    a = [ev("a", {"latency_ms": 100})]
    b = [ev("a", {"latency_ms": 200})]
    default = await TOOL_REGISTRY["diff_traces"].execute(ctx, {"baseline": a, "candidate": b})
    assert default["divergences"] == [] and default["structural_only"] is True
    off = await TOOL_REGISTRY["diff_traces"].execute(
        ctx, {"baseline": a, "candidate": b, "structural_only": False}
    )
    assert len(off["divergences"]) == 1 and off["divergences"][0]["change_type"] == "value-jitter"


@pytest.mark.asyncio
async def test_tool_diff_traces_noise_toggle(ctx):
    a = [ev("llm.retry"), ev("a")]
    b = [ev("a")]
    on = await TOOL_REGISTRY["diff_traces"].execute(ctx, {"baseline": a, "candidate": b})
    off = await TOOL_REGISTRY["diff_traces"].execute(
        ctx, {"baseline": a, "candidate": b, "regression": False}
    )
    assert on["n_masked_a"] == 1 and on["divergences"] == []
    assert off["n_masked_a"] == 0 and len(off["divergences"]) == 1


@pytest.mark.asyncio
async def test_tool_diff_traces_errors(ctx):
    assert (await TOOL_REGISTRY["diff_traces"].execute(
        ctx, {"baseline": "nope", "candidate": []}))["kind"] == "error"
    assert (await TOOL_REGISTRY["diff_traces"].execute(
        ctx, {"baseline": ["notdict"], "candidate": []}))["kind"] == "error"
    assert (await TOOL_REGISTRY["diff_traces"].execute(
        ctx, {"baseline": [], "candidate": [], "structural_only": "yes"}))["kind"] == "error"


@pytest.mark.asyncio
async def test_tool_diff_traces_concurrent_safe(ctx):
    assert TOOL_REGISTRY["diff_traces"].is_concurrent_safe is True


# ── Self-built benchmark (BENCH_DIFF gated; default CI skips) ─────────────────
@pytest.mark.skipif(os.environ.get("BENCH_DIFF") != "1", reason="BENCH_DIFF=1 gated perf bench")
def test_bench_align_large_near_identical_traces():
    n = 3000
    base = [ev(f"k{i % 50}", {"v": i}) for i in range(n)]
    cand = list(base)
    cand[n // 3] = ev("k0", {"v": n // 3}, status="error")  # one introduced error
    cand.insert(2 * n // 3, ev("extra"))  # one insertion
    t0 = time.perf_counter()
    d = td.diff_traces(base, cand).unwrap()
    elapsed_ms = (time.perf_counter() - t0) * 1000
    # Self-measured ~366ms median for n=3000 (arm64 darwin, CPython 3.12); 5000ms is
    # CI-variance headroom, NOT NodeVerdict's untested TS "well under a second" claim.
    # Correctness, not the timing, is the load-bearing assertion below.
    assert elapsed_ms < 5000
    assert d.similarity > 0.9
    assert not d.overflow
    assert any(x.change_type == "error-introduced" for x in d.divergences)
    assert any(x.change_type == "event-inserted" for x in d.divergences)