"""Confidence derivation for Trace frames / causal edges (NodeVerdict P0-4).

Pattern borrowed from NodeVerdict (MIT) ``confidenceOf`` / ``evidenceConfidence``
/ ``clamp[0.3, 0.95]`` — REWRITTEN for Python, not copied. It quantifies the
Jarvis 事实 / 推断 / 未知 three-state: a frame's confidence is derived from
EXECUTION EVIDENCE (source_ref completeness, event closure, sample size), never
from a model's self-rating.

Two-state criterion (§P0-4): a FACT has execution evidence (a complete
source_ref) AND a closed outcome -> 1.0. An INFERRED claim (unclosed outcome,
gap-healed edge, insufficient samples) is capped at 0.95 and floored at 0.3 — it
NEVER asserts certainty. No evidence at all is UNKNOWN (0.0), below the inferred
floor: "测不到" is not "测了不合格". Rules are versioned so the confidence 口径
cannot silently drift (detector_versions discipline, U5).

Pure module: zero SQLAlchemy / I/O. The adapter (write path) and the trace view
(read path) both call these rules so a frame's persisted confidence and its
presented band share ONE source of truth.
"""

from __future__ import annotations

from dataclasses import dataclass

# Bump on any rule change; persisted frames carry the value, the view carries this.
CONFIDENCE_RULES_VERSION = "confidence/v1"

FACT_CONFIDENCE = 1.0
INFERRED_CEILING = 0.95
INFERRED_FLOOR = 0.3
UNKNOWN_CONFIDENCE = 0.0
MIN_SAMPLES = 3

BAND_FACT = "fact"
BAND_INFERRED = "inferred"
BAND_UNKNOWN = "unknown"

# Causal edge kinds the trace view actually produces (no dead taxonomy entries —
# NodeVerdict's never-emitted "out-of-order" edge is the cautionary tale). Polynoia's
# causation_event_id is an explicit recorded parent, so there is no containment
# heuristic: an edge is either DECLARED (fact) or GAP_HEALED (inferred attach).
EDGE_DECLARED = "declared"
EDGE_GAP_HEALED = "gap_healed"

# An unclosed outcome is recorded but its result is not established -> discount.
_UNCLOSED_CEILING = 0.6
# A healed edge attaches a node whose declared parent is missing -> low confidence.
_GAP_HEALED_CONFIDENCE = 0.4


@dataclass(frozen=True)
class ConfidenceVerdict:
    """A derived confidence with its band + auditable reason codes."""

    confidence: float
    band: str
    reason_codes: tuple[str, ...] = ()
    rules_version: str = CONFIDENCE_RULES_VERSION

    def to_dict(self) -> dict[str, object]:
        return {
            "confidence": self.confidence,
            "band": self.band,
            "reason_codes": list(self.reason_codes),
            "rules_version": self.rules_version,
        }


def clamp_inferred(value: float) -> float:
    """Cap an inferred confidence at 0.95, floor at 0.3 — never claim certainty."""
    return max(INFERRED_FLOOR, min(INFERRED_CEILING, value))


def evidence_confidence(closed: int, min_samples: int = MIN_SAMPLES) -> float:
    """Sample-size discount: closed/minSamples, linear, clamped to [0, 1].

    Too few samples -> proportionally less sure, never a hard guess (NodeVerdict
    evidenceConfidence). ``min_samples <= 0`` disables the discount.
    """
    if min_samples <= 0:
        return 1.0
    return max(0.0, min(1.0, closed / min_samples))


def derive_frame_confidence(
    *,
    source_ref_complete: bool,
    closed: bool,
    sample_count: int | None = None,
    min_samples: int = MIN_SAMPLES,
) -> ConfidenceVerdict:
    """Derive a Trace frame's confidence from execution-evidence signals.

    ``source_ref_complete``: the frame cites a real recorded event with a digest.
    ``closed``: the operation's outcome is established (not lost-contact/unclosed).
    ``sample_count``: optional aggregate sample size for the window discount.
    """
    if not source_ref_complete:
        return ConfidenceVerdict(UNKNOWN_CONFIDENCE, BAND_UNKNOWN, ("no_source_ref",))

    reasons: list[str] = []
    if not closed:
        reasons.append("unclosed_outcome")
    if sample_count is not None and sample_count < min_samples:
        reasons.append("insufficient_samples")
    if not reasons:
        return ConfidenceVerdict(FACT_CONFIDENCE, BAND_FACT, ())

    value = INFERRED_CEILING
    if not closed:
        value = min(value, _UNCLOSED_CEILING)
    if sample_count is not None:
        value = min(value, INFERRED_CEILING * evidence_confidence(sample_count, min_samples))
    return ConfidenceVerdict(clamp_inferred(value), BAND_INFERRED, tuple(reasons))


def derive_edge_confidence(edge_kind: str) -> ConfidenceVerdict:
    """Confidence of a causal-DAG edge by its evidence kind (P0-1 trace view).

    DECLARED edges rest on a recorded causation_event_id (fact, solid line);
    GAP_HEALED edges attach a node whose declared parent is missing (inferred,
    dashed line, low). An unknown kind is a programmer error, not a data boundary.
    """
    if edge_kind == EDGE_DECLARED:
        return ConfidenceVerdict(FACT_CONFIDENCE, BAND_FACT, ("explicit_causation",))
    if edge_kind == EDGE_GAP_HEALED:
        return ConfidenceVerdict(
            clamp_inferred(_GAP_HEALED_CONFIDENCE), BAND_INFERRED, ("gap_healed",)
        )
    raise ValueError(f"unknown causal edge kind: {edge_kind!r}")


def band_for_confidence(value: float) -> str:
    """Presentation inverse: map a persisted confidence back to its band.

    Exact under the rules above (fact=1.0, unknown=0.0, inferred in [0.3, 0.95]).
    Lets a read-only badge color a stored frame without re-deriving its signals.
    """
    if value >= FACT_CONFIDENCE:
        return BAND_FACT
    if value <= UNKNOWN_CONFIDENCE:
        return BAND_UNKNOWN
    return BAND_INFERRED
