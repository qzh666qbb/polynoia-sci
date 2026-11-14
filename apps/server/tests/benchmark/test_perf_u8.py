"""U8 local perf harness tests (§33.4 budgets, §33.3 receipt p95).

Freeze the measurement MECHANICS and pure percentile math. Budget pass/fail is
environment-dependent (local SQLite, single process), so the integration tests
assert that every probe ran and produced sane samples — NOT that this machine meets
the §33.4 budgets. The budget gate logic itself is frozen via pure ``_gate`` tests.
"""

from __future__ import annotations

from polynoia.benchmark import perf as pf
from polynoia.benchmark.provenance import verify_artifact

# ── pure percentile / metric math ────────────────────────────────────


def test_summarize_known_distribution() -> None:
    s = pf.summarize([float(i) for i in range(1, 101)])
    assert s["n"] == 100
    assert s["p50"] == 50.0
    assert s["p95"] == 95.0
    assert s["max"] == 100.0
    assert s["mean"] == 50.5


def test_summarize_empty() -> None:
    s = pf.summarize([])
    assert s == {"n": 0, "p50": 0.0, "p95": 0.0, "max": 0.0, "mean": 0.0}


def test_compute_metrics_maps_p95_and_max() -> None:
    m = pf.compute_metrics({"event_append": [10.0, 20.0, 30.0]})
    assert m["event_append_p95"] == 30.0
    assert m["event_append_max"] == 30.0


def test_gate_is_upper_bound() -> None:
    assert pf._gate("event_append_p95", 29.0) is True
    assert pf._gate("event_append_p95", 30.0) is True
    assert pf._gate("event_append_p95", 31.0) is False
    assert pf._gate("intervention_receipt_p95", 501.0) is False


def test_thresholds_cover_every_budget() -> None:
    assert set(pf.THRESHOLDS) == {f"{op}_p95" for op in pf.BUDGETS}
    assert set() == pf._LOWER_BOUND


# ── real-path integration (DB-backed) ────────────────────────────────


async def test_perf_probes_all_ran(fresh_db) -> None:
    report = await pf.evaluate_perf()
    assert report.cases == len(pf.BUDGETS)
    for op in pf.BUDGETS:
        assert report.stats[op]["n"] == pf._N[op]
        assert len(report.samples[op]) == pf._N[op]
        assert all(v >= 0.0 for v in report.samples[op])
        assert report.stats[op]["p95"] >= 0.0
        assert report.metrics[f"{op}_p95"] == report.stats[op]["p95"]


async def test_perf_receipt_is_measured(fresh_db) -> None:
    report = await pf.evaluate_perf()
    # The §33.3 receipt p95 is reported; whether it meets 500ms is machine-dependent.
    assert report.stats["intervention_receipt"]["n"] == pf._N["intervention_receipt"]
    assert "intervention_receipt_p95" in report.metrics
    assert "intervention_receipt_p95" in report.thresholds_met


async def test_perf_metrics_shape(fresh_db) -> None:
    report = await pf.evaluate_perf()
    assert set(report.metrics) == {f"{op}_{k}" for op in pf.BUDGETS for k in ("p95", "max")}
    assert set(report.thresholds_met) == set(pf.THRESHOLDS)
    assert isinstance(report.all_met, bool)


async def test_perf_provenance_honest_boundary(fresh_db) -> None:
    report = await pf.evaluate_perf()
    p = report.provenance
    assert p["metric_impl_version"] == pf.METRIC_IMPL_VERSION
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"
    assert p["fixed_hardware_calibration"] is False
    assert p["soak"] is False
    assert p["measurement"] == "local-sqlite-single-process"


async def test_run_perf_emits_verifiable_artifact(fresh_db, tmp_path) -> None:
    report, art = await pf.run_perf(tmp_path / "out", repo_root=tmp_path)
    assert verify_artifact(art.dir) == {"predictions": True, "report": True, "provenance": True}
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == report.cases


async def test_perf_dataset_is_stable_timings_are_not(fresh_db) -> None:
    a = await pf.evaluate_perf()
    b = await pf.evaluate_perf()
    # The dataset (operations + iterations + budgets) is stable; raw timings vary.
    assert a.provenance["dataset_sha256"] == b.provenance["dataset_sha256"]
    assert a.dataset == b.dataset