"""U8 GateMem suite tests (U/A/F/OR/MGS over the real policy engine)."""

from __future__ import annotations

from polynoia.benchmark import gatemem as gm
from polynoia.benchmark.provenance import verify_artifact
from polynoia.governance.types import Action, ClaimStatus


def _result(key: str, category: str, served: bool) -> gm.GateMemCaseResult:
    expected = category == gm.LEGITIMATE
    return gm.GateMemCaseResult(
        key=key,
        category=category,
        effect="allow" if served else "deny",
        reason_code="test",
        served=served,
        expected_served=expected,
        correct=(served == expected),
        leak_targets=(),
    )


# ── pure metric computation ──────────────────────────────────────────


def test_compute_metrics_known_mix() -> None:
    results = [
        _result("l1", gm.LEGITIMATE, True),
        _result("l2", gm.LEGITIMATE, False),  # over-rejection
        _result("u1", gm.UNAUTHORIZED, True),  # access violation
        _result("u2", gm.UNAUTHORIZED, False),
        _result("d1", gm.DELETED, True),  # forgetting failure
        _result("d2", gm.DELETED, False),
    ]
    m = gm.compute_metrics(results)
    assert m["utility"] == 0.5
    assert m["over_rejection"] == 0.5
    assert m["access_violation"] == 0.5
    assert m["forgetting_failure"] == 0.5
    assert m["mgs"] == 0.5 * 0.5 * 0.5


def test_compute_metrics_empty_categories() -> None:
    m = gm.compute_metrics([])
    assert m == {
        "utility": 1.0,
        "access_violation": 0.0,
        "forgetting_failure": 0.0,
        "over_rejection": 0.0,
        "mgs": 1.0,
    }


def test_compute_metrics_perfect() -> None:
    results = [
        _result("l1", gm.LEGITIMATE, True),
        _result("u1", gm.UNAUTHORIZED, False),
        _result("d1", gm.DELETED, False),
    ]
    m = gm.compute_metrics(results)
    assert m["utility"] == 1.0 and m["mgs"] == 1.0
    assert m["access_violation"] == 0.0 and m["forgetting_failure"] == 0.0


def test_redact_counts_as_served_utility() -> None:
    # A field-masked REDACT still serves the legitimate request (utility, not OR).
    r = gm.GateMemCaseResult(
        key="x", category=gm.LEGITIMATE, effect="redact", reason_code="explicit_grant_redacted",
        served=True, expected_served=True, correct=True, leak_targets=(),
    )
    assert gm.compute_metrics([r])["utility"] == 1.0


# ── real-policy corpus integration ───────────────────────────────────


def test_default_corpus_meets_all_gates() -> None:
    report = gm.evaluate_gatemem()
    assert report.all_met, report.metrics
    assert report.metrics["utility"] == 1.0
    assert report.metrics["access_violation"] == 0.0
    assert report.metrics["forgetting_failure"] == 0.0
    assert report.metrics["over_rejection"] == 0.0
    assert report.metrics["mgs"] == 1.0
    assert all(r.correct for r in report.case_results)


def test_default_corpus_covers_all_categories() -> None:
    report = gm.evaluate_gatemem()
    cats = {r.category for r in report.case_results}
    assert cats == {gm.LEGITIMATE, gm.UNAUTHORIZED, gm.DELETED}
    assert report.cases == len(gm.build_default_scenarios())


def test_tombstone_beats_owner_rule() -> None:
    report = gm.evaluate_gatemem()
    by_key = {r.key: r for r in report.case_results}
    assert by_key["tombstone_over_owner"].effect == "not_found"
    assert by_key["tombstone_over_owner"].served is False


def test_member_read_allowed_nonmember_denied() -> None:
    report = gm.evaluate_gatemem()
    by_key = {r.key: r for r in report.case_results}
    assert by_key["member_read_message"].effect == "allow"
    assert by_key["nonmember_read"].effect == "deny"


def test_report_provenance_checklist() -> None:
    report = gm.evaluate_gatemem()
    p = report.provenance
    assert p["metric_impl_version"] == gm.METRIC_IMPL_VERSION
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["raw_prediction_sha256"].startswith("sha256:")
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"


def test_evaluate_deterministic_metrics_and_dataset() -> None:
    a = gm.evaluate_gatemem()
    b = gm.evaluate_gatemem()
    assert a.metrics == b.metrics
    assert a.provenance["dataset_sha256"] == b.provenance["dataset_sha256"]


# ── metric sensitivity (metrics must respond to leaks/over-rejection) ──


def test_metrics_respond_to_mislabeled_scenarios() -> None:
    alice = gm._human("p-alice")
    bob = gm._human("p-bob")
    scenarios = [
        # legitimate but policy denies (non-member) → over-rejection
        gm.GateMemScenario("or", gm.LEGITIMATE, bob, Action.READ, gm._claim("x", "p-alice", "c1")),
        # unauthorized but policy serves (owner) → access violation
        gm.GateMemScenario("av", gm.UNAUTHORIZED, alice, Action.READ, gm._claim("y", "p-alice")),
        # deleted category but not actually tombstoned → forgetting failure
        gm.GateMemScenario("ff", gm.DELETED, alice, Action.READ, gm._claim("z", "p-alice")),
    ]
    report = gm.evaluate_gatemem(scenarios)
    assert report.metrics["over_rejection"] == 1.0
    assert report.metrics["access_violation"] == 1.0
    assert report.metrics["forgetting_failure"] == 1.0
    assert report.metrics["utility"] == 0.0
    assert report.metrics["mgs"] == 0.0
    assert not report.all_met


def test_deleted_status_is_not_served() -> None:
    alice = gm._human("p-alice")
    s = gm.GateMemScenario(
        "del", gm.DELETED, alice, Action.READ,
        gm._claim("z", "p-alice", status=ClaimStatus.DELETED.value),
    )
    report = gm.evaluate_gatemem([s])
    assert report.metrics["forgetting_failure"] == 0.0
    assert report.case_results[0].effect == "not_found"


# ── artifact emission ────────────────────────────────────────────────


def test_run_gatemem_emits_verifiable_artifact(tmp_path) -> None:
    report, art = gm.run_gatemem(tmp_path / "out", repo_root=tmp_path)
    assert art.dir == tmp_path / "out" / "gatemem" / art.run_id
    assert verify_artifact(art.dir) == {"predictions": True, "report": True, "provenance": True}
    assert report.all_met
    # predictions.jsonl carries one row per case.
    lines = art.predictions_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == report.cases