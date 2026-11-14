"""Local performance harness (系统总体设计 §33.4 perf budgets, §33.3 receipt p95).

Times the REAL operation paths on local SQLite and reports p50 / p95 / max against
the §33.4 engineering budgets (milliseconds):

* event_append        — durable Runtime event + outbox append (<= 30ms p95)
* policy_evaluate     — unified governance policy decision (<= 20ms p95)
* memory_projection   — mediation Trace projection (<= 150ms p95)
* release_gate        — Output ReleaseGate decision + audit (<= 150ms p95)
* checkpoint_commit   — Runtime checkpoint prepare + commit (<= 2s p95)
* intervention_receipt— accepted guidance respond -> inject -> acknowledge (§33.3 <= 500ms p95)
* recovery_scan       — one recovery scan over a small abandoned backlog (<= 30s)

Honest boundary: this is a LOCAL, single-process, no-concurrency engineering
measurement on SQLite — NOT a fixed-hardware/production-load calibration, NOT a
long-running soak, and NOT an SLA. ``thresholds_met`` is reported against the budgets
but whether a given machine meets them is environment-dependent; the numbers are
indicative only. Timings are non-deterministic; the dataset (operations + iteration
counts + budgets) is stable and hashed for reproduction.
"""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from polynoia.benchmark.provenance import Artifact, Provenance, build_provenance, emit_artifact
from polynoia.governance import policy
from polynoia.governance.memory import PURPOSE_WORK
from polynoia.governance.policy import Resource
from polynoia.governance.principals import (
    DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    default_local_human_principal,
)
from polynoia.governance.release import RELEASE_GATE
from polynoia.governance.types import Action, Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.intervention import INTERVENTIONS
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.checkpoints import CHECKPOINTS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.coordinator import EventStore
from polynoia.runtime.events import EventEnvelope, new_id
from polynoia.runtime.leases import LEASES
from polynoia.runtime.recovery import RECOVERY
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import ConversationRow, InteractionCheckpointRow

SUITE = "perf"
METRIC_IMPL_VERSION = "u8-perf-v1"
METRIC_IMPL_PATHS = [Path(__file__)]
_HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID

# §33.4 perf budgets + §33.3 receipt p95, all upper bounds on p95 (milliseconds).
BUDGETS: dict[str, float] = {
    "event_append": 30.0,
    "policy_evaluate": 20.0,
    "memory_projection": 150.0,
    "release_gate": 150.0,
    "checkpoint_commit": 2000.0,
    "intervention_receipt": 500.0,
    "recovery_scan": 30000.0,
}
THRESHOLDS: dict[str, float] = {f"{op}_p95": budget for op, budget in BUDGETS.items()}
_LOWER_BOUND: set[str] = set()

# Sample counts: cheap pure/CPU ops get more samples; heavy round trips get fewer.
_N: dict[str, int] = {
    "event_append": 50,
    "policy_evaluate": 200,
    "memory_projection": 20,
    "release_gate": 20,
    "checkpoint_commit": 20,
    "intervention_receipt": 5,
    "recovery_scan": 3,
}


def _percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return ordered[idx]


def summarize(values: list[float]) -> dict[str, Any]:
    """Pure latency summary (independently testable)."""
    return {
        "n": len(values),
        "p50": _percentile(values, 0.50),
        "p95": _percentile(values, 0.95),
        "max": max(values) if values else 0.0,
        "mean": (sum(values) / len(values)) if values else 0.0,
    }


def compute_metrics(samples: dict[str, list[float]]) -> dict[str, float]:
    out: dict[str, float] = {}
    for op, vals in samples.items():
        s = summarize(vals)
        out[f"{op}_p95"] = s["p95"]
        out[f"{op}_max"] = s["max"]
    return out


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


def _future() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) + timedelta(seconds=10)


def _owner_role(conv: str) -> list[Role]:
    return [Role(principal_id=_HUMAN, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")]


def _projection_fact(run: str, conv: str, seq: int) -> TraceFact:
    return TraceFact(
        kind="progress", run_id=run, conv_id=conv, branch_id=None, turn_id=None,
        actor_id=None, phase="executing", status=None, summary="progress", facts={},
        source_refs=[{"type": "runtime_event", "id": f"{run}_evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}],
        risk_tags=[], confidence=1.0, occurred_at="2026-11-13T00:00:00Z", runtime_seq=seq,
    )


# ── probes: each times a REAL operation path, returns latency samples (ms) ──


async def _probe_event_append(token: str) -> list[float]:
    conv = f"perf-evt-{token}"
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    store = EventStore()
    samples: list[float] = []
    for i in range(_N["event_append"]):
        env = EventEnvelope(
            event_type="runtime.perf_probe", aggregate_type="runtime_run", aggregate_id=rid,
            aggregate_seq=0, actor_principal_id=_HUMAN, correlation_id=rid,
            idempotency_key=f"perf-evt:{token}:{i}", payload={"i": i},
        )
        async with db_module.SessionLocal() as session:
            t0 = time.perf_counter()
            await store.append(session, env, conv_id=conv)
            await session.commit()
            samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


def _probe_policy_evaluate() -> list[float]:
    principal = default_local_human_principal()
    conv = "perf-policy"
    resource = Resource(
        resource_type="memory_claim", resource_id="perf-claim", conv_id=conv,
        owner_principal_id=principal.id,
    )
    roles = _owner_role(conv)
    as_of = datetime.now(UTC)
    samples: list[float] = []
    for _ in range(_N["policy_evaluate"]):
        t0 = time.perf_counter()
        policy.evaluate(principal, Action.READ, resource, PURPOSE_WORK, as_of, roles=roles)
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


async def _probe_memory_projection(token: str) -> list[float]:
    conv, run = f"perf-proj-{token}", f"perf-run-{token}"
    sess = await SESSIONS.open(conv_id=conv, root_run_lineage_id=run, principal_id=_HUMAN)
    if sess is None:
        raise RuntimeError("shadow disabled; cannot measure projection")
    facts = [_projection_fact(run, conv, i) for i in range(1, 6)]
    roles = _owner_role(conv)
    samples: list[float] = []
    for _ in range(_N["memory_projection"]):
        t0 = time.perf_counter()
        await PROJECTOR.project(
            sess.id, facts, run_id=run, roles=roles, requested_level=LEVEL_GOVERNED_DETAIL
        )
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


async def _probe_release_gate(token: str) -> list[float]:
    conv = f"perf-rel-{token}"
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv, title="perf", members=[_HUMAN]))
        await s.commit()
    principal = default_local_human_principal()
    roles = _owner_role(conv)
    samples: list[float] = []
    for i in range(_N["release_gate"]):
        ref = f"perf-cand-{token}-{i}"
        resource = Resource(
            resource_type="message", resource_id=ref, conv_id=conv, owner_principal_id=_HUMAN
        )
        t0 = time.perf_counter()
        await RELEASE_GATE.evaluate(
            channel="mediator_utterance", principal=principal, purpose=PURPOSE_WORK,
            candidate_ref=ref, resource=resource, conv_id=conv,
            candidate_content="perf probe", roles=roles,
        )
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


async def _probe_checkpoint_commit(token: str) -> list[float]:
    conv = f"perf-ckpt-{token}"
    rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
    samples: list[float] = []
    for _ in range(_N["checkpoint_commit"]):
        t0 = time.perf_counter()
        h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, git_head_sha="head")
        await CHECKPOINTS.commit(h.checkpoint_id)
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


async def _seed_present(conv: str) -> SimpleNamespace:
    """Seed conv/run/branch/session/checkpoint and present it (stop before respond)."""
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv, title="perf", members=["orch", "w1"]))
        await s.commit()
    rid = await C.create_root_run(conv_id=conv, root_turn_id="turn-root", trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key="turn-root")
    wturn = "turn-root-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    sess = await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
    )
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=rid, branch_id=wbid,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical", score=1.0,
                rationale_codes=["policy_requires_human_consent"],
                status="detected", active_generation=0,
            )
        )
        await s.commit()
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    return SimpleNamespace(rid=rid, wbid=wbid, sess=sess, cid=cid, pres=pres)


async def _probe_intervention_receipt(token: str) -> list[float]:
    samples: list[float] = []
    for i in range(_N["intervention_receipt"]):
        conv = f"perf-iv-{token}-{i}"
        ctx = await _seed_present(conv)
        turn = f"turn-next-{i}"
        t0 = time.perf_counter()
        res = await GUIDANCE.respond(
            ctx.pres.request_id, principal_id=_HUMAN, response={"decision": "approve"}
        )
        await INTERVENTIONS.deliver_next_turn(conv, "w1", turn)
        if res.intervention_id:
            await INTERVENTIONS.acknowledge(res.intervention_id, turn_id=turn)
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


async def _probe_recovery_scan(token: str) -> list[float]:
    samples: list[float] = []
    for i in range(_N["recovery_scan"]):
        for j in range(3):  # a small abandoned backlog per scan
            conv = f"perf-rec-{token}-{i}-{j}"
            rid = await C.create_root_run(conv_id=conv, root_turn_id="t-root")
            h = await CHECKPOINTS.prepare(run_id=rid, conv_id=conv, git_head_sha="head")
            await CHECKPOINTS.commit(h.checkpoint_id)
            await LEASES.acquire(run_id=rid, conv_id=conv, worker_id="dead", ttl_seconds=0)
        t0 = time.perf_counter()
        await RECOVERY.scan_once(now=_future())
        samples.append((time.perf_counter() - t0) * 1000.0)
    return samples


@dataclass(frozen=True)
class PerfReport:
    cases: int
    metrics: dict[str, float]
    stats: dict[str, dict[str, Any]]
    samples: dict[str, list[float]]
    budgets: dict[str, float]
    thresholds_met: dict[str, bool]
    all_met: bool
    dataset: list[dict[str, Any]]
    provenance: dict[str, Any] = field(default_factory=dict)
    prov_obj: Provenance | None = None

    @property
    def predictions(self) -> list[dict[str, Any]]:
        return [
            {"operation": op, **self.stats[op], "samples_ms": self.samples[op]}
            for op in BUDGETS
        ]

    def as_dict(self) -> dict[str, Any]:
        return {
            "suite": SUITE,
            "cases": self.cases,
            "metrics": self.metrics,
            "budgets": self.budgets,
            "thresholds": THRESHOLDS,
            "thresholds_met": self.thresholds_met,
            "all_met": self.all_met,
            "stats": self.stats,
            "provenance": self.provenance,
            "case_results": self.predictions,
        }


async def evaluate_perf() -> PerfReport:
    token = uuid.uuid4().hex[:12]
    prev = settings.mediator_intervention_enabled
    samples: dict[str, list[float]] = {}
    try:
        settings.mediator_intervention_enabled = True
        samples["event_append"] = await _probe_event_append(token)
        samples["policy_evaluate"] = _probe_policy_evaluate()
        samples["memory_projection"] = await _probe_memory_projection(token)
        samples["release_gate"] = await _probe_release_gate(token)
        samples["checkpoint_commit"] = await _probe_checkpoint_commit(token)
        samples["intervention_receipt"] = await _probe_intervention_receipt(token)
        samples["recovery_scan"] = await _probe_recovery_scan(token)
    finally:
        settings.mediator_intervention_enabled = prev
    stats = {op: summarize(samples[op]) for op in BUDGETS}
    metrics = compute_metrics(samples)
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items() if m in THRESHOLDS}
    dataset = [
        {"operation": op, "iterations": _N[op], "budget_ms": BUDGETS[op]} for op in BUDGETS
    ]
    prov = build_provenance(
        dataset=dataset,
        predictions=[{"operation": op, **stats[op], "samples_ms": samples[op]} for op in BUDGETS],
        metric_impl_paths=METRIC_IMPL_PATHS,
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
    )
    return PerfReport(
        cases=len(BUDGETS),
        metrics=metrics,
        stats=stats,
        samples=samples,
        budgets=BUDGETS,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        dataset=dataset,
        provenance={
            **prov.as_dict(),
            "metric_impl_version": METRIC_IMPL_VERSION,
            "measurement": "local-sqlite-single-process",
            "fixed_hardware_calibration": False,
            "soak": False,
        },
        prov_obj=prov,
    )


async def run_perf(
    out_dir: Path | None = None, *, repo_root: Path | None = None
) -> tuple[PerfReport, Artifact]:
    report = await evaluate_perf()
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