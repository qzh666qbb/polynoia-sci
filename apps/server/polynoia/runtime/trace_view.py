"""Execution-level Trace view mapper: governed frames -> waterfall + causal DAG
(NodeVerdict P0-1, 系统总体设计 §10.3-10.5, §11.5; 借鉴方案 §3.4/§3.6/§3.10/§6.3).

Pattern borrowed from NodeVerdict (MIT) ``causal-rebuilder`` / ``trace-aggregator``
/ ``span-tree.correctClockSkew`` — REWRITTEN for Python, not copied. The causal DAG
is the SINGLE source of truth: the waterfall is an ordered projection of its nodes,
never a second "waterfall guesses its own parents" logic (§3.4).

Polynoia is stronger than NodeVerdict here: ``EventEnvelope.causation_event_id`` is
an explicit recorded parent, so there is NO containment heuristic. An edge is either
DECLARED (a recorded causation link -> fact, solid) or GAP_HEALED (the declared parent
is missing/invisible -> inferred, dashed, low). A missing causation link is honestly
healed to a virtual root, never drawn as a solid declared edge.

Governance: this mapper consumes ONLY already-projected, level-narrowed TraceFrames
(``PROJECTOR.list_frames``). It never reads the raw ledger and never expands a frame
beyond its ``projection_level`` — at ``status`` level summaries/refs are stripped, so
labels are empty and no causal edge can be resolved (honest degradation, no leak).

Duration is computed from lifecycle event PAIRS (start -> terminal), never the
``event.duration ?? 0`` shortcut NodeVerdict relies on (§3.5 缺口). An unpairable
operation has ``duration_ms=None`` (unknown), rendered as a point marker — not a
fabricated zero-width bar.

Pure module: zero SQLAlchemy / I/O (pytest-direct, §7.4).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any

from polynoia.runtime.confidence import (
    CONFIDENCE_RULES_VERSION,
    EDGE_DECLARED,
    EDGE_GAP_HEALED,
    band_for_confidence,
    derive_edge_confidence,
)

# §3.6: a child may not start before its causal parent; re-anchor by at least this
# much, preserving duration. Small enough to be invisible, large enough to order.
MIN_DELTA_MS = 0.001

# The synthetic heal target. It lives ONLY in the causal layer — it is never a
# waterfall span (§3.4 虚拟节点不出 span).
VIRTUAL_ROOT_ID = "virtual:root"
ROOT_LANE = "root"

# Effect lifecycle kinds (paired by effect_id when governed_detail exposes it).
_EFFECT_KINDS = frozenset(
    {"effect_prepared", "tool_started", "effect_completed", "tool_failed", "effect_unknown"}
)
# Terminal kinds that establish an outcome (closed). effect_unknown is terminal in
# time but its OUTCOME is not established -> unclosed (P0-4 discounts it to 0.6).
_CLOSED_END_KINDS = frozenset({"effect_completed", "tool_failed", "run_failed"})
_UNCLOSED_KINDS = frozenset({"effect_unknown"})
_CLOSED_END_STATUSES = frozenset({"completed", "failed", "cancelled"})


def epoch_ms(iso: str | None) -> float | None:
    """ISO occurred_at -> epoch milliseconds. Naive timestamps are UTC (storage
    convention). Unparseable/absent -> None, never a fabricated 0."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp() * 1000.0


def _source_event_id(frame: dict[str, Any]) -> str | None:
    """The recorded event a frame cites (summary+ level). Empty at status level."""
    refs = frame.get("source_refs") or []
    for ref in refs:
        if ref.get("type") == "runtime_event" and ref.get("id"):
            return ref["id"]
    return refs[0].get("id") if refs else None


def _lifecycle_key(frame: dict[str, Any]) -> tuple[str, ...] | None:
    """Group frames that belong to one operation lifecycle. None -> point span."""
    kind = frame.get("kind")
    if kind == "progress" and frame.get("phase") == "executing" and frame.get("turn_id"):
        return ("attempt", frame.get("branch_id") or "", frame["turn_id"])
    if kind in _EFFECT_KINDS:
        effect_id = (frame.get("facts") or {}).get("effect_id")
        if effect_id:
            return ("effect", effect_id)
    return None


def _is_terminal(frame: dict[str, Any]) -> bool:
    kind = frame.get("kind")
    if kind in _CLOSED_END_KINDS or kind in _UNCLOSED_KINDS:
        return True
    return (
        kind == "progress"
        and frame.get("phase") == "executing"
        and frame.get("status") in _CLOSED_END_STATUSES
    )


def _is_unclosed(frame: dict[str, Any]) -> bool:
    return frame.get("kind") in _UNCLOSED_KINDS or frame.get("status") == "unknown"


@dataclass(frozen=True)
class Span:
    """One waterfall row: a lifecycle operation (or a point event) in time."""

    span_id: str
    lane: str
    kind: str
    phase: str | None
    status: str | None
    label: str
    start_ms: float
    duration_ms: float | None
    confidence: float
    band: str
    closed: bool
    source_event_id: str | None
    parent_event_id: str | None
    trace_seq: int
    occurred_at: str
    frame_ids: tuple[str, ...]
    skew_correction_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "span_id": self.span_id,
            "lane": self.lane,
            "kind": self.kind,
            "phase": self.phase,
            "status": self.status,
            "label": self.label,
            "start_ms": self.start_ms,
            "duration_ms": self.duration_ms,
            "confidence": self.confidence,
            "band": self.band,
            "closed": self.closed,
            "source_event_id": self.source_event_id,
            "parent_event_id": self.parent_event_id,
            "trace_seq": self.trace_seq,
            "occurred_at": self.occurred_at,
            "frame_ids": list(self.frame_ids),
            "skew_correction_ms": self.skew_correction_ms,
            "end_ms": self.start_ms + self.duration_ms if self.duration_ms is not None else None,
        }


@dataclass(frozen=True)
class Edge:
    """A causal-DAG edge. DECLARED is solid (fact); GAP_HEALED is dashed (inferred)."""

    from_span_id: str
    to_span_id: str
    edge_kind: str
    confidence: float
    band: str
    dashed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "from_span_id": self.from_span_id,
            "to_span_id": self.to_span_id,
            "edge_kind": self.edge_kind,
            "confidence": self.confidence,
            "band": self.band,
            "dashed": self.dashed,
        }


def _make_span(group: list[dict[str, Any]], causation: dict[str, str | None]) -> Span:
    """Fold one lifecycle group (or a single point frame) into a display span."""
    ordered = sorted(group, key=lambda f: (epoch_ms(f.get("occurred_at")) or 0.0, f["trace_seq"]))
    start = ordered[0]
    terminals = [f for f in ordered if _is_terminal(f)]
    end = terminals[-1] if terminals else None
    start_ms = epoch_ms(start.get("occurred_at")) or 0.0
    duration_ms: float | None = None
    # Only a DISTINCT start/end pair establishes a duration. A lone terminal frame
    # (no visible start) has an unknown duration -> None, never a fabricated 0.
    if end is not None and end["id"] != start["id"]:
        end_ms = epoch_ms(end.get("occurred_at"))
        if end_ms is not None and end_ms >= start_ms:
            duration_ms = end_ms - start_ms
    closed = end is not None and not _is_unclosed(end)
    # Reuse the persisted P0-4 confidence of the outcome frame (or the start when
    # still open). band_for_confidence is the exact presentation inverse — the view
    # never re-derives signals, it colors what the write path already established.
    representative = end if end is not None else start
    confidence = float(representative.get("confidence", 1.0))
    source_event_id = _source_event_id(start)
    parent_event_id = causation.get(source_event_id) if source_event_id else None
    label = (end or start).get("summary") or start.get("summary") or ""
    return Span(
        span_id=start["id"],
        lane=start.get("branch_id") or ROOT_LANE,
        kind=representative.get("kind") or start.get("kind") or "progress",
        phase=representative.get("phase"),
        status=(end or start).get("status"),
        label=label,
        start_ms=start_ms,
        duration_ms=duration_ms,
        confidence=confidence,
        band=band_for_confidence(confidence),
        closed=closed,
        source_event_id=source_event_id,
        parent_event_id=parent_event_id,
        trace_seq=min(f["trace_seq"] for f in group),
        occurred_at=start.get("occurred_at") or "",
        frame_ids=tuple(f["id"] for f in ordered),
    )


def build_spans(
    frames: list[dict[str, Any]], causation: dict[str, str | None] | None = None
) -> list[Span]:
    """Fold governed frames into lifecycle spans, ordered by (start_ms, trace_seq)."""
    causation = causation or {}
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    points: list[dict[str, Any]] = []
    for frame in frames:
        key = _lifecycle_key(frame)
        if key is None:
            points.append(frame)
        else:
            groups.setdefault(key, []).append(frame)
    spans = [_make_span(g, causation) for g in groups.values()]
    spans.extend(_make_span([f], causation) for f in points)
    spans.sort(key=lambda s: (s.start_ms, s.trace_seq, s.span_id))
    return spans


def build_dag(spans: list[Span]) -> tuple[list[Edge], dict[str, Any]]:
    """Resolve causal edges from recorded parent links. The DAG is the source.

    DECLARED: parent_event_id resolves to another visible span -> fact, solid.
    GAP_HEALED: the declared parent is missing/invisible (or absent) -> healed to
    the virtual root, inferred, dashed. A declared-but-unresolvable parent is an
    orphan (evidence broken); a true root (no declared parent) is NOT an orphan.
    Cycles among declared edges are downgraded to the root rather than crashing.
    """
    by_event = {s.source_event_id: s for s in spans if s.source_event_id}
    declared: dict[str, str] = {}  # child span_id -> parent span_id
    orphan_ids: set[str] = set()
    for span in spans:
        if not span.parent_event_id:
            continue
        parent = by_event.get(span.parent_event_id)
        if parent is not None and parent.span_id != span.span_id:
            declared[span.span_id] = parent.span_id
        else:
            orphan_ids.add(span.span_id)

    # Cycle detection (DFS back-edges): downgrade the offending child to the root.
    cyclic_ids: set[str] = set()
    state: dict[str, int] = {}  # 0=unvisited 1=in-stack 2=done

    def visit(node: str) -> None:
        state[node] = 1
        parent = declared.get(node)
        if parent is not None:
            if state.get(parent, 0) == 1:
                cyclic_ids.add(node)
            elif state.get(parent, 0) == 0:
                visit(parent)
        state[node] = 2

    for span in spans:
        if state.get(span.span_id, 0) == 0:
            visit(span.span_id)
    for node in cyclic_ids:
        declared.pop(node, None)

    edges: list[Edge] = []
    declared_verdict = derive_edge_confidence(EDGE_DECLARED)
    healed_verdict = derive_edge_confidence(EDGE_GAP_HEALED)
    for span in spans:
        parent_id = declared.get(span.span_id)
        if parent_id is not None:
            edges.append(
                Edge(
                    from_span_id=parent_id,
                    to_span_id=span.span_id,
                    edge_kind=EDGE_DECLARED,
                    confidence=declared_verdict.confidence,
                    band=declared_verdict.band,
                    dashed=False,
                )
            )
        else:
            edges.append(
                Edge(
                    from_span_id=VIRTUAL_ROOT_ID,
                    to_span_id=span.span_id,
                    edge_kind=EDGE_GAP_HEALED,
                    confidence=healed_verdict.confidence,
                    band=healed_verdict.band,
                    dashed=True,
                )
            )
    confidence_counts = {"fact": 0, "inferred": 0, "unknown": 0}
    for span in spans:
        confidence_counts[span.band] = confidence_counts.get(span.band, 0) + 1
    stats = {
        "declared_count": len(declared),
        "gap_heal_count": len(spans) - len(declared),
        "orphan_count": len(orphan_ids),
        "cyclic_count": len(cyclic_ids),
        "confidence_counts": confidence_counts,
    }
    return edges, stats


def correct_clock_skew(spans: list[Span], edges: list[Edge]) -> list[Span]:
    """Duration-preserving, idempotent re-anchor of child-before-parent (§3.6).

    Along DECLARED edges only, a child that starts before its parent is shifted to
    ``parent.start + MIN_DELTA_MS``; the whole subtree shifts by the same delta so
    every duration is preserved. ``skew_correction_ms`` accumulates auditably.
    Applying this twice is a no-op (adjusted starts already satisfy the order).
    """
    children: dict[str, list[str]] = {}
    parent_of: dict[str, str] = {}
    for edge in edges:
        if edge.edge_kind == EDGE_DECLARED:
            children.setdefault(edge.from_span_id, []).append(edge.to_span_id)
            parent_of[edge.to_span_id] = edge.from_span_id
    by_id = {s.span_id: s for s in spans}
    adjusted: dict[str, Span] = {}

    # Topological order (parents before children) over the declared DAG.
    indegree = {s.span_id: 0 for s in spans}
    for child in parent_of:
        indegree[child] += 1
    queue = sorted(sid for sid, deg in indegree.items() if deg == 0)
    order: list[str] = []
    while queue:
        node = queue.pop(0)
        order.append(node)
        for child in sorted(children.get(node, [])):
            indegree[child] -= 1
            if indegree[child] == 0:
                queue.append(child)
    # Any node left out (defensive: a cycle slipped through) keeps its raw start.
    order.extend(sid for sid in by_id if sid not in set(order))

    for sid in order:
        span = by_id[sid]
        parent_id = parent_of.get(sid)
        if parent_id is None or parent_id not in adjusted:
            adjusted[sid] = span
            continue
        parent = adjusted[parent_id]
        floor = parent.start_ms + MIN_DELTA_MS
        if span.start_ms < floor:
            delta = floor - span.start_ms
            adjusted[sid] = replace(
                span,
                start_ms=span.start_ms + delta,
                skew_correction_ms=span.skew_correction_ms + delta,
            )
        else:
            adjusted[sid] = span
    return [adjusted[s.span_id] for s in spans]


def build_trace_view(
    frames: list[dict[str, Any]], *, causation: dict[str, str | None] | None = None
) -> dict[str, Any]:
    """Governed frames -> {spans, edges, lanes, time_domain, stats}. Pure.

    The waterfall (``spans``) is an ordered projection of the causal DAG nodes;
    there is no second parent-guessing path. ``projection_level`` is reported so the
    UI can show an honest disclosure banner; the mapper never widens it.
    """
    spans = build_spans(frames, causation)
    edges, stats = build_dag(spans)
    spans = correct_clock_skew(spans, edges)
    spans.sort(key=lambda s: (s.lane, s.start_ms, s.trace_seq, s.span_id))

    governance = (frames[0].get("governance") or {}) if frames else {}
    run_id = frames[0].get("run_id") if frames else None
    conv_id = frames[0].get("conv_id") if frames else None

    lane_ids = sorted({s.lane for s in spans})
    lanes = [
        {
            "id": lane,
            "span_count": sum(1 for s in spans if s.lane == lane),
        }
        for lane in lane_ids
    ]
    starts = [s.start_ms for s in spans]
    ends = [s.start_ms + s.duration_ms for s in spans if s.duration_ms is not None]
    domain_start = min(starts) if starts else 0.0
    domain_end = max([*starts, *ends]) if starts else 0.0
    if domain_end <= domain_start:
        domain_end = domain_start + 1.0  # zero-width guard: a visible 1ms domain

    stats = {
        **stats,
        "frame_count": len(frames),
        "span_count": len(spans),
        "skew_corrected_count": sum(1 for s in spans if s.skew_correction_ms > 0.0),
    }
    return {
        "run_id": run_id,
        "conv_id": conv_id,
        "projection_level": governance.get("projection_level", "summary"),
        "decision": governance.get("decision"),
        "reason_code": governance.get("reason_code"),
        "virtual_root_id": VIRTUAL_ROOT_ID,
        "spans": [s.to_dict() for s in spans],
        "edges": [e.to_dict() for e in edges],
        "lanes": lanes,
        "time_domain": {"start_ms": domain_start, "end_ms": domain_end},
        "stats": stats,
        "rules_version": CONFIDENCE_RULES_VERSION,
    }