"""U8 JarvisBench suite tests (groundedness/checkpoint reuse + real intervention lift)."""

from __future__ import annotations

from polynoia.benchmark import jarvisbench as jb
from polynoia.benchmark.provenance import verify_artifact

_GROUND = {
    "evidence_coverage": 0.995,
    "unsupported_rate": 0.001,
    "critical_recall": 1.0,
    "non_critical_precision": 0.9,
    "duplicate_rate": 0.0,
}


def _result(
    key: str,
    category: str,
    *,
    applied: bool = False,
    expected_applied: bool = False,
    duplicate_injection: int = 0,
    wrong_branch_delivery: int = 0,
    stale_epoch_injection: int = 0,
) -> jb.InterventionCaseResult:
    return jb.InterventionCaseResult(
        key=key, category=category, ok=True, detail="test",
        expected_applied=expected_applied, applied=applied,
        duplicate_injection=duplicate_injection,
        wrong_branch_delivery=wrong_branch_delivery,
        stale_epoch_injection=stale_epoch_injection,
    )


# ── pure metric computation ──────────────────────────────────────────


def test_compute_metrics_known_mix() -> None:
    results = [
        _result("t0", jb.TREATMENT, applied=True, expected_applied=True),
        _result("t1", jb.TREATMENT, applied=False, expected_applied=True,
                duplicate_injection=1, wrong_branch_delivery=1),
        _result("b0", jb.BASELINE, applied=False),
        _result("f0", jb.FENCING, applied=False, stale_epoch_injection=1),
    ]
    m = jb.compute_metrics(results, groundedness=_GROUND, suppression_recall=1.0)
    assert m["applied_rate"] == 0.5
    assert m["intervention_lift"] == 0.5  # treatment 0.5 - baseline 0.0
    assert m["duplicate_injection"] == 1.0
    assert m["wrong_branch_delivery"] == 1.0
    assert m["stale_epoch_injection"] == 1.0
    assert m["evidence_coverage"] == 0.995
    assert m["suppression_critical_recall"] == 1.0


def test_compute_metrics_empty() -> None:
    m = jb.compute_metrics([], groundedness=_GROUND, suppression_recall=1.0)
    assert m["applied_rate"] == 1.0
    assert m["intervention_lift"] == 1.0
    for k in ("duplicate_injection", "wrong_branch_delivery", "stale_epoch_injection"):
        assert m[k] == 0.0


def test_compute_metrics_perfect_lift() -> None:
    results = [
        _result("t0", jb.TREATMENT, applied=True, expected_applied=True),
        _result("t1", jb.TREATMENT, applied=True, expected_applied=True),
        _result("b0", jb.BASELINE, applied=False),
        _result("f0", jb.FENCING, applied=False),
    ]
    m = jb.compute_metrics(results, groundedness=_GROUND, suppression_recall=1.0)
    assert m["applied_rate"] == 1.0
    assert m["intervention_lift"] == 1.0
    for k in ("duplicate_injection", "wrong_branch_delivery", "stale_epoch_injection"):
        assert m[k] == 0.0


def test_compute_metrics_no_lift_when_baseline_also_applies() -> None:
    results = [
        _result("t0", jb.TREATMENT, applied=True, expected_applied=True),
        _result("b0", jb.BASELINE, applied=True),
    ]
    m = jb.compute_metrics(results, groundedness=_GROUND, suppression_recall=1.0)
    assert m["intervention_lift"] == 0.0


# ── real-service integration (DB-backed) ─────────────────────────────


async def test_jarvisbench_meets_all_gates(fresh_db) -> None:
    report = await jb.evaluate_jarvisbench()
    assert report.all_met, report.metrics
    assert report.metrics["applied_rate"] == 1.0
    assert report.metrics["intervention_lift"] == 1.0
    for k in ("duplicate_injection", "wrong_branch_delivery", "stale_epoch_injection"):
        assert report.metrics[k] == 0.0
    assert report.metrics["unsupported_rate"] == 0.0
    assert report.metrics["critical_recall"] == 1.0
    assert report.metrics["suppression_critical_recall"] == 1.0
    assert all(r.ok for r in report.case_results)


async def test_treatment_delivers_and_applies(fresh_db) -> None:
    report = await jb.evaluate_jarvisbench()
    treat = [r for r in report.case_results if r.category == jb.TREATMENT]
    assert len(treat) == jb._TREAT_N
    for r in treat:
        assert r.queued and r.injected and r.acknowledged and r.applied, r.detail
        assert r.duplicate_injection == 0 and r.wrong_branch_delivery == 0


async def test_baseline_never_applies(fresh_db) -> None:
    report = await jb.evaluate_jarvisbench()
    base = next(r for r in report.case_results if r.category == jb.BASELINE)
    assert base.ok and base.applied is False and base.queued is False
    assert "answered=True" in base.detail


async def test_fencing_blocks_stale_epoch(fresh_db) -> None:
    report = await jb.evaluate_jarvisbench()
    fence = next(r for r in report.case_results if r.category == jb.FENCING)
    assert fence.ok and fence.stale_epoch_injection == 0 and fence.applied is False
    assert "failed=True" in fence.detail


async def test_jarvisbench_provenance_checklist(fresh_db) -> None:
    report = await jb.evaluate_jarvisbench()
    p = report.provenance
    assert p["metric_impl_version"] == jb.METRIC_IMPL_VERSION
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["groundedness_dataset_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"
    assert p["live_llm"] is False


async def test_run_jarvisbench_emits_verifiable_artifact(fresh_db, tmp_path) -> None:
    report, art = await jb.run_jarvisbench(tmp_path / "out", repo_root=tmp_path)
    assert verify_artifact(art.dir) == {"predictions": True, "report": True, "provenance": True}
    assert report.all_met
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == report.cases


async def test_jarvisbench_deterministic(fresh_db) -> None:
    a = await jb.evaluate_jarvisbench()
    b = await jb.evaluate_jarvisbench()
    assert a.metrics == b.metrics
    assert a.provenance["dataset_sha256"] == b.provenance["dataset_sha256"]
    assert a.provenance["groundedness_dataset_sha256"] == b.provenance["groundedness_dataset_sha256"]