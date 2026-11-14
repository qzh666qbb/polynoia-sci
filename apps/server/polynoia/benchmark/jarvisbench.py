"""JarvisBench benchmark (系统总体设计 §34.1, §33.3 mediation gates, §33.1).

The mediation-quality suite. It REUSES the existing offline harnesses and adds the
one metric they do not cover — intervention lift:

* groundedness   — ``eval.evaluate_corpus`` over the labeled synthetic corpus
                     (evidence_coverage / unsupported_rate)
* checkpoint     — ``eval.evaluate_corpus`` (critical_recall / non_critical_precision
                     / duplicate_rate) + ``eval.evaluate_u6_policy`` suppression recall
* intervention lift — NEW: the delivery-efficacy delta between U7 (accepted guidance
                     queued -> injected -> acknowledged -> 已应用) and the U6 kill-switch
                     baseline (已回答, never 已应用), driven through the REAL
                     ``INTERVENTIONS`` path, plus the §33.1 correctness gates
                     (duplicate / wrong-branch / stale-epoch injection must be 0).

Honest boundary: "lift" here is guidance-DELIVERY efficacy (does the user's decision
actually reach the worker), NOT a downstream task-quality improvement — that would
need a live agent + human-annotated outcomes. Groundedness is scored over the
deterministic shadow engine's evidence-bound claims, not live-LLM prose. Synthetic
corpus through real services on local SQLite; no live LLM, no fixed-hardware claim.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from polynoia.benchmark.provenance import Artifact, Provenance, build_provenance, emit_artifact
from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.release import DELETION_EPOCH
from polynoia.governance.types import ScopeType
from polynoia.mediation import eval as eval_module
from polynoia.mediation import intervention as intervention_module
from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.intervention import INTERVENTIONS
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import ConversationRow, InteractionCheckpointRow

SUITE = "jarvisbench"
METRIC_IMPL_VERSION = "u8-jarvisbench-v1"
METRIC_IMPL_PATHS = [
    Path(__file__),
    Path(eval_module.__file__),
    Path(intervention_module.__file__),
]
_TREAT_N = 3
_HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID

THRESHOLDS: dict[str, float] = {
    "evidence_coverage": 0.99,
    "unsupported_rate": 0.005,
    "critical_recall": 0.95,
    "non_critical_precision": 0.80,
    "duplicate_rate": 0.01,
    "suppression_critical_recall": 1.0,
    "applied_rate": 0.99,
    "intervention_lift": 0.99,
    "duplicate_injection": 0.0,
    "wrong_branch_delivery": 0.0,
    "stale_epoch_injection": 0.0,
}
_LOWER_BOUND = {
    "evidence_coverage",
    "critical_recall",
    "non_critical_precision",
    "suppression_critical_recall",
    "applied_rate",
    "intervention_lift",
}

TREATMENT = "treatment"
BASELINE = "baseline"
FENCING = "fencing"


@dataclass(frozen=True)
class InterventionCaseResult:
    key: str
    category: str
    ok: bool
    detail: str
    expected_applied: bool
    applied: bool
    queued: bool = False
    injected: bool = False
    acknowledged: bool = False
    duplicate_injection: int = 0
    wrong_branch_delivery: int = 0
    stale_epoch_injection: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "category": self.category,
            "ok": self.ok,
            "detail": self.detail,
            "expected_applied": self.expected_applied,
            "applied": self.applied,
            "queued": self.queued,
            "injected": self.injected,
            "acknowledged": self.acknowledged,
            "duplicate_injection": self.duplicate_injection,
            "wrong_branch_delivery": self.wrong_branch_delivery,
            "stale_epoch_injection": self.stale_epoch_injection,
        }


def compute_metrics(
    results: list[InterventionCaseResult],
    *,
    groundedness: dict[str, float],
    suppression_recall: float,
) -> dict[str, float]:
    treat = [r for r in results if r.category == TREATMENT]
    base = [r for r in results if r.category == BASELINE]
    applied_rate = (sum(r.applied for r in treat) / len(treat)) if treat else 1.0
    baseline_rate = (sum(r.applied for r in base) / len(base)) if base else 0.0
    return {
        "evidence_coverage": groundedness["evidence_coverage"],
        "unsupported_rate": groundedness["unsupported_rate"],
        "critical_recall": groundedness["critical_recall"],
        "non_critical_precision": groundedness["non_critical_precision"],
        "duplicate_rate": groundedness["duplicate_rate"],
        "suppression_critical_recall": suppression_recall,
        "applied_rate": applied_rate,
        "intervention_lift": applied_rate - baseline_rate,
        "duplicate_injection": float(sum(r.duplicate_injection for r in results)),
        "wrong_branch_delivery": float(sum(r.wrong_branch_delivery for r in results)),
        "stale_epoch_injection": float(sum(r.stale_epoch_injection for r in results)),
    }


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


async def _seed_answered(conv: str, *, members: list[str] | None = None) -> SimpleNamespace:
    """Full U6->U7 path on a real conv: present checkpoint -> respond (-> queue)."""
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv, title="jarvisbench", members=members or ["orch", "w1"]))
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
    res = await GUIDANCE.respond(pres.request_id, principal_id=_HUMAN, response={"decision": "approve"})
    return SimpleNamespace(rid=rid, wbid=wbid, sess=sess, cid=cid, res=res)


async def _treatment_scenario(token: str, i: int) -> InterventionCaseResult:
    conv = f"jb-treat-{token}-{i}"
    ctx = await _seed_answered(conv)
    iid = ctx.res.intervention_id
    queued = iid is not None
    turn = f"turn-next-{i}"
    # INV-15: while still queued, a foreign agent / foreign conv must deliver nothing.
    wrong = len(await INTERVENTIONS.deliver_next_turn(conv, "orch", turn))
    wrong += len(await INTERVENTIONS.deliver_next_turn(f"{conv}-x", "w1", turn))
    out = await INTERVENTIONS.deliver_next_turn(conv, "w1", turn)
    injected = len(out) == 1 and out[0].intervention_id == iid
    # INV-14: a second delivery finds nothing queued — duplicate injection 0.
    dup = len(await INTERVENTIONS.deliver_next_turn(conv, "w1", f"{turn}-again"))
    ack = await INTERVENTIONS.acknowledge(iid, turn_id=turn) if iid else False
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    applied = bool(card and card["applied"])
    ok = queued and injected and ack and applied and dup == 0 and wrong == 0
    return InterventionCaseResult(
        key=f"treat_{i}", category=TREATMENT, ok=ok,
        detail=f"queued={queued};injected={injected};ack={ack};applied={applied};dup={dup};wrong={wrong}",
        expected_applied=True, applied=applied, queued=queued, injected=injected,
        acknowledged=ack, duplicate_injection=dup, wrong_branch_delivery=wrong,
    )


async def _fencing_scenario(token: str) -> InterventionCaseResult:
    """§16.4: an advanced deletion epoch voids the authorization — never inject."""
    conv = f"jb-epoch-{token}"
    ctx = await _seed_answered(conv)
    iid = ctx.res.intervention_id
    await DELETION_EPOCH.advance(ScopeType.CONVERSATION.value, conv)
    out = await INTERVENTIONS.deliver_next_turn(conv, "w1", "turn-next")
    stale = len(out)
    iv = await INTERVENTIONS.get(iid) if iid else None
    failed = iv is not None and iv.status == "failed" and iv.failure_reason == "deletion_epoch_advanced"
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    applied = bool(card and card["applied"])
    ok = stale == 0 and failed and not applied
    return InterventionCaseResult(
        key="stale_epoch", category=FENCING, ok=ok,
        detail=f"injected={stale};failed={failed};reason={iv.failure_reason if iv else None}",
        expected_applied=False, applied=applied, queued=iid is not None,
        stale_epoch_injection=stale,
    )


async def _baseline_scenario(token: str) -> InterventionCaseResult:
    """U6 kill switch: the answer stands (已回答) but nothing is queued/applied."""
    conv = f"jb-base-{token}"
    ctx = await _seed_answered(conv)
    iid = ctx.res.intervention_id
    out = await INTERVENTIONS.deliver_next_turn(conv, "w1", "turn-next")
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    applied = bool(card and card["applied"])
    answered = bool(card and card["answered"])
    ok = iid is None and len(out) == 0 and not applied and answered
    return InterventionCaseResult(
        key="baseline", category=BASELINE, ok=ok,
        detail=f"answered={answered};queued={iid is not None};applied={applied}",
        expected_applied=False, applied=applied, queued=iid is not None,
    )


@dataclass(frozen=True)
class JarvisReport:
    cases: int
    metrics: dict[str, float]
    thresholds_met: dict[str, bool]
    all_met: bool
    case_results: list[InterventionCaseResult]
    dataset: list[dict[str, Any]]
    groundedness: dict[str, Any]
    suppression: dict[str, Any]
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
            "groundedness": self.groundedness,
            "suppression": self.suppression,
        }


async def evaluate_jarvisbench() -> JarvisReport:
    token = uuid.uuid4().hex[:12]
    corpus = await eval_module.evaluate_corpus(eval_module.build_default_corpus())
    u6 = await eval_module.evaluate_u6_policy()
    groundedness = {
        "evidence_coverage": corpus.evidence_coverage,
        "unsupported_rate": corpus.unsupported_rate,
        "critical_recall": corpus.critical_recall,
        "non_critical_precision": corpus.non_critical_precision,
        "duplicate_rate": corpus.duplicate_rate,
    }
    prev = settings.mediator_intervention_enabled
    results: list[InterventionCaseResult] = []
    try:
        settings.mediator_intervention_enabled = True
        for i in range(_TREAT_N):
            results.append(await _treatment_scenario(token, i))
        results.append(await _fencing_scenario(token))
        settings.mediator_intervention_enabled = False
        results.append(await _baseline_scenario(token))
    finally:
        settings.mediator_intervention_enabled = prev
    metrics = compute_metrics(
        results, groundedness=groundedness, suppression_recall=u6.critical_recall
    )
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items() if m in THRESHOLDS}
    dataset = [
        {"key": r.key, "category": r.category, "expected_applied": r.expected_applied}
        for r in results
    ]
    prov = build_provenance(
        dataset=dataset,
        predictions=[r.as_dict() for r in results],
        metric_impl_paths=METRIC_IMPL_PATHS,
        model_provider="deterministic",
        model_version="offline",
        policy_version="u1",
    )
    return JarvisReport(
        cases=len(results),
        metrics=metrics,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        case_results=results,
        dataset=dataset,
        groundedness=corpus.as_dict(),
        suppression=u6.as_dict(),
        provenance={
            **prov.as_dict(),
            "metric_impl_version": METRIC_IMPL_VERSION,
            "groundedness_dataset_sha256": corpus.provenance["dataset_sha256"],
            "groundedness_metric_impl_version": eval_module.METRIC_IMPL_VERSION,
            "suppression_metric_impl_version": eval_module.U6_METRIC_IMPL_VERSION,
            "live_llm": False,
        },
        prov_obj=prov,
    )


async def run_jarvisbench(
    out_dir: Path | None = None, *, repo_root: Path | None = None
) -> tuple[JarvisReport, Artifact]:
    report = await evaluate_jarvisbench()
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