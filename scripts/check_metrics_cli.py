#!/usr/bin/env python3
"""check_metrics CLI — the CI shell over the SAME metric-contract gate (NodeVerdict P0-3).

A THIN shell: it imports ``research/metric_contract.py::validate_submission`` and
copies ZERO validation logic. One contract, two entry points — the ``check_metrics``
MCP tool (agents, in-session) and this CLI (human CI / scripts) — so the baseline
gate stops depending on agent self-discipline and becomes a repo-level constraint.

Exit codes (borrowed three-state, NodeVerdict):
  0 = pass   (verdict.ok is True)
  1 = fail   (missing / non-numeric metrics, contract_errors, submission_errors)
  2 = input error (unreadable file / invalid JSON / bad args) — NOT a verdict

Honest boundaries (the CLI relaxes NOTHING):
  - ``waived`` baseline status passes through validate_submission unchanged; the
    report prints baseline_status (+ decision_ref) so a waived pass is transparent,
    never disguised as a reproduced confirmation.
  - A required contract metric with no data is a FAIL here (Polynoia's stronger
    semantics), never a silent pass nor a NodeVerdict-style "skip". The report
    labels missing metrics explicitly so "no data" is never mistaken for "pass".
  - Threshold-key validation lives in validate_contract (e.g. the advisory
    regression.max_severity range); its errors surface verbatim as contract_errors.
  - The advisory regression severity budget is surfaced but NEVER gates ok.

Run under the server env (``uv run python scripts/check_metrics_cli.py …`` from
apps/server, or ``make check-metrics``). The CI example
(scripts/ci/check-metrics-example.yml) uses ``if ! python …; then`` + an always()
comment step, avoiding the bash -e defect that swallows the FAIL comment.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from polynoia.research.metric_contract import validate_submission

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_INPUT = 2

MAX_BYTES = 1_000_000


def _load_json(path: str) -> Any:
    """Read a JSON surface from a file (``-`` = stdin). Raises ValueError on any
    read/parse problem so the caller maps it to the input-error exit code."""
    if path == "-":
        raw = sys.stdin.read()
    else:
        p = Path(path)
        if not p.is_file():
            raise ValueError(f"file not found: {path}")
        if p.stat().st_size > MAX_BYTES:
            raise ValueError(f"file too large (>1MB): {path}")
        raw = p.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc


def _fmt_ids(ids: Any) -> str:
    return ", ".join(str(i) for i in ids) if ids else "—"


def markdown_report(
    verdict: dict[str, Any],
    contract_path: str,
    metrics_path: str,
    decision_ref: str | None = None,
) -> str:
    """Render the verdict as a markdown CI report. Presentation only — every
    field comes straight from validate_submission, nothing is re-derived. The
    baseline decision_ref (passed in from the contract) makes a waived pass
    auditable: you can see WHICH human decision waived reproduction."""
    ok = verdict.get("ok", False)
    status = verdict.get("baseline_status")
    lines = [
        f"# Metric contract gate — {'PASS ✅' if ok else 'FAIL ❌'}",
        "",
        f"- contract: `{contract_path}`",
        f"- submission: `{metrics_path}`",
        f"- baseline.status: **{status if status is not None else '—'}**",
    ]
    if decision_ref:
        lines.append(f"- baseline.decision_ref: `{decision_ref}`")
    lines += [
        f"- verdict.ok: **{ok}**",
        "",
        "## Contract errors",
        "",
    ]
    contract_errors = verdict.get("contract_errors") or []
    lines += [f"- {e}" for e in contract_errors] if contract_errors else ["- none"]
    lines += ["", "## Missing metric ids (no data → FAIL, never pass/skip)", ""]
    missing = verdict.get("missing_metric_ids") or []
    lines += [f"- `{m}`" for m in missing] if missing else ["- none"]
    lines += ["", "## Non-numeric metric ids", ""]
    non_numeric = verdict.get("non_numeric_metric_ids") or []
    lines += [f"- `{m}`" for m in non_numeric] if non_numeric else ["- none"]
    submission_errors = verdict.get("submission_errors") or []
    if submission_errors:
        lines += ["", "## Submission errors", ""]
        lines += [f"- {e}" for e in submission_errors]
    lines += [
        "",
        "## Coverage",
        "",
        f"- baseline metric ids: {_fmt_ids(verdict.get('baseline_metric_ids'))}",
        f"- reported metric ids: {_fmt_ids(verdict.get('reported_metric_ids'))}",
        f"- extra metric ids (allowed): {_fmt_ids(verdict.get('extra_metric_ids'))}",
    ]
    advisory = verdict.get("regression_advisory")
    if isinstance(advisory, dict):
        lines += [
            "",
            "## Regression severity budget (ADVISORY — never gates the verdict)",
            "",
            f"- max_severity: {advisory.get('max_severity')}",
            f"- decision_ref: {advisory.get('decision_ref')}",
            f"- {advisory.get('note')}",
        ]
    lines += [
        "",
        "---",
        "_A required metric with no data is a FAIL (Polynoia semantics), not a skip.",
        "A waived baseline passes by human decision, not by reproduction._",
        "",
    ]
    return "\n".join(lines)


def _summary(verdict: dict[str, Any]) -> str:
    ok = verdict.get("ok", False)
    head = "PASS" if ok else "FAIL"
    parts = [f"{head} (baseline.status={verdict.get('baseline_status')})"]
    if verdict.get("contract_errors"):
        parts.append(f"contract_errors={verdict['contract_errors']}")
    if verdict.get("missing_metric_ids"):
        parts.append(f"missing={verdict['missing_metric_ids']}")
    if verdict.get("non_numeric_metric_ids"):
        parts.append(f"non_numeric={verdict['non_numeric_metric_ids']}")
    if verdict.get("submission_errors"):
        parts.append(f"submission_errors={verdict['submission_errors']}")
    return " · ".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="check_metrics_cli",
        description="CI gate over the frozen baseline metric contract (same logic as check_metrics).",
    )
    parser.add_argument("--contract", required=True, help="path to metric_contract.json (- = stdin)")
    parser.add_argument("--metrics", required=True, help="path to the flat {metric_id: number} submission (- = stdin)")
    parser.add_argument("--json", action="store_true", help="print the raw verdict JSON to stdout")
    parser.add_argument("--report", metavar="PATH", help="write a markdown report to PATH")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:  # argparse uses 2 for bad args, 0 for --help
        return int(exc.code) if exc.code is not None else EXIT_INPUT

    try:
        contract = _load_json(args.contract)
        metrics = _load_json(args.metrics)
    except ValueError as exc:
        print(f"input error: {exc}", file=sys.stderr)
        return EXIT_INPUT

    verdict = validate_submission(contract, metrics)

    if args.json:
        print(json.dumps(verdict, ensure_ascii=False, indent=2))
    if args.report:
        decision_ref = None
        if isinstance(contract, dict) and isinstance(contract.get("baseline"), dict):
            ref = contract["baseline"].get("decision_ref")
            if isinstance(ref, str) and ref.strip():
                decision_ref = ref
        Path(args.report).write_text(
            markdown_report(verdict, args.contract, args.metrics, decision_ref), encoding="utf-8"
        )
    if not args.json and not args.report:
        print(_summary(verdict))

    return EXIT_PASS if verdict.get("ok") else EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())