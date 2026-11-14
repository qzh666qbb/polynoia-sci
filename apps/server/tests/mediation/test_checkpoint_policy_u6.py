"""U6-a InteractionCheckpoint policy tests (§14.4, §30 U6).

Freeze the U6 budget / cooldown / dedup / mute upgrades over the U4 detector:
* ``user_muted`` suppresses proactive soft checkpoints, but mandatory hard
  governance gates still fire (exit: 硬治理 checkpoint 不被预算抑制).
* ``already_pending`` enforces max_pending_checkpoints = 1.
* ``duplicate_signature`` enforces same_signature_cooldown_seconds = 600.
* Hard rules never enter the soft suppression path at all.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import new_id
from polynoia.storage import db as db_module
from polynoia.storage.models import InteractionCheckpointRow, MediatorSessionRow


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(
            principal_id=DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


def _fact(kind: str, run_id: str, *, seq: int, facts: dict | None = None) -> TraceFact:
    return TraceFact(
        kind=kind,
        run_id=run_id,
        conv_id="c1",
        branch_id=None,
        turn_id=None,
        actor_id=None,
        phase="executing",
        status=None,
        summary=kind,
        facts=facts or {},
        source_refs=[
            {"type": "runtime_event", "id": f"evt_{seq:03d}", "digest": f"sha256:{seq:064x}"}
        ],
        risk_tags=[],
        confidence=1.0,
        occurred_at="2026-11-13T00:00:00Z",
        runtime_seq=seq,
    )


def _high_soft_facts(rid: str) -> list[TraceFact]:
    # F=1, T=1, R=1, Q=1 -> S=0.76 (>=0.72). Q co-occurs with a hard rule, which is
    # expected: the soft checkpoint is decided independently of the hard ones.
    return [
        _fact("tool_failed", rid, seq=1, facts={"error_code": "E_SAME"}),
        _fact("tool_failed", rid, seq=2, facts={"error_code": "E_SAME"}),
        _fact("tool_failed", rid, seq=3, facts={"error_code": "E_SAME"}),
        _fact("stalled", rid, seq=4),
        _fact("effect_unknown", rid, seq=5),
        _fact("effect_unknown", rid, seq=6),
        _fact("final_candidate", rid, seq=7),
    ]


async def _session(rid: str):
    return await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid)


async def _project(sess, rid: str, facts: list[TraceFact]):
    return await PROJECTOR.project(
        sess.id, facts, run_id=rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )


def _by_kind(report, kind: str):
    return next(c for c in report.checkpoints if c.trigger_kind == kind)


def _soft_row(**kw) -> InteractionCheckpointRow:
    base = {
        "id": new_id("interaction_checkpoint"),
        "run_id": "r",
        "trigger_kind": "soft_experience",
        "status": "detected",
        "created_at": _now(),
    }
    base.update(kw)
    return InteractionCheckpointRow(**base)


# ── _decide_soft unit tests (pure, §14.4) ────────────────────────────


def test_soft_user_muted() -> None:
    status, reason = DETECTOR._decide_soft(0.9, [], None, muted=True)
    assert status == "suppressed" and reason == "user_muted"


def test_soft_already_pending() -> None:
    status, reason = DETECTOR._decide_soft(0.9, [], None, pending_count=1)
    assert status == "suppressed" and reason == "already_pending"


def test_soft_duplicate_signature_within_cooldown() -> None:
    resolved = _soft_row(status="dismissed", resolved_at=_now())
    status, reason = DETECTOR._decide_soft(0.9, [], resolved)
    assert status == "suppressed" and reason == "duplicate_signature"


def test_soft_duplicate_signature_after_cooldown() -> None:
    old = _now() - timedelta(seconds=601)
    resolved = _soft_row(status="dismissed", resolved_at=old, created_at=old)
    status, reason = DETECTOR._decide_soft(0.9, [], resolved)
    assert status == "detected" and reason is None


def test_soft_below_threshold_precedes_mute() -> None:
    status, reason = DETECTOR._decide_soft(0.1, [], None, muted=True)
    assert status == "suppressed" and reason == "below_threshold"


def test_soft_update_original_ignores_pending() -> None:
    # Updating an already-detected signature is not a new prompt (§14.4): it does
    # not consume the pending budget, so it stays detected even at max_pending.
    existing = _soft_row(status="detected")
    status, reason = DETECTOR._decide_soft(0.9, [], existing, pending_count=1)
    assert status == "detected" and reason is None


def test_soft_budget_exhausted() -> None:
    # §14.4 max_proactive_checkpoints = 3: a fourth proactive soft prompt is
    # suppressed once three are already detected. Isolated from the fatigue term
    # (which dominates end-to-end under the U4 whitelist, see evaluate_u6_policy).
    recent = [_soft_row() for _ in range(3)]
    status, reason = DETECTOR._decide_soft(0.9, recent, None)
    assert status == "suppressed" and reason == "budget_exhausted"


def test_soft_cooldown() -> None:
    # §14.4 cooldown_seconds = 180: a recent detected soft prompt suppresses a new
    # one within the window (below the proactive budget).
    recent = [_soft_row(created_at=_now())]
    status, reason = DETECTOR._decide_soft(0.9, recent, None)
    assert status == "suppressed" and reason == "cooldown"


def test_soft_cooldown_elapsed_allows() -> None:
    old = _now() - timedelta(seconds=181)
    recent = [_soft_row(created_at=old)]
    status, reason = DETECTOR._decide_soft(0.9, recent, None)
    assert status == "detected" and reason is None


# ── detect() integration (§14.4 + exit: hard never suppressed) ───────


async def test_muted_suppresses_soft_but_not_hard_governance(fresh_db) -> None:
    rid = "u6-mute"
    sess = await _session(rid)
    async with db_module.SessionLocal() as s:
        row = await s.get(MediatorSessionRow, sess.id)
        row.muted = True
        await s.commit()
    facts = [_fact("waiting_permission", rid, seq=1, facts={"wait_id": "w1"})]
    facts += _high_soft_facts(rid)
    await _project(sess, rid, facts)
    rep = await DETECTOR.detect(sess.id, rid)
    hard = _by_kind(rep, "policy_requires_human_consent")
    assert hard.status == "detected" and hard.suppression_reason is None
    soft = _by_kind(rep, "soft_experience")
    assert soft.status == "suppressed" and soft.suppression_reason == "user_muted"


async def test_already_pending_suppresses_soft(fresh_db) -> None:
    rid = "u6-pending"
    sess = await _session(rid)
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=new_id("interaction_checkpoint"),
                session_id=sess.id,
                run_id=rid,
                trigger_kind="policy_requires_human_consent",
                trigger_signature="hard:seed",
                severity="critical",
                score=1.0,
                status="presented",
                active_generation=0,
                created_at=_now(),
            )
        )
        await s.commit()
    await _project(sess, rid, _high_soft_facts(rid))
    rep = await DETECTOR.detect(sess.id, rid)
    soft = _by_kind(rep, "soft_experience")
    assert soft.status == "suppressed" and soft.suppression_reason == "already_pending"


async def test_hard_governance_survives_mute_pending_and_budget(fresh_db) -> None:
    rid = "u6-hard-floor"
    sess = await _session(rid)
    async with db_module.SessionLocal() as s:
        row = await s.get(MediatorSessionRow, sess.id)
        row.muted = True
        s.add(
            InteractionCheckpointRow(
                id=new_id("interaction_checkpoint"),
                session_id=sess.id,
                run_id=rid,
                trigger_kind="policy_requires_human_consent",
                trigger_signature="hard:pending",
                severity="critical",
                score=1.0,
                status="presented",
                active_generation=0,
                created_at=_now(),
            )
        )
        for i in range(3):
            s.add(
                InteractionCheckpointRow(
                    id=new_id("interaction_checkpoint"),
                    session_id=sess.id,
                    run_id=rid,
                    trigger_kind="soft_experience",
                    trigger_signature=f"soft_experience:seed{i}",
                    severity="warning",
                    score=0.8,
                    status="detected",
                    active_generation=0,
                    created_at=_now(),
                )
            )
        await s.commit()
    await _project(sess, rid, [_fact("waiting_permission", rid, seq=1, facts={"wait_id": "w9"})])
    rep = await DETECTOR.detect(sess.id, rid)
    hard = _by_kind(rep, "policy_requires_human_consent")
    assert hard.status == "detected" and hard.suppression_reason is None