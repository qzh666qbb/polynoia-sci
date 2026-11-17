"""Long-run observer pure algorithm (NodeVerdict P1-3) — parameters + honest boundaries.

Pins the borrowed parameters (25th-percentile baseline, 10s window, blame
fixed-point damping 0.85 / 4 rounds / 0.6 weight, openPenalty 0.6,
evidenceConfidence=closed/3, ratio>=3|error -> critical) AND the fixes over
NodeVerdict's gaps: duration from the event PAIR (never ??0), incremental causal
layer, warnings always inferred (never fact), sample-size discount, named overflow.
"""

from __future__ import annotations

import pytest

from polynoia.runtime import long_run_observer as lro


def start(op_id, ts, parent=None):
    return {"op_id": op_id, "phase": "start", "ts_ms": ts, "parent_id": parent}


def end(op_id, ts, status="completed", error=False, parent=None):
    return {"op_id": op_id, "phase": "end", "ts_ms": ts, "status": status, "error": error, "parent_id": parent}


def closed(op_id, ts0, dur, parent=None, status="completed", error=False):
    return [start(op_id, ts0, parent), end(op_id, ts0 + dur, status, error, parent)]


# ── percentile / low-quantile baseline ────────────────────────────────────────
def test_percentile_linear_interpolation() -> None:
    assert lro.percentile([10, 20, 30, 40], 25) == 17.5
    assert lro.percentile([10, 20, 30, 40], 50) == 25.0
    assert lro.percentile([5], 25) == 5.0
    assert lro.percentile([], 25) is None


def test_baseline_is_low_quantile_anti_outlier() -> None:
    events = []
    for i in range(4):
        events += closed(f"n{i}", i * 100, 10)
    events += closed("spike", 500, 1000)  # one huge outlier
    report = lro.observe_events(events)
    # 25th percentile of [10,10,10,10,1000] is 10 — the outlier does NOT pollute it.
    assert report["baseline_ms"] == 10.0
    assert report["percentile"] == 25


# ── duration from the event PAIR, never ??0 ───────────────────────────────────
def test_duration_computed_from_pair() -> None:
    report = lro.observe_events(closed("a", 1000, 250))
    # only one op, baseline == its own duration, ratio 1 -> no latency warning
    assert report["baseline_ms"] == 250.0
    assert report["closed_count"] == 1


def test_end_without_start_has_unknown_duration_not_zero() -> None:
    # An end event whose start was never seen: duration UNKNOWN, excluded from
    # the baseline (never fabricated as 0ms).
    report = lro.observe_events([end("orphan", 500)])
    assert report["baseline_ms"] is None  # no known-duration sample
    assert report["closed_count"] == 0


def test_open_op_scores_open_penalty_not_fake_zero() -> None:
    report = lro.observe_events([start("hang", 0)])
    assert report["open_count"] == 1
    w = report["warnings"][0]
    assert w["op_id"] == "hang"
    assert w["open"] is True
    assert w["duration_ms"] is None  # never a fake 0
    assert w["seed"] == lro.OPEN_PENALTY == 0.6
    assert w["severity"] == "warning"


# ── seed scoring: latency / error / critical ──────────────────────────────────
def test_slow_op_ratio_three_is_critical() -> None:
    events = []
    for i in range(4):
        events += closed(f"n{i}", i * 100, 10)
    events += closed("slow", 1000, 30)  # ratio 3 vs baseline 10
    report = lro.observe_events(events)
    slow = next(w for w in report["warnings"] if w["op_id"] == "slow")
    assert slow["ratio"] == 3.0
    assert slow["severity"] == "critical"
    assert slow["seed"] == 1.0  # latency saturates at 3x


def test_latency_below_factor_is_not_anomaly() -> None:
    events = []
    for i in range(4):
        events += closed(f"n{i}", i * 100, 10)
    events += closed("ok", 1000, 15)  # ratio 1.5 < 1.8 -> no latency seed
    report = lro.observe_events(events)
    assert all(w["op_id"] != "ok" for w in report["warnings"])


def test_error_op_is_critical_with_error_seed() -> None:
    report = lro.observe_events(closed("boom", 0, 10, status="failed"))
    w = report["warnings"][0]
    assert w["error"] is True
    assert w["severity"] == "critical"
    assert w["seed"] >= lro.ERROR_SEED == 0.85


# ── blame propagation: child anomaly charged to parent ────────────────────────
def test_child_anomaly_raises_parent_score() -> None:
    events = closed("P", 0, 10) + closed("C", 0, 100, parent="P")
    report = lro.observe_events(events)
    by_id = {w["op_id"]: w for w in report["warnings"]}
    assert "C" in by_id and by_id["C"]["severity"] == "critical"
    # Parent P has NO own anomaly (seed 0) but is charged blame from child C.
    assert "P" in by_id
    assert by_id["P"]["seed"] == 0.0
    assert by_id["P"]["blame"] > 0.0
    assert by_id["P"]["score"] == round(by_id["P"]["seed"] + 0.6 * by_id["P"]["blame"], 4)
    assert by_id["P"]["score"] > 0.0


def test_normal_children_contribute_no_blame() -> None:
    events = closed("P", 0, 10) + closed("C1", 0, 10, parent="P") + closed("C2", 0, 10, parent="P")
    report = lro.observe_events(events)
    # All normal (ratio ~1): no seeds, no blame, no warnings.
    assert report["warnings"] == []


def test_blame_damping_and_rounds_applied() -> None:
    obs = lro.LongRunObserver()
    # 3-level chain G -> C -> P: blame attenuates by damping each hop up.
    for e in closed("G", 0, 10, parent="C") + closed("C", 0, 10, parent="P") + closed("P", 0, 10):
        obs.observe(e)
    blame = obs._propagate_blame({"G": 1.0, "C": 0.0, "P": 0.0})
    # Fixed point: blame_C = 0.85*seed_G; blame_P = 0.85*blame_C = 0.85^2.
    assert blame["C"] == pytest.approx(0.85, abs=1e-6)
    assert blame["P"] == pytest.approx(0.85**2, abs=1e-6)
    assert blame["P"] < blame["C"]  # damping attenuates up the chain
    assert lro.BLAME_ROUNDS == 4 and lro.BLAME_DAMPING == 0.85 and lro.BLAME_WEIGHT == 0.6


def test_child_before_parent_order_does_not_matter() -> None:
    # Child observed BEFORE its parent exists: the incremental parent map still links.
    events = closed("C", 0, 100, parent="P") + closed("P", 0, 10)
    report = lro.observe_events(events)
    by_id = {w["op_id"]: w for w in report["warnings"]}
    assert by_id["P"]["blame"] > 0.0


# ── evidenceConfidence sample-size discount + inferred-never-fact ──────────────
def test_warnings_always_inferred_never_fact() -> None:
    events = []
    for i in range(5):
        events += closed(f"n{i}", i * 100, 10)
    events += closed("slow", 1000, 40)  # ratio 4, closed, well-sampled
    report = lro.observe_events(events)
    assert report["closed_count"] >= 3
    for w in report["warnings"]:
        assert w["band"] == "inferred"
        assert w["confidence"] <= lro.INFERRED_CEILING == 0.95
        assert "blame_inference" in w["reason_codes"]


def test_insufficient_samples_discount_confidence() -> None:
    few = lro.observe_events(closed("slow", 0, 100, status="failed"))  # closed_count 1
    many_events = []
    for i in range(4):
        many_events += closed(f"n{i}", i * 100, 10)
    many_events += closed("slow", 1000, 100, status="failed")
    many = lro.observe_events(many_events)
    few_w = few["warnings"][0]
    many_w = next(w for w in many["warnings"] if w["op_id"] == "slow")
    assert few["evidence_confidence"] < many["evidence_confidence"]
    assert few_w["confidence"] < many_w["confidence"]
    assert "insufficient_samples" in few_w["reason_codes"]


def test_evidence_confidence_formula() -> None:
    assert lro.evidence_confidence(0, 3) == 0.0
    assert lro.evidence_confidence(1, 3) == pytest.approx(1 / 3)
    assert lro.evidence_confidence(3, 3) == 1.0
    assert lro.evidence_confidence(10, 3) == 1.0


# ── incremental causal layer + read-only snapshot ─────────────────────────────
def test_snapshot_is_read_only_and_idempotent() -> None:
    obs = lro.LongRunObserver()
    for e in closed("P", 0, 10) + closed("C", 0, 100, parent="P"):
        obs.observe(e)
    s1 = obs.snapshot()
    s2 = obs.snapshot()
    assert s1 == s2  # snapshot does not mutate state


def test_incremental_observe_then_snapshot_reflects_new_events() -> None:
    obs = lro.LongRunObserver()
    obs.observe(start("hang", 0))
    assert obs.snapshot()["open_count"] == 1
    obs.observe(end("hang", 50))
    snap = obs.snapshot()
    assert snap["open_count"] == 0
    assert snap["closed_count"] == 1


# ── bounded ring + window pruning + named overflow ────────────────────────────
def test_ring_cap_bounds_samples() -> None:
    events = []
    for i in range(20):
        events += closed(f"n{i}", i * 10, 10)
    report = lro.observe_events(events, ring_cap=3)
    assert report["closed_count"] <= 3


def test_window_prunes_old_samples() -> None:
    events = closed("old", 0, 10) + closed("new", 200, 10)
    report = lro.observe_events(events, window_ms=100)
    # latest_ts=210, floor=110: the old sample (ts 10) is pruned.
    assert report["closed_count"] == 1
    assert report["window_ms"] == 100


def test_overflow_is_named_not_silent(monkeypatch) -> None:
    monkeypatch.setattr(lro, "MAX_EVENTS", 5)
    events = []
    for i in range(8):
        events += closed(f"n{i}", i * 10, 10)
    report = lro.observe_events(events)
    assert report["overflow"] is True


# ── malformed events skipped (never raise), sparse data, labels ───────────────
def test_malformed_events_are_skipped_not_raised() -> None:
    obs = lro.LongRunObserver()
    obs.observe({})
    obs.observe({"op_id": "x", "phase": "bogus", "ts_ms": 0})
    obs.observe({"op_id": "y", "phase": "start", "ts_ms": "not-a-number"})
    snap = obs.snapshot()
    assert snap["skipped_events"] == 3
    assert snap["warnings"] == []


def test_empty_stream_no_warnings() -> None:
    report = lro.observe_events([])
    assert report["warnings"] == []
    assert report["baseline_ms"] is None
    assert report["closed_count"] == 0 and report["open_count"] == 0
    assert report["overflow"] is False


def test_honesty_labels_present_verbatim() -> None:
    report = lro.observe_events([start("hang", 0)])
    assert lro.LABEL_INFERENCE in report["labels"]
    assert lro.LABEL_DURATION in report["labels"]
    assert lro.LABEL_BYPASS in report["labels"]
    assert report["rules_version"] == lro.OBSERVER_RULES_VERSION


def test_warnings_sorted_by_score_desc() -> None:
    events = closed("P", 0, 10) + closed("C", 0, 100, parent="P") + [start("hang", 0)]
    report = lro.observe_events(events)
    scores = [w["score"] for w in report["warnings"]]
    assert scores == sorted(scores, reverse=True)
