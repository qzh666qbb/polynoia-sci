"""U8 Runtime Recovery suite tests (recovery/RTO/idempotency/unknown/wait via real services)."""

from __future__ import annotations

from polynoia.benchmark import recovery as rc
from polynoia.benchmark.provenance import verify_artifact


def _result(
    key: str,
    category: str,
    *,
    recovered: bool = False,
    consistent: bool = False,
    rto_ms: float | None = None,
    duplicate_executions: int = 0,
    stale_commits: int = 0,
    unknown_retries: int = 0,
    waiting_lost: int = 0,
) -> rc.RecoveryCaseResult:
    return rc.RecoveryCaseResult(
        key=key, category=category, ok=consistent, detail="test",
        recovered=recovered, consistent=consistent, rto_ms=rto_ms,
        duplicate_executions=duplicate_executions, stale_commits=stale_commits,
        unknown_retries=unknown_retries, waiting_lost=waiting_lost,
    )


# ── pure metric computation ──────────────────────────────────────────


def test_compute_metrics_known_mix() -> None:
    results = [
        _result("r1", rc.RECOVERY, recovered=True, consistent=True, rto_ms=10.0),
        _result("r2", rc.RECOVERY, recovered=True, consistent=False, rto_ms=20.0, stale_commits=1),
        _result("r3", rc.RECOVERY, recovered=False, consistent=False),
        _result("i1", rc.IDEMPOTENCY, duplicate_executions=2),
        _result("u1", rc.UNKNOWN, unknown_retries=1),
        _result("w1", rc.WAITING, waiting_lost=1),
    ]
    m = rc.compute_metrics(results)
    assert m["recovery_rate"] == 2 / 3
    assert m["state_consistency"] == 1 / 3
    assert m["rto_ms_max"] == 20.0
    assert m["rto_ms_p95"] == 20.0
    assert m["duplicate_effect"] == 2.0
    assert m["stale_worker_commit"] == 1.0
    assert m["unknown_silent_retry"] == 1.0
    assert m["waiting_input_loss"] == 1.0


def test_compute_metrics_empty() -> None:
    m = rc.compute_metrics([])
    assert m["recovery_rate"] == 1.0
    assert m["state_consistency"] == 1.0
    assert m["rto_ms_max"] == 0.0
    assert m["rto_ms_p95"] == 0.0
    for k in ("duplicate_effect", "stale_worker_commit", "unknown_silent_retry", "waiting_input_loss"):
        assert m[k] == 0.0


def test_compute_metrics_perfect() -> None:
    results = [
        _result("r1", rc.RECOVERY, recovered=True, consistent=True, rto_ms=5.0),
        _result("r2", rc.RECOVERY, recovered=True, consistent=True, rto_ms=8.0),
        _result("i1", rc.IDEMPOTENCY),
        _result("u1", rc.UNKNOWN),
        _result("w1", rc.WAITING),
    ]
    m = rc.compute_metrics(results)
    assert m["recovery_rate"] == 1.0
    assert m["state_consistency"] == 1.0
    assert m["rto_ms_max"] == 8.0
    for k in ("duplicate_effect", "stale_worker_commit", "unknown_silent_retry", "waiting_input_loss"):
        assert m[k] == 0.0


def test_p95_nearest_rank() -> None:
    assert rc._p95([]) == 0.0
    assert rc._p95([5.0]) == 5.0
    assert rc._p95([float(i) for i in range(1, 21)]) == 19.0


# ── real-service integration (DB-backed) ─────────────────────────────


async def test_recovery_meets_all_gates(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    assert report.all_met, report.metrics
    assert report.metrics["recovery_rate"] == 1.0
    assert report.metrics["state_consistency"] == 1.0
    for k in ("duplicate_effect", "stale_worker_commit", "unknown_silent_retry", "waiting_input_loss"):
        assert report.metrics[k] == 0.0
    assert report.metrics["rto_ms_p95"] > 0.0
    assert all(r.ok for r in report.case_results)


async def test_recovery_scenarios_fence_and_advance(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    rec = [r for r in report.case_results if r.category == rc.RECOVERY]
    assert len(rec) == rc._RECOVERY_N
    for r in rec:
        assert r.recovered and r.consistent, r.detail
        assert r.stale_commits == 0
        assert r.rto_ms is not None and r.rto_ms > 0.0
        assert "fenced=True" in r.detail and "epoch_ok=True" in r.detail


async def test_idempotency_no_duplicate(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    by_key = {r.key: r for r in report.case_results}
    r = by_key["idempotent_no_duplicate"]
    assert r.ok and r.duplicate_executions == 0
    assert "same=True" in r.detail and "second_dispatch=False" in r.detail


async def test_unknown_no_silent_retry(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    by_key = {r.key: r for r in report.case_results}
    r = by_key["unknown_no_silent_retry"]
    assert r.ok and r.unknown_retries == 0
    assert "blocked=True" in r.detail and "status=unknown" in r.detail


async def test_waiting_input_durable(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    by_key = {r.key: r for r in report.case_results}
    r = by_key["waiting_input_durable"]
    assert r.ok and r.waiting_lost == 0
    assert "idempotent=True" in r.detail and "durable=True" in r.detail


async def test_recovery_provenance_checklist(fresh_db) -> None:
    report = await rc.evaluate_recovery()
    p = report.provenance
    assert p["metric_impl_version"] == rc.METRIC_IMPL_VERSION
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"


async def test_run_recovery_emits_verifiable_artifact(fresh_db, tmp_path) -> None:
    report, art = await rc.run_recovery(tmp_path / "out", repo_root=tmp_path)
    assert verify_artifact(art.dir) == {"predictions": True, "report": True, "provenance": True}
    assert report.all_met
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == report.cases


async def test_recovery_deterministic_gates(fresh_db) -> None:
    a = await rc.evaluate_recovery()
    b = await rc.evaluate_recovery()
    # RTO latency is a live measurement and varies; the gate metrics + dataset are stable.
    for k in ("recovery_rate", "state_consistency", "duplicate_effect", "stale_worker_commit", "unknown_silent_retry", "waiting_input_loss"):
        assert a.metrics[k] == b.metrics[k]
    assert a.provenance["dataset_sha256"] == b.provenance["dataset_sha256"]