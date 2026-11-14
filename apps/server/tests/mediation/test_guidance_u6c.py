"""U6-c restart recovery + checkpoint card + suppression annotation tests
(§14.4, §16.3, §21.4-21.7, §23.4, §30 U6).

Freeze the U6-c exit conditions:
* pending checkpoint 重启恢复: a presented card whose Run reached a terminal state
  (or whose TTL elapsed, or whose Run vanished) is expired on recovery — its durable
  wait resolved ``expired`` — while a still-valid card is kept. Recovery is
  idempotent, scoped, and NEVER resumes a Run on its own.
* 已回答 ≠ 已应用: the checkpoint card surfaces ``answered`` from the checkpoint
  state but ``applied`` is ALWAYS False (applying guidance is a U7 Intervention).
* checkpoint precision / critical recall 标注: under mute / pending / fatigue /
  signature-dedup pressure, hard-governance recall stays 1.0 (never suppressed),
  soft suppression precision and the duplicate-prompt rate meet the §33.3 gates.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation.eval import U6_THRESHOLDS, evaluate_u6_policy
from polynoia.mediation.guidance import GUIDANCE
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.runtime.wait_states import RUN_TERMINAL
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    InteractionCheckpointRow,
    RuntimeEventRow,
    RuntimeRunRow,
    RuntimeWaitStateRow,
)

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _member_roles(conv: str) -> list[Role]:
    return [
        Role(principal_id=HUMAN, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")
    ]


async def _live_run(conv: str, turn: str = "turn-root"):
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid, wbid


async def _assist(rid: str, conv: str):
    return await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
    )


async def _seed_checkpoint(
    sess, rid: str, *, status: str = "detected", expires_at: datetime | None = None
) -> str:
    cid = new_id("interaction_checkpoint")
    now = _now()
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=rid,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical", score=1.0, status=status, active_generation=0,
                created_at=now, presented_at=now if status == "presented" else None,
                expires_at=expires_at,
            )
        )
        await s.commit()
    return cid


async def _set_run_status(rid: str, status: str) -> None:
    async with db_module.SessionLocal() as s:
        row = await s.get(RuntimeRunRow, rid)
        row.status = status
        await s.commit()


async def _checkpoint(cid: str) -> InteractionCheckpointRow:
    async with db_module.SessionLocal() as s:
        return await s.get(InteractionCheckpointRow, cid)


async def _run_status(rid: str) -> str:
    async with db_module.SessionLocal() as s:
        return (await s.get(RuntimeRunRow, rid)).status


async def _wait_for(cid: str) -> RuntimeWaitStateRow | None:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(RuntimeWaitStateRow).where(
                RuntimeWaitStateRow.source_object_type == "interaction_checkpoint",
                RuntimeWaitStateRow.source_object_id == cid,
            )
        )


async def _resolved_events(reason: str) -> int:
    async with db_module.SessionLocal() as s:
        rows = (
            await s.scalars(
                select(RuntimeEventRow).where(
                    RuntimeEventRow.event_type == "mediation.checkpoint_resolved"
                )
            )
        ).all()
    return sum(1 for r in rows if (r.payload or {}).get("reason") == reason)


# ── restart recovery (§21.7, §23.4) ────────────────────────────────────


async def test_recover_keeps_valid_presented(fresh_db) -> None:
    rid, _ = await _live_run("c-keep")
    sess = await _assist(rid, "c-keep")
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert pres.status == "presented" and pres.wait_id
    out = await GUIDANCE.recover_pending(run_id=rid)
    assert out == {"expired": [], "kept": [cid]}
    assert (await _checkpoint(cid)).status == "presented"
    assert (await _wait_for(cid)).status == "pending"


async def test_recover_expires_terminal_run_and_never_resumes(fresh_db) -> None:
    rid, _ = await _live_run("c-term")
    sess = await _assist(rid, "c-term")
    cid = await _seed_checkpoint(sess, rid)
    await GUIDANCE.present_checkpoint(sess.id, cid)
    assert await _run_status(rid) == "waiting"
    # the Run reaches a terminal state while the card is still pending
    await _set_run_status(rid, "completed")
    out = await GUIDANCE.recover_pending(run_id=rid)
    assert out == {"expired": [cid], "kept": []}
    assert (await _checkpoint(cid)).status == "expired"
    assert (await _wait_for(cid)).status == "expired"
    assert await _run_status(rid) == "completed"  # recovery never resumes a Run
    assert await _resolved_events("restart_recovery") == 1


async def test_recover_expires_elapsed_ttl(fresh_db) -> None:
    rid, _ = await _live_run("c-ttl")
    sess = await _assist(rid, "c-ttl")
    cid = await _seed_checkpoint(sess, rid)
    await GUIDANCE.present_checkpoint(sess.id, cid)
    async with db_module.SessionLocal() as s:
        row = await s.get(InteractionCheckpointRow, cid)
        row.expires_at = _now() - timedelta(seconds=1)
        await s.commit()
    out = await GUIDANCE.recover_pending(run_id=rid)
    assert out == {"expired": [cid], "kept": []}
    assert (await _checkpoint(cid)).status == "expired"
    assert (await _wait_for(cid)).status == "expired"
    assert await _run_status(rid) == "waiting"  # live Run untouched, only the stale card


async def test_recover_expires_missing_run(fresh_db) -> None:
    rid, _ = await _live_run("c-ghost")
    sess = await _assist(rid, "c-ghost")
    # a presented card whose Run row no longer exists (purged / never recorded)
    cid = await _seed_checkpoint(sess, "ghost-run", status="presented")
    out = await GUIDANCE.recover_pending(run_id="ghost-run")
    assert out == {"expired": [cid], "kept": []}
    assert (await _checkpoint(cid)).status == "expired"


async def test_recover_idempotent(fresh_db) -> None:
    rid, _ = await _live_run("c-idem")
    sess = await _assist(rid, "c-idem")
    cid = await _seed_checkpoint(sess, rid)
    await GUIDANCE.present_checkpoint(sess.id, cid)
    await _set_run_status(rid, "failed")
    first = await GUIDANCE.recover_pending(run_id=rid)
    assert first == {"expired": [cid], "kept": []}
    second = await GUIDANCE.recover_pending(run_id=rid)
    assert second == {"expired": [], "kept": []}  # nothing presented left
    assert await _resolved_events("restart_recovery") == 1  # not re-emitted


async def test_recover_scoped_by_run(fresh_db) -> None:
    rid_a, _ = await _live_run("c-a", turn="t-a")
    rid_b, _ = await _live_run("c-b", turn="t-b")
    sess_a = await _assist(rid_a, "c-a")
    sess_b = await _assist(rid_b, "c-b")
    cid_a = await _seed_checkpoint(sess_a, rid_a)
    cid_b = await _seed_checkpoint(sess_b, rid_b)
    await GUIDANCE.present_checkpoint(sess_a.id, cid_a)
    await GUIDANCE.present_checkpoint(sess_b.id, cid_b)
    await _set_run_status(rid_a, "cancelled")
    scoped = await GUIDANCE.recover_pending(run_id=rid_a)
    assert scoped == {"expired": [cid_a], "kept": []}
    assert (await _checkpoint(cid_b)).status == "presented"  # B untouched
    everything = await GUIDANCE.recover_pending()
    assert everything == {"expired": [], "kept": [cid_b]}


async def test_recover_terminal_set_matches_runtime(fresh_db) -> None:
    # guard: the recovery staleness test uses the same terminal set as the Runtime
    assert "completed" in RUN_TERMINAL and "waiting" not in RUN_TERMINAL


# ── checkpoint card: 已回答 ≠ 已应用 (§16.3, §21.4-21.5) ────────────────


async def test_card_presented_critical_has_request_and_wait(fresh_db) -> None:
    rid, _ = await _live_run("c-card")
    sess = await _assist(rid, "c-card")
    cid = await _seed_checkpoint(sess, rid)
    await GUIDANCE.present_checkpoint(sess.id, cid)
    card = await GUIDANCE.get_checkpoint_card(cid)
    assert card["status"] == "presented"
    assert card["answered"] is False and card["applied"] is False
    assert card["request"]["response_kind"] == "confirm"
    assert card["request"]["options"]
    assert card["wait"]["wait_kind"] == "mediator_checkpoint"
    assert card["checkpoint"]["id"] == cid


async def test_card_answered_is_not_applied(fresh_db) -> None:
    rid, _ = await _live_run("c-ans")
    sess = await _assist(rid, "c-ans")
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    card = await GUIDANCE.get_checkpoint_card(cid)
    assert card["status"] == "answered"
    assert card["answered"] is True
    assert card["applied"] is False  # §16.3: applying guidance is a U7 Intervention
    assert card["receipt"] == "answered"


async def test_card_informational_has_no_wait(fresh_db) -> None:
    rid, _ = await _live_run("c-info")
    sess = await _assist(rid, "c-info")
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid, session_id=sess.id, run_id=rid, trigger_kind="soft_experience",
                trigger_signature=f"soft_experience:{cid}", severity="info", score=0.5,
                status="detected", active_generation=0, created_at=_now(),
            )
        )
        await s.commit()
    await GUIDANCE.present_checkpoint(sess.id, cid, blocking=False)
    card = await GUIDANCE.get_checkpoint_card(cid)
    assert card["wait"] is None
    assert card["answered"] is False and card["applied"] is False


async def test_card_unknown_returns_none(fresh_db) -> None:
    assert await GUIDANCE.get_checkpoint_card("does-not-exist") is None


# ── suppression annotation: precision / critical recall (§14.4, §33.3) ──


async def test_u6_policy_gates_met(fresh_db) -> None:
    report = await evaluate_u6_policy()
    assert report.all_met is True
    assert report.critical_recall == 1.0
    assert report.hard_suppressed_count == 0
    assert report.duplicate_prompt_rate <= U6_THRESHOLDS["duplicate_prompt_rate"]
    assert report.soft_suppression_precision >= U6_THRESHOLDS["soft_suppression_precision"]
    assert all(report.thresholds_met.values())
    assert report.provenance["live_llm"] is False


async def test_u6_policy_hard_recall_per_scenario(fresh_db) -> None:
    report = await evaluate_u6_policy()
    assert len(report.scenarios) == 5
    for s in report.scenarios:
        assert s.hard_detected == s.hard_expected  # every hard gate fires
        assert s.hard_suppressed == frozenset()  # never budget-suppressed
        assert s.duplicates == 0  # signature dedup on replay


async def test_u6_policy_suppression_reasons(fresh_db) -> None:
    report = await evaluate_u6_policy()
    counts = report.suppression_counts
    # the reachable end-to-end suppression reasons (budget_exhausted is dominated
    # by fatigue under the U4 whitelist; covered by a pure _decide_soft unit test)
    assert counts.get("user_muted") == 1
    assert counts.get("already_pending") == 1
    assert counts.get("duplicate_signature") == 1
    assert counts.get("below_threshold") == 1  # fatigue scenario
    allowed = next(s for s in report.scenarios if s.scenario == "allowed")
    assert allowed.soft_status == "detected" and allowed.soft_suppression_reason is None


async def test_u6_policy_metrics_are_deterministic(fresh_db) -> None:
    report = await evaluate_u6_policy()
    # fixed by construction: a fresh corpus always yields these exact metrics
    assert report.as_dict()["metrics"] == {
        "critical_recall": 1.0,
        "duplicate_prompt_rate": 0.0,
        "soft_suppression_precision": 1.0,
        "hard_suppressed_count": 0,
    }
    assert report.suppression_counts == {
        "user_muted": 1, "already_pending": 1, "below_threshold": 1, "duplicate_signature": 1,
    }


async def test_u6_policy_no_duplicate_checkpoint_rows(fresh_db) -> None:
    await evaluate_u6_policy()
    async with db_module.SessionLocal() as s:
        rows = await s.scalar(select(func.count(InteractionCheckpointRow.id)))
        uniq = await s.scalar(
            select(func.count(func.distinct(InteractionCheckpointRow.trigger_signature)))
        )
    assert rows == uniq  # replay never duplicated a signature (§14.4)