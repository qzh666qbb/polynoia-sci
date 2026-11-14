"""U4-c groundedness offline eval harness tests (§33.3, §34, §30 U4).

Freeze the U4-c evaluation exit conditions:
* The labeled corpus meets every §33.3 Mediation gate (coverage / unsupported /
  critical recall / non-critical precision / duplicate rate).
* Groundedness is measured over evidence-bound claims; zero unsupported.
* Signature dedup holds across replay (duplicate rate 0).
* The report carries a deterministic §34.3-style provenance; no live LLM.
* evaluate_run measures groundedness over a real Run rebuilt from Runtime facts.
"""

from __future__ import annotations

from sqlalchemy import func, select

from polynoia.mediation.eval import (
    THRESHOLDS,
    build_default_corpus,
    evaluate_corpus,
    evaluate_run,
)
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    InteractionCheckpointRow,
    MediatorUtteranceRow,
    RuntimeWaitStateRow,
)


async def _run(conv: str = "c1", turn: str = "turn-root") -> str:
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    await C.finish_attempt(turn_id=wturn, status="completed", end_commit_sha="b" * 40)
    return rid


# ── §33.3 gates over the labeled corpus ──────────────────────────────


async def test_default_corpus_meets_all_gates(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    assert report.cases == 8
    assert report.evidence_coverage >= THRESHOLDS["evidence_coverage"]
    assert report.unsupported_rate <= THRESHOLDS["unsupported_rate"]
    assert report.critical_recall >= THRESHOLDS["critical_recall"]
    assert report.non_critical_precision >= THRESHOLDS["non_critical_precision"]
    assert report.duplicate_rate <= THRESHOLDS["duplicate_rate"]
    assert report.all_met is True
    assert all(report.thresholds_met.values())


async def test_critical_recall_is_perfect(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    assert report.critical_recall == 1.0
    for c in report.case_results:
        assert c.hard_hits == len(c.hard_expected)  # every labeled hard rule found
        assert c.detected_hard >= c.hard_expected


async def test_non_critical_precision_is_perfect(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    assert report.non_critical_precision == 1.0
    soft = next(c for c in report.case_results if c.case_key == "soft_high")
    assert soft.soft_detected is True and soft.soft_expected is True


async def test_below_threshold_soft_is_suppressed(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    repeat = next(c for c in report.case_results if c.case_key == "repeat_fail")
    assert repeat.soft_detected is False  # score 0.24 < 0.72 -> suppressed


async def test_zero_unsupported_claims(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    assert report.unsupported_rate == 0.0
    assert sum(c.unsupported for c in report.case_results) == 0
    assert sum(c.claims for c in report.case_results) > 0


async def test_duplicate_rate_zero_on_replay(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    assert report.duplicate_rate == 0.0
    assert all(c.duplicates == 0 for c in report.case_results)


async def test_eval_is_shadow_only(fresh_db) -> None:
    await evaluate_corpus(build_default_corpus())
    async with db_module.SessionLocal() as s:
        waits = await s.scalar(select(func.count(RuntimeWaitStateRow.id)))
        presented = await s.scalar(
            select(func.count(InteractionCheckpointRow.id)).where(
                InteractionCheckpointRow.presented_at.is_not(None)
            )
        )
        released = await s.scalar(
            select(func.count(MediatorUtteranceRow.id)).where(
                MediatorUtteranceRow.release_action != "shadow"
            )
        )
    assert waits == 0  # never blocks
    assert presented == 0  # never presented
    assert released == 0  # never user-visible


# ── Provenance + determinism (§34.3) ─────────────────────────────────


async def test_provenance_is_deterministic(fresh_db) -> None:
    r1 = await evaluate_corpus(build_default_corpus())
    prov = r1.provenance
    assert prov["model_id"] == "deterministic-shadow"
    assert prov["live_llm"] is False
    assert prov["random_seed"] == "deterministic"
    assert prov["dataset_sha256"].startswith("sha256:")
    assert prov["policy_version"] == "u1"
    r2 = await evaluate_corpus(build_default_corpus())
    assert r2.provenance["dataset_sha256"] == prov["dataset_sha256"]  # stable dataset hash


async def test_report_as_dict_shape(fresh_db) -> None:
    report = await evaluate_corpus(build_default_corpus())
    d = report.as_dict()
    assert set(d) >= {
        "cases", "metrics", "thresholds", "thresholds_met", "all_met", "provenance", "case_results"
    }
    assert set(d["metrics"]) == set(THRESHOLDS)
    assert len(d["case_results"]) == report.cases


async def test_empty_corpus_is_vacuously_met(fresh_db) -> None:
    report = await evaluate_corpus([])
    assert report.cases == 0
    assert report.evidence_coverage == 1.0
    assert report.unsupported_rate == 0.0
    assert report.critical_recall == 1.0
    assert report.non_critical_precision == 1.0
    assert report.duplicate_rate == 0.0
    assert report.all_met is True


# ── Groundedness over a real Run ─────────────────────────────────────


async def test_evaluate_run_grounding(fresh_db) -> None:
    rid = await _run()
    res = await evaluate_run("c1", rid)
    assert res["run_id"] == rid
    assert res["claims"] > 0
    assert res["unsupported"] == 0
    assert res["evidence_coverage"] == 1.0
    assert res["unsupported_rate"] == 0.0
    assert res["live_llm"] is False
