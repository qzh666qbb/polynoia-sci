"""Event-level trace differential: banded DP align + noise model + severity (NodeVerdict P0-2).

Pipeline REWRITTEN in Python from NodeVerdict's ``src/shared/differential/``
(fingerprint / align / noise-model / semantic-differ / regression-scoring /
divergence, MIT) — not copied. Pure functions, zero SQLAlchemy / zero I/O: two
event sequences arrive as plain dicts (the caller parses the ledger at the
boundary). This complements ``metric_contract`` (metric-level "did it pass?")
with an event-level "where did baseline and candidate diverge, and is the
divergence noise or a regression?".

Six stages (doc §3.3):
* fingerprint   — drop run-specific keys, quantize numbers, cap depth, sort keys;
                  split a STRUCTURE signature from a VALUE signature.
* banded align  — edit distance GAP=2 / SUB_VALUE=1 / SUB_STRUCTURE=5, common
                  prefix/suffix trim, largest-feasible-band binary search under
                  MAX_BAND / MAX_CELLS, two-row rolling score + windowed choices.
* noise mask    — configurable agent noise kinds (LLM retry / poll / approval
                  wait) + idle gap after a CLOSED event; masked events never
                  become divergences.
* semantic differ — five structural change types; value jitter filtered out by
                  DEFAULT (LLM runs are non-deterministic, so only structural
                  changes are reported unless explicitly asked otherwise).
* regression score — severity = confidence x impact, breadth over channels.
* causal classify — cause / effect / AMBIGUOUS (honest three-state, never forced).

Honest boundaries (never overclaim):
* A value-only difference is NOT a regression by default. LLM execution jitter is
  expected; ``structural_only=True`` drops it. Turning it off is a human choice.
* ``ambiguous`` stays ambiguous — the classifier never invents a cause/effect link
  it cannot support from channel/error evidence.
* Divergence confidence is an INFERENCE about causality, capped at 0.95 (the P0-4
  inferred ceiling); the structural change itself is observed, the blame is not.
* The band budget bounds work to MAX_CELLS. When even the largest feasible band
  cannot span the length gap, the overflow tail is converted to gaps and
  ``overflow=True`` is reported — a named lossy degradation, never a silent pass.
* choices backtrack is O(n*band) memory (the score is two rows). No "O(band)
  memory" claim is made for the whole aligner.
* Similarity is a normalized edit-distance ratio, NOT a statistical-significance
  measure. No benchmark timing is claimed here; the NodeVerdict BENCH_DIFF 5s
  acceptance is a reference only and its "well under a second" claim was untested.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from polynoia.domain.errors import ErrorCode, Result, err, ok

# ── Cost model + budgets (doc §3.3 ②) ─────────────────────────────────────────
GAP = 2
SUB_VALUE = 1
SUB_STRUCTURE = 5
MAX_BAND = 2048
MAX_CELLS = 40_000_000
MAX_EVENTS = 50_000  # hard input guard; the band budget bounds the DP work below this

# ── Fingerprint (doc §3.3 ①) ──────────────────────────────────────────────────
PRECISION = 1e4  # numbers quantized to 1e-4
MAX_DEPTH = 8
# Polynoia run-specific keys + NodeVerdict's time/id keys: never part of a signature.
DEFAULT_IGNORE_KEYS = frozenset(
    {
        "run_id", "attempt_id", "conv_id", "branch_id", "turn_id", "seed",
        "timestamp", "time", "now", "hrtime", "monotonic_time", "occurred_at",
        "recorded_at", "event_id", "aggregate_id", "aggregate_seq", "global_seq",
        "correlation_id", "idempotency_key", "actor_principal_id", "session_id",
        "request_id", "request.id", "trace_id", "trace.id", "span_id", "span.id",
        "payload_ref", "payload_hash", "schema_version",
    }
)

# ── Noise model (doc §3.3 ③, adapted to agent runs) ───────────────────────────
DEFAULT_NOISE_PREFIXES = (
    "llm.retry", "llm.stream", "tool.poll", "approval.wait", "runtime.waiting",
    "gc", "timer", "dns", "net.idle",
)
IDLE_GAP_MS = 50.0  # an idle gap longer than this, after a CLOSED event, is noise
TERMINAL_STATUSES = frozenset(
    {"completed", "error", "failed", "cancelled", "expired", "finished", "closed", "denied"}
)

# ── Semantic differ + scoring (doc §3.3 ④⑤⑥) ──────────────────────────────────
MIN_SIG = 0.3
SIG_DROP = 0.6  # value jitter below this significance is discarded
MIN_DELTA_MS = 1.0
CHANGE_TYPES = (
    "error-introduced", "stack-change", "event-inserted", "event-missing", "channel-sequence",
)
# Base significance per structural change type (observed structure, not blame).
_BASE_SIG = {
    "error-introduced": 0.9, "event-missing": 0.85, "stack-change": 0.8,
    "event-inserted": 0.7, "channel-sequence": 0.6,
}
INFERRED_CEILING = 0.95  # causal blame is an inference (P0-4)
INFERRED_FLOOR = 0.3

DIFF_LABEL = "事件差分默认只报结构变化;LLM 值抖动非回归;ambiguous 不强行归因;置信度是因果推断非事实"
OVERFLOW_LABEL = "带宽预算溢出尾部转 gap,是有损降级非静默通过"


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# ── Stage 1: fingerprint ──────────────────────────────────────────────────────
def _canonicalize(value: Any, depth: int, ignore: frozenset[str]) -> Any:
    """Quantize numbers, cap depth, sort keys, drop ignore keys at every level."""
    if depth > MAX_DEPTH:
        return "[depth]"
    if _is_number(value):
        return math.trunc(value * PRECISION) / PRECISION
    if isinstance(value, Mapping):
        return {
            k: _canonicalize(v, depth + 1, ignore)
            for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))
            if k not in ignore
        }
    if isinstance(value, (list, tuple)):
        return [_canonicalize(v, depth + 1, ignore) for v in value]
    return value


def _kind(event: Mapping[str, Any]) -> str:
    return str(event.get("kind") or event.get("event_type") or "")


def _payload(event: Mapping[str, Any]) -> Mapping[str, Any]:
    p = event.get("payload")
    if isinstance(p, Mapping):
        return p
    f = event.get("facts")
    return f if isinstance(f, Mapping) else {}


def _has_error(event: Mapping[str, Any]) -> bool:
    if event.get("error"):
        return True
    return str(event.get("status") or "") in {"error", "failed", "denied"}


def _is_closed(event: Mapping[str, Any]) -> bool:
    if event.get("closed") is True:
        return True
    status = str(event.get("status") or "")
    if status in TERMINAL_STATUSES:
        return True
    kind = _kind(event)
    return kind.endswith(("_completed", "_finished", "_failed", "_error", ".error", ".completed"))


def _stack_shape(event: Mapping[str, Any]) -> int:
    stack = event.get("stack")
    if isinstance(stack, (list, tuple)):
        return len(stack)
    if isinstance(stack, str) and stack:
        return stack.count("\n") + 1
    return 0


def _has_parent(event: Mapping[str, Any]) -> bool:
    return bool(event.get("causation_event_id") or event.get("parent"))


def structure_key(event: Mapping[str, Any]) -> tuple:
    """Content-free STRUCTURE signature: kind + error + closed + causal/stack shape.

    Numeric payload values are deliberately excluded — a value-only change keeps
    the same structure key and is therefore SUB_VALUE, not SUB_STRUCTURE.
    """
    return (
        _kind(event),
        _has_error(event),
        _is_closed(event),
        _has_parent(event),
        _stack_shape(event),
    )


def value_key(event: Mapping[str, Any], ignore: frozenset[str] = DEFAULT_IGNORE_KEYS) -> str:
    """Canonical VALUE signature: quantized, depth-capped, key-sorted payload JSON."""
    canon = _canonicalize(dict(_payload(event)), 0, ignore)
    return json.dumps(canon, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def fingerprint(
    event: Mapping[str, Any], ignore: frozenset[str] = DEFAULT_IGNORE_KEYS
) -> tuple[tuple, str]:
    return (structure_key(event), value_key(event, ignore))


# ── Stage 3: noise mask ───────────────────────────────────────────────────────
@dataclass(frozen=True)
class NoiseConfig:
    prefixes: tuple[str, ...] = DEFAULT_NOISE_PREFIXES
    idle_gap_ms: float = IDLE_GAP_MS
    enabled: bool = True


def _event_time_ms(event: Mapping[str, Any]) -> float | None:
    t = event.get("t_ms")
    if _is_number(t):
        return float(t)
    raw = event.get("occurred_at")
    if not isinstance(raw, str) or not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.timestamp() * 1000.0
    except ValueError:
        return None


def noise_mask(
    events: Sequence[Mapping[str, Any]], config: NoiseConfig | None = None
) -> list[bool]:
    """Per-trace mask: True where an event is configurable noise.

    A kind matching a noise prefix is noise. An idle gap longer than idle_gap_ms
    whose PRECEDING event is closed is noise (the wait itself, not the work). The
    mask never deletes events — alignment still sees them; the differ drops them.
    """
    cfg = config or NoiseConfig()
    if not cfg.enabled:
        return [False] * len(events)
    mask: list[bool] = []
    prev_time: float | None = None
    prev_closed = False
    for event in events:
        kind = _kind(event)
        noisy = any(kind.startswith(p) for p in cfg.prefixes)
        t = _event_time_ms(event)
        if (
            not noisy and t is not None and prev_time is not None and prev_closed
            and t - prev_time > cfg.idle_gap_ms
        ):
            noisy = True
        mask.append(noisy)
        if t is not None:
            prev_time = t
        prev_closed = _is_closed(event)
    return mask


# ── Stage 2: banded DP align ──────────────────────────────────────────────────
@dataclass(frozen=True)
class Alignment:
    ops: tuple[tuple[int, int, str], ...]  # (baseline_index, candidate_index, op); -1 = gap
    cost: float
    band_used: int
    overflow: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "ops": [list(o) for o in self.ops],
            "cost": self.cost,
            "band_used": self.band_used,
            "overflow": self.overflow,
        }


def _sub_cost(fa: tuple[tuple, str], fb: tuple[tuple, str]) -> float:
    if fa[0] != fb[0]:
        return SUB_STRUCTURE
    if fa[1] != fb[1]:
        return SUB_VALUE
    return 0.0


def largest_feasible_band(n: int, m: int) -> int:
    """Binary search the largest band <= MAX_BAND whose cell count fits MAX_CELLS."""
    lo, hi = 0, MAX_BAND
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        cells = (n + 1) * min(m + 1, 2 * mid + 1)
        if cells <= MAX_CELLS:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def _banded_dp(
    fa: Sequence[tuple[tuple, str]], fb: Sequence[tuple[tuple, str]], band: int
) -> tuple[list[tuple[int, int, str]], float, bool]:
    """Banded edit-distance DP with two-row score + windowed choices backtrack.

    Returns LOCAL-index ops, total cost, and an overflow flag. When the length gap
    exceeds the band the diagonal is unreachable: align the common-length head and
    convert the overflow tail to gaps (named lossy degradation).
    """
    n, m = len(fa), len(fb)
    if abs(n - m) > band:
        k = min(n, m)
        head_ops, head_cost, _ = _banded_dp(fa[:k], fb[:k], band)
        tail: list[tuple[int, int, str]] = []
        for i in range(k, n):
            tail.append((i, -1, "gap_b"))
        for j in range(k, m):
            tail.append((-1, j, "gap_a"))
        return head_ops + tail, head_cost + GAP * (abs(n - m)), True

    inf = float("inf")
    # choices[i] covers j in [lo_i, hi_i]; 0=diag, 1=up(gap_b), 2=left(gap_a).
    choices: list[bytearray] = []
    prev = [inf] * (m + 1)
    lo0, hi0 = 0, min(m, band)
    for j in range(lo0, hi0 + 1):
        prev[j] = GAP * j
    choices.append(bytearray([2] * (hi0 - lo0 + 1)))  # row 0: all left/insert

    for i in range(1, n + 1):
        lo_i, hi_i = max(0, i - band), min(m, i + band)
        curr = [inf] * (m + 1)
        row_choices = bytearray(hi_i - lo_i + 1)
        for j in range(lo_i, hi_i + 1):
            best = inf
            choice = 0
            if j >= 1 and abs((i - 1) - (j - 1)) <= band:
                diag = prev[j - 1] + _sub_cost(fa[i - 1], fb[j - 1])
                if diag < best:
                    best, choice = diag, 0
            if abs((i - 1) - j) <= band:
                up = prev[j] + GAP
                if up < best:
                    best, choice = up, 1
            if j >= 1 and abs(i - (j - 1)) <= band:
                left = curr[j - 1] + GAP
                if left < best:
                    best, choice = left, 2
            curr[j] = best
            row_choices[j - lo_i] = choice
        choices.append(row_choices)
        prev = curr

    # Backtrack from (n, m).
    ops: list[tuple[int, int, str]] = []
    i, j = n, m
    while i > 0 or j > 0:
        lo_i = max(0, i - band)
        choice = choices[i][j - lo_i] if i > 0 else 2
        if i > 0 and j > 0 and choice == 0:
            cost = _sub_cost(fa[i - 1], fb[j - 1])
            op = "match" if cost == 0 else ("sub_value" if cost == SUB_VALUE else "sub_structure")
            ops.append((i - 1, j - 1, op))
            i, j = i - 1, j - 1
        elif i > 0 and choice == 1:
            ops.append((i - 1, -1, "gap_b"))
            i -= 1
        else:
            ops.append((-1, j - 1, "gap_a"))
            j -= 1
    ops.reverse()
    return ops, prev[m], False


def align(
    baseline: Sequence[Mapping[str, Any]],
    candidate: Sequence[Mapping[str, Any]],
    *,
    ignore: frozenset[str] = DEFAULT_IGNORE_KEYS,
    band: int | None = None,
) -> Alignment:
    """Fingerprint both traces, trim common prefix/suffix, banded-align the middle.

    Ops carry ORIGINAL event indices (-1 for a gap). ``band`` overrides the budget
    search (tests use a wide band to compare against ``align_exact``).
    """
    fa = [fingerprint(e, ignore) for e in baseline]
    fb = [fingerprint(e, ignore) for e in candidate]
    n, m = len(fa), len(fb)

    p = 0
    while p < n and p < m and fa[p] == fb[p]:
        p += 1
    s = 0
    while s < (n - p) and s < (m - p) and fa[n - 1 - s] == fb[m - 1 - s]:
        s += 1

    mid_a, mid_b = fa[p : n - s], fb[p : m - s]
    used_band = band if band is not None else largest_feasible_band(len(mid_a), len(mid_b))
    mid_ops, mid_cost, overflow = _banded_dp(mid_a, mid_b, used_band)

    ops: list[tuple[int, int, str]] = [(i, i, "match") for i in range(p)]
    ops.extend((i + p if i >= 0 else -1, j + p if j >= 0 else -1, op) for i, j, op in mid_ops)
    for k in range(s):
        ops.append((n - s + k, m - s + k, "match"))
    cost = mid_cost  # trimmed prefix/suffix are exact matches (cost 0)
    return Alignment(tuple(ops), cost, used_band, overflow)


def align_exact(
    baseline: Sequence[Mapping[str, Any]],
    candidate: Sequence[Mapping[str, Any]],
    *,
    ignore: frozenset[str] = DEFAULT_IGNORE_KEYS,
) -> Alignment:
    """Unbanded O(n*m) reference DP — test oracle for the banded aligner."""
    fa = [fingerprint(e, ignore) for e in baseline]
    fb = [fingerprint(e, ignore) for e in candidate]
    n, m = len(fa), len(fb)
    ops, cost, overflow = _banded_dp(fa, fb, max(n, m))
    return Alignment(tuple(ops), cost, max(n, m), overflow)


# ── Stage 4: semantic differ ──────────────────────────────────────────────────
@dataclass(frozen=True)
class Divergence:
    change_type: str
    baseline_index: int
    candidate_index: int
    kind_a: str
    kind_b: str
    significance: float
    region_id: int = 0
    cause_class: str = "ambiguous"  # cause | effect | ambiguous
    confidence: float = INFERRED_FLOOR  # causal-blame inference, capped 0.95
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "change_type": self.change_type,
            "baseline_index": self.baseline_index,
            "candidate_index": self.candidate_index,
            "kind_a": self.kind_a,
            "kind_b": self.kind_b,
            "significance": round(self.significance, 4),
            "region_id": self.region_id,
            "cause_class": self.cause_class,
            "confidence": round(self.confidence, 4),
            "detail": self.detail,
        }


def _value_significance(
    ea: Mapping[str, Any], eb: Mapping[str, Any], ignore: frozenset[str]
) -> float:
    """Relative magnitude of numeric payload jitter, max over changed keys."""
    pa = _canonicalize(dict(_payload(ea)), 0, ignore)
    pb = _canonicalize(dict(_payload(eb)), 0, ignore)
    if not isinstance(pa, dict) or not isinstance(pb, dict):
        return 0.0
    sig = 0.0
    for key in set(pa) & set(pb):
        va, vb = pa[key], pb[key]
        if _is_number(va) and _is_number(vb) and va != vb:
            denom = max(abs(va), 1e-9)
            sig = max(sig, min(1.0, abs(vb - va) / denom))
    return sig


def _classify_structural(
    ea: Mapping[str, Any] | None, eb: Mapping[str, Any] | None
) -> str:
    if ea is None:
        return "event-inserted"
    if eb is None:
        return "event-missing"
    if _has_error(eb) and not _has_error(ea):
        return "error-introduced"
    if _kind(ea) != _kind(eb):
        return "channel-sequence"
    return "stack-change"


def semantic_diff(
    baseline: Sequence[Mapping[str, Any]],
    candidate: Sequence[Mapping[str, Any]],
    alignment: Alignment,
    *,
    mask_a: Sequence[bool] | None = None,
    mask_b: Sequence[bool] | None = None,
    structural_only: bool = True,
    ignore: frozenset[str] = DEFAULT_IGNORE_KEYS,
) -> list[Divergence]:
    """Turn alignment ops into divergences; drop noise + (by default) value jitter.

    Because SUB_STRUCTURE (5) > 2*GAP (4), a lone structural change aligns as a
    delete+insert GAP PAIR, not a substitution op. Contiguous gap runs are therefore
    reconstructed: the k-th gap_b pairs with the k-th gap_a as one substitution
    (classified into error-introduced / stack-change / channel-sequence); leftover
    unpaired gaps are event-missing / event-inserted. This is why a single structural
    change yields exactly ONE divergence. Pairing is positional — an insertion
    immediately adjacent to a substitution may pair by order rather than by kind.

    A divergence touching a masked event on either side is noise and is dropped.
    With ``structural_only`` (the default) a value-only change never reports — LLM
    value jitter is not a regression. Otherwise jitter below SIG_DROP is discarded.
    """
    ma = mask_a or [False] * len(baseline)
    mb = mask_b or [False] * len(candidate)
    out: list[Divergence] = []

    def emit_sub(i: int, j: int) -> None:
        if ma[i] or mb[j]:
            return
        ea, eb = baseline[i], candidate[j]
        change = _classify_structural(ea, eb)
        out.append(
            Divergence(
                change_type=change, baseline_index=i, candidate_index=j,
                kind_a=_kind(ea), kind_b=_kind(eb),
                significance=_BASE_SIG.get(change, MIN_SIG), detail=f"structural:{change}",
            )
        )

    def emit_missing(i: int) -> None:
        if ma[i]:
            return
        out.append(
            Divergence(
                change_type="event-missing", baseline_index=i, candidate_index=-1,
                kind_a=_kind(baseline[i]), kind_b="",
                significance=_BASE_SIG["event-missing"], detail="structural:event-missing",
            )
        )

    def emit_inserted(j: int) -> None:
        if mb[j]:
            return
        out.append(
            Divergence(
                change_type="event-inserted", baseline_index=-1, candidate_index=j,
                kind_a="", kind_b=_kind(candidate[j]),
                significance=_BASE_SIG["event-inserted"], detail="structural:event-inserted",
            )
        )

    gap_b: list[int] = []
    gap_a: list[int] = []

    def flush_gaps() -> None:
        paired = min(len(gap_b), len(gap_a))
        for k in range(paired):
            emit_sub(gap_b[k], gap_a[k])
        for k in range(paired, len(gap_b)):
            emit_missing(gap_b[k])
        for k in range(paired, len(gap_a)):
            emit_inserted(gap_a[k])
        gap_b.clear()
        gap_a.clear()

    for i, j, op in alignment.ops:
        if op == "gap_b":
            gap_b.append(i)
            continue
        if op == "gap_a":
            gap_a.append(j)
            continue
        flush_gaps()
        if op == "match" or ma[i] or mb[j]:
            continue
        if op == "sub_value":
            if structural_only:
                continue
            sig = _value_significance(baseline[i], candidate[j], ignore)
            if sig < SIG_DROP:
                continue
            out.append(
                Divergence(
                    change_type="value-jitter", baseline_index=i, candidate_index=j,
                    kind_a=_kind(baseline[i]), kind_b=_kind(candidate[j]),
                    significance=sig, detail="value-only payload change",
                )
            )
        else:  # sub_structure (reachable only at band 0, where gaps leave the band)
            emit_sub(i, j)
    flush_gaps()
    return out


# ── Stage 6: causal classification (regions + cause/effect/ambiguous) ─────────
def _group_regions(divergences: Sequence[Divergence]) -> list[list[int]]:
    """Group divergences contiguous in alignment position into regions."""
    if not divergences:
        return []
    ordered = sorted(
        range(len(divergences)),
        key=lambda k: (divergences[k].baseline_index, divergences[k].candidate_index),
    )
    regions: list[list[int]] = [[ordered[0]]]
    for k in ordered[1:]:
        prev = divergences[regions[-1][-1]]
        cur = divergences[k]
        gap = min(
            abs(cur.baseline_index - prev.baseline_index),
            abs(cur.candidate_index - prev.candidate_index),
        )
        if gap <= 1:
            regions[-1].append(k)
        else:
            regions.append([k])
    return regions


def classify_causes(divergences: Sequence[Divergence]) -> list[Divergence]:
    """Assign region ids + cause/effect/AMBIGUOUS + capped inference confidence.

    The earliest region is the cause. A later divergence sharing the cause's
    channel, or itself carrying an error, is an effect; everything else stays
    ambiguous (never forced). Confidence is an inference capped at 0.95.
    """
    if not divergences:
        return []
    regions = _group_regions(divergences)
    cause_kind = divergences[regions[0][0]].kind_a or divergences[regions[0][0]].kind_b
    result: list[Divergence] = list(divergences)
    for rid, region in enumerate(regions):
        size_bonus = min(0.15, 0.03 * (len(region) - 1))
        for k in region:
            d = divergences[k]
            if rid == 0:
                cause_class = "cause"
            elif d.kind_a == cause_kind or d.kind_b == cause_kind or d.change_type == "error-introduced":
                cause_class = "effect"
            else:
                cause_class = "ambiguous"
            base = _BASE_SIG.get(d.change_type, MIN_SIG)
            order_penalty = min(0.3, 0.05 * rid)
            conf = max(INFERRED_FLOOR, min(INFERRED_CEILING, base + size_bonus - order_penalty))
            result[k] = Divergence(
                change_type=d.change_type, baseline_index=d.baseline_index,
                candidate_index=d.candidate_index, kind_a=d.kind_a, kind_b=d.kind_b,
                significance=d.significance, region_id=rid, cause_class=cause_class,
                confidence=conf, detail=d.detail,
            )
    return result


# ── Stage 5: regression scoring ───────────────────────────────────────────────
@dataclass(frozen=True)
class Score:
    severity: float
    confidence: float
    impact: float
    breadth: float
    structural_ratio: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": round(self.severity, 4),
            "confidence": round(self.confidence, 4),
            "impact": round(self.impact, 4),
            "breadth": round(self.breadth, 4),
            "structural_ratio": round(self.structural_ratio, 4),
        }


def regression_score(
    divergences: Sequence[Divergence], *, compared_events: int
) -> Score:
    """severity = confidence x impact (doc §3.3 ⑤).

    confidence = max(0.2, structural-change ratio over compared events).
    impact = min(1, meanSig x (0.6 + 0.4 x breadth)), breadth = min(1, channels/3).
    With no divergences everything is zero — a clean run is not a regression.
    """
    if not divergences:
        return Score(0.0, 0.0, 0.0, 0.0, 0.0)
    structural = [d for d in divergences if d.change_type in CHANGE_TYPES]
    ratio = len(structural) / max(1, compared_events)
    confidence = max(0.2, min(1.0, ratio))
    mean_sig = sum(d.significance for d in divergences) / len(divergences)
    channels = {d.kind_a or d.kind_b for d in divergences}
    breadth = min(1.0, len(channels) / 3.0)
    impact = min(1.0, mean_sig * (0.6 + 0.4 * breadth))
    return Score(confidence * impact, confidence, impact, breadth, ratio)


# ── Entry ─────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class TraceDiff:
    similarity: float
    n_baseline: int
    n_candidate: int
    n_aligned: int
    n_masked_a: int
    n_masked_b: int
    divergences: tuple[Divergence, ...]
    score: Score
    regions: int
    structural_only: bool
    band_used: int
    overflow: bool
    labels: tuple[str, ...] = field(default_factory=lambda: (DIFF_LABEL,))

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "trace_diff",
            "similarity": round(self.similarity, 4),
            "n_baseline": self.n_baseline,
            "n_candidate": self.n_candidate,
            "n_aligned": self.n_aligned,
            "n_masked_a": self.n_masked_a,
            "n_masked_b": self.n_masked_b,
            "divergences": [d.to_dict() for d in self.divergences],
            "score": self.score.to_dict(),
            "regions": self.regions,
            "structural_only": self.structural_only,
            "band_used": self.band_used,
            "overflow": self.overflow,
            "labels": list(self.labels),
        }


def _similarity(cost: float, n: int, m: int) -> float:
    worst = GAP * (n + m)
    if worst <= 0:
        return 1.0
    return max(0.0, min(1.0, 1.0 - cost / worst))


def diff_traces(
    baseline: Any,
    candidate: Any,
    *,
    regression: bool = True,
    structural_only: bool = True,
    noise_config: NoiseConfig | None = None,
    ignore_keys: Sequence[str] | None = None,
) -> Result[TraceDiff]:
    """Diff two event sequences (baseline vs candidate). Pure; validates at the edge.

    ``regression`` enables the noise pipeline (doc §3.3 entry, backward compatible).
    ``structural_only`` (default True) reports only structural changes — LLM value
    jitter is not a regression. Each event is a dict; ``kind``/``event_type`` names
    the channel, ``payload``/``facts`` carries values, ``occurred_at``/``t_ms`` the
    time, ``status``/``error``/``closed`` the lifecycle, ``causation_event_id`` the
    causal parent. Run-specific keys are ignored by the fingerprint.
    """
    if not isinstance(baseline, (list, tuple)) or not isinstance(candidate, (list, tuple)):
        return err(ErrorCode.EINVALID, "baseline and candidate must both be event lists")
    if len(baseline) > MAX_EVENTS or len(candidate) > MAX_EVENTS:
        return err(
            ErrorCode.EOVERFLOW,
            f"trace exceeds {MAX_EVENTS} events (baseline={len(baseline)}, candidate={len(candidate)})",
        )
    for name, seq in (("baseline", baseline), ("candidate", candidate)):
        for idx, event in enumerate(seq):
            if not isinstance(event, Mapping):
                return err(ErrorCode.EINVALID, f"{name}[{idx}] must be an event object")

    ignore = frozenset(ignore_keys) if ignore_keys is not None else DEFAULT_IGNORE_KEYS
    cfg = noise_config if noise_config is not None else NoiseConfig(enabled=regression)
    if not regression:
        cfg = NoiseConfig(prefixes=cfg.prefixes, idle_gap_ms=cfg.idle_gap_ms, enabled=False)

    alignment = align(baseline, candidate, ignore=ignore)
    mask_a = noise_mask(baseline, cfg)
    mask_b = noise_mask(candidate, cfg)
    divergences = semantic_diff(
        baseline, candidate, alignment,
        mask_a=mask_a, mask_b=mask_b, structural_only=structural_only, ignore=ignore,
    )
    divergences = classify_causes(divergences)
    score = regression_score(divergences, compared_events=max(1, len(alignment.ops)))
    regions = (max((d.region_id for d in divergences), default=-1) + 1) if divergences else 0
    labels = [DIFF_LABEL]
    if alignment.overflow:
        labels.append(OVERFLOW_LABEL)

    return ok(
        TraceDiff(
            similarity=_similarity(alignment.cost, len(baseline), len(candidate)),
            n_baseline=len(baseline),
            n_candidate=len(candidate),
            n_aligned=len(alignment.ops),
            n_masked_a=sum(mask_a),
            n_masked_b=sum(mask_b),
            divergences=tuple(divergences),
            score=score,
            regions=regions,
            structural_only=structural_only,
            band_used=alignment.band_used,
            overflow=alignment.overflow,
            labels=tuple(labels),
        )
    )