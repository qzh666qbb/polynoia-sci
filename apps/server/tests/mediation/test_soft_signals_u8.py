"""U8 soft-signal calibration tests (§14.1/§14.3/§14.4, §30 U8).

Freeze the U8-a exit condition: A (歧义) and C (上下文压力) are grounded in
whitelisted frames — never invented (INV-16) — with dead-zones that keep an
ordinary Run at A=C=0, and ``budget_exhausted`` becomes reachable end-to-end once
A/C hold the soft score above threshold under full interruption fatigue.
"""

from __future__ import annotations

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.eval import evaluate_u8_soft_signals
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS


def _roles(conv: str = "c1") -> list[Role]:
    return [
        Role(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


def _fact(
    kind: str,
    run_id: str,
    *,
    seq: int,
    conv_id: str = "c1",
    branch_id: str | None = None,
    facts: dict | None = None,
    risk_tags: list[str] | None = None,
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
            {"type": "runtime_event", "id": f"evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}
        ],
        risk_tags=risk_tags or [],
        confidence=1.0,
        occurred_at="2026-11-13T00:00:00Z",
        runtime_seq=seq,
    )


async def _detect(rid: str, facts: list[TraceFact]):
    sess = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)
    await PROJECTOR.project(
        sess.id, facts, run_id=rid, roles=_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )
    return await DETECTOR.detect(sess.id, rid)


# ── A (歧义): grounded in dispatched-lane multiplicity (§16.4) ─────────


async def test_ambiguity_zero_for_single_lane(fresh_db) -> None:
    rep = await _detect("a1", [_fact("task_dispatched", "a1", seq=1, branch_id="lane-0")])
    assert rep.signals["A"] == 0.0  # one lane is unambiguous


async def test_ambiguity_rises_with_lanes(fresh_db) -> None:
    two = await _detect(
        "a2", [_fact("task_dispatched", "a2", seq=i, branch_id=f"lane-{i}") for i in (1, 2)]
    )
    assert two.signals["A"] == 0.5  # (2-1)/2
    four = await _detect(
        "a3", [_fact("task_dispatched", "a3", seq=i, branch_id=f"lane-{i}") for i in range(1, 5)]
    )
    assert four.signals["A"] == 1.0  # clip((4-1)/2)


async def test_ambiguity_ignores_non_dispatch_frames(fresh_db) -> None:
    # branch_id on a non-task_dispatched frame is not a dispatched lane.
    rep = await _detect(
        "a4", [_fact("progress", "a4", seq=i, branch_id=f"lane-{i}") for i in (1, 2, 3)]
    )
    assert rep.signals["A"] == 0.0


# ── C (上下文压力): volume near budget + repeated invalidation (§14.1) ──


async def test_context_pressure_zero_below_floor(fresh_db) -> None:
    rep = await _detect("c1", [_fact("progress", "c1", seq=i) for i in range(1, 31)])
    assert rep.signals["C"] == 0.0  # 30 steps == floor, no pressure yet


async def test_context_pressure_rises_with_volume(fresh_db) -> None:
    mid = await _detect("c2", [_fact("progress", "c2", seq=i) for i in range(1, 36)])
    assert mid.signals["C"] == 0.5  # (35-30)/(40-30)
    full = await _detect("c3", [_fact("progress", "c3", seq=i) for i in range(1, 41)])
    assert full.signals["C"] == 1.0  # clip((40-30)/10)


async def test_context_pressure_deadzone_single_invalidation(fresh_db) -> None:
    one = await _detect(
        "c4", [_fact("risk_detected", "c4", seq=1, facts={"checkpoint_id": "cp1"})]
    )
    assert one.signals["C"] == 0.0  # a single invalidated checkpoint is normal recovery


async def test_context_pressure_grounded_in_compaction(fresh_db) -> None:
    rep = await _detect(
        "c5",
        [_fact("risk_detected", "c5", seq=i, facts={"checkpoint_id": f"cp{i}"}) for i in (1, 2, 3)],
    )
    assert rep.signals["C"] == 1.0  # clip((3-1)/2): repeated compaction losing constraints


# ── Dead-zones keep the U4 corpus scores unchanged (regression guards) ──


async def test_normal_run_signals_zero(fresh_db) -> None:
    rep = await _detect(
        "n1",
        [_fact("run_started", "n1", seq=1), _fact("effect_completed", "n1", seq=2)],
    )
    assert rep.signals["A"] == 0.0 and rep.signals["C"] == 0.0
    assert rep.soft_score == 0.0


async def test_repeat_fail_score_unchanged(fresh_db) -> None:
    rep = await _detect(
        "n2", [_fact("tool_failed", "n2", seq=i, facts={"error_code": "E_SAME"}) for i in (1, 2, 3)]
    )
    assert rep.signals["F"] == 1.0
    assert abs(rep.soft_score - 0.24) < 1e-9  # A=C=0 still holds for a short single-lane Run


# ── budget_exhausted reachable end-to-end (§14.4, §30 U8) ──────────────


async def test_budget_exhausted_reachable_end_to_end(fresh_db) -> None:
    report = await evaluate_u8_soft_signals()
    assert report["ambiguity_grounded"] is True
    assert report["context_pressure_grounded"] is True
    assert report["signals"]["A"] == 1.0 and report["signals"]["C"] == 1.0
    # A=C=1 holds the score at 0.85 even under full fatigue (H=1, -0.15).
    assert report["score_holds_under_fatigue"] is True
    assert abs(report["soft_score"] - 0.85) < 1e-9
    assert report["budget_exhausted_reachable"] is True
    assert report["suppression_reason"] == "budget_exhausted"
    assert report["soft_status"] == "suppressed"


async def test_u8_eval_provenance_offline(fresh_db) -> None:
    report = await evaluate_u8_soft_signals()
    prov = report["provenance"]
    assert prov["live_llm"] is False
    assert prov["model_id"] == "deterministic-shadow"
    assert prov["metric_impl_version"] == "u8-soft-signals-v1"
    assert prov["random_seed"] == "deterministic"