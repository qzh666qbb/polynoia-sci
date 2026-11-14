"""Run the U8 benchmark suites — ``python -m polynoia.benchmark``.

The harness ALWAYS runs against a fresh, isolated scratch SQLite DB (created below
before any storage import). It never reads or writes your live ``polynoia.db``: the
suites seed synthetic conversations/effects, and polluting real data would be both
unsafe and dishonest. Artifacts are written to ``--out-dir`` (default
``~/.polynoia/benchmarks``); the scratch DB lives in a temp dir and is disposable.

Exit code reflects the DETERMINISTIC gates only (``gates_met``); the perf budgets are
reported but never gate the exit code, because local timings are environment-dependent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        prog="polynoia.benchmark", description="U8 benchmark suites (系统总体设计 §33-§34)"
    )
    p.add_argument("--suites", default="", help="comma-separated subset (default: all)")
    p.add_argument("--out-dir", default=None, help="artifact root (default: ~/.polynoia/benchmarks)")
    p.add_argument("--repo-root", default=None, help="repo root for git provenance")
    p.add_argument("--json", action="store_true", help="print the full combined report as JSON")
    return p.parse_args(argv)


async def _run(args: argparse.Namespace):
    # Lazy imports so the __main__ guard can pin POLYNOIA_DB_URL to a scratch DB
    # BEFORE the import-time engine is built. In-process callers (tests) keep their
    # already-bound engine and simply bootstrap it.
    from polynoia.benchmark.runner import run_all
    from polynoia.storage.bootstrap import bootstrap_db

    await bootstrap_db()
    suites = [s.strip() for s in args.suites.split(",") if s.strip()] or None
    out_dir = Path(args.out_dir) if args.out_dir else None
    repo_root = Path(args.repo_root) if args.repo_root else None
    return await run_all(out_dir, repo_root=repo_root, suites=suites)


def main(argv: list[str] | None = None) -> int:
    args = _parse(argv)
    result = asyncio.run(_run(args))
    if args.json:
        print(json.dumps(result.report, ensure_ascii=False, indent=2))
    else:
        print("U8 Benchmark — combined report")
        for o in result.report["suites"]:
            flag = "PASS" if o["all_met"] else "FAIL"
            print(f"  [{flag}] {o['suite']:<12} cases={o['cases']}")
        print("Dimensions:")
        for dim, body in result.report["dimensions"].items():
            if dim == "performance":
                flag = "PASS" if body["budgets_met"] else "OVER-BUDGET"
                print(f"  {dim:<12} {flag} (environment-dependent)")
            else:
                flag = "PASS" if body["gates_met"] else "FAIL"
                print(f"  {dim:<12} {flag}")
        print(f"gates_met={result.gates_met} perf_all_met={result.perf_all_met}")
        print(f"combined artifact: {result.combined_artifact.dir}")
    return 0 if result.gates_met else 1


if __name__ == "__main__":
    # Isolated scratch DB — pinned before any polynoia.storage import builds the engine.
    _scratch = Path(tempfile.mkdtemp(prefix="polynoia-bench-")) / "scratch.db"
    os.environ["POLYNOIA_DB_URL"] = f"sqlite+aiosqlite:///{_scratch}"
    sys.exit(main())