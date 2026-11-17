"""NodeVerdict P0-4: confidence derivation rules (pure, no DB).

Freeze the 事实/推断/未知 three-state, the [0.3, 0.95] inferred clamp (never
certainty), the sample-size discount, and the versioned rule tag. The two-state
criterion is execution evidence, not a model self-rating.
"""

from __future__ import annotations

import pytest

from polynoia.runtime import confidence as cf


def test_fact_frame_is_certain_with_evidence_and_closure() -> None:
    v = cf.derive_frame_confidence(source_ref_complete=True, closed=True)
    assert v.confidence == 1.0
    assert v.band == cf.BAND_FACT
    assert v.reason_codes == ()
    assert v.rules_version == cf.CONFIDENCE_RULES_VERSION


def test_no_source_ref_is_unknown_not_a_guess() -> None:
    # No execution evidence -> 0.0 unknown, even if "closed"; below the inferred floor.
    v = cf.derive_frame_confidence(source_ref_complete=False, closed=True)
    assert v.confidence == 0.0
    assert v.band == cf.BAND_UNKNOWN
    assert v.reason_codes == ("no_source_ref",)


def test_unclosed_outcome_is_inferred_and_discounted() -> None:
    v = cf.derive_frame_confidence(source_ref_complete=True, closed=False)
    assert v.band == cf.BAND_INFERRED
    assert v.confidence == 0.6
    assert v.reason_codes == ("unclosed_outcome",)
    assert v.confidence <= cf.INFERRED_CEILING


def test_insufficient_samples_discount_linearly() -> None:
    v = cf.derive_frame_confidence(source_ref_complete=True, closed=True, sample_count=1)
    assert v.band == cf.BAND_INFERRED
    assert v.reason_codes == ("insufficient_samples",)
    assert v.confidence == pytest.approx(0.95 * (1 / 3))


def test_zero_samples_hits_inferred_floor_not_zero() -> None:
    v = cf.derive_frame_confidence(source_ref_complete=True, closed=True, sample_count=0)
    assert v.band == cf.BAND_INFERRED
    assert v.confidence == cf.INFERRED_FLOOR  # 0.3, never the unknown 0.0


def test_enough_samples_stays_fact() -> None:
    v = cf.derive_frame_confidence(source_ref_complete=True, closed=True, sample_count=3)
    assert v.band == cf.BAND_FACT
    assert v.confidence == 1.0


def test_unclosed_and_insufficient_combine_to_the_min() -> None:
    v = cf.derive_frame_confidence(
        source_ref_complete=True, closed=False, sample_count=1
    )
    assert v.band == cf.BAND_INFERRED
    assert set(v.reason_codes) == {"unclosed_outcome", "insufficient_samples"}
    assert v.confidence == pytest.approx(min(0.6, 0.95 / 3))


def test_clamp_inferred_bounds() -> None:
    assert cf.clamp_inferred(1.5) == cf.INFERRED_CEILING
    assert cf.clamp_inferred(0.0) == cf.INFERRED_FLOOR
    assert cf.clamp_inferred(0.5) == 0.5


def test_evidence_confidence_caps_and_floors() -> None:
    assert cf.evidence_confidence(3) == 1.0
    assert cf.evidence_confidence(9) == 1.0  # capped, never >1
    assert cf.evidence_confidence(1) == pytest.approx(1 / 3)
    assert cf.evidence_confidence(0) == 0.0
    assert cf.evidence_confidence(0, min_samples=0) == 1.0  # discount disabled


def test_inferred_never_claims_certainty_across_samples() -> None:
    for n in range(0, 3):
        v = cf.derive_frame_confidence(source_ref_complete=True, closed=True, sample_count=n)
        assert v.confidence <= cf.INFERRED_CEILING
        assert v.confidence >= cf.INFERRED_FLOOR


def test_declared_edge_is_fact_solid() -> None:
    v = cf.derive_edge_confidence(cf.EDGE_DECLARED)
    assert v.confidence == 1.0
    assert v.band == cf.BAND_FACT
    assert v.reason_codes == ("explicit_causation",)


def test_gap_healed_edge_is_inferred_low_dashed() -> None:
    v = cf.derive_edge_confidence(cf.EDGE_GAP_HEALED)
    assert v.band == cf.BAND_INFERRED
    assert v.confidence == 0.4
    assert v.reason_codes == ("gap_healed",)


def test_unknown_edge_kind_is_programmer_error() -> None:
    with pytest.raises(ValueError, match="unknown causal edge kind"):
        cf.derive_edge_confidence("containment")  # not a kind Polynoia produces


def test_band_inverse_matches_derivation() -> None:
    assert cf.band_for_confidence(1.0) == cf.BAND_FACT
    assert cf.band_for_confidence(0.0) == cf.BAND_UNKNOWN
    assert cf.band_for_confidence(0.95) == cf.BAND_INFERRED
    assert cf.band_for_confidence(0.6) == cf.BAND_INFERRED
    assert cf.band_for_confidence(0.3) == cf.BAND_INFERRED


def test_to_dict_is_json_shaped() -> None:
    d = cf.derive_frame_confidence(source_ref_complete=True, closed=False).to_dict()
    assert d["band"] == cf.BAND_INFERRED
    assert d["reason_codes"] == ["unclosed_outcome"]
    assert d["rules_version"] == cf.CONFIDENCE_RULES_VERSION
    assert isinstance(d["confidence"], float)
