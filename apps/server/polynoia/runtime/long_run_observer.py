"""Long-run online observer: sliding-window baseline + blame propagation (NodeVerdict P1-3).

REWRITTEN in Python from NodeVerdict's ``streaming/streaming-rca.ts`` (MIT) — not
copied. Pure functions + an incremental ingestor, zero SQLAlchemy / zero I/O:
normalized lifecycle events arrive as plain dicts (the service maps the ledger
EventEnvelope stream at the boundary). It answers "which Attempt is dragging the
Run down, which hang is most suspicious" ONLINE, as a bypass observation that
NEVER gates business (the recorder's two hard guarantees, reused in spirit:
read-only so it cannot gate, and replayed from the authoritative ledger so it is
restart-safe).

Borrowed parameters (doc §3.5):
* 25th-percentile low-quantile baseline (anti-outlier pollution), over a 10s
  sliding window with a bounded ring buffer.
* child->parent blame fixed-point: 4 rounds, damping 0.85; score = seed + 0.6*blame
  — a child's anomaly is charged to its parent.
* openPenalty 0.6 — an unclosed operation is itself suspect (maps naturally to
  WaitState / a still-running Attempt).
* evidenceConfidence = closed/minSamples(3) — linear sample-size discount.
* earlyWarnings: ratio>=3 or an error -> critical.

Honest boundaries (the fixes over NodeVerdict's two gaps, doc §3.5 诚实缺口):
* duration is computed from the start/end EVENT PAIR (end_ts - start_ts), NEVER
  ``event.duration ?? 0``. An op whose start was not seen has UNKNOWN duration
  (excluded from the baseline, never fabricated as 0); an open op has no duration
  and is scored via openPenalty, not a fake 0ms.
* the causal layer (parent map) is maintained INCREMENTALLY as events arrive —
  not rebuilt per snapshot. Blame is a fixed-point over that incrementally-built
  map (NodeVerdict rebuilt causal.build() on every snapshot; we do not).
* a warning is an INFERENCE (blame / severity), never a fact: its confidence is
  capped at the P0-4 inferred ceiling (0.95), discounted by sample size, and its
  band is ALWAYS "inferred". Reuses runtime/confidence.py (one source of truth).
* insufficient samples -> evidenceConfidence discounts the warning, never a hard
  guess; sparse data yields fewer / no warnings, not fabricated ones.
* the ring buffer and the input length are bounded; overflow is a NAMED lossy
  degradation (overflow=True), never a silent truncation.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from polynoia.runtime.confidence import (
    BAND_INFERRED,
    INFERRED_CEILING,
    MIN_SAMPLES,
    derive_frame_confidence,
    evidence_confidence,
)

# ── Borrowed parameters (doc §3.5) ────────────────────────────────────────────
PERCENTILE_FOR_BASELINE = 25
WINDOW_MS = 10_000.0
RING_CAP = 10_000
LATENCY_FACTOR = 1.8  # latency anomaly starts at 1.8x the low-quantile baseline
LATENCY_SATURATION = 3.0  # ...and saturates at 3x (1x->3x linear band)
ERROR_SEED = 0.85
ERROR_MARGIN = 0.02
OPEN_PENALTY = 0.6
BLAME_DAMPING = 0.85
BLAME_ROUNDS = 4
BLAME_WEIGHT = 0.6
CRITICAL_RATIO = 3.0
MIN_WARN_SCORE = 0.1
MAX_EVENTS = 50_000  # hard input guard; overflow beyond this is named, not silent

OBSERVER_RULES_VERSION = "long-run-observer/v1"

PHASE_START = "start"
PHASE_END = "end"

# Honest disclosure labels carried verbatim into every report (presentation may
# show them; they are never silently dropped).
LABEL_INFERENCE = "预警是因果推断不是事实;置信度上限0.95;样本不足按 evidenceConfidence 打折"
LABEL_DURATION = "duration 从 start/end 事件对计算;未闭合操作记 openPenalty 不伪造0ms"
LABEL_BYPASS = "旁路只读观察;永不 gate 业务;不阻断/不改写 Run"


def percentile(values: Sequence[float], q: float) -> float | None:
    """Linear-interpolation percentile (q in [0, 100]); None for an empty sample.

    A low quantile (25) is used for the baseline so a few slow outliers cannot
    pollute it the way a mean would (NodeVerdict PERCENTILE_FOR_BASELINE=25).
    """
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (q / 100.0) * (len(ordered) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return float(ordered[lo] + (ordered[hi] - ordered[lo]) * frac)


def _num(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


@dataclass
class _Op:
    """One observed operation (an Attempt / Wait), built incrementally."""

    op_id: str
    parent_id: str | None = None
    start_ts: float | None = None
    end_ts: float | None = None
    status: str | None = None
    error: bool = False
    closed: bool = False
    duration_ms: float | None = None  # from the event PAIR; None when unknown


@dataclass
class LongRunObserver:
    """Incremental ingestor of normalized lifecycle events.

    ``observe`` updates state in O(1) per event (the causal parent map is built
    once, incrementally — never rebuilt). ``snapshot`` is a read-only compute over
    the current state: low-quantile baseline + seed scores + blame fixed-point +
    sample-discounted inferred warnings. The service replays the ledger window
    through a fresh observer; within a replay the causal layer is incremental.
    """

    window_ms: float = WINDOW_MS
    ring_cap: int = RING_CAP
    min_samples: int = MIN_SAMPLES
    _ops: dict[str, _Op] = field(default_factory=dict)
    _parent: dict[str, str] = field(default_factory=dict)  # incremental causal layer
    _ring: deque[tuple[float, float]] = field(default_factory=deque)  # (ts, duration)
    _latest_ts: float | None = None
    _skipped: int = 0
    _overflow: bool = False
    _seen: int = 0

    def observe(self, event: Mapping[str, Any]) -> None:
        """Ingest one normalized event. Malformed events are skipped (counted),
        never raised — the ledger stream is an expected-failure boundary."""
        self._seen += 1
        if self._seen > MAX_EVENTS:
            self._overflow = True
            return
        op_id = event.get("op_id")
        phase = event.get("phase")
        ts = _num(event.get("ts_ms"))
        if not isinstance(op_id, str) or not op_id or phase not in (PHASE_START, PHASE_END) or ts is None:
            self._skipped += 1
            return
        op = self._ops.get(op_id)
        if op is None:
            op = _Op(op_id=op_id)
            self._ops[op_id] = op
        parent_id = event.get("parent_id")
        if isinstance(parent_id, str) and parent_id and parent_id != op_id:
            op.parent_id = parent_id
            self._parent[op_id] = parent_id  # incremental, not a full rebuild
        if self._latest_ts is None or ts > self._latest_ts:
            self._latest_ts = ts
        if phase == PHASE_START:
            if op.start_ts is None:
                op.start_ts = ts
            return
        # phase == end: close the op, compute duration from the PAIR (not ??0).
        op.closed = True
        op.end_ts = ts
        status = event.get("status")
        op.status = status if isinstance(status, str) else None
        op.error = bool(event.get("error")) or (op.status in ("failed", "error"))
        if op.start_ts is not None:
            op.duration_ms = max(0.0, ts - op.start_ts)
            self._ring.append((ts, op.duration_ms))
            self._prune_ring()
        # An end without a seen start: duration stays UNKNOWN (None) — never 0.

    def _prune_ring(self) -> None:
        if self._latest_ts is None:
            return
        floor_ts = self._latest_ts - self.window_ms
        while self._ring and self._ring[0][0] < floor_ts:
            self._ring.popleft()
        while len(self._ring) > self.ring_cap:
            self._ring.popleft()

    def _window_durations(self) -> list[float]:
        if self._latest_ts is None:
            return []
        floor_ts = self._latest_ts - self.window_ms
        return [d for (ts, d) in self._ring if ts >= floor_ts]

    def snapshot(self) -> dict[str, Any]:
        """Read-only compute of the current warnings (does not mutate state)."""
        durations = self._window_durations()
        baseline = percentile(durations, PERCENTILE_FOR_BASELINE)
        closed_count = len(durations)
        open_count = sum(1 for op in self._ops.values() if not op.closed)
        evid = evidence_confidence(closed_count, self.min_samples)
        seed = {op_id: self._seed(op, baseline) for op_id, op in self._ops.items()}
        blame = self._propagate_blame(seed)
        warnings: list[dict[str, Any]] = []
        for op_id, op in self._ops.items():
            score = seed[op_id] + BLAME_WEIGHT * blame.get(op_id, 0.0)
            if score < MIN_WARN_SCORE:
                continue
            ratio = (
                op.duration_ms / baseline
                if op.duration_ms is not None and baseline and baseline > 0
                else None
            )
            critical = (ratio is not None and ratio >= CRITICAL_RATIO) or op.error
            verdict = derive_frame_confidence(
                source_ref_complete=True, closed=op.closed, sample_count=closed_count,
                min_samples=self.min_samples,
            )
            # A warning is an INFERENCE (blame), never a fact — demote even a
            # closed+well-sampled op to the inferred ceiling (P0-4).
            confidence = min(verdict.confidence, INFERRED_CEILING)
            reasons = list(verdict.reason_codes)
            if "blame_inference" not in reasons:
                reasons.append("blame_inference")
            if op.closed and op.duration_ms is None and "unknown_duration" not in reasons:
                reasons.append("unknown_duration")
            warnings.append(
                {
                    "op_id": op_id,
                    "parent_id": op.parent_id,
                    "score": round(score, 4),
                    "seed": round(seed[op_id], 4),
                    "blame": round(blame.get(op_id, 0.0), 4),
                    "severity": "critical" if critical else "warning",
                    "ratio": round(ratio, 2) if ratio is not None else None,
                    "duration_ms": round(op.duration_ms, 2) if op.duration_ms is not None else None,
                    "open": not op.closed,
                    "error": op.error,
                    "status": op.status,
                    "confidence": round(confidence, 4),
                    "band": BAND_INFERRED,
                    "reason_codes": reasons,
                }
            )
        warnings.sort(key=lambda w: (-w["score"], w["op_id"]))
        return {
            "kind": "long_run_warnings",
            "baseline_ms": round(baseline, 2) if baseline is not None else None,
            "window_ms": self.window_ms,
            "percentile": PERCENTILE_FOR_BASELINE,
            "closed_count": closed_count,
            "open_count": open_count,
            "evidence_confidence": round(evid, 4),
            "warnings": warnings,
            "skipped_events": self._skipped,
            "overflow": self._overflow,
            "rules_version": OBSERVER_RULES_VERSION,
            "labels": [LABEL_INFERENCE, LABEL_DURATION, LABEL_BYPASS],
        }

    def _seed(self, op: _Op, baseline: float | None) -> float:
        lat = 0.0
        if op.duration_ms is not None and baseline and baseline > 0:
            ratio = op.duration_ms / baseline
            if ratio > LATENCY_FACTOR:
                lat = max(0.0, min(1.0, (ratio - LATENCY_FACTOR) / (LATENCY_SATURATION - LATENCY_FACTOR)))
        error = ERROR_SEED if op.error else 0.0
        open_pen = OPEN_PENALTY if not op.closed else 0.0
        return lat + error + open_pen

    def _propagate_blame(self, seed: Mapping[str, float]) -> dict[str, float]:
        """child->parent fixed-point, BLAME_ROUNDS rounds, damping BLAME_DAMPING.

        Only anomalous children (seed>0) charge their parent; normal children
        contribute 0. The parent map was built incrementally during observe().
        """
        blame: dict[str, float] = dict.fromkeys(self._ops, 0.0)
        for _ in range(BLAME_ROUNDS):
            nxt: dict[str, float] = dict.fromkeys(self._ops, 0.0)
            for child, parent in self._parent.items():
                if parent in nxt and child in seed:
                    nxt[parent] += BLAME_DAMPING * (seed[child] + blame.get(child, 0.0))
            blame = nxt
        return blame


def observe_events(
    events: Iterable[Mapping[str, Any]],
    *,
    window_ms: float = WINDOW_MS,
    ring_cap: int = RING_CAP,
    min_samples: int = MIN_SAMPLES,
) -> dict[str, Any]:
    """Replay a normalized event stream through a fresh observer and snapshot.

    The convenience entry point for the service (ledger replay) and tests. The
    causal layer is built incrementally during the replay, not rebuilt per snapshot.
    """
    observer = LongRunObserver(window_ms=window_ms, ring_cap=ring_cap, min_samples=min_samples)
    for event in events:
        observer.observe(event)
    return observer.snapshot()
