"""Pure-module tests for repro_lock (ErgalicsStudio P0-2).

Pins the borrowed contract: six-category four-state drift, version-skew warn-only,
relativeMetricError dual tolerance, LLM metrics excluded from the verdict, the
honest reproduce semantics (tolerance-compare, not bit-replay), and the single-file
HTML export's byte-exact integrity anchor (base64 of canonical JSON, never raw data).
"""
from __future__ import annotations

import base64
import hashlib
import json
import re

from polynoia.research.lineage import FileRef, RunRecord
from polynoia.research.repro_lock import (
    CPU_TOLERANCE,
    GPU_TOLERANCE,
    LOCK_VERSION,
    UNKNOWN,
    build_lock,
    compare_metrics,
    current_snapshot,
    export_html,
    export_json,
    lock_from_dict,
    relative_metric_error,
    reproduce_with_lock,
    verify_lock,
)
from polynoia.runtime.events import canonical_json


def _record(**kw) -> RunRecord:
    base = dict(
        run_id="R1", source="experiment", label="baseline fit",
        inputs=(FileRef("f1", "data/in.csv", "sha256:aaa"),),
        outputs=(FileRef("f2", "out/fit.json", "sha256:bbb"),),
        params={"lr": 0.01, "epochs": 10},
        metrics={"rmse": 0.5, "r2": 0.9},
        seed="42", code_commit="abc123",
    )
    base.update(kw)
    return RunRecord(**base)


def _lock(**kw):
    return build_lock(_record(), scope_id="ws1", **kw)


# ── relativeMetricError ───────────────────────────────────────────────────────


def test_relative_metric_error_formula():
    assert relative_metric_error(1.0, 1.0) == 0.0
    assert relative_metric_error(2.0, 1.0) == 1.0  # |2-1|/max(1,1)=1


def test_relative_metric_error_floor_for_small_reference():
    # max(1,|b|) floor: near-zero reference uses absolute-error regime, not explode
    assert relative_metric_error(0.0001, 0.0) == 0.0001
    assert relative_metric_error(0.5, 0.25) == 0.25  # |0.25|/max(1,0.25)=0.25


# ── build_lock + round-trip ───────────────────────────────────────────────────


def test_build_lock_populates_six_categories():
    lock = _lock(skill_hashes={"experiment-run": "sha256:s1"}, prompt_hash="sha256:p1")
    assert lock.lock_version == LOCK_VERSION
    assert lock.data == {"f1": "sha256:aaa"}
    assert lock.code["commit"] == "abc123"
    assert lock.code["prompt"] == "sha256:p1"
    assert lock.code["skill:experiment-run"] == "sha256:s1"
    assert lock.params == {"lr": 0.01, "epochs": 10}
    assert lock.seed == "42"
    assert lock.versions["model"] == "offline"
    assert lock.container_digest == UNKNOWN  # honest: no container runtime


def test_lock_hash_stable_and_canonical():
    a, b = _lock(), _lock()
    assert a.lock_hash == b.lock_hash
    assert a.lock_hash.startswith("sha256:")
    # hash is over the core dict (no lock_hash field — no circularity)
    assert a.lock_hash == "sha256:" + hashlib.sha256(
        canonical_json(a.as_dict()).encode("utf-8")
    ).hexdigest()


def test_lock_roundtrip_through_dict():
    lock = _lock(llm_metrics=["r2"], tolerance_mode="gpu")
    back = lock_from_dict(lock.as_dict())
    assert back is not None
    assert back.as_dict() == lock.as_dict()
    assert back.lock_hash == lock.lock_hash


def test_lock_from_dict_rejects_invalid():
    assert lock_from_dict(None) is None
    assert lock_from_dict({}) is None
    assert lock_from_dict({"run_id": "R1"}) is None  # missing scope/label/source
    assert lock_from_dict({**_lock().as_dict(), "tolerance_mode": "tpu"}) is None


def test_import_forces_container_digest_unknown():
    raw = _lock().as_dict()
    raw["container_digest"] = "sha256:deadbeef"  # a fabricated claim
    back = lock_from_dict(raw)
    assert back is not None
    assert back.container_digest == UNKNOWN  # never trusts an imported digest


def test_llm_metrics_flagged():
    lock = _lock(llm_metrics=["r2"])
    assert lock.metric_flags == {"r2": True}


# ── verify_lock: six categories, four states ──────────────────────────────────


def _snapshot(lock, **overrides):
    snap = lock.categories()
    snap.update(overrides)
    return snap


def test_verify_clean_when_identical():
    lock = _lock()
    report = verify_lock(lock, _snapshot(lock))
    assert report["clean"] is True
    assert report["findings"] == []
    assert report["error_count"] == 0


def test_verify_data_changed_is_error():
    lock = _lock()
    snap = _snapshot(lock, data={"f1": "sha256:DIFFERENT"})
    report = verify_lock(lock, snap)
    f = report["findings"][0]
    assert (f["category"], f["state"], f["severity"]) == ("data", "changed", "error")
    assert report["clean"] is False


def test_verify_data_missing_is_error():
    lock = _lock()
    report = verify_lock(lock, _snapshot(lock, data={}))
    assert report["findings"][0]["state"] == "missing"
    assert report["findings"][0]["severity"] == "error"


def test_verify_data_added_is_warning():
    lock = _lock()
    snap = _snapshot(lock, data={"f1": "sha256:aaa", "f9": "sha256:new"})
    report = verify_lock(lock, snap)
    added = next(f for f in report["findings"] if f["key"] == "f9")
    assert (added["state"], added["severity"]) == ("added", "warning")
    assert report["clean"] is True  # added doesn't break reproduction


def test_verify_params_incompatible_on_type_flip():
    lock = _lock()
    snap = _snapshot(lock, params={"lr": "0.01", "epochs": 10})  # num→str
    report = verify_lock(lock, snap)
    f = next(x for x in report["findings"] if x["key"] == "lr")
    assert (f["state"], f["severity"]) == ("incompatible", "error")


def test_verify_version_skew_is_warn_only():
    lock = _lock()
    snap = _snapshot(lock, versions={**lock.versions, "model": "gpt-next"})
    report = verify_lock(lock, snap)
    f = next(x for x in report["findings"] if x["category"] == "versions")
    assert f["severity"] == "warning"
    assert report["clean"] is True  # version skew never blocks


def test_verify_dependency_major_bump_incompatible_warning():
    lock = build_lock(_record(), scope_id="ws1", dependency_versions={"numpy": "1.26.4"})
    snap = lock.categories()
    snap["dependency"] = {"numpy": "2.1.0"}
    report = verify_lock(lock, snap)
    f = report["findings"][0]
    assert (f["category"], f["state"], f["severity"]) == ("dependency", "incompatible", "warning")


def test_verify_seed_changed_missing_added():
    lock = _lock()
    assert verify_lock(lock, _snapshot(lock, seed="43"))["findings"][0]["state"] == "changed"
    assert verify_lock(lock, _snapshot(lock, seed=None))["findings"][0]["state"] == "missing"
    none_lock = build_lock(_record(seed=None), scope_id="ws1")
    rep = verify_lock(none_lock, _snapshot(none_lock, seed="42"))
    assert rep["findings"][0]["state"] == "added"
    assert rep["findings"][0]["severity"] == "warning"


def test_verify_by_category_covers_all_six():
    lock = _lock()
    report = verify_lock(lock, _snapshot(lock))
    assert set(report["by_category"]) == {"data", "code", "params", "seed", "versions", "dependency"}


# ── compare_metrics: dual tolerance + LLM exclusion ───────────────────────────


def test_compare_metrics_exact_match():
    out = compare_metrics({"rmse": 0.5}, {"rmse": 0.5})
    assert out["deterministic_matched"] == 1
    assert out["all_deterministic_match"] is True
    assert out["comparisons"][0]["status"] == "match"


def test_compare_metrics_cpu_tolerance_tight():
    # 1e-8 relative drift exceeds CPU 1e-9 → drift
    out = compare_metrics({"m": 1.0}, {"m": 1.0 + 1e-8}, tolerance_mode="cpu")
    assert out["tolerance"] == CPU_TOLERANCE
    assert out["comparisons"][0]["status"] == "drift"
    assert out["all_deterministic_match"] is False


def test_compare_metrics_gpu_tolerance_relaxed():
    # same 1e-8 drift is within GPU 1e-6 → match
    out = compare_metrics({"m": 1.0}, {"m": 1.0 + 1e-8}, tolerance_mode="gpu")
    assert out["tolerance"] == GPU_TOLERANCE
    assert out["comparisons"][0]["status"] == "match"


def test_compare_metrics_llm_excluded_from_verdict():
    out = compare_metrics(
        {"rmse": 0.5, "score": 0.8}, {"rmse": 0.5, "score": 0.99},
        metric_flags={"score": True},
    )
    assert out["llm_count"] == 1
    assert out["deterministic_total"] == 1  # only rmse counts
    assert out["all_deterministic_match"] is True  # huge LLM drift doesn't gate
    llm = next(c for c in out["comparisons"] if c["key"] == "score")
    assert llm["status"] == "non_deterministic"


def test_compare_metrics_missing_and_added():
    out = compare_metrics({"a": 1.0}, {"b": 2.0})
    statuses = {c["key"]: c["status"] for c in out["comparisons"]}
    assert statuses == {"a": "missing", "b": "added"}
    assert out["deterministic_total"] == 1  # missing counts, added doesn't
    assert out["all_deterministic_match"] is False


def test_compare_metrics_non_numeric_exact():
    out = compare_metrics({"label": "ok"}, {"label": "ok"})
    assert out["comparisons"][0]["status"] == "match"
    out2 = compare_metrics({"label": "ok"}, {"label": "no"})
    assert out2["comparisons"][0]["status"] == "drift"


# ── reproduce_with_lock: honest verdict ───────────────────────────────────────


def test_reproduce_true_when_clean_and_match():
    lock = _lock()
    rec = _record()
    out = reproduce_with_lock(
        lock, current=current_snapshot(rec), fresh_metrics=rec.metrics,
        fresh_status="ok", fresh_run_id="R2",
    )
    assert out["reproduced"] is True
    assert out["fresh_run_id"] == "R2"


def test_reproduce_false_on_data_drift():
    lock = _lock()
    rec = _record(inputs=(FileRef("f1", "data/in.csv", "sha256:CHANGED"),))
    out = reproduce_with_lock(
        lock, current=current_snapshot(rec), fresh_metrics=rec.metrics, fresh_status="ok",
    )
    assert out["reproduced"] is False
    assert out["drift"]["clean"] is False


def test_reproduce_false_on_metric_drift():
    lock = _lock()
    rec = _record(metrics={"rmse": 9.0, "r2": 0.9})  # rmse far off
    out = reproduce_with_lock(
        lock, current=current_snapshot(rec), fresh_metrics=rec.metrics, fresh_status="ok",
    )
    assert out["reproduced"] is False
    assert out["metrics"]["all_deterministic_match"] is False


def test_reproduce_false_on_failed_fresh_run():
    lock = _lock()
    rec = _record()
    out = reproduce_with_lock(
        lock, current=current_snapshot(rec), fresh_metrics=rec.metrics, fresh_status="failed",
    )
    assert out["reproduced"] is False


def test_reproduce_llm_drift_does_not_gate():
    lock = _lock(llm_metrics=["r2"])
    rec = _record(metrics={"rmse": 0.5, "r2": 0.1})  # r2 (LLM) way off, rmse exact
    out = reproduce_with_lock(
        lock, current=current_snapshot(rec), fresh_metrics=rec.metrics, fresh_status="ok",
    )
    assert out["reproduced"] is True  # deterministic rmse matched; LLM r2 excluded


# ── export: HTML integrity + JSON, never raw data ─────────────────────────────


def test_export_html_embeds_base64_lock_and_hash():
    lock = _lock()
    html = export_html(lock)
    assert lock.lock_hash in html
    m = re.search(r'<script id="repro-lock-b64" type="text/plain">([^<]+)</script>', html)
    assert m is not None
    decoded = base64.b64decode(m.group(1)).decode("utf-8")
    # byte-exact integrity: the embedded canonical text hashes to lock_hash
    assert "sha256:" + hashlib.sha256(decoded.encode("utf-8")).hexdigest() == lock.lock_hash
    assert json.loads(decoded) == lock.as_dict()


def test_export_html_never_embeds_raw_dataset():
    lock = _lock()
    html = export_html(lock)
    # input file paths/content are never embedded — only hash anchors in the lock
    assert "data/in.csv" not in html
    m = re.search(r'<script id="repro-lock-b64" type="text/plain">([^<]+)</script>', html)
    decoded = json.loads(base64.b64decode(m.group(1)).decode("utf-8"))
    assert decoded["data"] == {"f1": "sha256:aaa"}  # hashes only, no dataset content
    assert "页内验证器" in html  # the in-page validator ships


def test_export_html_has_validator_and_honest_label():
    html = export_html(_lock())
    assert "crypto.subtle" in html
    assert "relativeMetricError" in html or "relErr" in html
    assert "非位级回放" in html  # REPRO_LABEL honest boundary


def test_export_json_valid_with_hash_and_label():
    lock = _lock()
    obj = json.loads(export_json(lock))
    assert obj["lock_hash"] == lock.lock_hash
    assert obj["run_id"] == "R1"
    assert "label_note" in obj
    assert lock_from_dict(obj) is not None