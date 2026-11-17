"""Metric contract validation — frozen baseline↔experiment comparison surface."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from polynoia.mcp.tools import TOOL_REGISTRY, ToolContext
from polynoia.research.metric_contract import validate_contract, validate_submission

CONTRACT = {
    "baseline_id": "bert-base-glue",
    "baseline": {"status": "confirmed", "decision_ref": "G7:dec-01"},
    "primary_metric": "accuracy",
    "metrics": {
        "accuracy": {
            "description": "Official GLUE validation accuracy",
            "origin_path": "results.eval.accuracy",
            "source_ref": "runs/R-001.md",
        },
        "f1": {
            "description": "Macro F1 on the official split",
            "derivation": "sklearn f1_score(average='macro') on eval preds",
            "source_ref": "runs/R-001.md",
        },
    },
}


def test_well_formed_contract_has_no_errors() -> None:
    assert validate_contract(CONTRACT) == []


@pytest.mark.parametrize(
    ("mutation", "expected_fragment"),
    [
        (lambda c: c.update(metrics={}), "non-empty"),
        (lambda c: c["metrics"]["accuracy"].pop("source_ref"), "source_ref"),
        (lambda c: c["metrics"]["accuracy"].pop("origin_path"), "origin_path or derivation"),
        (lambda c: c["metrics"]["accuracy"].pop("description"), "description"),
        (lambda c: c.update(primary_metric="nope"), "primary_metric"),
        (lambda c: c.pop("baseline"), "contract.baseline is required"),
        (lambda c: c["baseline"].update(status="draft"), "baseline.status"),
        (lambda c: c["baseline"].pop("decision_ref"), "decision_ref"),
        (lambda c: c["baseline"].update(decision_ref="   "), "decision_ref"),
    ],
)
def test_contract_structure_errors(mutation, expected_fragment) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    mutation(contract)
    errors = validate_contract(contract)
    assert errors and any(expected_fragment in e for e in errors)


def test_unconfirmed_baseline_blocks_even_a_complete_submission() -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"]["status"] = "draft"
    verdict = validate_submission(contract, {"accuracy": 0.842, "f1": 0.81})
    assert verdict["ok"] is False
    assert verdict["baseline_status"] == "draft"
    assert any("baseline.status" in e for e in verdict["contract_errors"])


def test_waived_baseline_passes_with_decision_ref() -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"] = {"status": "waived", "decision_ref": "G7:dec-02"}
    verdict = validate_submission(contract, {"accuracy": 0.842, "f1": 0.81})
    assert verdict["ok"] is True
    assert verdict["baseline_status"] == "waived"


def test_complete_submission_passes() -> None:
    verdict = validate_submission(CONTRACT, {"accuracy": 0.842, "f1": 0.81})
    assert verdict["ok"] is True
    assert verdict["baseline_status"] == "confirmed"
    assert verdict["missing_metric_ids"] == []
    assert verdict["extra_metric_ids"] == []


def test_missing_metric_is_a_structured_error() -> None:
    verdict = validate_submission(CONTRACT, {"accuracy": 0.842})
    assert verdict["ok"] is False
    assert verdict["missing_metric_ids"] == ["f1"]
    assert verdict["baseline_metric_ids"] == ["accuracy", "f1"]


def test_extra_metrics_allowed_but_reported() -> None:
    verdict = validate_submission(CONTRACT, {"accuracy": 0.842, "f1": 0.81, "latency_ms": 12})
    assert verdict["ok"] is True
    assert verdict["extra_metric_ids"] == ["latency_ms"]


@pytest.mark.parametrize("bad_value", ["0.84", True, None, float("nan"), float("inf"), [0.8]])
def test_non_numeric_values_fail(bad_value) -> None:
    verdict = validate_submission(CONTRACT, {"accuracy": bad_value, "f1": 0.81})
    assert verdict["ok"] is False
    assert verdict["non_numeric_metric_ids"] == ["accuracy"]


def test_broken_contract_blocks_submission() -> None:
    verdict = validate_submission({"metrics": {}}, {"accuracy": 0.9})
    assert verdict["ok"] is False
    assert verdict["contract_errors"]


def test_non_object_submission_is_rejected() -> None:
    verdict = validate_submission(CONTRACT, [0.84, 0.81])
    assert verdict["ok"] is False
    assert verdict["submission_errors"]


# ── Optional advisory regression-severity budget (NodeVerdict P0-2) ───────────
def test_regression_extension_absent_leaves_verdict_unchanged() -> None:
    assert validate_contract(CONTRACT) == []
    verdict = validate_submission(CONTRACT, {"accuracy": 0.85, "f1": 0.82})
    assert verdict["ok"] is True and verdict["regression_advisory"] is None


def test_well_formed_regression_extension_accepted() -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 0.5, "decision_ref": "G11:dec-09"}
    assert validate_contract(contract) == []


@pytest.mark.parametrize(
    ("mutation", "expected_fragment"),
    [
        (lambda c: c.update(regression="high"), "regression must be an object"),
        (lambda c: c.update(regression={"max_severity": 1.5, "decision_ref": "d"}), "max_severity"),
        (lambda c: c.update(regression={"max_severity": -0.1, "decision_ref": "d"}), "max_severity"),
        (lambda c: c.update(regression={"max_severity": "x", "decision_ref": "d"}), "max_severity"),
        (lambda c: c.update(regression={"max_severity": 0.5}), "decision_ref"),
        (lambda c: c.update(regression={"max_severity": 0.5, "decision_ref": "  "}), "decision_ref"),
    ],
)
def test_regression_extension_shape_errors(mutation, expected_fragment) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    mutation(contract)
    errors = validate_contract(contract)
    assert errors and any(expected_fragment in e for e in errors)


def test_regression_advisory_surfaced_but_never_gates_ok() -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 0.5, "decision_ref": "G11:dec-09"}
    passing = validate_submission(contract, {"accuracy": 0.85, "f1": 0.82})
    assert passing["ok"] is True
    adv = passing["regression_advisory"]
    assert adv["max_severity"] == 0.5 and adv["decision_ref"] == "G11:dec-09"
    assert "never gates" in adv["note"].lower()
    # A failing submission stays failing — the advisory budget cannot flip ok either way.
    failing = validate_submission(contract, {"accuracy": 0.85})
    assert failing["ok"] is False and failing["missing_metric_ids"] == ["f1"]


def test_regression_advisory_none_when_contract_malformed() -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 0.5, "decision_ref": "G11:dec-09"}
    contract["baseline"]["status"] = "draft"  # contract error -> early return, no advisory
    verdict = validate_submission(contract, {"accuracy": 0.85, "f1": 0.82})
    assert verdict["ok"] is False and verdict["regression_advisory"] is None


@pytest.fixture
async def ctx(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    c = ToolContext(conv_id="conv_test", agent_id="test-agent")
    await c.ensure_sandbox()
    yield c
    await c.sandbox.cleanup()


@pytest.mark.asyncio
async def test_check_metrics_tool_reads_contract_and_submission_files(ctx) -> None:
    (ctx.sandbox.root / "baselines").mkdir()
    (ctx.sandbox.root / "baselines" / "metric_contract.json").write_text(
        json.dumps(CONTRACT), encoding="utf-8"
    )
    (ctx.sandbox.root / "results.json").write_text(
        json.dumps({"accuracy": 0.85, "f1": 0.82}), encoding="utf-8"
    )
    res = await TOOL_REGISTRY["check_metrics"].execute(
        ctx,
        {"contract_path": "baselines/metric_contract.json", "metrics_path": "results.json"},
    )
    assert res["kind"] == "metric_check"
    assert res["ok"] is True

    missing = await TOOL_REGISTRY["check_metrics"].execute(
        ctx,
        {"contract_path": "baselines/metric_contract.json", "metrics": {"accuracy": 0.85}},
    )
    assert missing["ok"] is False
    assert missing["missing_metric_ids"] == ["f1"]


@pytest.mark.asyncio
async def test_check_metrics_tool_error_paths(ctx) -> None:
    no_args = await TOOL_REGISTRY["check_metrics"].execute(ctx, {"contract_path": "x.json"})
    assert no_args["kind"] == "error"

    both = await TOOL_REGISTRY["check_metrics"].execute(
        ctx, {"contract_path": "x.json", "metrics": {}, "metrics_path": "y.json"}
    )
    assert both["kind"] == "error"

    missing_file = await TOOL_REGISTRY["check_metrics"].execute(
        ctx, {"contract_path": "absent.json", "metrics": {}}
    )
    assert missing_file["kind"] == "error"
    assert "not found" in missing_file["error"]

    (ctx.sandbox.root / "bad.json").write_text("{not json", encoding="utf-8")
    bad_json = await TOOL_REGISTRY["check_metrics"].execute(
        ctx, {"contract_path": "bad.json", "metrics": {}}
    )
    assert bad_json["kind"] == "error"
    assert "invalid JSON" in bad_json["error"]


@pytest.mark.asyncio
async def test_check_metrics_surfaces_regression_advisory(ctx) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 0.4, "decision_ref": "G11:dec-11"}
    (ctx.sandbox.root / "baselines").mkdir()
    (ctx.sandbox.root / "baselines" / "metric_contract.json").write_text(
        json.dumps(contract), encoding="utf-8"
    )
    res = await TOOL_REGISTRY["check_metrics"].execute(
        ctx,
        {"contract_path": "baselines/metric_contract.json", "metrics": {"accuracy": 0.85, "f1": 0.82}},
    )
    assert res["kind"] == "metric_check" and res["ok"] is True
    assert res["regression_advisory"]["max_severity"] == 0.4
    assert res["regression_advisory"]["decision_ref"] == "G11:dec-11"