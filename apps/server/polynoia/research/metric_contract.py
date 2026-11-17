"""Metric contract — the frozen baseline↔experiment comparison surface.

A confirmed baseline owns a ``metric_contract.json``: every paper-facing metric
id with an explicit provenance (``origin_path`` or ``derivation`` + ``source_ref``).
A main-experiment submission must report EVERY contract metric — extra metrics
are allowed, missing ones are not. This makes metric shopping (reporting only
the flattering subset) a structured, machine-checkable error instead of a
prose promise.

The contract also carries the baseline lifecycle gate: ``baseline.status`` must
be ``confirmed`` (reproduced and human-confirmed) or ``waived`` (human decided
to proceed without reproduction), with a ``decision_ref`` pointing at that
human decision. A draft/unconfirmed baseline fails validation, so iteration
submissions cannot pass ``check_metrics`` before the gate is cleared.
"""

from __future__ import annotations

import math
from typing import Any

BASELINE_STATUSES = frozenset({"confirmed", "waived"})


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def validate_contract(contract: Any) -> list[str]:
    """Structural errors in a metric contract; empty list == well-formed."""
    errors: list[str] = []
    if not isinstance(contract, dict):
        return ["contract must be a JSON object"]
    metrics = contract.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        return ["contract.metrics must be a non-empty object keyed by metric id"]
    baseline = contract.get("baseline")
    if not isinstance(baseline, dict):
        errors.append(
            "contract.baseline is required: {status: confirmed|waived, decision_ref: ...}"
        )
    else:
        if baseline.get("status") not in BASELINE_STATUSES:
            errors.append(
                "baseline.status must be 'confirmed' or 'waived' — an unconfirmed "
                "baseline cannot gate experiment submissions"
            )
        decision_ref = baseline.get("decision_ref")
        if not isinstance(decision_ref, str) or not decision_ref.strip():
            errors.append(
                "baseline.decision_ref is required (the human decision that "
                "confirmed or waived this baseline)"
            )
    for metric_id, entry in metrics.items():
        if not isinstance(entry, dict):
            errors.append(f"metrics.{metric_id}: entry must be an object")
            continue
        description = entry.get("description")
        if not isinstance(description, str) or not description.strip():
            errors.append(f"metrics.{metric_id}: description is required")
        origin_path = entry.get("origin_path")
        derivation = entry.get("derivation")
        has_origin = isinstance(origin_path, str) and origin_path.strip()
        has_derivation = isinstance(derivation, str) and derivation.strip()
        if not has_origin and not has_derivation:
            errors.append(f"metrics.{metric_id}: origin_path or derivation is required")
        source_ref = entry.get("source_ref")
        if not isinstance(source_ref, str) or not source_ref.strip():
            errors.append(f"metrics.{metric_id}: source_ref is required")
    primary = contract.get("primary_metric")
    if primary is not None and primary not in metrics:
        errors.append(f"primary_metric {primary!r} is not a contract metric id")
    # Optional, ADVISORY regression-severity budget (NodeVerdict P0-2). Additive:
    # contracts without it are unaffected. Setting it is a human decision (decision_ref
    # required); it NEVER gates the metric verdict — severity is an inference, not a fact.
    regression = contract.get("regression")
    if regression is not None:
        if not isinstance(regression, dict):
            errors.append("regression must be an object: {max_severity: 0..1, decision_ref: ...}")
        else:
            max_sev = regression.get("max_severity")
            if not _is_number(max_sev) or not (0.0 <= max_sev <= 1.0):
                errors.append("regression.max_severity must be a finite number in [0, 1]")
            ref = regression.get("decision_ref")
            if not isinstance(ref, str) or not ref.strip():
                errors.append(
                    "regression.decision_ref is required (the human decision that "
                    "set this advisory severity budget)"
                )
    return errors


def validate_submission(contract: Any, metrics: Any) -> dict[str, Any]:
    """Check one experiment submission against the frozen baseline contract.

    Returns a structured verdict: ``ok`` plus the exact missing / non-numeric /
    extra metric ids so the caller can fix the submission rather than guess.
    """
    contract_errors = validate_contract(contract)
    baseline_ids = (
        sorted(contract["metrics"].keys())
        if isinstance(contract, dict) and isinstance(contract.get("metrics"), dict)
        else []
    )
    result: dict[str, Any] = {
        "ok": False,
        "contract_errors": contract_errors,
        "baseline_status": (
            contract.get("baseline", {}).get("status")
            if isinstance(contract, dict) and isinstance(contract.get("baseline"), dict)
            else None
        ),
        "baseline_metric_ids": baseline_ids,
        "reported_metric_ids": [],
        "missing_metric_ids": [],
        "non_numeric_metric_ids": [],
        "extra_metric_ids": [],
        "regression_advisory": None,
    }
    if contract_errors:
        return result
    if not isinstance(metrics, dict):
        result["submission_errors"] = ["metrics must be a flat object keyed by metric id"]
        return result
    reported = sorted(metrics.keys())
    missing = [metric_id for metric_id in baseline_ids if metric_id not in metrics]
    non_numeric = [
        metric_id for metric_id in baseline_ids if metric_id in metrics and not _is_number(metrics[metric_id])
    ]
    extra = [metric_id for metric_id in reported if metric_id not in baseline_ids]
    result.update(
        ok=not missing and not non_numeric,
        reported_metric_ids=reported,
        missing_metric_ids=missing,
        non_numeric_metric_ids=non_numeric,
        extra_metric_ids=extra,
    )
    regression = contract.get("regression")
    if isinstance(regression, dict):
        result["regression_advisory"] = {
            "max_severity": regression.get("max_severity"),
            "decision_ref": regression.get("decision_ref"),
            "note": (
                "Advisory severity budget set by a human decision. Compare the observed "
                "severity from diff_traces against it; this NEVER gates ok — severity "
                "is a causal inference, not a measured fact."
            ),
        }
    return result