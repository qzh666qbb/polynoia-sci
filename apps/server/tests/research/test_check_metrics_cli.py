"""check_metrics CLI shell (NodeVerdict P0-3) — exit codes, report, stdin, CI wiring.

The gate LOGIC is covered by test_metric_contract.py; this file pins only the
THIN SHELL around it: the three-state exit code, the markdown report contents,
stdin handling, argparse input errors, and the real subprocess exit code. It also
pins the zero-copy requirement structurally (the CLI imports the SAME
validate_submission object) and the honesty boundaries the CLI must not relax:
missing required metric = FAIL (never pass/skip), waived passes transparently,
the advisory regression budget never gates.
"""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from polynoia.research.metric_contract import validate_submission

_HERE = Path(__file__).resolve()
SERVER_DIR = _HERE.parents[2]
REPO_ROOT = _HERE.parents[4]
SCRIPT = REPO_ROOT / "scripts" / "check_metrics_cli.py"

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
            "derivation": "sklearn f1_score(average='macro')",
            "source_ref": "runs/R-001.md",
        },
    },
}
PASS_METRICS = {"accuracy": 0.842, "f1": 0.81}
MISSING_METRICS = {"accuracy": 0.842}  # f1 absent -> FAIL, never pass/skip


@pytest.fixture(scope="module")
def cli():
    """Load the repo-root script as a module (it is not an installed package)."""
    spec = importlib.util.spec_from_file_location("check_metrics_cli", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(tmp_path: Path, name: str, obj) -> str:
    p = tmp_path / name
    p.write_text(json.dumps(obj), encoding="utf-8")
    return str(p)


def _contract_file(tmp_path: Path, contract=None) -> str:
    return _write(tmp_path, "contract.json", CONTRACT if contract is None else contract)


# ── Zero logic copy: the CLI must import the SAME gate, not re-implement it ────
def test_cli_imports_the_same_validate_submission(cli) -> None:
    assert cli.validate_submission is validate_submission


# ── Three-state exit code (in-process main()) ─────────────────────────────────
def test_pass_exits_zero(cli, tmp_path, capsys) -> None:
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", PASS_METRICS)])
    assert code == cli.EXIT_PASS == 0
    assert "PASS" in capsys.readouterr().out


def test_missing_metric_exits_one_not_pass(cli, tmp_path, capsys) -> None:
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", MISSING_METRICS)])
    assert code == cli.EXIT_FAIL == 1
    out = capsys.readouterr().out
    assert "FAIL" in out and "PASS" not in out
    assert "f1" in out  # the missing id is named, never silently skipped


def test_non_numeric_exits_one(cli, tmp_path) -> None:
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", {"accuracy": "0.84", "f1": 0.81})])
    assert code == cli.EXIT_FAIL == 1


def test_unconfirmed_baseline_exits_one(cli, tmp_path) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"]["status"] = "draft"
    code = cli.main(["--contract", _contract_file(tmp_path, contract), "--metrics", _write(tmp_path, "m.json", PASS_METRICS)])
    assert code == cli.EXIT_FAIL == 1


def test_broken_contract_exits_one(cli, tmp_path) -> None:
    code = cli.main(["--contract", _write(tmp_path, "c.json", {"metrics": {}}), "--metrics", _write(tmp_path, "m.json", PASS_METRICS)])
    assert code == cli.EXIT_FAIL == 1


def test_non_object_submission_exits_one(cli, tmp_path) -> None:
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", [0.84, 0.81])])
    assert code == cli.EXIT_FAIL == 1


def test_file_not_found_exits_two(cli, tmp_path) -> None:
    code = cli.main(["--contract", str(tmp_path / "absent.json"), "--metrics", _write(tmp_path, "m.json", PASS_METRICS)])
    assert code == cli.EXIT_INPUT == 2


def test_invalid_json_exits_two(cli, tmp_path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", str(bad)])
    assert code == cli.EXIT_INPUT == 2


def test_oversized_file_exits_two(cli, tmp_path) -> None:
    big = tmp_path / "big.json"
    big.write_text(json.dumps({"accuracy": 0.9, "pad": "x" * 1_000_001}), encoding="utf-8")
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", str(big)])
    assert code == cli.EXIT_INPUT == 2


def test_bad_args_exit_two(cli, capsys) -> None:
    assert cli.main([]) == 2  # missing required --contract/--metrics
    assert cli.main(["--contract", "x.json"]) == 2  # missing --metrics
    assert "usage" in capsys.readouterr().err.lower()


def test_help_exits_zero(cli, capsys) -> None:
    assert cli.main(["--help"]) == 0
    assert "usage" in capsys.readouterr().out.lower()


# ── waived passthrough: the CLI relaxes NOTHING, status stays transparent ──────
def test_waived_baseline_passes_and_is_transparent(cli, tmp_path) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"] = {"status": "waived", "decision_ref": "G7:dec-02"}
    report = tmp_path / "gate.md"
    code = cli.main([
        "--contract", _contract_file(tmp_path, contract),
        "--metrics", _write(tmp_path, "m.json", PASS_METRICS),
        "--report", str(report),
    ])
    assert code == cli.EXIT_PASS == 0
    text = report.read_text(encoding="utf-8")
    assert "waived" in text and "G7:dec-02" in text
    assert "by human decision, not by reproduction" in text


# ── skipped != pass honesty: missing required metric is a FAIL, labeled ────────
def test_missing_metric_report_is_fail_never_skip(cli, tmp_path) -> None:
    report = tmp_path / "gate.md"
    code = cli.main([
        "--contract", _contract_file(tmp_path),
        "--metrics", _write(tmp_path, "m.json", MISSING_METRICS),
        "--report", str(report),
    ])
    assert code == cli.EXIT_FAIL == 1
    text = report.read_text(encoding="utf-8")
    assert text.startswith("# Metric contract gate — FAIL")
    assert "PASS" not in text.splitlines()[0]
    assert "## Missing metric ids" in text
    assert "`f1`" in text
    assert "not a skip" in text  # footer honesty note


# ── Threshold-key validation surfaces verbatim as contract_errors -> exit 1 ────
def test_regression_max_severity_out_of_range_fails(cli, tmp_path) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 1.5, "decision_ref": "G11:dec-09"}
    report = tmp_path / "gate.md"
    code = cli.main([
        "--contract", _contract_file(tmp_path, contract),
        "--metrics", _write(tmp_path, "m.json", PASS_METRICS),
        "--report", str(report),
    ])
    assert code == cli.EXIT_FAIL == 1
    text = report.read_text(encoding="utf-8")
    assert "## Contract errors" in text and "max_severity" in text


# ── Advisory regression budget is surfaced but NEVER gates the exit code ───────
def test_regression_advisory_surfaced_but_never_gates(cli, tmp_path) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["regression"] = {"max_severity": 0.5, "decision_ref": "G11:dec-09"}
    cfile = _contract_file(tmp_path, contract)
    report = tmp_path / "gate.md"
    # Complete submission -> PASS even with an advisory budget present.
    code = cli.main(["--contract", cfile, "--metrics", _write(tmp_path, "m.json", PASS_METRICS), "--report", str(report)])
    assert code == cli.EXIT_PASS == 0
    text = report.read_text(encoding="utf-8")
    assert "ADVISORY" in text and "never gates" in text and "0.5" in text
    # Failing submission stays failing — the advisory cannot flip the exit code.
    code2 = cli.main(["--contract", cfile, "--metrics", _write(tmp_path, "m2.json", MISSING_METRICS)])
    assert code2 == cli.EXIT_FAIL == 1


# ── markdown report contents (presentation only, every field from the gate) ────
def test_markdown_report_renders_missing_and_non_numeric(cli) -> None:
    # Valid (confirmed) contract + submission with non-numeric accuracy AND
    # missing f1: no early return, so the gate populates both lists.
    verdict = validate_submission(CONTRACT, {"accuracy": "x"})
    text = cli.markdown_report(verdict, "c.json", "m.json")
    assert "baseline.status: **confirmed**" in text
    assert "## Non-numeric metric ids" in text and "`accuracy`" in text
    assert "## Missing metric ids" in text and "`f1`" in text
    assert "## Coverage" in text


def test_markdown_report_contract_errors_section(cli) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"]["status"] = "draft"  # force contract_errors
    verdict = validate_submission(contract, {"accuracy": "x"})
    text = cli.markdown_report(verdict, "c.json", "m.json")
    assert "baseline.status: **draft**" in text
    assert "## Contract errors" in text and "baseline.status" in text
    # The gate early-returns on contract_errors, so missing/non-numeric stay none.
    assert "## Missing metric ids" in text and "## Non-numeric metric ids" in text
    assert verdict["missing_metric_ids"] == [] and verdict["non_numeric_metric_ids"] == []


def test_markdown_report_decision_ref_surfaced(cli) -> None:
    verdict = validate_submission(CONTRACT, PASS_METRICS)
    text = cli.markdown_report(verdict, "c.json", "m.json", "G7:dec-01")
    assert "baseline.decision_ref: `G7:dec-01`" in text
    # Without a decision_ref the line is omitted (no fabricated placeholder).
    assert "decision_ref" not in cli.markdown_report(verdict, "c.json", "m.json")


def test_markdown_report_pass_has_no_error_sections_filled(cli) -> None:
    verdict = validate_submission(CONTRACT, PASS_METRICS)
    text = cli.markdown_report(verdict, "c.json", "m.json")
    assert text.startswith("# Metric contract gate — PASS")
    assert "baseline.status: **confirmed**" in text
    assert text.count("- none") >= 3  # contract errors / missing / non-numeric all none


# ── --json prints the raw verdict; --report writes the markdown file ───────────
def test_json_flag_prints_raw_verdict(cli, tmp_path, capsys) -> None:
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", MISSING_METRICS), "--json"])
    assert code == 1
    verdict = json.loads(capsys.readouterr().out)
    assert verdict["ok"] is False and verdict["missing_metric_ids"] == ["f1"]


def test_report_flag_writes_file(cli, tmp_path) -> None:
    report = tmp_path / "out.md"
    cli.main(["--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", PASS_METRICS), "--report", str(report)])
    assert report.is_file()
    assert report.read_text(encoding="utf-8").startswith("# Metric contract gate — PASS")


# ── stdin ("-") for either surface ─────────────────────────────────────────────
def test_metrics_from_stdin(cli, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(json.dumps(PASS_METRICS)))
    code = cli.main(["--contract", _contract_file(tmp_path), "--metrics", "-"])
    assert code == cli.EXIT_PASS == 0


def test_contract_from_stdin(cli, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(cli.sys, "stdin", io.StringIO(json.dumps(CONTRACT)))
    code = cli.main(["--contract", "-", "--metrics", _write(tmp_path, "m.json", PASS_METRICS)])
    assert code == cli.EXIT_PASS == 0


def test_summary_format(cli) -> None:
    verdict = validate_submission(CONTRACT, MISSING_METRICS)
    s = cli._summary(verdict)
    assert s.startswith("FAIL (baseline.status=confirmed)")
    assert "missing=['f1']" in s


# ── Real subprocess exit codes (the actual CI entry point, not just main()) ────
@pytest.mark.parametrize(
    ("metrics", "expected"),
    [
        (PASS_METRICS, 0),
        (MISSING_METRICS, 1),
        ({"accuracy": "0.84", "f1": 0.81}, 1),
    ],
)
def test_subprocess_exit_codes(tmp_path, metrics, expected) -> None:
    cfile = _contract_file(tmp_path)
    mfile = _write(tmp_path, "m.json", metrics)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--contract", cfile, "--metrics", mfile],
        cwd=SERVER_DIR, capture_output=True, text=True,
    )
    assert proc.returncode == expected, proc.stderr


def test_subprocess_input_error_exit_two(tmp_path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--contract", str(tmp_path / "absent.json"), "--metrics", "-"],
        cwd=SERVER_DIR, capture_output=True, text=True, input=json.dumps(PASS_METRICS),
    )
    assert proc.returncode == 2
    assert "input error" in proc.stderr


def test_subprocess_bad_args_exit_two(tmp_path) -> None:
    proc = subprocess.run([sys.executable, str(SCRIPT)], cwd=SERVER_DIR, capture_output=True, text=True)
    assert proc.returncode == 2


def test_subprocess_waived_exit_zero(tmp_path) -> None:
    contract = json.loads(json.dumps(CONTRACT))
    contract["baseline"] = {"status": "waived", "decision_ref": "G7:dec-02"}
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--contract", _contract_file(tmp_path, contract), "--metrics", _write(tmp_path, "m.json", PASS_METRICS)],
        cwd=SERVER_DIR, capture_output=True, text=True,
    )
    assert proc.returncode == 0
    assert "waived" in proc.stdout


def test_subprocess_stdin_metrics_exit_zero(tmp_path) -> None:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--contract", _contract_file(tmp_path), "--metrics", "-"],
        cwd=SERVER_DIR, capture_output=True, text=True, input=json.dumps(PASS_METRICS),
    )
    assert proc.returncode == 0, proc.stderr


def test_subprocess_report_writes_markdown(tmp_path) -> None:
    report = tmp_path / "gate.md"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--contract", _contract_file(tmp_path), "--metrics", _write(tmp_path, "m.json", MISSING_METRICS), "--report", str(report)],
        cwd=SERVER_DIR, capture_output=True, text=True,
    )
    assert proc.returncode == 1
    text = report.read_text(encoding="utf-8")
    assert "FAIL" in text and "`f1`" in text and "not a skip" in text
