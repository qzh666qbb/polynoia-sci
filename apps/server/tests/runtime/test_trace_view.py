"""P0-1 trace view mapper tests (NodeVerdict §3.4/§3.6/§3.10/§6.3).

Freeze the P0-1 exit conditions on the PURE mapper (zero SQLAlchemy):
* Duration comes from lifecycle event PAIRS, never ``?? 0``; unpairable -> None.
* The causal DAG is the single source; the waterfall derives from its nodes.
* causation_event_id -> DECLARED (solid, fact); missing -> GAP_HEALED (dashed, low)
  to a virtual root that is never a waterfall span. No containment heuristic.
* Orphan = declared-but-unresolvable parent; a true root is NOT an orphan.
* Cycles downgrade to the root rather than crashing.
* Clock correction preserves duration, is idempotent, accumulates skew auditable.
* Confidence reuses the persisted P0-4 value (band_for_confidence inverse).
* status level strips labels/refs -> no declared edge, no governed_detail leak.
"""

from __future__ import annotations

import pytest

from polynoia.runtime.confidence import BAND_FACT, BAND_INFERRED, EDGE_DECLARED, EDGE_GAP_HEALED
from polynoia.runtime.trace_view import (
    MIN_DELTA_MS,
    ROOT_LANE,
    VIRTUAL_ROOT_ID,
    build_dag,
    build_spans,
    build_trace_view,
    correct_clock_skew,
    epoch_ms,
)


def _frame(
    fid: str,
    kind: str,
    occurred_at: str,
    *,
    phase: str | None = None,
    status: str | None = None,
    branch_id: str | None = None,
    turn_id: str | None = None,
    summary: str = "s",
    confidence: float = 1.0,
    source_refs: list | None = None,
    facts: dict | None = None,
    level: str = "governed_detail",
    trace_seq: int = 1,
) -> dict:
    return {
        "id": fid,
        "projection_id": "p1",
        "trace_seq": trace_seq,
        "run_id": "r1",
        "branch_id": branch_id,
        "conv_id": "c1",
        "turn_id": turn_id,
        "actor_id": None,
        "kind": kind,
        "phase": phase,
        "summary": summary,
        "status": status,
        "confidence": confidence,
        "risk_tags": [],
        "source_refs": (
            [{"type": "runtime_event", "id": f"ev-{fid}", "digest": "d"}]
            if source_refs is None
            else source_refs
        ),
        "facts": facts or {},
        "governance": {"projection_level": level, "decision": "allow", "reason_code": "owner"},
        "frame_hash": f"h-{fid}",
        "occurred_at": occurred_at,
        "observed_at": occurred_at,
    }


T0 = "2026-11-17T00:00:00Z"
T1 = "2026-11-17T00:00:01Z"
T2 = "2026-11-17T00:00:02Z"
T3 = "2026-11-17T00:00:03Z"
T5 = "2026-11-17T00:00:05Z"


# ── epoch parsing ────────────────────────────────────────────────────


def test_epoch_ms_parses_iso_and_naive() -> None:
    assert epoch_ms(T0) == epoch_ms("2026-11-17T00:00:00")  # naive == UTC
    assert epoch_ms(T1) - epoch_ms(T0) == 1000.0
    assert epoch_ms("2026-11-17T00:00:00.500Z") - epoch_ms(T0) == 500.0
    assert epoch_ms(None) is None
    assert epoch_ms("") is None
    assert epoch_ms("not-a-date") is None  # never a fabricated 0


# ── duration from event pairs, never ?? 0 ────────────────────────────


def test_attempt_duration_from_pair() -> None:
    frames = [
        _frame("f1", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1"),
        _frame("f2", "progress", T2, phase="executing", status="completed", branch_id="b1", turn_id="t1", trace_seq=2),
    ]
    spans = build_spans(frames)
    assert len(spans) == 1  # start+end folded into one operation span
    s = spans[0]
    assert s.duration_ms == 2000.0
    assert s.closed is True
    assert s.band == BAND_FACT
    assert s.frame_ids == ("f1", "f2")
    assert s.status == "completed"


def test_unpaired_start_has_unknown_duration_not_zero() -> None:
    frames = [
        _frame("f1", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1"),
    ]
    s = build_spans(frames)[0]
    assert s.duration_ms is None  # honest unknown, NOT a fabricated 0
    assert s.closed is False
    assert s.confidence == 1.0  # the recorded start is still a fact


def test_lone_terminal_frame_has_unknown_duration_not_zero() -> None:
    # A terminal event with no visible start (e.g. effect_completed at summary level
    # where effect_id is stripped) must NOT pair with itself into a fabricated 0ms.
    frames = [_frame("f1", "effect_completed", T2, phase="executing", status="completed")]
    s = build_spans(frames)[0]
    assert s.duration_ms is None
    assert s.closed is True  # the outcome is recorded, only the span length is unknown


def test_effect_pairing_needs_governed_detail_effect_id() -> None:
    frames = [
        _frame("f1", "effect_prepared", T0, phase="executing", status="prepared", facts={"effect_id": "e1"}),
        _frame("f2", "tool_started", T1, phase="executing", status="dispatched", facts={"effect_id": "e1"}, trace_seq=2),
        _frame("f3", "effect_completed", T3, phase="executing", status="completed", facts={"effect_id": "e1"}, trace_seq=3),
    ]
    spans = build_spans(frames)
    assert len(spans) == 1
    assert spans[0].duration_ms == 3000.0  # prepared -> completed
    assert spans[0].closed is True
    # At summary level facts are stripped -> effect_id invisible -> point spans.
    summary_frames = [{**f, "facts": {}, "governance": {"projection_level": "summary"}} for f in frames]
    assert len(build_spans(summary_frames)) == 3
    assert all(s.duration_ms is None for s in build_spans(summary_frames))


def test_effect_unknown_span_is_inferred_not_fact() -> None:
    frames = [
        _frame("f1", "tool_started", T0, phase="executing", status="dispatched", facts={"effect_id": "e1"}),
        _frame("f2", "effect_unknown", T5, phase="executing", status="unknown", facts={"effect_id": "e1"}, confidence=0.6, trace_seq=2),
    ]
    s = build_spans(frames)[0]
    assert s.duration_ms == 5000.0
    assert s.closed is False  # lost contact: outcome not established
    assert s.confidence == 0.6  # reuses the persisted P0-4 value
    assert s.band == BAND_INFERRED


# ── causal edges: declared vs gap-healed, orphan, cycle ──────────────


def test_declared_edge_is_solid_fact() -> None:
    frames = [
        _frame("f1", "run_started", T0, phase="starting"),
        _frame("f2", "task_dispatched", T1, phase="planning", branch_id="b1", trace_seq=2),
    ]
    view = build_trace_view(frames, causation={"ev-f2": "ev-f1"})
    declared = [e for e in view["edges"] if e["edge_kind"] == EDGE_DECLARED]
    assert len(declared) == 1
    assert declared[0]["from_span_id"] == "f1" and declared[0]["to_span_id"] == "f2"
    assert declared[0]["dashed"] is False
    assert declared[0]["confidence"] == 1.0
    assert view["stats"]["declared_count"] == 1
    assert view["stats"]["orphan_count"] == 0


def test_missing_causation_gap_heals_to_virtual_root_dashed() -> None:
    frames = [_frame("f1", "run_started", T0), _frame("f2", "task_dispatched", T1, trace_seq=2)]
    view = build_trace_view(frames)  # no causation recorded
    assert view["stats"]["declared_count"] == 0
    assert view["stats"]["gap_heal_count"] == 2
    assert view["stats"]["orphan_count"] == 0  # true roots are NOT orphans
    assert all(e["edge_kind"] == EDGE_GAP_HEALED for e in view["edges"])
    assert all(e["dashed"] is True and e["confidence"] == 0.4 for e in view["edges"])
    assert all(e["from_span_id"] == VIRTUAL_ROOT_ID for e in view["edges"])
    # the virtual root lives only in the causal layer, never a waterfall span
    assert VIRTUAL_ROOT_ID not in {s["span_id"] for s in view["spans"]}


def test_declared_but_unresolvable_parent_is_orphan() -> None:
    frames = [_frame("f1", "run_started", T0), _frame("f2", "task_dispatched", T1, trace_seq=2)]
    view = build_trace_view(frames, causation={"ev-f2": "ev-gone"})  # parent not visible
    assert view["stats"]["orphan_count"] == 1
    assert view["stats"]["declared_count"] == 0
    f2_edge = next(e for e in view["edges"] if e["to_span_id"] == "f2")
    assert f2_edge["edge_kind"] == EDGE_GAP_HEALED and f2_edge["dashed"] is True


def test_cycle_downgrades_to_root_without_crashing() -> None:
    frames = [_frame("f1", "run_started", T0), _frame("f2", "task_dispatched", T1, trace_seq=2)]
    view = build_trace_view(frames, causation={"ev-f1": "ev-f2", "ev-f2": "ev-f1"})
    assert view["stats"]["cyclic_count"] >= 1
    # the surviving declared edges form an acyclic graph (no span is its own ancestor)
    parent = {e["to_span_id"]: e["from_span_id"] for e in view["edges"] if e["edge_kind"] == EDGE_DECLARED}
    for start in parent:
        seen, node = set(), start
        while node in parent and node not in seen:
            seen.add(node)
            node = parent[node]
        assert node not in seen  # terminated at a root, not a loop


# ── clock correction: duration-preserving + idempotent ───────────────


def test_clock_skew_reanchors_child_preserving_duration() -> None:
    frames = [
        _frame("p", "run_started", T5, phase="starting"),  # parent at 5000ms
        _frame("c1", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1", trace_seq=2),
        _frame("c2", "progress", T2, phase="executing", status="completed", branch_id="b1", turn_id="t1", trace_seq=3),
    ]
    spans = build_spans(frames, causation={"ev-c1": "ev-p"})
    edges, _ = build_dag(spans)
    fixed = correct_clock_skew(spans, edges)
    child = next(s for s in fixed if s.span_id == "c1")
    parent = next(s for s in fixed if s.span_id == "p")
    assert child.start_ms == parent.start_ms + MIN_DELTA_MS
    assert child.duration_ms == 2000.0  # duration preserved across the shift
    # skew is an audit quantity; sub-ms float error at epoch scale (~1.8e12 ms) is
    # expected, so compare with a tolerance rather than exact equality.
    assert child.skew_correction_ms == pytest.approx(5000.0 + MIN_DELTA_MS, abs=1e-3)
    assert parent.skew_correction_ms == 0.0


def test_clock_skew_is_idempotent() -> None:
    frames = [
        _frame("p", "run_started", T5),
        _frame("c1", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1", trace_seq=2),
        _frame("c2", "progress", T2, phase="executing", status="completed", branch_id="b1", turn_id="t1", trace_seq=3),
    ]
    spans = build_spans(frames, causation={"ev-c1": "ev-p"})
    edges, _ = build_dag(spans)
    once = correct_clock_skew(spans, edges)
    twice = correct_clock_skew(once, edges)
    assert [(s.span_id, s.start_ms, s.duration_ms, s.skew_correction_ms) for s in once] == [
        (s.span_id, s.start_ms, s.duration_ms, s.skew_correction_ms) for s in twice
    ]


def test_no_skew_when_child_already_after_parent() -> None:
    frames = [
        _frame("p", "run_started", T0),
        _frame("c", "task_dispatched", T2, branch_id="b1", trace_seq=2),
    ]
    spans = build_spans(frames, causation={"ev-c": "ev-p"})
    edges, _ = build_dag(spans)
    fixed = correct_clock_skew(spans, edges)
    assert all(s.skew_correction_ms == 0.0 for s in fixed)


# ── governance: status level strips labels/refs, no leak ─────────────


def test_status_level_no_labels_no_declared_edges() -> None:
    frames = [
        _frame("f1", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1", summary="", source_refs=[], facts={}, level="status"),
        _frame("f2", "progress", T2, phase="executing", status="completed", branch_id="b1", turn_id="t1", summary="", source_refs=[], facts={}, level="status", trace_seq=2),
    ]
    view = build_trace_view(frames, causation={"ev-f2": "ev-f1"})
    assert view["projection_level"] == "status"
    assert all(s["label"] == "" for s in view["spans"])
    assert all(s["source_event_id"] is None for s in view["spans"])
    assert view["stats"]["declared_count"] == 0  # refs stripped -> no edge resolves
    assert all(e["edge_kind"] == EDGE_GAP_HEALED for e in view["edges"])
    # duration still derivable from turn_id (not level-gated), but no content leaks
    assert view["spans"][0]["duration_ms"] == 2000.0


def test_governed_detail_facts_not_dumped_into_spans() -> None:
    frames = [
        _frame("f1", "tool_started", T0, phase="executing", status="dispatched", facts={"effect_id": "e1", "reason": "secret-ish"}),
    ]
    view = build_trace_view(frames)
    span = view["spans"][0]
    assert "facts" not in span  # the mapper never copies the facts body
    assert "reason" not in span


# ── view shape: lanes, domain, stats, empty ──────────────────────────


def test_lanes_and_shown_total_stats() -> None:
    frames = [
        _frame("f1", "run_started", T0),
        _frame("f2", "progress", T0, phase="executing", status="running", branch_id="b1", turn_id="t1", trace_seq=2),
        _frame("f3", "progress", T2, phase="executing", status="completed", branch_id="b1", turn_id="t1", trace_seq=3),
        _frame("f4", "task_dispatched", T1, branch_id="b2", trace_seq=4),
    ]
    view = build_trace_view(frames)
    assert view["stats"]["frame_count"] == 4
    assert view["stats"]["span_count"] == 3  # f2+f3 folded
    assert [lane["id"] for lane in view["lanes"]] == ["b1", "b2", ROOT_LANE]
    assert view["time_domain"]["end_ms"] > view["time_domain"]["start_ms"]


def test_empty_frames_yield_empty_view() -> None:
    view = build_trace_view([])
    assert view["spans"] == [] and view["edges"] == [] and view["lanes"] == []
    assert view["run_id"] is None
    assert view["stats"]["frame_count"] == 0 and view["stats"]["span_count"] == 0
    assert view["time_domain"]["end_ms"] > view["time_domain"]["start_ms"]  # zero-width guard


def test_single_point_span_zero_width_guard() -> None:
    view = build_trace_view([_frame("f1", "run_started", T0)])
    assert view["time_domain"]["end_ms"] == view["time_domain"]["start_ms"] + 1.0