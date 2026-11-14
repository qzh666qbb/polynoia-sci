"""U8-b observe-mode progress answering tests (§15.2-15.5, §17, §30 U8).

Freeze the U8-b exit conditions:
* An observe (or assist) session with observe enabled releases a grounded answer
  ONLY through the Output ReleaseGate on the mediator_utterance channel (§17):
  allow/redact → user-visible; deny → recorded for audit but nothing returned.
* A shadow session, or observe disabled, records release_action=shadow and NEVER
  returns content (U4 semantics intact, §15.5).
* Every claim cites TraceFrames at or before the bundle cursor; no evidence → the
  explicit "unknown", never a guess (INV-16). Replay is idempotent.
* observe carries progress Q&A only — it never presents a checkpoint or blocks a Run.
"""

from __future__ import annotations

from types import SimpleNamespace

from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.release import RELEASE_GATE
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation import observe
from polynoia.mediation.answer import UNKNOWN_ANSWER
from polynoia.mediation.composer import ComposedAnswer
from polynoia.mediation.observe import OBSERVE
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import (
    InteractionCheckpointRow,
    MediatorUtteranceRow,
    RuntimeEventRow,
    RuntimeWaitStateRow,
)

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(principal_id=HUMAN, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")
    ]


async def _run(conv: str = "c1", turn: str = "turn-root"):
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    await C.finish_attempt(turn_id=wturn, status="completed", end_commit_sha="b" * 40)
    return rid, bid, wbid


async def _session(rid: str, conv: str = "c1", mode: str = "observe"):
    return await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode=mode
    )


async def _project(sess, rid: str) -> None:
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(), requested_level=LEVEL_GOVERNED_DETAIL
    )


async def _count_events(event_type: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(RuntimeEventRow.id)).where(RuntimeEventRow.event_type == event_type)
        )


# ── gate-released observe answer ───────────────────────────────────────


async def test_observe_session_releases_grounded_answer(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    ans = await OBSERVE.answer(sess.id, rid, question="how far along?")
    assert ans is not None
    assert ans.released is True
    assert ans.release_action == "allow"
    assert ans.status == "released"
    assert ans.content and ans.content != UNKNOWN_ANSWER
    assert ans.claims and ans.coverage == 1.0 and ans.unsupported == 0
    assert ans.live_llm is False  # deterministic by default
    assert ans.model_id == "deterministic-shadow"
    # the persisted utterance is user-visible (allow), bound to frozen evidence
    row = await OBSERVE.get_utterance(ans.utterance_id)
    assert row.release_action == "allow"
    assert row.kind == "progress_answer"
    assert row.evidence_bundle_id == ans.evidence_bundle_id
    assert await _count_events("mediation.utterance_recorded") == 1


async def test_observe_records_release_decision(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    ans = await OBSERVE.answer(sess.id, rid)
    decisions = await RELEASE_GATE.list_decisions(sess.conv_id, channel="mediator_utterance")
    assert len(decisions) == 1
    assert decisions[0]["action"] == "allow"
    assert decisions[0]["candidate_ref"] == ans.utterance_id


async def test_assist_mode_also_releases(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="assist")
    await _project(sess, rid)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans.released is True and ans.release_action == "allow"


# ── shadow / disabled → never user-visible ─────────────────────────────


async def test_shadow_session_records_shadow_only(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="shadow")
    await _project(sess, rid)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans is not None
    assert ans.released is False
    assert ans.release_action == "shadow"
    assert ans.status == "shadow"
    assert ans.content is None  # NEVER returned to the user (§15.5)
    row = await OBSERVE.get_utterance(ans.utterance_id)
    assert row.release_action == "shadow"
    assert row.content  # the candidate is still recorded for offline eval


async def test_observe_disabled_falls_back_to_shadow(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    monkeypatch.setattr(settings, "mediator_observe_enabled", False)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans.released is False and ans.release_action == "shadow"
    assert ans.content is None


async def test_observe_kill_switch_noops(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    monkeypatch.setattr(settings, "mediator_shadow_enabled", False)
    assert await OBSERVE.answer(sess.id, rid) is None


# ── gate deny / redact (§17, never fail-open) ──────────────────────────


async def test_observe_deny_returns_nothing(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)

    async def _deny(**kwargs):
        return SimpleNamespace(released=False, action="deny", redacted_content=None)

    monkeypatch.setattr(observe.RELEASE_GATE, "evaluate", _deny)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans.released is False
    assert ans.release_action == "deny"
    assert ans.status == "denied"
    assert ans.content is None  # refuse, never fail-open (§31.3)
    row = await OBSERVE.get_utterance(ans.utterance_id)
    assert row.release_action == "deny"  # candidate recorded for audit


async def test_observe_redact_returns_redacted(fresh_db, monkeypatch) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)

    async def _redact(**kwargs):
        return SimpleNamespace(released=True, action="redact", redacted_content="[REDACTED]")

    monkeypatch.setattr(observe.RELEASE_GATE, "evaluate", _redact)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans.released is True
    assert ans.release_action == "redact"
    assert ans.content == "[REDACTED]"
    row = await OBSERVE.get_utterance(ans.utterance_id)
    assert row.content == "[REDACTED]"


# ── grounding / idempotency / cursor ───────────────────────────────────


async def test_observe_no_evidence_is_unknown(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    # no projection → no frames → honest "unknown", never a guess (INV-16)
    ans = await OBSERVE.answer(sess.id, rid)
    assert ans.claims == []
    assert ans.content == UNKNOWN_ANSWER
    assert ans.confidence == 0.0
    assert ans.coverage == 1.0 and ans.unsupported == 0
    assert ans.trace_cursor == 0


async def test_observe_cursor_pins_claims(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    ans = await OBSERVE.answer(sess.id, rid, trace_cursor=2)
    assert ans.trace_cursor == 2
    visible = await PROJECTOR.list_frames(rid, through_seq=2)
    visible_ids = {f["id"] for f in visible}
    assert visible_ids
    for c in ans.claims:
        assert set(c.frame_ids) <= visible_ids  # never cites a future frame (§15.3)


async def test_observe_replay_is_idempotent(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    a1 = await OBSERVE.answer(sess.id, rid, question="progress?")
    n = await _count_events("mediation.utterance_recorded")
    a2 = await OBSERVE.answer(sess.id, rid, question="progress?")
    assert a2.utterance_id == a1.utterance_id
    assert a2.prompt_hash == a1.prompt_hash
    assert a2.already_answered is True
    assert a2.released is True and a2.content == a1.content
    assert await _count_events("mediation.utterance_recorded") == n  # no dup event
    async with db_module.SessionLocal() as s:
        count = await s.scalar(
            select(func.count(MediatorUtteranceRow.id)).where(
                MediatorUtteranceRow.session_id == sess.id
            )
        )
    assert count == 1


# ── pluggable composition + observe boundaries ─────────────────────────


async def test_observe_uses_injected_composer(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)

    class _FakeComposer:
        model_id = "fake-model"
        live_llm = True

        async def compose(self, *, claims, question):
            return ComposedAnswer(content="fake live answer", model_id="fake-model", live_llm=True)

    ans = await OBSERVE.answer(sess.id, rid, composer=_FakeComposer())
    assert ans.content == "fake live answer"
    assert ans.model_id == "fake-model"
    assert ans.live_llm is True
    # grounding is still measured over the deterministic claims (honest boundary)
    assert ans.coverage == 1.0 and ans.unsupported == 0


async def test_observe_never_blocks_or_presents(fresh_db) -> None:
    rid, _, _ = await _run()
    sess = await _session(rid, mode="observe")
    await _project(sess, rid)
    await OBSERVE.answer(sess.id, rid)
    # observe carries progress Q&A only — no checkpoint, no durable wait (§15.5)
    async with db_module.SessionLocal() as s:
        waits = await s.scalar(select(func.count(RuntimeWaitStateRow.id)))
        cps = await s.scalar(select(func.count(InteractionCheckpointRow.id)))
    assert waits == 0 and cps == 0