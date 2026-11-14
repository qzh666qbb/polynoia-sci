"""U7 Intervention lifecycle tests (§16, §22.6, §30 U7; kill point 8).

Freeze the U7 exit conditions:
* respond → authorized → queued in ONE transaction (fault injection rolls back
  the answer too); replay returns the SAME intervention (INV-14).
* Ambiguous target queues nothing — the user must select explicitly (§16.4);
  a non-member agent is default-denied by the agent_handoff release gate.
* delivery: exactly-once per agent, never cross-Branch (INV-15); injected rows
  commit an Envelope naming accepted_intervention_ids; acknowledge completes the
  two-phase receipt and only THEN is the card applied=True (已回答≠已应用).
* Fencing: stale lease / advanced deletion epoch → failed (re-confirm, never
  silent injection); terminal run / stale branch / TTL → expired.
* Restart recovery keeps durable queued rows, fails receipt-timeout injections,
  and NEVER auto-injects. The kill switch restores U6 semantics.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.release import DELETION_EPOCH
from polynoia.governance.types import ScopeType
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.guidance import GUIDANCE, build_guidance_request
from polynoia.mediation.intervention import (
    INTERVENTIONS,
    InterventionConflictError,
    render_guidance,
)
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    ConversationRow,
    GuidanceRequestRow,
    GuidanceResponseRow,
    InteractionCheckpointRow,
    InterventionRow,
    ReleaseDecisionRow,
    RuntimeBranchRow,
    RuntimeEventRow,
    RuntimeRunRow,
)

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


async def _seed_conv(conv: str = "c1", members: list[str] | None = None) -> None:
    """A real conversation so the agent_handoff gate sees membership roles."""
    async with db_module.SessionLocal() as s:
        s.add(
            ConversationRow(
                id=conv, title="u7", members=members if members is not None else ["orch", "w1"]
            )
        )
        await s.commit()


async def _live_run(conv: str = "c1", turn: str = "turn-root"):
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid, bid, wbid


async def _assist_session(rid: str, conv: str = "c1"):
    return await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist"
    )


async def _seed_checkpoint(sess, rid: str, *, branch_id: str | None = None) -> str:
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid,
                session_id=sess.id,
                run_id=rid,
                branch_id=branch_id,
                trigger_kind="policy_requires_human_consent",
                trigger_signature=f"policy_requires_human_consent:{cid}",
                severity="critical",
                score=1.0,
                rationale_codes=["policy_requires_human_consent"],
                status="detected",
                active_generation=0,
            )
        )
        await s.commit()
    return cid


async def _answered(conv: str = "c1", *, decision: str = "approve", members=None):
    """Full U6 path with a real conv: present → respond → queued intervention."""
    await _seed_conv(conv, members)
    rid, bid, wbid = await _live_run(conv)
    sess = await _assist_session(rid, conv)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": decision})
    return SimpleNamespace(rid=rid, bid=bid, wbid=wbid, sess=sess, cid=cid, pres=pres, res=res)


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


async def _iv(iid: str) -> InterventionRow:
    async with db_module.SessionLocal() as s:
        return await s.get(InterventionRow, iid)


async def _set_iv(iid: str, **fields) -> None:
    async with db_module.SessionLocal() as s:
        row = await s.get(InterventionRow, iid)
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


async def _set_run(rid: str, **fields) -> None:
    async with db_module.SessionLocal() as s:
        row = await s.get(RuntimeRunRow, rid)
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


async def _set_branch(bid: str, **fields) -> None:
    async with db_module.SessionLocal() as s:
        row = await s.get(RuntimeBranchRow, bid)
        for k, v in fields.items():
            setattr(row, k, v)
        await s.commit()


# ── pure rendering (§16.6) ─────────────────────────────────────────────


def test_render_guidance_decision_is_deterministic() -> None:
    req = GuidanceRequestRow(
        id="req", checkpoint_id="cp", question="是否覆盖现有产物？",
        options=[
            {"id": "create_new_version", "label": "另存新版本", "description": "保留现有产物"},
            {"id": "cancel", "label": "取消"},
        ],
    )
    resp = {
        "decision": "create_new_version",
        "free_text": "文件名加日期后缀",
        "constraints": ["preserve_existing_artifact"],
    }
    a = render_guidance(req, resp)
    assert a == render_guidance(req, resp)
    assert "另存新版本" in a and "保留现有产物" in a
    assert "文件名加日期后缀" in a
    assert "preserve_existing_artifact" in a
    assert "是否覆盖现有产物" in a


def test_render_guidance_free_text() -> None:
    req = GuidanceRequestRow(id="req", checkpoint_id="cp", question="怎么做？", options=[])
    text = render_guidance(req, {"free_text": "先备份再改", "constraints": []})
    assert "用户指示：先备份再改" in text


# ── queue on respond (§22.6 atomicity, INV-14) ─────────────────────────


async def test_respond_queues_intervention_atomically(fresh_db) -> None:
    ctx = await _answered()
    assert ctx.res.status == "answered" and ctx.res.applied is False
    assert ctx.res.intervention_id and ctx.res.injection_mode == "next_turn"
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "queued"
    assert iv.target_run_id == ctx.rid and iv.target_branch_id == ctx.wbid
    assert iv.target_agent_id == "w1"
    assert iv.response_id == ctx.res.response_id and iv.checkpoint_id == ctx.cid
    assert iv.guidance_text and iv.guidance_hash
    assert iv.release_decision_id  # the guide-permission decision is linked
    async with db_module.SessionLocal() as s:
        dec = await s.get(ReleaseDecisionRow, iv.release_decision_id)
        assert dec.channel == "agent_handoff" and dec.action == "allow"
    assert await _count_events("mediation.intervention_authorized") == 1
    assert await _count_events("mediation.intervention_queued") == 1
    assert await _count_events("guidance.responded") == 1


async def test_queue_fault_rolls_back_the_answer_too(fresh_db, monkeypatch) -> None:
    """§22.6: response + intervention + events share ONE transaction — a fault
    between the two commits must leave NO half-applied answer behind."""
    await _seed_conv()
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)

    real_emit = INTERVENTIONS._emit_status

    async def boom(session, iv, event_type, **kw):
        if event_type == "mediation.intervention_queued":
            raise RuntimeError("kill point: crash before queue commit")
        return await real_emit(session, iv, event_type, **kw)

    monkeypatch.setattr(INTERVENTIONS, "_emit_status", boom)
    with pytest.raises(RuntimeError, match="kill point"):
        await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    async with db_module.SessionLocal() as s:
        assert (await s.get(InteractionCheckpointRow, cid)).status == "presented"
        n_resp = await s.scalar(
            select(func.count(GuidanceResponseRow.id)).where(
                GuidanceResponseRow.request_id == pres.request_id
            )
        )
        n_iv = await s.scalar(select(func.count(InterventionRow.id)))
        assert n_resp == 0 and n_iv == 0
    assert await _count_events("guidance.responded") == 0


async def test_respond_replay_returns_same_intervention(fresh_db) -> None:
    await _seed_conv()
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    payload = {"decision": "approve"}
    a = await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response=payload, client_request_id="k1"
    )
    b = await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response=payload, client_request_id="k1"
    )
    assert b.already_responded is True
    assert b.intervention_id == a.intervention_id and a.intervention_id
    assert b.injection_mode == "next_turn"
    assert len(await INTERVENTIONS.list_for_response(a.response_id)) == 1
    assert await _count_events("mediation.intervention_queued") == 1


async def test_ambiguous_target_queues_nothing_then_explicit_targeting(fresh_db) -> None:
    await _seed_conv()
    rid, _bid, wbid = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)  # no branch → two live lanes
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    assert res.status == "answered" and res.intervention_id is None  # §16.4 never broadcast
    assert await INTERVENTIONS.list_for_response(res.response_id) == []
    iv = await INTERVENTIONS.queue_for_response(
        res.response_id, principal_id=HUMAN, target_branch_id=wbid
    )
    assert iv.status == "queued" and iv.target_branch_id == wbid
    again = await INTERVENTIONS.queue_for_response(
        res.response_id, principal_id=HUMAN, target_branch_id=wbid
    )
    assert again.id == iv.id  # INV-14: one injection per response+target+version
    assert len(await INTERVENTIONS.list_for_response(res.response_id)) == 1


async def test_explicit_target_foreign_branch_conflicts(fresh_db) -> None:
    ctx = await _answered()
    other_rid = await C.create_root_run(conv_id="c1", root_turn_id="t-other")
    other_bid = await C.create_branch(
        run_id=other_rid, conv_id="c1", agent_id="w1", lane_key="t-other"
    )
    with pytest.raises(InterventionConflictError, match="does not belong"):
        await INTERVENTIONS.queue_for_response(
            ctx.res.response_id, principal_id=HUMAN, target_branch_id=other_bid
        )
    with pytest.raises(PermissionError):
        await INTERVENTIONS.queue_for_response(
            ctx.res.response_id, principal_id="principal_agent_intruder", target_branch_id=ctx.wbid
        )


async def test_non_member_agent_is_gate_denied(fresh_db) -> None:
    ctx = await _answered(members=["orch"])  # w1 is NOT a member
    assert ctx.res.status == "answered"  # the answer still stands
    assert ctx.res.intervention_id is None
    assert await INTERVENTIONS.list_for_response(ctx.res.response_id) == []
    async with db_module.SessionLocal() as s:
        dec = await s.scalar(
            select(ReleaseDecisionRow).where(ReleaseDecisionRow.channel == "agent_handoff")
        )
        assert dec is not None and dec.action == "deny"  # audited default-deny
    assert await _count_events("mediation.intervention_queued") == 0


async def test_intervention_kill_switch_preserves_u6(fresh_db, monkeypatch) -> None:
    monkeypatch.setattr(settings, "mediator_intervention_enabled", False)
    ctx = await _answered()
    assert ctx.res.status == "answered" and ctx.res.applied is False
    assert ctx.res.intervention_id is None
    assert await _count_events("mediation.intervention_queued") == 0
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []


async def test_terminal_run_queues_nothing(fresh_db) -> None:
    await _seed_conv()
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid, blocking=False)
    await C.finish_attempt(turn_id="turn-root-w1", status="completed", end_commit_sha="b" * 40)
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    assert res.status == "answered" and res.intervention_id is None


# ── delivery + receipt (§16.3, INV-15, kill point 8) ───────────────────


async def test_deliver_injects_once_with_envelope(fresh_db) -> None:
    ctx = await _answered()
    # next_turn tolerates lifecycle CAS version bumps (§16.5 design decision):
    # identity + lease + deletion epoch fence the target, not strict version.
    await _set_run(ctx.rid, version=(await C.get_run(ctx.rid)).version + 1)
    iv0 = await _iv(ctx.res.intervention_id)
    out = await INTERVENTIONS.deliver_next_turn("c1", "w1", "turn-next")
    assert len(out) == 1
    assert out[0].intervention_id == ctx.res.intervention_id
    assert out[0].guidance_text == iv0.guidance_text
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "injected" and iv.target_turn_id == "turn-next"
    assert iv.injected_at is not None
    envs = await C.list_envelopes(ctx.wbid)
    injected = [e for e in envs if e.body["lineage"]["phase"] == "intervention_injected"]
    assert len(injected) == 1
    assert injected[0].body["execution"]["accepted_intervention_ids"] == [iv.id]
    assert await _count_events("mediation.intervention_injected") == 1
    # a second delivery finds nothing queued — 重复注入 0
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "turn-next-2") == []
    assert await _count_events("mediation.intervention_injected") == 1


async def test_delivery_never_crosses_agents(fresh_db) -> None:
    ctx = await _answered()
    assert await INTERVENTIONS.deliver_next_turn("c1", "orch", "t-o") == []
    assert await INTERVENTIONS.deliver_next_turn("c2", "w1", "t-x") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "queued"  # untouched — INV-15
    assert len(await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-ok")) == 1


async def test_acknowledge_completes_receipt_and_applies_card(fresh_db) -> None:
    ctx = await _answered()
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    assert card["answered"] is True and card["applied"] is False  # 已回答 ≠ 已应用
    assert card["receipt"] == "answered"
    await INTERVENTIONS.deliver_next_turn("c1", "w1", "turn-next")
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    assert card["applied"] is True and card["receipt"] == "applied"
    assert card["interventions"][0]["status"] == "injected"
    iid = ctx.res.intervention_id
    assert await INTERVENTIONS.acknowledge(iid, turn_id="wrong-turn") is False
    assert await INTERVENTIONS.acknowledge(iid, turn_id="turn-next") is True
    iv = await _iv(iid)
    assert iv.status == "acknowledged" and iv.acknowledged_at is not None
    assert await INTERVENTIONS.acknowledge(iid) is True  # idempotent
    assert await _count_events("mediation.intervention_acknowledged") == 1
    card = await GUIDANCE.get_checkpoint_card(ctx.cid)
    assert card["interventions"][0]["status"] == "acknowledged" and card["applied"] is True


async def test_concurrent_delivery_exactly_once(fresh_db) -> None:
    await _answered()
    a, b = await asyncio.gather(
        INTERVENTIONS.deliver_next_turn("c1", "w1", "t-a"),
        INTERVENTIONS.deliver_next_turn("c1", "w1", "t-b"),
    )
    assert len(a) + len(b) == 1
    assert await _count_events("mediation.intervention_injected") == 1


# ── fencing (§16.4-16.5) ───────────────────────────────────────────────


async def test_stale_lease_epoch_fails_never_injects(fresh_db) -> None:
    ctx = await _answered()
    await _set_run(ctx.rid, lease_epoch=99)
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "failed" and iv.failure_reason == "stale_lease_epoch"
    assert await _count_events("mediation.intervention_failed") == 1
    assert await _count_events("mediation.intervention_injected") == 0


async def test_advanced_deletion_epoch_requires_reconfirmation(fresh_db) -> None:
    ctx = await _answered()
    await DELETION_EPOCH.advance(ScopeType.CONVERSATION.value, "c1")
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "failed" and iv.failure_reason == "deletion_epoch_advanced"


async def test_ttl_expiry_is_terminal(fresh_db) -> None:
    ctx = await _answered()
    await _set_iv(ctx.res.intervention_id, expires_at=_now() - timedelta(seconds=1))
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "expired" and iv.failure_reason == "ttl_expired"


async def test_stale_branch_expires(fresh_db) -> None:
    ctx = await _answered()
    await _set_branch(ctx.wbid, status="merged")
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "expired" and iv.failure_reason == "branch_stale"


async def test_terminal_run_expires_queued(fresh_db) -> None:
    ctx = await _answered()
    await C.finish_attempt(turn_id="turn-root-w1", status="completed", end_commit_sha="b" * 40)
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    iv = await _iv(ctx.res.intervention_id)
    assert iv.status == "expired" and iv.failure_reason == "run_terminal"


async def test_strict_mode_requires_exact_version(fresh_db) -> None:
    """next_turn tolerates lifecycle CAS bumps; safe_point/pre_effect do not."""
    ctx = await _answered()
    iid = ctx.res.intervention_id
    await _set_iv(iid, injection_mode="safe_point")
    await _set_run(ctx.rid, version=(await C.get_run(ctx.rid)).version + 1)
    out = await INTERVENTIONS.recover()
    assert iid in out["failed"]
    iv = await _iv(iid)
    assert iv.failure_reason == "stale_runtime_version"


# ── withdrawal (§16.7) ─────────────────────────────────────────────────


async def test_cancel_only_before_injection(fresh_db) -> None:
    ctx = await _answered()
    iid = ctx.res.intervention_id
    with pytest.raises(PermissionError):
        await INTERVENTIONS.cancel(iid, principal_id="principal_agent_intruder")
    iv = await INTERVENTIONS.cancel(iid, principal_id=HUMAN)
    assert iv.status == "canceled"
    assert (await INTERVENTIONS.cancel(iid, principal_id=HUMAN)).status == "canceled"
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next") == []
    assert await _count_events("mediation.intervention_canceled") == 1


async def test_cancel_after_injection_conflicts(fresh_db) -> None:
    ctx = await _answered()
    await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next")
    with pytest.raises(InterventionConflictError, match="only queued"):
        await INTERVENTIONS.cancel(ctx.res.intervention_id, principal_id=HUMAN)


# ── restart recovery (§23.4, kill point 8) ─────────────────────────────


async def test_recover_keeps_queued_and_never_injects(fresh_db) -> None:
    ctx = await _answered()
    out = await INTERVENTIONS.recover()
    assert out["kept_queued"] == [ctx.res.intervention_id]
    assert (await _iv(ctx.res.intervention_id)).status == "queued"
    assert await _count_events("mediation.intervention_injected") == 0
    # the durable row still delivers after the restart
    assert len(await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-after-restart")) == 1


async def test_recover_receipt_timeout_fails_stale_injection(fresh_db) -> None:
    ctx = await _answered()
    iid = ctx.res.intervention_id
    await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-next")
    out = await INTERVENTIONS.recover()
    assert out["kept_injected"] == [iid]  # recent → a live worker may still ack
    await _set_iv(iid, injected_at=_now() - timedelta(seconds=700))
    out = await INTERVENTIONS.recover()
    assert out["failed"] == [iid]
    iv = await _iv(iid)
    assert iv.status == "failed" and iv.failure_reason == "receipt_timeout"
    # failed never auto-retries
    assert await INTERVENTIONS.deliver_next_turn("c1", "w1", "t-again") == []


async def test_recover_fails_queued_on_advanced_epoch(fresh_db) -> None:
    ctx = await _answered()
    await DELETION_EPOCH.advance(ScopeType.CONVERSATION.value, "c1")
    out = await INTERVENTIONS.recover()
    assert out["failed"] == [ctx.res.intervention_id]
    assert (await _iv(ctx.res.intervention_id)).failure_reason == "deletion_epoch_advanced"


# ── cross-scope hard rule (§14.2, grounded signal) ─────────────────────


async def test_permission_error_projects_cross_scope_checkpoint(fresh_db) -> None:
    from polynoia.governance.types import Role
    from polynoia.mediation.adapter import _risk_tags

    tags = _risk_tags("tool_failed", {"error_code": "PermissionError"})
    assert "cross_scope" in tags  # grounded in the recorded error code
    await _seed_conv()
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    fact = TraceFact(
        kind="tool_failed", run_id=rid, conv_id="c1", branch_id=wbid,
        turn_id="turn-root-w1", actor_id=None, phase="executing", status=None,
        summary="tool_failed", facts={"error_code": "PermissionError", "effect_id": "eff_x"},
        source_refs=[{"type": "runtime_event", "id": "evt_x", "digest": "sha256:" + "0" * 64}],
        risk_tags=tags, confidence=1.0, occurred_at="2026-11-13T00:00:00Z", runtime_seq=1,
    )
    await PROJECTOR.project(
        sess.id, [fact], run_id=rid, branch_id=wbid,
        roles=[Role(principal_id=HUMAN, scope_type=ScopeType.CONVERSATION, scope_id="c1", role="owner")],
        requested_level=LEVEL_GOVERNED_DETAIL,
    )
    report = await DETECTOR.detect(sess.id, rid, branch_id=wbid)
    cp = next(c for c in report.checkpoints if c.trigger_kind == "cross_scope_access_request")
    assert cp.severity == "critical"
    async with db_module.SessionLocal() as s:
        row = await s.get(InteractionCheckpointRow, cp.checkpoint_id)
        req = build_guidance_request(row, expires_at=_now() + timedelta(hours=1))
    assert req["response_kind"] == "confirm"
    assert req["recommended_option"] == "deny"
    assert {o["id"] for o in req["options"]} == {"deny", "review"}