"""Pure-module tests for science_output (ErgalicsStudio P0-3).

Pins the borrowed presentation paradigm and its honest boundaries: per-source
ScienceMetric normalization, registry LABELS existing ids (never a new contract),
severity/hint aligned with provenance (lexical-proxy is warning, None is info not
error), and the canonical-JSON idempotency hash that is order- and locale-
independent so an SSE reconnect / language switch never re-triggers count-up.
"""

from __future__ import annotations

from polynoia.research.lineage import RunRecord
from polynoia.research.science_output import (
    SCIENCE_OUTPUT_LABEL,
    SOURCE_KINDS,
    ScienceMetric,
    from_checks,
    from_evidence,
    from_metrics,
    from_run,
    output,
    same_output,
)
from polynoia.runtime.events import payload_hash


def test_known_ids_get_registry_labels_and_units():
    sm = from_metrics({"citation_truth_rate": 0.9, "rmse": 0.5, "review_rounds": 3})
    by_key = {m.key: m for m in sm}
    assert by_key["citation_truth_rate"].label == "引用真实率"
    assert by_key["citation_truth_rate"].unit == "%"
    assert by_key["rmse"].label == "RMSE"
    assert by_key["rmse"].unit == ""
    assert by_key["review_rounds"].unit == "轮"
    # raw value preserved (a 0..1 rate stays 0..1; the web formats it)
    assert by_key["citation_truth_rate"].value == 0.9


def test_unknown_id_passes_through_generic_no_invented_semantics():
    sm = from_metrics({"my_custom_metric": 1.23})
    assert len(sm) == 1
    m = sm[0]
    assert m.key == "my_custom_metric"
    assert m.label == "my_custom_metric"  # generic fallback, not a registry label
    assert m.unit == ""
    assert m.severity == "info"


def test_english_labels():
    sm = from_metrics({"citation_truth_rate": 0.9}, lang="en")
    assert sm[0].label == "Citation truth"


def test_provenance_severity_lexical_proxy_is_warning():
    sm = from_metrics(
        {"claim_evidence_alignment": 0.8},
        methods={"claim_evidence_alignment": "lexical-proxy"},
    )
    m = sm[0]
    assert m.severity == "warning"
    assert m.method == "lexical-proxy"
    assert "未标定" in m.hint
    # the honest caliber: a proxy is NEVER presented as a judged/ok score
    assert m.severity != "ok"


def test_provenance_severity_llm_judge_and_gold_label():
    llm = from_metrics({"claim_evidence_alignment": 1.0}, methods={"claim_evidence_alignment": "llm-judge"})[0]
    gold = from_metrics({"claim_evidence_alignment": 1.0}, methods={"claim_evidence_alignment": "gold-label"})[0]
    assert llm.severity == "info"
    assert "非确定性" in llm.hint
    assert gold.severity == "ok"
    assert gold.method == "gold-label"


def test_none_value_is_info_not_error():
    # absence of evidence is not evidence of failure (writing_eval caliber)
    m = from_metrics({"citation_truth_rate": None})[0]
    assert m.severity == "info"
    assert m.value is None
    assert "未测量" in m.hint


def test_contract_description_labels_unknown_id_and_source_ref_enriches_hint():
    contract = {
        "metrics": {
            "custom_kpi": {
                "description": "自定义关键指标",
                "derivation": "x/y",
                "source_ref": "paper#sec3",
            }
        }
    }
    m = from_metrics({"custom_kpi": 0.42}, contract=contract)[0]
    assert m.label == "自定义关键指标"  # contract description, not the bare id
    assert "paper#sec3" in m.hint
    # contract never overrides a KNOWN registry id's label
    known = from_metrics({"rmse": 0.5}, contract={"metrics": {"rmse": {"description": "override"}}})[0]
    assert known.label == "RMSE"


def test_from_checks_ok_and_failed():
    checks = [
        {"name": "consistency_pass", "ok": True, "value": 1.0, "detail": "无硬性问题"},
        {"name": "citation_truth_rate", "ok": False, "value": 0.5, "detail": "1/2 核验通过"},
    ]
    sm = {m.key: m for m in from_checks(checks)}
    assert sm["consistency_pass"].severity == "ok"
    assert sm["consistency_pass"].hint == "无硬性问题"
    assert sm["citation_truth_rate"].severity == "warning"
    assert sm["citation_truth_rate"].hint == "1/2 核验通过"


def test_from_checks_lexical_proxy_overrides_ok_boolean():
    # provenance outranks the ok flag: a passing proxy is still uncalibrated
    checks = [{"name": "claim_evidence_alignment", "ok": True, "value": 0.9, "method": "lexical-proxy", "detail": "x"}]
    m = from_checks(checks)[0]
    assert m.severity == "warning"
    assert "未标定" in m.hint


def test_from_checks_ignores_malformed():
    assert from_checks("not a list") == []
    assert from_checks([{"no_name": 1}, "x", {}]) == []


def test_from_evidence_mean_reuses_existing_id():
    hits = [
        {"chunk_id": "a", "relevance_score": 0.8},
        {"chunk_id": "b", "relevance_score": 0.6},
        {"chunk_id": "c"},  # unannotated, ignored
    ]
    sm = from_evidence(hits)
    assert len(sm) == 1
    m = sm[0]
    assert m.key == "relevance_score"
    assert m.value == 0.7
    assert m.method == "llm-judge"
    assert m.unit == "%"
    assert "2 个片段" in m.hint


def test_from_evidence_no_annotated_hits_is_empty():
    assert from_evidence([{"chunk_id": "a"}, {"chunk_id": "b"}]) == []
    assert from_evidence([]) == []
    assert from_evidence(None) == []


def test_output_hash_stable_and_order_independent():
    a = output("run", "R1", "fit", [ScienceMetric("rmse", "RMSE", 0.5), ScienceMetric("r2", "R2", 0.9)])
    b = output("run", "R1", "fit", [ScienceMetric("r2", "R2", 0.9), ScienceMetric("rmse", "RMSE", 0.5)])
    assert a["hash"] == b["hash"]
    assert a["hash"].startswith("sha256:")
    assert same_output(a, b)


def test_output_hash_locale_independent():
    zh = output("run", "R1", "拟合", from_metrics({"rmse": 0.5}, lang="zh"), lang="zh")
    en = output("run", "R1", "fit", from_metrics({"rmse": 0.5}, lang="en"), lang="en")
    # label/lang chrome differs but the numbers are identical -> no re-animation
    assert zh["hash"] == en["hash"]
    assert same_output(zh, en)


def test_output_hash_changes_with_value():
    a = output("run", "R1", "fit", from_metrics({"rmse": 0.5}))
    b = output("run", "R1", "fit", from_metrics({"rmse": 0.6}))
    assert a["hash"] != b["hash"]
    assert not same_output(a, b)


def test_output_unknown_source_kind_falls_back_to_run():
    o = output("plugin", "P1", "x", [])
    assert o["source_kind"] == "run"
    assert "run" in SOURCE_KINDS


def test_output_hash_matches_canonical_identity():
    sm = from_metrics({"rmse": 0.5, "r2": 0.9})
    o = output("run", "R1", "fit", sm)
    expected = payload_hash(
        {
            "source_kind": "run",
            "source_id": "R1",
            "metrics": sorted([m.as_dict() for m in sm], key=lambda m: m["key"]),
        }
    )
    assert o["hash"] == expected


def test_same_output_without_hash_compares_identity():
    a = {"source_kind": "run", "source_id": "R1", "metrics": [{"key": "rmse", "value": 0.5}]}
    b = {"source_kind": "run", "source_id": "R1", "metrics": [{"key": "rmse", "value": 0.5}]}
    assert same_output(a, b)
    assert not same_output(a, {"source_kind": "run", "source_id": "R2", "metrics": []})
    assert not same_output(a, None)


def test_from_run_record():
    rec = RunRecord(
        run_id="R1",
        source="experiment",
        label="baseline fit",
        metrics={"rmse": 0.5, "r2": 0.9},
        params={"methods": {}, "lr": 0.01},
    )
    o = from_run(rec)
    assert o["source_kind"] == "run"
    assert o["source_id"] == "R1"
    assert o["label"] == "baseline fit"
    assert {m["key"] for m in o["metrics"]} == {"rmse", "r2"}


def test_from_run_reads_provenance_from_params():
    rec = RunRecord(
        run_id="R2",
        source="analysis",
        label="align",
        metrics={"claim_evidence_alignment": 0.7},
        params={"methods": {"claim_evidence_alignment": "lexical-proxy"}},
    )
    o = from_run(rec)
    assert o["metrics"][0]["severity"] == "warning"
    assert o["metrics"][0]["method"] == "lexical-proxy"


def test_from_run_failed_run_no_metrics_is_empty_strip():
    rec = RunRecord(run_id="R3", source="experiment", label="broken", status="failed", error="boom", metrics={})
    o = from_run(rec)
    assert o["metrics"] == []  # nothing measured -> nothing presented, never fabricated
    assert o["source_id"] == "R3"


def test_from_run_accepts_plain_dict():
    o = from_run({"run_id": "R4", "label": "d", "metrics": {"rmse": 0.1}})
    assert o["source_id"] == "R4"
    assert o["metrics"][0]["key"] == "rmse"


def test_label_constant_present():
    assert isinstance(SCIENCE_OUTPUT_LABEL, str) and SCIENCE_OUTPUT_LABEL