"""U4-c groundedness offline evaluation harness (系统总体设计 §33.3, §34, §30 U4).

Drives the shadow pipeline (project -> answer -> detect) over a labeled corpus and
measures the §33.3 Mediation quality gates:

* progress-answer evidence coverage      >= 99%
* unsupported factual claim              <= 0.5%
* critical checkpoint recall             >= 95%
* non-critical checkpoint precision      >= 80%
* duplicate checkpoint                   <= 1%

Everything is deterministic and offline: no live LLM, no user-visible output. The
answer engine is the deterministic shadow engine, so groundedness is measured over
its evidence-bound claims, and checkpoint precision/recall over cases whose expected
triggers are known by construction. ``evaluate_run`` measures groundedness over a
real Run (no labels); ``evaluate_corpus`` measures all five gates over a labeled
synthetic corpus. The report carries a §34.3-style reproduction provenance subset
(dataset hash, model/policy/schema version, deterministic seed).

This is an offline evaluation tool, NOT a live write API — the read-only Trace
Inspector (``mediation.inspector``) never triggers it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.answer import ANSWER, MODEL_ID
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import payload_hash
from polynoia.storage import db as db_module
from polynoia.storage.models import InteractionCheckpointRow

# §33.3 initial thresholds. coverage/recall/precision are lower bounds (>=);
# unsupported_rate/duplicate_rate are upper bounds (<=).
THRESHOLDS: dict[str, float] = {
    "evidence_coverage": 0.99,
    "unsupported_rate": 0.005,
    "critical_recall": 0.95,
    "non_critical_precision": 0.80,
    "duplicate_rate": 0.01,
}
_LOWER_BOUND = {"evidence_coverage", "critical_recall", "non_critical_precision"}
_HARD_CLASSES = frozenset({"hard_governance", "hard_engineering"})
METRIC_IMPL_VERSION = "u4-c-groundedness-v1"


def _fact(
    kind: str,
    run_id: str,
    *,
    seq: int,
    conv_id: str,
    facts: dict[str, Any] | None = None,
    risk_tags: list[str] | None = None,
    branch_id: str | None = None,
) -> TraceFact:
    return TraceFact(
        kind=kind,
        run_id=run_id,
        conv_id=conv_id,
        branch_id=branch_id,
        turn_id=None,
        actor_id=None,
        phase="executing",
        status=None,
        summary=kind,
        facts=facts or {},
        source_refs=[
            {"type": "runtime_event", "id": f"{run_id}_evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}
        ],
        risk_tags=risk_tags or [],
        confidence=1.0,
        occurred_at="2026-11-13T00:00:00Z",
        runtime_seq=seq,
    )


@dataclass(frozen=True)
class EvalCase:
    """One labeled corpus case: facts + the triggers a correct detector must find."""

    case_key: str
    conv_id: str
    run_id: str
    facts: list[TraceFact]
    expected_hard: frozenset[str] = frozenset()
    expect_soft: bool = False


@dataclass(frozen=True)
class CaseResult:
    case_key: str
    run_id: str
    claims: int
    unsupported: int
    coverage: float
    detected_hard: frozenset[str]
    hard_expected: frozenset[str]
    hard_hits: int
    soft_detected: bool
    soft_expected: bool
    checkpoint_rows: int
    unique_signatures: int

    @property
    def duplicates(self) -> int:
        return self.checkpoint_rows - self.unique_signatures


@dataclass(frozen=True)
class EvalReport:
    cases: int
    evidence_coverage: float
    unsupported_rate: float
    critical_recall: float
    non_critical_precision: float
    duplicate_rate: float
    thresholds_met: dict[str, bool]
    all_met: bool
    case_results: list[CaseResult] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "cases": self.cases,
            "metrics": {
                "evidence_coverage": self.evidence_coverage,
                "unsupported_rate": self.unsupported_rate,
                "critical_recall": self.critical_recall,
                "non_critical_precision": self.non_critical_precision,
                "duplicate_rate": self.duplicate_rate,
            },
            "thresholds": THRESHOLDS,
            "thresholds_met": self.thresholds_met,
            "all_met": self.all_met,
            "provenance": self.provenance,
            "case_results": [
                {
                    "case_key": c.case_key,
                    "run_id": c.run_id,
                    "claims": c.claims,
                    "unsupported": c.unsupported,
                    "coverage": c.coverage,
                    "detected_hard": sorted(c.detected_hard),
                    "expected_hard": sorted(c.hard_expected),
                    "hard_hits": c.hard_hits,
                    "soft_detected": c.soft_detected,
                    "soft_expected": c.soft_expected,
                    "checkpoint_rows": c.checkpoint_rows,
                    "unique_signatures": c.unique_signatures,
                    "duplicates": c.duplicates,
                }
                for c in self.case_results
            ],
        }


def _roles(principal_id: str, conv_id: str) -> list[Role]:
    return [
        Role(
            principal_id=principal_id,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv_id,
            role="owner",
        )
    ]


async def _run_case(case: EvalCase, principal_id: str) -> CaseResult:
    sess = await SESSIONS.open(
        conv_id=case.conv_id, root_run_lineage_id=case.run_id, principal_id=principal_id
    )
    if sess is None:
        raise RuntimeError("shadow disabled; cannot evaluate")
    await PROJECTOR.project(
        sess.id,
        case.facts,
        run_id=case.run_id,
        roles=_roles(principal_id, case.conv_id),
        requested_level=LEVEL_GOVERNED_DETAIL,
    )
    ans = await ANSWER.answer(sess.id, case.run_id)
    claims = len(ans.claims) if ans is not None else 0
    unsupported = ans.unsupported if ans is not None else 0
    coverage = ans.coverage if ans is not None else 1.0

    first = await DETECTOR.detect(sess.id, case.run_id)
    detected_hard: set[str] = set()
    soft_detected = False
    if first is not None:
        for c in first.checkpoints:
            if c.trigger_class in _HARD_CLASSES and c.status == "detected":
                detected_hard.add(c.trigger_kind)
            if c.trigger_kind == "soft_experience" and c.status == "detected":
                soft_detected = True
    # Replay once to exercise signature dedup (§14.4): rows must not duplicate.
    await DETECTOR.detect(sess.id, case.run_id)
    async with db_module.SessionLocal() as s:
        rows = await s.scalar(
            select(func.count(InteractionCheckpointRow.id)).where(
                InteractionCheckpointRow.run_id == case.run_id
            )
        )
        uniq = await s.scalar(
            select(func.count(func.distinct(InteractionCheckpointRow.trigger_signature))).where(
                InteractionCheckpointRow.run_id == case.run_id
            )
        )
    hits = len(detected_hard & case.expected_hard)
    return CaseResult(
        case_key=case.case_key,
        run_id=case.run_id,
        claims=claims,
        unsupported=unsupported,
        coverage=coverage,
        detected_hard=frozenset(detected_hard),
        hard_expected=case.expected_hard,
        hard_hits=hits,
        soft_detected=soft_detected,
        soft_expected=case.expect_soft,
        checkpoint_rows=rows or 0,
        unique_signatures=uniq or 0,
    )


def _gate(metric: str, value: float) -> bool:
    bound = THRESHOLDS[metric]
    return value >= bound if metric in _LOWER_BOUND else value <= bound


async def evaluate_corpus(
    cases: list[EvalCase], *, principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
) -> EvalReport:
    """Measure all five §33.3 gates over a labeled corpus (deterministic, offline)."""
    results = [await _run_case(c, principal_id) for c in cases]
    total_claims = sum(r.claims for r in results)
    total_unsupported = sum(r.unsupported for r in results)
    coverage = (total_claims - total_unsupported) / total_claims if total_claims else 1.0
    unsupported_rate = total_unsupported / total_claims if total_claims else 0.0

    expected_hard = sum(len(r.hard_expected) for r in results)
    hard_hits = sum(r.hard_hits for r in results)
    recall = hard_hits / expected_hard if expected_hard else 1.0

    soft_positives = [r for r in results if r.soft_detected]
    soft_tp = sum(1 for r in soft_positives if r.soft_expected)
    precision = soft_tp / len(soft_positives) if soft_positives else 1.0

    total_rows = sum(r.checkpoint_rows for r in results)
    total_dups = sum(r.duplicates for r in results)
    duplicate_rate = total_dups / total_rows if total_rows else 0.0

    metrics = {
        "evidence_coverage": coverage,
        "unsupported_rate": unsupported_rate,
        "critical_recall": recall,
        "non_critical_precision": precision,
        "duplicate_rate": duplicate_rate,
    }
    thresholds_met = {m: _gate(m, v) for m, v in metrics.items()}
    dataset_hash = payload_hash(
        [
            {
                "case_key": c.case_key,
                "run_id": c.run_id,
                "expected_hard": sorted(c.expected_hard),
                "expect_soft": c.expect_soft,
                "facts": [
                    {"kind": f.kind, "seq": f.runtime_seq, "facts": f.facts, "risk_tags": f.risk_tags}
                    for f in c.facts
                ],
            }
            for c in cases
        ]
    )
    return EvalReport(
        cases=len(results),
        evidence_coverage=coverage,
        unsupported_rate=unsupported_rate,
        critical_recall=recall,
        non_critical_precision=precision,
        duplicate_rate=duplicate_rate,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()),
        case_results=results,
        provenance={
            "dataset_sha256": dataset_hash,
            "model_id": MODEL_ID,
            "policy_version": "u1",
            "event_schema_version": 1,
            "metric_impl_version": METRIC_IMPL_VERSION,
            "random_seed": "deterministic",
            "live_llm": False,
        },
    )


async def evaluate_run(
    conv_id: str, run_id: str, *, principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
) -> dict[str, Any]:
    """Groundedness over one real Run (no checkpoint labels). Reads Runtime facts."""
    sess = await SESSIONS.open(
        conv_id=conv_id, root_run_lineage_id=run_id, principal_id=principal_id
    )
    if sess is None:
        raise RuntimeError("shadow disabled; cannot evaluate")
    await PROJECTOR.project_run(
        sess.id, run_id, roles=_roles(principal_id, conv_id), requested_level=LEVEL_GOVERNED_DETAIL
    )
    ans = await ANSWER.answer(sess.id, run_id)
    claims = len(ans.claims) if ans is not None else 0
    unsupported = ans.unsupported if ans is not None else 0
    return {
        "run_id": run_id,
        "claims": claims,
        "unsupported": unsupported,
        "evidence_coverage": ans.coverage if ans is not None else 1.0,
        "unsupported_rate": (unsupported / claims) if claims else 0.0,
        "model_id": MODEL_ID,
        "live_llm": False,
    }


def build_default_corpus() -> list[EvalCase]:
    """A labeled synthetic corpus covering every U4 hard rule + soft gate.

    Labels are known by construction (the facts are built to trigger exactly the
    documented rules), so recall/precision are measurable without a human-annotated
    JarvisBench (the full labeled benchmark + intervention lift land in U6/U8).
    """
    cases: list[EvalCase] = []

    def add(key: str, facts: list[TraceFact], hard: set[str], soft: bool) -> None:
        cases.append(
            EvalCase(
                case_key=key,
                conv_id=f"conv-{key}",
                run_id=f"run-{key}",
                facts=facts,
                expected_hard=frozenset(hard),
                expect_soft=soft,
            )
        )

    # Clean run: evidence, no trigger.
    add(
        "clean",
        [
            _fact("run_started", "run-clean", seq=1, conv_id="conv-clean"),
            _fact("effect_completed", "run-clean", seq=2, conv_id="conv-clean"),
        ],
        set(),
        False,
    )
    # Repeated failure: soft F=1 -> score 0.24, below threshold (suppressed).
    add(
        "repeat_fail",
        [
            _fact("tool_failed", "run-repeat_fail", seq=i, conv_id="conv-repeat_fail",
                  facts={"error_code": "E_SAME"})
            for i in (1, 2, 3)
        ],
        set(),
        False,
    )
    # Permission wait: hard governance.
    add(
        "permission",
        [_fact("waiting_permission", "run-permission", seq=1, conv_id="conv-permission",
               facts={"wait_id": "w1"})],
        {"policy_requires_human_consent"},
        False,
    )
    # High-risk effect: hard governance.
    add(
        "high_risk",
        [_fact("effect_completed", "run-high_risk", seq=1, conv_id="conv-high_risk",
               facts={"effect_id": "e1"}, risk_tags=["high_risk"])],
        {"irreversible_effect_without_approval"},
        False,
    )
    # Unrecoverable run failure: hard engineering.
    add(
        "run_failed",
        [_fact("run_failed", "run-run_failed", seq=1, conv_id="conv-run_failed")],
        {"unrecoverable_conflict"},
        False,
    )
    # Invalidated checkpoint / deletion risk: hard engineering.
    add(
        "risk_detected",
        [_fact("risk_detected", "run-risk_detected", seq=1, conv_id="conv-risk_detected",
               facts={"checkpoint_id": "cp1"})],
        {"deletion_or_overwrite_without_recovery_path"},
        False,
    )
    # Final candidate despite a failed required check: hard engineering.
    add(
        "final_with_failure",
        [
            _fact("tool_failed", "run-final_with_failure", seq=1, conv_id="conv-final_with_failure",
                  facts={"error_code": "E"}),
            _fact("final_candidate", "run-final_with_failure", seq=2,
                  conv_id="conv-final_with_failure"),
        ],
        {"final_candidate_with_failed_required_check"},
        False,
    )
    # High soft signal (F+T+R+Q = 0.76 >= 0.72): soft fires AND a hard rule co-occurs.
    add(
        "soft_high",
        [
            _fact("tool_failed", "run-soft_high", seq=1, conv_id="conv-soft_high",
                  facts={"error_code": "E_SAME"}),
            _fact("tool_failed", "run-soft_high", seq=2, conv_id="conv-soft_high",
                  facts={"error_code": "E_SAME"}),
            _fact("tool_failed", "run-soft_high", seq=3, conv_id="conv-soft_high",
                  facts={"error_code": "E_SAME"}),
            _fact("stalled", "run-soft_high", seq=4, conv_id="conv-soft_high"),
            _fact("effect_unknown", "run-soft_high", seq=5, conv_id="conv-soft_high"),
            _fact("effect_unknown", "run-soft_high", seq=6, conv_id="conv-soft_high"),
            _fact("final_candidate", "run-soft_high", seq=7, conv_id="conv-soft_high"),
        ],
        {"final_candidate_with_failed_required_check"},
        True,
    )
    return cases


# ── U6-c checkpoint precision / critical-recall annotation (§14.4, §30 U6) ──
#
# The U4 corpus measures detection in a clean shadow session. U6 adds the
# suppression policy (mute / pending / budget / signature dedup), so the critical
# recall that matters is measured UNDER that pressure: a hard-governance checkpoint
# must NEVER be budget-suppressed (recall 1.0), while soft prompts are suppressed
# for the documented reason. This annotates each scenario's suppression reason and
# the duplicate-prompt rate, offline and deterministically (no live LLM, no Run).

U6_THRESHOLDS: dict[str, float] = {
    "critical_recall": 1.0,  # hard triggers survive every suppression rule
    "duplicate_prompt_rate": 0.01,
    "soft_suppression_precision": 0.80,
}
_U6_LOWER_BOUND = {"critical_recall", "soft_suppression_precision"}
U6_METRIC_IMPL_VERSION = "u6-c-suppression-v1"


@dataclass(frozen=True)
class U6ScenarioResult:
    scenario: str
    hard_expected: frozenset[str]
    hard_detected: frozenset[str]
    hard_suppressed: frozenset[str]
    soft_status: str | None
    soft_suppression_reason: str | None
    soft_should_suppress: bool
    checkpoint_rows: int
    unique_signatures: int

    @property
    def duplicates(self) -> int:
        return self.checkpoint_rows - self.unique_signatures


@dataclass(frozen=True)
class U6PolicyReport:
    critical_recall: float
    duplicate_prompt_rate: float
    soft_suppression_precision: float
    hard_suppressed_count: int
    suppression_counts: dict[str, int]
    thresholds_met: dict[str, bool]
    all_met: bool
    scenarios: list[U6ScenarioResult] = field(default_factory=list)
    provenance: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "metrics": {
                "critical_recall": self.critical_recall,
                "duplicate_prompt_rate": self.duplicate_prompt_rate,
                "soft_suppression_precision": self.soft_suppression_precision,
                "hard_suppressed_count": self.hard_suppressed_count,
            },
            "thresholds": U6_THRESHOLDS,
            "thresholds_met": self.thresholds_met,
            "all_met": self.all_met,
            "suppression_counts": self.suppression_counts,
            "provenance": self.provenance,
            "scenarios": [
                {
                    "scenario": s.scenario,
                    "hard_expected": sorted(s.hard_expected),
                    "hard_detected": sorted(s.hard_detected),
                    "hard_suppressed": sorted(s.hard_suppressed),
                    "soft_status": s.soft_status,
                    "soft_suppression_reason": s.soft_suppression_reason,
                    "soft_should_suppress": s.soft_should_suppress,
                    "duplicates": s.duplicates,
                }
                for s in self.scenarios
            ],
        }


def _u6_facts(run: str, conv: str) -> list[TraceFact]:
    """waiting_permission (hard governance) + a high soft signal that co-occurs
    with the final-candidate hard rule. Labels are known by construction."""
    return [
        _fact("waiting_permission", run, seq=1, conv_id=conv, facts={"wait_id": "w1"}),
        _fact("tool_failed", run, seq=2, conv_id=conv, facts={"error_code": "E_SAME"}),
        _fact("tool_failed", run, seq=3, conv_id=conv, facts={"error_code": "E_SAME"}),
        _fact("tool_failed", run, seq=4, conv_id=conv, facts={"error_code": "E_SAME"}),
        _fact("stalled", run, seq=5, conv_id=conv),
        _fact("effect_unknown", run, seq=6, conv_id=conv),
        _fact("effect_unknown", run, seq=7, conv_id=conv),
        _fact("final_candidate", run, seq=8, conv_id=conv),
    ]


_U6_HARD_EXPECTED = frozenset(
    {"policy_requires_human_consent", "final_candidate_with_failed_required_check"}
)


async def _u6_seed(
    run: str,
    sess_id: str,
    *,
    presented: bool = False,
    budget: int = 0,
    dup_signature: str | None = None,
) -> None:
    from datetime import UTC, datetime

    from polynoia.runtime.events import new_id

    now = datetime.now(UTC).replace(tzinfo=None)
    async with db_module.SessionLocal() as s:
        if presented:
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"), session_id=sess_id, run_id=run,
                    trigger_kind="irreversible_effect_without_approval",
                    trigger_signature=f"seed-presented:{new_id('interaction_checkpoint')}",
                    severity="critical", score=1.0, status="presented", active_generation=0,
                    created_at=now, presented_at=now,
                )
            )
        for i in range(budget):
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"), session_id=sess_id, run_id=run,
                    trigger_kind="soft_experience",
                    trigger_signature=f"soft_experience:budget{i}",
                    severity="warning", score=0.8, status="detected", active_generation=0,
                    created_at=now,
                )
            )
        if dup_signature is not None:
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"), session_id=sess_id, run_id=run,
                    trigger_kind="soft_experience", trigger_signature=dup_signature,
                    severity="warning", score=0.8, status="answered", active_generation=0,
                    created_at=now, resolved_at=now,
                )
            )
        await s.commit()


async def _u6_scenario(
    key: str,
    *,
    mute: bool = False,
    presented: bool = False,
    budget: int = 0,
    dup: bool = False,
    soft_should_suppress: bool,
    principal_id: str,
) -> U6ScenarioResult:
    from polynoia.mediation.checkpoint import _sig

    conv, run = f"u6-{key}", f"u6run-{key}"
    sess = await SESSIONS.open(conv_id=conv, root_run_lineage_id=run, mode="assist")
    if sess is None:
        raise RuntimeError("shadow disabled; cannot evaluate")
    if mute:
        await SESSIONS.mute(sess.id)
    dup_sig = _sig("soft_experience", run, None, "soft") if dup else None
    await _u6_seed(run, sess.id, presented=presented, budget=budget, dup_signature=dup_sig)
    await PROJECTOR.project(
        sess.id, _u6_facts(run, conv), run_id=run,
        roles=_roles(principal_id, conv), requested_level=LEVEL_GOVERNED_DETAIL,
    )
    first = await DETECTOR.detect(sess.id, run)
    hard_detected: set[str] = set()
    hard_suppressed: set[str] = set()
    soft_status: str | None = None
    soft_reason: str | None = None
    if first is not None:
        for c in first.checkpoints:
            if c.trigger_class in _HARD_CLASSES:
                if c.status == "detected":
                    hard_detected.add(c.trigger_kind)
                elif c.status == "suppressed":
                    hard_suppressed.add(c.trigger_kind)
            if c.trigger_kind == "soft_experience":
                soft_status = c.status
                soft_reason = c.suppression_reason
    await DETECTOR.detect(sess.id, run)  # replay exercises signature dedup (§14.4)
    async with db_module.SessionLocal() as s:
        rows = await s.scalar(
            select(func.count(InteractionCheckpointRow.id)).where(
                InteractionCheckpointRow.run_id == run
            )
        )
        uniq = await s.scalar(
            select(func.count(func.distinct(InteractionCheckpointRow.trigger_signature))).where(
                InteractionCheckpointRow.run_id == run
            )
        )
    return U6ScenarioResult(
        scenario=key,
        hard_expected=_U6_HARD_EXPECTED,
        hard_detected=frozenset(hard_detected),
        hard_suppressed=frozenset(hard_suppressed),
        soft_status=soft_status,
        soft_suppression_reason=soft_reason,
        soft_should_suppress=soft_should_suppress,
        checkpoint_rows=rows or 0,
        unique_signatures=uniq or 0,
    )


async def evaluate_u6_policy(
    *, principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
) -> U6PolicyReport:
    """Annotate U6 checkpoint suppression: critical recall under mute / pending /
    fatigue / signature-dedup pressure, soft suppression precision and the duplicate
    prompt rate (§14.4, §30 U6). Deterministic and offline.

    Calibration note (§14.4 "calibrated via replay/shadow in U6/U8"): under the U4
    signal whitelist A=C=0, so the soft score caps at 0.76. Accumulating three
    detected soft checkpoints drives interruption fatigue H to 1.0 (weight -0.15),
    dropping the score to 0.61 < 0.72 — the soft prompt self-suppresses as
    ``below_threshold`` before the proactive budget can. The ``fatigue`` scenario
    therefore measures that hard gates STILL fire under that accumulated pressure;
    the ``budget_exhausted`` branch itself is covered by a pure ``_decide_soft`` unit
    test and becomes reachable end-to-end once A/C signals land in U8.
    """
    scenarios = [
        await _u6_scenario("muted", mute=True, soft_should_suppress=True, principal_id=principal_id),
        await _u6_scenario("pending", presented=True, soft_should_suppress=True, principal_id=principal_id),
        await _u6_scenario("fatigue", budget=3, soft_should_suppress=True, principal_id=principal_id),
        await _u6_scenario("duplicate", dup=True, soft_should_suppress=True, principal_id=principal_id),
        await _u6_scenario("allowed", soft_should_suppress=False, principal_id=principal_id),
    ]
    expected_hard = sum(len(s.hard_expected) for s in scenarios)
    detected_hard = sum(len(s.hard_detected & s.hard_expected) for s in scenarios)
    recall = detected_hard / expected_hard if expected_hard else 1.0
    hard_suppressed_count = sum(len(s.hard_suppressed) for s in scenarios)

    suppressed = [s for s in scenarios if s.soft_status == "suppressed"]
    correct = sum(1 for s in suppressed if s.soft_should_suppress)
    precision = correct / len(suppressed) if suppressed else 1.0

    total_rows = sum(s.checkpoint_rows for s in scenarios)
    total_dups = sum(s.duplicates for s in scenarios)
    duplicate_rate = total_dups / total_rows if total_rows else 0.0

    suppression_counts: dict[str, int] = {}
    for s in scenarios:
        if s.soft_suppression_reason:
            suppression_counts[s.soft_suppression_reason] = (
                suppression_counts.get(s.soft_suppression_reason, 0) + 1
            )

    metrics = {
        "critical_recall": recall,
        "duplicate_prompt_rate": duplicate_rate,
        "soft_suppression_precision": precision,
    }
    thresholds_met = {
        m: (v >= U6_THRESHOLDS[m] if m in _U6_LOWER_BOUND else v <= U6_THRESHOLDS[m])
        for m, v in metrics.items()
    }
    return U6PolicyReport(
        critical_recall=recall,
        duplicate_prompt_rate=duplicate_rate,
        soft_suppression_precision=precision,
        hard_suppressed_count=hard_suppressed_count,
        suppression_counts=suppression_counts,
        thresholds_met=thresholds_met,
        all_met=all(thresholds_met.values()) and hard_suppressed_count == 0,
        scenarios=scenarios,
        provenance={
            "model_id": MODEL_ID,
            "policy_version": "u1",
            "event_schema_version": 1,
            "metric_impl_version": U6_METRIC_IMPL_VERSION,
            "random_seed": "deterministic",
            "live_llm": False,
        },
    )


# ── U8 soft-signal calibration: A/C grounded, budget_exhausted reachable ──
#
# Under the U4 whitelist A=C=0, so the soft score capped at 0.76 and full
# interruption fatigue (H=1, weight -0.15) dropped it to 0.61 < 0.72 — the soft
# prompt self-suppressed as ``below_threshold`` before the proactive budget could
# bind, leaving ``budget_exhausted`` reachable only in a pure _decide_soft unit
# test. U8 grounds A (dispatched-lane multiplicity, §16.4) and C (execution volume
# near the trace budget / repeated checkpoint invalidation, §14.1) in whitelisted
# frames. With A=C=1 the score holds at 0.85 even under H=1, so once three soft
# checkpoints are already detected the NEXT soft trigger is suppressed by the
# proactive budget (§14.4) — ``budget_exhausted`` is now reachable end-to-end.

U8_METRIC_IMPL_VERSION = "u8-soft-signals-v1"


def _u8_budget_facts(run: str, conv: str) -> list[TraceFact]:
    """A multi-lane, high-volume Trace grounding A=1 (4 dispatched lanes) and C=1
    (execution volume past the budget floor) on top of F=T=R=Q=1. Labels are known
    by construction; no signal is invented (INV-16)."""
    facts: list[TraceFact] = []
    seq = 0
    for i in range(4):  # 4 distinct dispatched lanes -> A = clip((4-1)/2) = 1.0
        seq += 1
        facts.append(
            _fact("task_dispatched", run, seq=seq, conv_id=conv, branch_id=f"lane-{i}")
        )
    for _ in range(40):  # execution volume past _CONTEXT_STEP_FLOOR -> C = 1.0
        seq += 1
        facts.append(_fact("progress", run, seq=seq, conv_id=conv))
    for _ in range(3):  # repeated same-code failure -> F = 1.0
        seq += 1
        facts.append(
            _fact("tool_failed", run, seq=seq, conv_id=conv, facts={"error_code": "E_SAME"})
        )
    seq += 1
    facts.append(_fact("stalled", run, seq=seq, conv_id=conv))  # T = 1.0
    for _ in range(2):  # lost-contact effects -> R = 1.0
        seq += 1
        facts.append(_fact("effect_unknown", run, seq=seq, conv_id=conv))
    seq += 1
    facts.append(_fact("final_candidate", run, seq=seq, conv_id=conv))  # Q = 1.0
    return facts


async def _u8_seed_old_soft(run: str, sess_id: str, n: int = 3) -> None:
    """Seed ``n`` already-detected soft checkpoints whose cooldown has elapsed, so
    the proactive budget is full but ``cooldown`` does not mask ``budget_exhausted``."""
    from datetime import UTC, datetime, timedelta

    from polynoia.runtime.events import new_id

    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=400)
    async with db_module.SessionLocal() as s:
        for i in range(n):
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"), session_id=sess_id, run_id=run,
                    trigger_kind="soft_experience", trigger_signature=f"soft_experience:u8budget{i}",
                    severity="warning", score=0.85, status="detected", active_generation=0,
                    created_at=old,
                )
            )
        await s.commit()


async def evaluate_u8_soft_signals(
    *, principal_id: str = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
) -> dict[str, Any]:
    """Prove A/C are grounded and ``budget_exhausted`` is reachable end-to-end.

    Deterministic and offline (no live LLM, no user-visible output). Returns the
    grounded signals, the soft score under full fatigue, and the binding
    suppression reason for a fresh soft trigger once the proactive budget is full.
    """
    conv, run = "u8-soft", "u8run-soft"
    sess = await SESSIONS.open(conv_id=conv, root_run_lineage_id=run, mode="assist")
    if sess is None:
        raise RuntimeError("shadow disabled; cannot evaluate")
    await _u8_seed_old_soft(run, sess.id, n=3)
    await PROJECTOR.project(
        sess.id, _u8_budget_facts(run, conv), run_id=run,
        roles=_roles(principal_id, conv), requested_level=LEVEL_GOVERNED_DETAIL,
    )
    report = await DETECTOR.detect(sess.id, run)
    if report is None:
        raise RuntimeError("shadow disabled; cannot evaluate")
    soft = next((c for c in report.checkpoints if c.trigger_kind == "soft_experience"), None)
    reason = soft.suppression_reason if soft is not None else None
    return {
        "signals": report.signals,
        "soft_score": report.soft_score,
        "soft_status": soft.status if soft is not None else None,
        "suppression_reason": reason,
        "ambiguity_grounded": report.signals["A"] > 0,
        "context_pressure_grounded": report.signals["C"] > 0,
        "budget_exhausted_reachable": reason == "budget_exhausted",
        "score_holds_under_fatigue": report.soft_score >= 0.72,
        "provenance": {
            "model_id": MODEL_ID,
            "policy_version": "u1",
            "event_schema_version": 1,
            "metric_impl_version": U8_METRIC_IMPL_VERSION,
            "random_seed": "deterministic",
            "live_llm": False,
        },
    }
