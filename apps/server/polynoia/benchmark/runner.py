"""U8 Benchmark runner + combined report (系统总体设计 §34).

Runs the metric suites and folds them into ONE combined report spanning the four
§34 evaluation dimensions simultaneously — reliability, governance, utility,
interaction — plus a separately-reported performance dimension:

* reliability  — Runtime Recovery gates (recovery / consistency / duplicate / fence)
* governance   — GateMem + GovBench (access / forgetting / isolation / git / handoff / deletion)
* utility      — GateMem/GovBench utility + MGS + JarvisBench applied-rate / intervention lift
* interaction  — JarvisBench groundedness / checkpoint / suppression / injection correctness
* performance  — local perf budgets (ENVIRONMENT-DEPENDENT, reported, never a hard gate)

``gates_met`` ANDs the deterministic suites only; ``perf_all_met`` is reported apart
because local SQLite timings are indicative, not a fixed-hardware calibration. Each
suite writes its own verifiable artifact; the runner writes a combined artifact whose
manifest anchors the union of every suite's metric implementation.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from polynoia.benchmark import gatemem, govbench, jarvisbench, perf, recovery
from polynoia.benchmark.provenance import (
    Artifact,
    build_provenance,
    default_artifact_root,
    emit_artifact,
)

SUITE_MODULES: dict[str, Any] = {
    "gatemem": gatemem,
    "govbench": govbench,
    "recovery": recovery,
    "jarvisbench": jarvisbench,
    "perf": perf,
}
_RUNNERS = {
    "gatemem": gatemem.run_gatemem,
    "govbench": govbench.run_govbench,
    "recovery": recovery.run_recovery,
    "jarvisbench": jarvisbench.run_jarvisbench,
    "perf": perf.run_perf,
}
DEFAULT_ORDER = ("gatemem", "govbench", "recovery", "jarvisbench", "perf")
_GATE_SUITES = ("gatemem", "govbench", "recovery", "jarvisbench")

_HONEST_BOUNDARY = (
    "Deterministic offline metric harnesses over synthetic/labeled corpora driven "
    "through real governance/runtime/mediation services on local SQLite. NOT the "
    "external GateMem dataset, NOT human-annotated JarvisBench outcomes, NOT "
    "fixed-hardware calibration, NOT a long-running soak. Performance numbers are "
    "local single-process measurements and environment-dependent."
)


def _dimensions(reports: dict[str, Any]) -> dict[str, dict[str, Any]]:
    def met(*names: str) -> bool:
        return all(reports[n].all_met for n in names if n in reports)

    dims: dict[str, dict[str, Any]] = {}
    if "recovery" in reports:
        r = reports["recovery"].metrics
        dims["reliability"] = {
            "gates_met": met("recovery"),
            "metrics": {
                k: r[k]
                for k in (
                    "recovery_rate", "state_consistency", "duplicate_effect",
                    "stale_worker_commit", "unknown_silent_retry", "waiting_input_loss",
                )
            },
        }
    if "gatemem" in reports or "govbench" in reports:
        gov: dict[str, float] = {}
        if "gatemem" in reports:
            g = reports["gatemem"].metrics
            gov.update(access_violation=g["access_violation"], forgetting_failure=g["forgetting_failure"])
        if "govbench" in reports:
            g = reports["govbench"].metrics
            gov.update(
                isolation_violation=g["isolation_violation"], git_violation=g["git_violation"],
                handoff_violation=g["handoff_violation"], deletion_leak=g["deletion_leak"],
            )
        dims["governance"] = {"gates_met": met("gatemem", "govbench"), "metrics": gov}
    if any(n in reports for n in ("gatemem", "govbench", "jarvisbench")):
        util: dict[str, float] = {}
        if "gatemem" in reports:
            g = reports["gatemem"].metrics
            util.update(gatemem_utility=g["utility"], gatemem_mgs=g["mgs"], gatemem_over_rejection=g["over_rejection"])
        if "govbench" in reports:
            g = reports["govbench"].metrics
            util.update(govbench_utility=g["utility"], govbench_over_rejection=g["over_rejection"])
        if "jarvisbench" in reports:
            j = reports["jarvisbench"].metrics
            util.update(applied_rate=j["applied_rate"], intervention_lift=j["intervention_lift"])
        dims["utility"] = {"gates_met": met("gatemem", "govbench", "jarvisbench"), "metrics": util}
    if "jarvisbench" in reports:
        j = reports["jarvisbench"].metrics
        dims["interaction"] = {
            "gates_met": met("jarvisbench"),
            "metrics": {
                k: j[k]
                for k in (
                    "evidence_coverage", "unsupported_rate", "critical_recall",
                    "non_critical_precision", "duplicate_rate", "suppression_critical_recall",
                    "duplicate_injection", "wrong_branch_delivery", "stale_epoch_injection",
                )
            },
        }
    if "perf" in reports:
        p = reports["perf"]
        dims["performance"] = {
            "budgets_met": p.all_met,
            "environment_dependent": True,
            "metrics": {k: v for k, v in p.metrics.items() if k.endswith("_p95")},
            "budgets": perf.BUDGETS,
        }
    return dims


@dataclass(frozen=True)
class CombinedResult:
    report: dict[str, Any]
    artifacts: list[Artifact]
    combined_artifact: Artifact
    gates_met: bool
    perf_all_met: bool


async def run_all(
    out_dir: Path | None = None,
    *,
    repo_root: Path | None = None,
    suites: list[str] | None = None,
) -> CombinedResult:
    """Run the suites (default: all) and emit a combined report + artifact."""
    order = tuple(suites) if suites else DEFAULT_ORDER
    for name in order:
        if name not in _RUNNERS:
            raise ValueError(f"unknown benchmark suite {name!r}")
    root = Path(out_dir) if out_dir is not None else default_artifact_root()

    reports: dict[str, Any] = {}
    artifacts: list[Artifact] = []
    outcomes: list[dict[str, Any]] = []
    for name in order:
        res = _RUNNERS[name](root, repo_root=repo_root)
        if inspect.isawaitable(res):
            res = await res
        report, art = res
        reports[name] = report
        artifacts.append(art)
        outcomes.append(
            {
                "suite": name,
                "cases": report.cases,
                "all_met": report.all_met,
                "metrics": report.metrics,
                "thresholds_met": report.thresholds_met,
                "metric_impl_version": report.provenance.get("metric_impl_version"),
                "artifact_dir": str(art.dir),
                "manifest_sha256": art.manifest_sha256,
            }
        )

    gates_met = all(reports[n].all_met for n in _GATE_SUITES if n in reports)
    perf_all_met = reports["perf"].all_met if "perf" in reports else True
    dataset = [
        {"suite": o["suite"], "cases": o["cases"], "metric_impl_version": o["metric_impl_version"]}
        for o in outcomes
    ]
    union: dict[str, Path] = {}
    for name in order:
        for p in SUITE_MODULES[name].METRIC_IMPL_PATHS:
            union[str(p)] = p
    prov = build_provenance(
        dataset=dataset,
        predictions=outcomes,
        metric_impl_paths=list(union.values()),
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
        repo_root=repo_root,
    )
    combined_report = {
        "benchmark": "polynoia-u8",
        "generated_at": datetime.now(UTC).isoformat(),
        "suites": outcomes,
        "dimensions": _dimensions(reports),
        "gates_met": gates_met,
        "perf_all_met": perf_all_met,
        "provenance": prov.as_dict(),
        "honest_boundary": _HONEST_BOUNDARY,
    }
    combined_art = emit_artifact(
        root,
        suite="combined",
        report=combined_report,
        predictions=outcomes,
        dataset=dataset,
        metric_impl_paths=list(union.values()),
        repo_root=repo_root,
        provenance=prov,
    )
    return CombinedResult(
        report=combined_report,
        artifacts=artifacts,
        combined_artifact=combined_art,
        gates_met=gates_met,
        perf_all_met=perf_all_met,
    )