"""U6-b checkpoint presentation + GuidanceResponse lifecycle tests (§15.4-15.5,
§16, §17.2, §19.2, §21.5, §30 U6).

Freeze the U6-b exit conditions:
* A detected checkpoint presents only in an assist session, passes the Output
  ReleaseGate, generates a deterministic GuidanceRequest and (when it requires a
  decision) maps a blocking RuntimeWaitState(wait_kind=mediator_checkpoint).
* An informational checkpoint only prompts — NO WaitState, the Run never blocks
  (§19.2). Presentation is idempotent; the kill switch no-ops.
* Suppression: run_terminal / branch_stale / already_pending (non-critical) /
  policy_denied. A critical governance gate is never budget-suppressed.
* An authenticated GuidanceResponse is idempotent by client_request_id (same key +
  same payload → first result; same key + different content → 409), normalized
  (§16.2), resolves the wait and moves presented → answered.
* 已回答 ≠ 已应用: a response NEVER marks guidance applied (§16.3, §21.5).
* dismiss / snooze / lazy-expiry are durable terminal transitions.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation import guidance as g
from polynoia.mediation.adapter import TraceFact
from polynoia.mediation.checkpoint import DETECTOR
from polynoia.mediation.guidance import (
    GUIDANCE,
    GuidanceConflictError,
    GuidancePermissionError,
    build_guidance_request,
    normalize_response,
)
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.runtime.events import new_id
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    GuidanceRequestRow,
    GuidanceResponseRow,
    InteractionCheckpointRow,
    MediatorUtteranceRow,
    RuntimeEventRow,
    RuntimeRunRow,
    RuntimeWaitStateRow,
)

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(
            principal_id=HUMAN,
            scope_type=ScopeType.CONVERSATION,
            scope_id=conv,
            role="owner",
        )
    ]


async def _live_run(conv: str = "c1", turn: str = "turn-root"):
    """A non-terminal Run (status=running) so a blocking wait can move it waiting."""
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid, bid, wbid


async def _assist_session(rid: str, conv: str = "c1", **kw):
    return await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode="assist", **kw
    )


async def _seed_checkpoint(
    sess,
    rid: str,
    *,
    kind: str = "policy_requires_human_consent",
    severity: str = "critical",
    branch_id: str | None = None,
    status: str = "detected",
) -> str:
    cid = new_id("interaction_checkpoint")
    async with db_module.SessionLocal() as s:
        s.add(
            InteractionCheckpointRow(
                id=cid,
                session_id=sess.id,
                run_id=rid,
                branch_id=branch_id,
                trigger_kind=kind,
                trigger_signature=f"{kind}:{cid}",
                severity=severity,
                score=1.0 if severity == "critical" else 0.8,
                rationale_codes=[kind],
                status=status,
                active_generation=0,
            )
        )
        await s.commit()
    return cid


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


async def _checkpoint(cid: str) -> InteractionCheckpointRow:
    async with db_module.SessionLocal() as s:
        return await s.get(InteractionCheckpointRow, cid)


async def _run_status(rid: str) -> str:
    async with db_module.SessionLocal() as s:
        row = await s.get(RuntimeRunRow, rid)
        return row.status


async def _wait_for(cid: str) -> RuntimeWaitStateRow | None:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(RuntimeWaitStateRow).where(
                RuntimeWaitStateRow.source_object_type == "interaction_checkpoint",
                RuntimeWaitStateRow.source_object_id == cid,
            )
        )


# ── pure helpers (§14.5 / §16.2) ───────────────────────────────────────


def test_build_request_is_deterministic_and_grounded() -> None:
    cp = InteractionCheckpointRow(
        id="cp", run_id="r", trigger_kind="deletion_or_overwrite_without_recovery_path",
        severity="critical", branch_id="b1",
    )
    exp = _now() + timedelta(hours=1)
    a = build_guidance_request(cp, expires_at=exp)
    b = build_guidance_request(cp, expires_at=exp)
    assert a == b
    assert a["response_kind"] == "single"
    assert 2 <= len(a["options"]) <= 3
    assert a["recommended_option"] == "create_new_version"
    assert "b1" in a["situation_summary"]  # target branch surfaced (§14.5)
    assert a["consequence_summary"]  # explicit default behavior


def test_build_request_unknown_trigger_falls_back_to_free_text() -> None:
    cp = InteractionCheckpointRow(id="cp", run_id="r", trigger_kind="mystery", severity="info")
    req = build_guidance_request(cp, expires_at=_now())
    assert req["response_kind"] == "free_text"
    assert req["options"] == []


def test_normalize_single_and_free_text() -> None:
    opts = [{"id": "create_new_version"}, {"id": "cancel"}]
    norm = normalize_response(
        {"decision": "create_new_version", "constraints": ["preserve_existing_artifact"],
         "free_text": "别覆盖，另存一份就行。"},
        response_kind="single", options=opts,
    )
    assert norm["decision"] == "create_new_version"
    assert norm["constraints"] == ["preserve_existing_artifact"]
    ft = normalize_response({"free_text": "另存一份"}, response_kind="free_text", options=[])
    assert ft == {"free_text": "另存一份", "constraints": []}


def test_normalize_rejects_invalid() -> None:
    opts = [{"id": "approve"}, {"id": "deny"}]
    with pytest.raises(ValueError):
        normalize_response({"decision": "nope"}, response_kind="confirm", options=opts)
    with pytest.raises(ValueError):
        normalize_response({"free_text": "  "}, response_kind="free_text", options=[])
    with pytest.raises(ValueError):
        normalize_response("not-an-object", response_kind="single", options=opts)


# ── presentation (§15.5, §17, §19.2) ───────────────────────────────────


async def test_present_critical_blocks_and_gates(fresh_db) -> None:
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    res = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert res.status == "presented" and res.blocking is True
    assert res.release_action == "allow"
    assert res.request_id and res.wait_id and res.utterance_id
    cp = await _checkpoint(cid)
    assert cp.status == "presented" and cp.presented_at is not None
    assert await _run_status(rid) == "waiting"  # blocking moved the Run to waiting
    wait = await _wait_for(cid)
    assert wait.wait_kind == "mediator_checkpoint" and wait.status == "pending"
    assert wait.branch_id == wbid
    # the user-visible prompt is a gated checkpoint_prompt utterance
    async with db_module.SessionLocal() as s:
        utt = await s.get(MediatorUtteranceRow, res.utterance_id)
        assert utt.kind == "checkpoint_prompt" and utt.release_action == "allow"
        req = await s.get(GuidanceRequestRow, res.request_id)
        assert req.checkpoint_id == cid and req.required is True
    assert await _count_events("mediation.checkpoint_presented") == 1
    assert await _count_events("guidance.requested") == 1
    assert await _count_events("release.allowed") == 1


async def test_present_informational_does_not_block(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, kind="soft_experience", severity="info")
    res = await GUIDANCE.present_checkpoint(sess.id, cid, blocking=False)
    assert res.status == "presented" and res.blocking is False
    assert res.wait_id is None  # §19.2 仅提示不阻塞
    assert await _wait_for(cid) is None
    assert await _run_status(rid) == "running"  # Run never blocked


async def test_present_requires_assist_mode(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="shadow")
    cid = await _seed_checkpoint(sess, rid)
    with pytest.raises(ValueError, match="assist"):
        await GUIDANCE.present_checkpoint(sess.id, cid)


async def test_present_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    monkeypatch.setattr(settings, "mediator_checkpoint_enabled", False)
    assert await GUIDANCE.present_checkpoint(sess.id, cid) is None
    assert (await _checkpoint(cid)).status == "detected"  # untouched
    assert await _count_events("mediation.checkpoint_presented") == 0


async def test_present_is_idempotent(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    first = await GUIDANCE.present_checkpoint(sess.id, cid)
    second = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert second.already_presented is True
    assert second.request_id == first.request_id and second.wait_id == first.wait_id
    assert await _count_events("mediation.checkpoint_presented") == 1
    assert await _count_events("guidance.requested") == 1
    async with db_module.SessionLocal() as s:
        n = await s.scalar(
            select(func.count(GuidanceRequestRow.id)).where(
                GuidanceRequestRow.checkpoint_id == cid
            )
        )
        assert n == 1


async def test_present_run_terminal_suppressed(fresh_db) -> None:
    rid, _, wbid = await _live_run()
    await C.finish_attempt(turn_id="turn-root-w1", status="completed", end_commit_sha="b" * 40)
    assert await _run_status(rid) in {"completed", "failed"}
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    res = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert res.status == "suppressed" and res.suppression_reason == "run_terminal"
    assert res.request_id is None and res.wait_id is None
    assert (await _checkpoint(cid)).status == "suppressed"


async def test_present_branch_stale_suppressed(fresh_db) -> None:
    rid, _, wbid = await _live_run()
    async with db_module.SessionLocal() as s:
        from polynoia.storage.models import RuntimeBranchRow

        br = await s.get(RuntimeBranchRow, wbid)
        br.status = "merged"
        await s.commit()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, branch_id=wbid)
    res = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert res.status == "suppressed" and res.suppression_reason == "branch_stale"


async def test_present_already_pending_suppresses_soft_not_critical(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    first = await _seed_checkpoint(sess, rid)  # critical, blocking
    await GUIDANCE.present_checkpoint(sess.id, first)
    # a second ordinary checkpoint waits its turn (§14.4 max_pending=1)
    soft = await _seed_checkpoint(sess, rid, kind="soft_experience", severity="warning")
    res = await GUIDANCE.present_checkpoint(sess.id, soft, blocking=False)
    assert res.status == "suppressed" and res.suppression_reason == "already_pending"
    # a second critical governance gate is NOT budget-suppressed
    crit = await _seed_checkpoint(sess, rid, kind="irreversible_effect_without_approval")
    res2 = await GUIDANCE.present_checkpoint(sess.id, crit)
    assert res2.status == "presented"


async def test_present_policy_denied_suppressed(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)

    async def _deny(**kwargs):
        return SimpleNamespace(released=False, action="deny", redacted_content=None)

    monkeypatch.setattr(g.RELEASE_GATE, "evaluate", _deny)
    res = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert res.status == "suppressed" and res.suppression_reason == "policy_denied"
    assert res.request_id is None and res.wait_id is None and res.utterance_id is None
    assert await _count_events("mediation.checkpoint_presented") == 0  # never shown
    assert await _run_status(rid) == "running"  # never blocked


# ── respond (§16.1-16.2, §23.6, answered ≠ applied) ────────────────────


async def test_respond_answers_resolves_wait_and_never_applies(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    assert await _run_status(rid) == "waiting"
    res = await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response={"decision": "approve"}
    )
    assert res.status == "answered"
    assert res.applied is False  # 已回答 ≠ 已应用 (§16.3, §21.5)
    assert res.response["decision"] == "approve"
    assert (await _checkpoint(cid)).status == "answered"
    assert await _run_status(rid) == "running"  # wait resolved → Run resumed
    wait = await _wait_for(cid)
    assert wait.status == "answered" and wait.response["decision"] == "approve"
    assert await _count_events("guidance.responded") == 1
    assert await _count_events("mediation.checkpoint_resolved") == 1
    # U6 never queues an Intervention (that is U7)
    assert await _count_events("mediation.intervention_queued") == 0
    async with db_module.SessionLocal() as s:
        row = await s.get(GuidanceResponseRow, res.response_id)
        assert row.status == "accepted" and row.principal_id == HUMAN


async def test_respond_idempotent_same_key_same_payload(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    payload = {"decision": "approve"}
    first = await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response=payload, client_request_id="k1"
    )
    again = await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response=payload, client_request_id="k1"
    )
    assert again.already_responded is True
    assert again.response_id == first.response_id
    assert await _count_events("guidance.responded") == 1
    async with db_module.SessionLocal() as s:
        n = await s.scalar(
            select(func.count(GuidanceResponseRow.id)).where(
                GuidanceResponseRow.request_id == pres.request_id
            )
        )
        assert n == 1


async def test_respond_same_key_different_payload_conflicts(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    await GUIDANCE.respond(
        pres.request_id, principal_id=HUMAN, response={"decision": "approve"}, client_request_id="k1"
    )
    with pytest.raises(GuidanceConflictError):
        await GUIDANCE.respond(
            pres.request_id, principal_id=HUMAN, response={"decision": "deny"}, client_request_id="k1"
        )


async def test_respond_reanswer_conflicts(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    with pytest.raises(GuidanceConflictError):
        await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "deny"})


async def test_respond_wrong_principal_rejected(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    with pytest.raises(GuidancePermissionError):
        await GUIDANCE.respond(
            pres.request_id, principal_id="principal_agent_intruder", response={"decision": "approve"}
        )
    assert (await _checkpoint(cid)).status == "presented"  # unchanged


async def test_respond_invalid_option_rejected(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    with pytest.raises(ValueError):
        await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "bogus"})
    assert (await _checkpoint(cid)).status == "presented"


async def test_respond_non_blocking_has_no_wait(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, kind="soft_experience", severity="info")
    pres = await GUIDANCE.present_checkpoint(sess.id, cid, blocking=False)
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "continue"})
    assert res.status == "answered" and res.wait_id is None
    assert (await _checkpoint(cid)).status == "answered"
    assert await _run_status(rid) == "running"


async def test_respond_lazy_expiry_is_terminal(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    past = _now() - timedelta(seconds=5)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid, expires_at=past)
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    assert res.status == "expired" and res.response_id is None
    assert (await _checkpoint(cid)).status == "expired"
    assert (await _wait_for(cid)).status == "expired"


async def test_respond_stale_deletion_epoch_conflicts(fresh_db) -> None:
    from polynoia.governance.release import DELETION_EPOCH

    rid, _, _ = await _live_run()
    sess = await _assist_session(rid, deletion_epoch_snapshot_id="0")
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    await DELETION_EPOCH.advance(ScopeType.CONVERSATION.value, "c1")
    with pytest.raises(GuidanceConflictError, match="stale"):
        await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    assert (await _checkpoint(cid)).status == "presented"  # not answered


# ── dismiss / snooze (§17.2, §21.4) ────────────────────────────────────


async def test_dismiss_resolves_wait(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    await GUIDANCE.present_checkpoint(sess.id, cid)
    out = await GUIDANCE.dismiss(cid, principal_id=HUMAN)
    assert out.status == "dismissed"
    assert (await _checkpoint(cid)).status == "dismissed"
    assert (await _wait_for(cid)).status == "dismissed"
    # only an *answer* resumes the Run (§11.4 / U3); a dismiss resolves the wait
    # but never auto-proceeds without guidance.
    assert await _run_status(rid) == "waiting"
    again = await GUIDANCE.dismiss(cid, principal_id=HUMAN)
    assert again.already_resolved is True


async def test_snooze_dismisses_and_dedups_signature(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid, kind="soft_experience", severity="warning")
    await GUIDANCE.present_checkpoint(sess.id, cid, blocking=False)
    out = await GUIDANCE.snooze(cid, principal_id=HUMAN)
    assert out.status == "dismissed"
    cp = await _checkpoint(cid)
    assert cp.status == "dismissed" and cp.resolved_at is not None
    # the detector's same_signature_cooldown (§14.4) now suppresses a re-ask
    async with db_module.SessionLocal() as s:
        resolved = await s.get(InteractionCheckpointRow, cid)
        assert (_now() - resolved.resolved_at).total_seconds() < 600


async def test_dismiss_answered_conflicts(fresh_db) -> None:
    rid, _, _ = await _live_run()
    sess = await _assist_session(rid)
    cid = await _seed_checkpoint(sess, rid)
    pres = await GUIDANCE.present_checkpoint(sess.id, cid)
    await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    with pytest.raises(GuidanceConflictError):
        await GUIDANCE.dismiss(cid, principal_id=HUMAN)


# ── end-to-end: detect → present → respond ─────────────────────────────


async def test_detect_present_respond_end_to_end(fresh_db) -> None:
    rid, _, wbid = await _live_run()
    sess = await _assist_session(rid)
    fact = TraceFact(
        kind="waiting_permission", run_id=rid, conv_id="c1", branch_id=wbid,
        turn_id="turn-root-w1", actor_id=None, phase="executing", status=None,
        summary="waiting_permission", facts={"wait_id": "w-perm"},
        source_refs=[{"type": "runtime_event", "id": "evt_001", "digest": "sha256:" + "0" * 64}],
        risk_tags=[], confidence=1.0, occurred_at="2026-11-13T00:00:00Z", runtime_seq=1,
    )
    await PROJECTOR.project(
        sess.id, [fact], run_id=rid, branch_id=wbid,
        roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL,
    )
    report = await DETECTOR.detect(sess.id, rid, branch_id=wbid)
    hard = next(c for c in report.checkpoints if c.trigger_kind == "policy_requires_human_consent")
    assert hard.status == "detected" and hard.severity == "critical"
    pres = await GUIDANCE.present_checkpoint(sess.id, hard.checkpoint_id)
    assert pres.status == "presented" and pres.blocking is True
    res = await GUIDANCE.respond(pres.request_id, principal_id=HUMAN, response={"decision": "approve"})
    assert res.status == "answered" and res.applied is False
    assert (await _checkpoint(hard.checkpoint_id)).status == "answered"
    assert await _run_status(rid) == "running"