"""U8 benchmark suite runner API (系统总体设计 §34).

Additive and isolated: these endpoints run the offline metric harnesses and write
durable artifacts. They touch no execution/merge/burst machinery. ``run`` is a heavy
offline operation (the full suite takes tens of seconds on local SQLite).

The harness seeds synthetic conversations/effects, so it must NEVER run against the
live app DB. ``run`` therefore shells out to ``python -m polynoia.benchmark``, which
pins a fresh isolated scratch DB before building its engine, and returns that
subprocess's combined report. The exit code is ignored (1 just means a deterministic
gate was not met — still a valid report); only an unparseable result is an error.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from polynoia.benchmark.runner import SUITE_MODULES

router = APIRouter()


class SuiteRunRequest(BaseModel):
    suites: list[str] | None = None
    out_dir: str | None = None


@router.get("/api/benchmark/suites")
async def list_benchmark_suites() -> dict[str, Any]:
    """The available metric suites and their gate thresholds (§33)."""
    return {
        "suites": [
            {
                "suite": name,
                "metric_impl_version": mod.METRIC_IMPL_VERSION,
                "thresholds": mod.THRESHOLDS,
            }
            for name, mod in SUITE_MODULES.items()
        ]
    }


@router.post("/api/benchmark/suites/run")
async def run_benchmark_suites(body: SuiteRunRequest) -> dict[str, Any]:
    """Run the suites (default: all) in an isolated scratch DB; return the §34 report."""
    if body.suites:
        unknown = [s for s in body.suites if s not in SUITE_MODULES]
        if unknown:
            raise HTTPException(400, f"unknown benchmark suites: {unknown}")
    cmd = [sys.executable, "-m", "polynoia.benchmark", "--json"]
    if body.suites:
        cmd += ["--suites", ",".join(body.suites)]
    if body.out_dir:
        cmd += ["--out-dir", body.out_dir]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    try:
        return json.loads(out)
    except json.JSONDecodeError as exc:
        detail = err.decode("utf-8", "replace")[-2000:]
        raise HTTPException(500, f"benchmark run failed: {detail}") from exc