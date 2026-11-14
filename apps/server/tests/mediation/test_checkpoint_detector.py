"""U4-b InteractionCheckpoint detector tests (§15.4, Jarvis §14, §30 U4).

Freeze the U4-b checkpoint exit conditions:
* Hard rules (§14.2) are detected as critical, ignore the soft score and are never
  suppressed by ordinary budget.
* Soft triggers use the documented score (§14.3) and are gated by threshold,
  budget, cooldown and signature dedup (§14.4), with the reason recorded.
* Same signature updates the original checkpoint (no duplicate row / event).
* Shadow-only: checkpoints are detected / suppressed, NEVER presented, and never
  create a blocking RuntimeWaitState (§15.5). The kill switch no-ops.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    InteractionCheckpointRow,
    RuntimeEventRow,
    RuntimeWaitStateRow,
)


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


async def _session(rid: str, conv: str = "c1"):
    return await SESSIONS.open(conv_id=conv, root_run_lineage_id=rid)


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


def _fact(
    kind: str,
    run_id: str,
    *,
    seq: int,
    conv_id: str = "c1",
    branch_id: str | None = None,
    turn_id: str | None = None,
    facts: dict | None = None,
    risk_tags: list[str] | None = None,
) -> TraceFact:
    return TraceFact(
        kind=kind,
        run_id=run_id,
        conv_id=conv_id,
        branch_id=branch_id,
        turn_id=turn_id,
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


async def _project(sess, rid: str, facts: list[TraceFact], *, branch_id: str | None = None):
    return await PROJECTOR.project(
        sess.id,
        facts,
        run_id=rid,
        branch_id=branch_id,
        roles=_member_roles(),
        requested_level=LEVEL_GOVERNED_DETAIL,
    )


def _by_kind(report, kind: str):
    return next(c for c in report.checkpoints if c.trigger_kind == kind)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _soft_row(created_at: datetime) -> InteractionCheckpointRow:
    return InteractionCheckpointRow(
        id=new_id("interaction_checkpoint"),
        run_id="r",
        trigger_kind="soft_experience",
        status="detected",
        created_at=created_at,
    )


async def _seed_soft(rid: str, n: int) -> None:
    async with db_module.SessionLocal() as s:
        for i in range(n):
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"),
                    session_id="sess-seed",
                    run_id=rid,
                    branch_id=None,
                    trigger_kind="soft_experience",
                    trigger_signature=f"soft_experience:seed{i}",
                    severity="warning",
                    score=0.8,
                    rationale_codes=["F"],
                    status="detected",
                    active_generation=0,
                    created_at=_now(),
                )
            )
        await s.commit()


# ── Hard rules (§14.2): critical, unsuppressible ─────────────────────


async def test_hard_waiting_permission(fresh_db) -> None:
    rid = "r1"
    sess = await _session(rid)
    await _project(sess, rid, [_fact("waiting_permission", rid, seq=1, facts={"wait_id": "w1"})])
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "policy_requires_human_consent")
    assert h.trigger_class == "hard_governance"
    assert h.severity == "critical" and h.status == "detected" and h.score == 1.0
    assert h.suppression_reason is None


async def test_hard_high_risk_effect(fresh_db) -> None:
    rid = "r2"
    sess = await _session(rid)
    await _project(
        sess,
        rid,
        [_fact("effect_completed", rid, seq=1, risk_tags=["high_risk"], facts={"effect_id": "e1"})],
    )
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "irreversible_effect_without_approval")
    assert h.trigger_class == "hard_governance" and h.severity == "critical"
    assert h.status == "detected"


async def test_hard_run_failed(fresh_db) -> None:
    rid = "r3"
    sess = await _session(rid)
    await _project(sess, rid, [_fact("run_failed", rid, seq=1)])
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "unrecoverable_conflict")
    assert h.trigger_class == "hard_engineering" and h.status == "detected"


async def test_hard_risk_detected(fresh_db) -> None:
    rid = "r4"
    sess = await _session(rid)
    await _project(
        sess, rid, [_fact("risk_detected", rid, seq=1, facts={"checkpoint_id": "cp1"})]
    )
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "deletion_or_overwrite_without_recovery_path")
    assert h.trigger_class == "hard_engineering" and h.status == "detected"


async def test_hard_final_candidate_with_failed_check(fresh_db) -> None:
    rid = "r5"
    sess = await _session(rid)
    await _project(
        sess,
        rid,
        [
            _fact("tool_failed", rid, seq=1, facts={"error_code": "E"}),
            _fact("final_candidate", rid, seq=2),
        ],
    )
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "final_candidate_with_failed_required_check")
    assert h.trigger_class == "hard_engineering" and h.status == "detected"


async def test_hard_unsuppressible_by_soft_budget(fresh_db) -> None:
    rid = "r6"
    sess = await _session(rid)
    await _seed_soft(rid, 3)  # soft budget already exhausted
    await _project(sess, rid, [_fact("waiting_permission", rid, seq=1, facts={"wait_id": "w"})])
    rep = await DETECTOR.detect(sess.id, rid)
    h = _by_kind(rep, "policy_requires_human_consent")
    assert h.status == "detected"  # hard ignores the soft budget (§14.4)


# ── Soft score (§14.3) + threshold / dedup (§14.4) ───────────────────


async def test_soft_repeated_failure_below_threshold(fresh_db) -> None:
    rid = "r7"
    sess = await _session(rid)
    await _project(
        sess,
        rid,
        [_fact("tool_failed", rid, seq=i, facts={"error_code": "E_SAME"}) for i in (1, 2, 3)],
    )
    rep = await DETECTOR.detect(sess.id, rid)
    assert rep.signals["F"] == 1.0
    assert abs(rep.soft_score - 0.24) < 1e-9  # 0.24 * F, all other signals 0
    soft = _by_kind(rep, "soft_experience")
    assert soft.status == "suppressed"
    assert soft.suppression_reason == "below_threshold"
    assert soft.severity == "info"


async def test_soft_dedup_updates_original(fresh_db) -> None:
    rid = "r8"
    sess = await _session(rid)
    facts = [_fact("tool_failed", rid, seq=i, facts={"error_code": "E"}) for i in (1, 2, 3)]
    await _project(sess, rid, facts)
    r1 = await DETECTOR.detect(sess.id, rid)
    n = await _count_events("mediation.checkpoint_detected")
    r2 = await DETECTOR.detect(sess.id, rid)
    s1 = _by_kind(r1, "soft_experience")
    s2 = _by_kind(r2, "soft_experience")
    assert s1.checkpoint_id == s2.checkpoint_id  # same signature -> same row
    assert await _count_events("mediation.checkpoint_detected") == n  # no dup event
    rows = await DETECTOR.list_checkpoints(rid)
    assert len([r for r in rows if r["trigger_kind"] == "soft_experience"]) == 1


async def test_no_signal_yields_no_checkpoint(fresh_db) -> None:
    rid = "r9"
    sess = await _session(rid)
    rep = await DETECTOR.detect(sess.id, rid)  # no frames at all
    assert rep.soft_score == 0.0
    assert rep.checkpoints == []


# ── _decide_soft gating unit tests (§14.4), no DB ────────────────────


def test_decide_soft_below_threshold() -> None:
    assert DETECTOR._decide_soft(0.5, [], None) == ("suppressed", "below_threshold")


def test_decide_soft_fresh_detected() -> None:
    assert DETECTOR._decide_soft(0.8, [], None) == ("detected", None)


def test_decide_soft_budget_exhausted() -> None:
    recent = [_soft_row(_now()) for _ in range(3)]
    assert DETECTOR._decide_soft(0.8, recent, None) == ("suppressed", "budget_exhausted")


def test_decide_soft_cooldown() -> None:
    recent = [_soft_row(_now())]
    assert DETECTOR._decide_soft(0.8, recent, None) == ("suppressed", "cooldown")


def test_decide_soft_existing_updates_original() -> None:
    existing = _soft_row(_now())
    assert DETECTOR._decide_soft(0.8, [existing], existing) == ("detected", None)


# ── Shadow-only boundary (§15.5) + kill switch ───────────────────────


async def test_shadow_never_presented_never_blocks(fresh_db) -> None:
    rid = "r10"
    sess = await _session(rid)
    await _project(
        sess,
        rid,
        [
            _fact("waiting_permission", rid, seq=1, facts={"wait_id": "w"}),
            _fact("run_failed", rid, seq=2),
            _fact("tool_failed", rid, seq=3, facts={"error_code": "E"}),
        ],
    )
    rep = await DETECTOR.detect(sess.id, rid)
    assert rep.checkpoints
    for c in rep.checkpoints:
        assert c.status in ("detected", "suppressed")  # never "presented"
    async with db_module.SessionLocal() as s:
        waits = await s.scalar(select(func.count(RuntimeWaitStateRow.id)))
        presented = await s.scalar(
            select(func.count(InteractionCheckpointRow.id)).where(
                InteractionCheckpointRow.presented_at.is_not(None)
            )
        )
    assert waits == 0  # shadow detection never blocks the Run
    assert presented == 0


async def test_detect_requires_active_session(fresh_db) -> None:
    rid = "r11"
    sess = await _session(rid)
    await SESSIONS.close(sess.id)
    with pytest.raises(ValueError):
        await DETECTOR.detect(sess.id, rid)


async def test_detect_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid = "r12"
    sess = await _session(rid)
    await _project(sess, rid, [_fact("run_failed", rid, seq=1)])
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await DETECTOR.detect(sess.id, rid) is None
