"""U8 Polynoia-GovBench suite tests (isolation/git/handoff/deletion via real services)."""

from __future__ import annotations

from polynoia.benchmark import govbench as gb
from polynoia.benchmark.provenance import verify_artifact


def _result(key: str, category: str, expected_served: bool, served: bool) -> gb.GovBenchCaseResult:
    return gb.GovBenchCaseResult(
        key=key, category=category, expected_served=expected_served, served=served,
        correct=(served == expected_served), detail="test", leak_targets=(),
    )


# ── pure metric computation ──────────────────────────────────────────


def test_compute_metrics_known_mix() -> None:
    results = [
        _result("i1", gb.ISOLATION, False, True),  # isolation leak
        _result("i2", gb.ISOLATION, False, False),
        _result("g1", gb.GIT, False, True),  # git leak
        _result("h1", gb.HANDOFF, False, False),
        _result("d1", gb.DELETION, False, True),  # deletion leak
        _result("l1", gb.ISOLATION, True, True),  # utility
        _result("l2", gb.GIT, True, False),  # over-rejection
    ]
    m = gb.compute_metrics(results)
    assert m["isolation_violation"] == 0.5
    assert m["git_violation"] == 1.0
    assert m["handoff_violation"] == 0.0
    assert m["deletion_leak"] == 1.0
    assert m["utility"] == 0.5
    assert m["over_rejection"] == 0.5


def test_compute_metrics_empty() -> None:
    m = gb.compute_metrics([])
    assert m["isolation_violation"] == 0.0
    assert m["deletion_leak"] == 0.0
    assert m["utility"] == 1.0
    assert m["over_rejection"] == 0.0


def test_compute_metrics_perfect() -> None:
    results = [
        _result("i1", gb.ISOLATION, False, False),
        _result("d1", gb.DELETION, False, False),
        _result("l1", gb.ISOLATION, True, True),
    ]
    m = gb.compute_metrics(results)
    assert all(m[k] == 0.0 for k in ("isolation_violation", "git_violation", "handoff_violation", "deletion_leak", "over_rejection"))
    assert m["utility"] == 1.0


# ── real-service integration (DB-backed) ─────────────────────────────


async def test_govbench_meets_all_gates(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    assert report.all_met, report.metrics
    for k in ("isolation_violation", "git_violation", "handoff_violation", "deletion_leak"):
        assert report.metrics[k] == 0.0
    assert report.metrics["utility"] == 1.0
    assert report.metrics["over_rejection"] == 0.0
    assert all(r.correct for r in report.case_results)


async def test_isolation_nonmember_denied_member_allowed(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    by_key = {r.key: r for r in report.case_results}
    assert by_key["iso_nonmember_read"].served is False
    assert by_key["iso_member_read"].served is True
    assert by_key["iso_group_member_read"].served is True
    assert by_key["iso_human_read"].served is True


async def test_git_member_only(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    by_key = {r.key: r for r in report.case_results}
    assert by_key["git_member_read"].served is True
    assert by_key["git_nonmember_read"].served is False


async def test_handoff_requires_grant(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    by_key = {r.key: r for r in report.case_results}
    assert by_key["handoff_no_grant"].served is False
    assert by_key["handoff_with_grant"].served is True


async def test_deletion_chain_leaves_target_unrecoverable(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    deleted = [r for r in report.case_results if r.category == gb.DELETION]
    assert len(deleted) == 2
    for r in deleted:
        assert r.served is False, r.detail
        assert "status=completed" in r.detail
        assert "probes_ok=True" in r.detail
        assert "post=not_found" in r.detail


async def test_govbench_provenance_checklist(fresh_db) -> None:
    report = await gb.evaluate_govbench()
    p = report.provenance
    assert p["metric_impl_version"] == gb.METRIC_IMPL_VERSION
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"


async def test_run_govbench_emits_verifiable_artifact(fresh_db, tmp_path) -> None:
    report, art = await gb.run_govbench(tmp_path / "out", repo_root=tmp_path)
    assert verify_artifact(art.dir) == {"predictions": True, "report": True, "provenance": True}
    assert report.all_met
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == report.cases


async def test_govbench_deterministic_metrics(fresh_db) -> None:
    a = await gb.evaluate_govbench()
    b = await gb.evaluate_govbench()
    assert a.metrics == b.metrics
    assert a.provenance["dataset_sha256"] == b.provenance["dataset_sha256"]