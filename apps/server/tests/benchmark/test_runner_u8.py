"""U8 benchmark runner + CLI + API tests (§34 combined report)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from polynoia.api.benchmark_routes import (
    SuiteRunRequest,
    list_benchmark_suites,
    run_benchmark_suites,
)
from polynoia.benchmark import runner
from polynoia.benchmark.provenance import verify_artifact

_OK = {"predictions": True, "report": True, "provenance": True}


# ── runner: combined report ──────────────────────────────────────────


async def test_run_all_full_combined(fresh_db, tmp_path) -> None:
    result = await runner.run_all(tmp_path / "out", repo_root=tmp_path)
    assert result.gates_met is True
    assert len(result.report["suites"]) == 5
    assert set(result.report["dimensions"]) == {
        "reliability", "governance", "utility", "interaction", "performance"
    }
    perf_dim = result.report["dimensions"]["performance"]
    assert perf_dim["environment_dependent"] is True
    assert "budgets_met" in perf_dim
    # every artifact (per-suite + combined) is integrity-verifiable
    assert verify_artifact(result.combined_artifact.dir) == _OK
    for art in result.artifacts:
        assert verify_artifact(art.dir) == _OK
    p = result.report["provenance"]
    assert p["metric_impl_sha256"].startswith("sha256:")
    assert p["dataset_sha256"].startswith("sha256:")
    assert p["container_image_digest"] == "unknown"
    assert result.report["honest_boundary"]


async def test_run_all_subset_dimensions(fresh_db, tmp_path) -> None:
    result = await runner.run_all(tmp_path / "out", repo_root=tmp_path, suites=["gatemem"])
    assert len(result.report["suites"]) == 1
    assert result.gates_met is True
    assert result.perf_all_met is True  # no perf run -> vacuously true
    dims = result.report["dimensions"]
    assert "governance" in dims and "utility" in dims
    assert "reliability" not in dims and "interaction" not in dims and "performance" not in dims


async def test_run_all_unknown_suite(fresh_db, tmp_path) -> None:
    with pytest.raises(ValueError, match="unknown benchmark suite"):
        await runner.run_all(tmp_path / "out", suites=["nope"])


async def test_combined_gates_exclude_perf(fresh_db, tmp_path) -> None:
    # gates_met ANDs only the deterministic suites; perf is reported apart.
    result = await runner.run_all(tmp_path / "out", repo_root=tmp_path, suites=["gatemem", "perf"])
    assert result.gates_met is True  # gatemem passes; perf cannot drag gates_met down
    assert "performance" in result.report["dimensions"]
    assert isinstance(result.perf_all_met, bool)


# ── CLI (gatemem is pure policy — no DB, so main() owns its event loop) ──


def test_cli_summary_subset(tmp_path, capsys) -> None:
    from polynoia.benchmark.__main__ import main as cli_main

    code = cli_main(
        ["--suites", "gatemem", "--out-dir", str(tmp_path / "o"), "--repo-root", str(tmp_path)]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "gatemem" in out and "gates_met=True" in out
    assert "combined artifact:" in out


def test_cli_json_subset(tmp_path, capsys) -> None:
    from polynoia.benchmark.__main__ import main as cli_main

    code = cli_main(
        ["--suites", "gatemem", "--json", "--out-dir", str(tmp_path / "o"), "--repo-root", str(tmp_path)]
    )
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["benchmark"] == "polynoia-u8"
    assert report["gates_met"] is True


def _fake_result(*, gates_met: bool, perf_all_met: bool) -> SimpleNamespace:
    return SimpleNamespace(
        gates_met=gates_met,
        perf_all_met=perf_all_met,
        report={
            "suites": [{"suite": "gatemem", "cases": 15, "all_met": gates_met}],
            "dimensions": {"performance": {"budgets_met": perf_all_met}},
        },
        combined_artifact=SimpleNamespace(dir="/tmp/combined"),
    )


def test_cli_exit_code_ignores_perf(monkeypatch, capsys) -> None:
    import polynoia.benchmark.__main__ as cli

    async def fake_run_all(*a, **k):
        return _fake_result(gates_met=True, perf_all_met=False)

    monkeypatch.setattr(runner, "run_all", fake_run_all)
    assert cli.main([]) == 0  # perf over-budget must NOT fail the exit code
    assert "OVER-BUDGET" in capsys.readouterr().out


def test_cli_exit_code_fails_on_gate(monkeypatch, capsys) -> None:
    import polynoia.benchmark.__main__ as cli

    async def fake_run_all(*a, **k):
        return _fake_result(gates_met=False, perf_all_met=True)

    monkeypatch.setattr(runner, "run_all", fake_run_all)
    assert cli.main([]) == 1


# ── API route functions ──────────────────────────────────────────────


async def test_api_list_suites() -> None:
    res = await list_benchmark_suites()
    names = {s["suite"] for s in res["suites"]}
    assert names == {"gatemem", "govbench", "recovery", "jarvisbench", "perf"}
    for s in res["suites"]:
        assert s["thresholds"] and s["metric_impl_version"]


async def test_api_run_subset(fresh_db, tmp_path) -> None:
    res = await run_benchmark_suites(
        SuiteRunRequest(suites=["gatemem"], out_dir=str(tmp_path / "o"))
    )
    assert res["benchmark"] == "polynoia-u8"
    assert res["gates_met"] is True
    assert len(res["suites"]) == 1


async def test_api_run_unknown_suite(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await run_benchmark_suites(SuiteRunRequest(suites=["nope"]))
    assert ei.value.status_code == 400


async def test_cli_subprocess_full_isolated(tmp_path) -> None:
    # The real entrypoint must bootstrap its OWN isolated scratch DB and run every
    # DB-writing suite end-to-end (regression: the standalone CLI once crashed with
    # "no such table" because it never bootstrapped). No fresh_db here on purpose.
    import asyncio
    import sys

    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "polynoia.benchmark", "--json",
        "--out-dir", str(tmp_path / "o"), "--repo-root", str(tmp_path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    assert proc.returncode == 0, err.decode("utf-8", "replace")[-2000:]
    report = json.loads(out)
    assert report["gates_met"] is True
    assert len(report["suites"]) == 5
    assert verify_artifact(Path(report["suites"][0]["artifact_dir"])) == _OK