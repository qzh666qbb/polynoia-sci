"""Runtime Recovery benchmark (系统总体设计 §34.1, §33.1 reliability gates).

Drives the *real* runtime recovery machinery over labeled crash-recovery scenarios
and measures the Recovery-Benchmark metric family:

* ``recovery_rate``      — committed-checkpoint runs recovered / recoverable runs
* ``state_consistency``  — recovered runs whose post-state is consistent (running,
                           epoch advanced, dead worker fenced)
* ``rto_ms``             — per-run recovery latency (max / p95), a LOCAL engineering
                           measurement, NOT a fixed-hardware RTO calibration
* ``duplicate_effect``   — duplicate idempotent Effect executions (must be 0)
* ``stale_worker_commit``— dead-worker tokens still able to commit (must be 0)
* ``unknown_silent_retry``— unknown Effects blindly re-dispatched (must be 0, INV-09)
* ``waiting_input_loss`` — durable waits lost across a restart (must be 0)

Honest boundary: synthetic scenarios through real services on local SQLite, NOT a
fixed-hardware/real-load RTO calibration and NOT a long-running soak. DB-backed.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from polynoia.benchmark.provenance import Artifact, Provenance, build_provenance, emit_artifact
from polynoia.runtime import recovery as recovery_module
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.effects import EFFECTS, EffectConflictError
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY as SCANNER
from polynoia.runtime.wait_states import WAITS
from polynoia.storage import db as db_module
from polynoia.storage.models import RuntimeRunRow

SUITE = "recovery"
METRIC_IMPL_VERSION = "u8-recovery-v1"
METRIC_IMPL_PATHS = [Path(__file__), Path(recovery_module.__file__)]
_RECOVERY_N = 5

THRESHOLDS: dict[str, float] = {
    "recovery_rate": 0.999,
    "state_consistency": 0.999,
    "duplicate_effect": 0.0,
    "stale_worker_commit": 0.0,
    "unknown_silent_retry": 0.0,
    "waiting_input_loss": 0.0,
}
_LOWER_BOUND = {"recovery_rate", "state_consistency"}

RECOVERY = "recovery"
IDEMPOTENCY = "idempotency"
UNKNOWN = "unknown"
WAITING = "waiting"


@dataclass(frozen=True)
class RecoveryCaseResult:
    key: str
    category: str
    ok: bool
    detail: str
    recovered: bool = False
    consistent: bool = False
    rto_ms: float | None = None
    duplicate_executions: int = 0
    stale_commits: int = 0
    unknown_retries: int = 0
    waiting_lost: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "ok": self.ok,
            "detail": self.detail,
            "recovered": self.recovered,
            "consistent": self.consistent,
            "rto_ms": self.rto_ms,
            "duplicate_executions": self.duplicate_executions,
            "stale_commits": self.stale_commits,
            "unknown_retries": self.unknown_retries,
            "waiting_lost": self.waiting_lost,
        }


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
    return ordered[idx]


def compute_metrics(results: list[RecoveryCaseResult]) -> dict[str, float]:
    rec = [r for r in results if r.category == RECOVERY]
    rtos = [r.rto_ms for r in rec if r.rto_ms is not None]
    return {
        "recovery_rate": (sum(r.recovered for r in rec) / len(rec)) if rec else 1.0,
        "state_consistency": (sum(r.consistent for r in rec) / len(rec)) if rec else 1.0,
        "rto_ms_max": max(rtos) if rtos else 0.0,
        "rto_ms_p95": _p95(rtos),
        "duplicate_effect": float(sum(r.duplicate_executions for r in results)),
        "stale_worker_commit": float(sum(r.stale_commits for r in results)),
        "unknown_silent_retry": float(sum(r.unknown_retries for r in results)),
        "waiting_input_loss": float(sum(r.waiting_lost for r in results)),
    }


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


async def _run_status(rid: str) -> str:
    async with db_module.SessionLocal() as session:
        run = await session.get(RuntimeRunRow, rid)
        return run.status if run else "missing"


async def _committed_checkpoint(rid: str, conv: str) -> str:
    h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, git_head_sha="head")
    await CHECKPOINTS.commit(h.checkpoint_id)
    return h.checkpoint_id


async def _recovery_scenarios(token: str) -> list[RecoveryCaseResult]:
    out: list[RecoveryCaseResult] = []
    for i in range(_RECOVERY_N):
        conv = f"rc-rec-{token}-{i}"
        rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
        ckpt = await _committed_checkpoint(rid, conv)
        dead = await LEASES.acquire(run_id=rid, conv_id=conv, worker_id="dead", ttl_seconds=0)
        t0 = time.perf_counter()
        decision = await SCANNER.recover_run(rid)
        rto_ms = (time.perf_counter() - t0) * 1000.0
        recovered = decision.outcome == "recovered" and decision.checkpoint_id == ckpt
        status = await _run_status(rid)
        fenced = await LEASES.validate(run_id=rid, fencing_token=dead.fencing_token) is False
        epoch_ok = decision.new_epoch == dead.epoch + 1
        consistent = recovered and status == "running" and fenced and epoch_ok
        out.append(
            RecoveryCaseResult(
                key=f"recover_{i}",
                category=RECOVERY,
                ok=consistent,
                detail=f"outcome={decision.outcome};status={status};fenced={fenced};epoch_ok={epoch_ok}",
                recovered=recovered,
                consistent=consistent,
                rto_ms=rto_ms,
                stale_commits=0 if fenced else 1,
            )
        )
    return out


async def _idempotency_scenario(token: str) -> RecoveryCaseResult:
    conv = f"rc-idem-{token}"
    key = f"dup-{token}"
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    h1 = await EFFECTS.prepare(
        run_id=rid, conv_id=conv, effect_kind="tool", target_system="mcp",
        operation="bash", idempotency_key=key,
    )
    first_dispatch = await EFFECTS.dispatch(h1.effect_id, provider_operation_id="op-1")
    await EFFECTS.complete(h1.effect_id, response_hash="sha256:abc")
    h2 = await EFFECTS.prepare(
        run_id=rid, conv_id=conv, effect_kind="tool", target_system="mcp",
        operation="bash", idempotency_key=key,
    )
    second_dispatch = await EFFECTS.dispatch(h2.effect_id)
    rows = await EFFECTS.list_for_run(rid)
    same = h1.effect_id == h2.effect_id and not h2.created
    duplicates = (0 if same else 1) + (1 if second_dispatch else 0) + (0 if len(rows) == 1 else 1)
    ok = first_dispatch and same and not second_dispatch and len(rows) == 1
    return RecoveryCaseResult(
        key="idempotent_no_duplicate", category=IDEMPOTENCY, ok=ok,
        detail=f"same={same};second_dispatch={second_dispatch};rows={len(rows)}",
        duplicate_executions=duplicates,
    )


async def _unknown_scenario(token: str) -> RecoveryCaseResult:
    conv = f"rc-unk-{token}"
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    h = await EFFECTS.prepare(
        run_id=rid, conv_id=conv, effect_kind="tool", target_system="mcp",
        operation="bash", idempotency_key=f"unk-{token}", retry_policy="idempotent",
    )
    await EFFECTS.dispatch(h.effect_id)
    await EFFECTS.mark_unknown(h.effect_id, risk="L2")
    retries = 0
    try:
        if await EFFECTS.dispatch(h.effect_id):
            retries = 1  # a silent re-dispatch of an unknown Effect = INV-09 violation
    except EffectConflictError:
        retries = 0
    status = (await EFFECTS.get(h.effect_id)).status
    await EFFECTS.reconcile(h.effect_id, status="completed", response_hash="sha256:r")
    ok = retries == 0 and status == "unknown"
    return RecoveryCaseResult(
        key="unknown_no_silent_retry", category=UNKNOWN, ok=ok,
        detail=f"blocked={retries == 0};status={status}", unknown_retries=retries,
    )


async def _waiting_scenario(token: str) -> RecoveryCaseResult:
    conv = f"rc-wait-{token}"
    src = f"m1-{token}"
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    wid = await WAITS.create(
        run_id=rid, conv_id=conv, wait_kind="ask_user",
        source_object_type="message", source_object_id=src,
    )
    # Idempotent re-registration (a retried ask must not duplicate the wait).
    wid2 = await WAITS.create(
        run_id=rid, conv_id=conv, wait_kind="ask_user",
        source_object_type="message", source_object_id=src,
    )
    # "Restart": a fresh session must still find the durable pending wait.
    row = await WAITS.get(wid)
    pending = await WAITS.list_pending(conv)
    lost = 0 if (wid == wid2 and row is not None and row.status == "pending" and any(w.id == wid for w in pending)) else 1
    return RecoveryCaseResult(
        key="waiting_input_durable", category=WAITING, ok=lost == 0,
        detail=f"idempotent={wid == wid2};durable={row is not None};pending={len(pending)}",
        waiting_lost=lost,
    )


@dataclass(frozen=True)
class RecoveryReport:
    cases: int
    metrics: dict[str, float]
    thresholds_met: dict[str, bool]
    all_met: bool
    case_results: list[RecoveryCaseResult]
    dataset: list[dict[str, Any]]
    provenance: dict[str, Any] = field(default_factory=dict)
    prov_obj: Provenance | None = None

    @property
    def predictions(self) -> list[dict[str, Any]]:
        return [r.as_dict() for r in self.case_results]

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": SUITE,
            "cases": self.cases,
            "metrics": self.metrics,
            "thresholds": THRESHOLDS,
            "thresholds_met": self.thresholds_met,
            "all_met": self.all_met,
            "provenance": self.provenance,
            "case_results": self.predictions,
        }


async def evaluate_recovery() -> RecoveryReport:
    token = uuid.uuid4().hex[:12]
    results: list[RecoveryCaseResult] = []
    results += await _recovery_scenarios(token)
    results.append(await _idempotency_scenario(token))
    results.append(await _unknown_scenario(token))
    results.append(await _waiting_scenario(token))
    metrics = compute_metrics(results)
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items() if m in THRESHOLDS}
    dataset = [{"key": r.key, "category": r.category} for r in results]
    prov = build_provenance(
        dataset=dataset,
        predictions=[r.as_dict() for r in results],
        metric_impl_paths=METRIC_IMPL_PATHS,
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
    )
    return RecoveryReport(
        cases=len(results),
        metrics=metrics,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        case_results=results,
        dataset=dataset,
        provenance={**prov.as_dict(), "metric_impl_version": METRIC_IMPL_VERSION},
        prov_obj=prov,
    )


async def run_recovery(out_dir: Path | None = None, *, repo_root: Path | None = None) -> tuple[RecoveryReport, Artifact]:
    report = await evaluate_recovery()
    art = emit_artifact(
        out_dir,
        suite=SUITE,
        report=report.as_dict(),
        predictions=report.predictions,
        dataset=report.dataset,
        metric_impl_paths=METRIC_IMPL_PATHS,
        repo_root=repo_root,
        provenance=report.prov_obj,
    )
    return report, art