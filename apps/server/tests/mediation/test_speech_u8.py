"""U8 Voice framework tests (系统总体设计 §22 / Jarvis §22, §30 U8).

Freeze the U8 Voice exit conditions (text-fallback adapters; no real audio provider):
* Voice is replaceable I/O around the governed text mediator — a progress query is
  answered by OBSERVE and spoken (sanitized); turning voice off leaves text intact.
* barge-in stops TTS ONLY, never the worker (§22.2).
* A worker-control / high-risk voice command is NEVER auto-executed — it surfaces a
  screen confirmation; only the authenticated owner can confirm (§22.3, §38.5).
* Low-confidence ASR yields no guidance; the transcript is echoed (§22.3).
* No raw audio is retained; purge clears ephemeral state (§22.3).
* TTS never reads secrets / full paths (sanitize_for_speech).
* ASR / VAD / TTS adapters are injectable (§22.4).
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from polynoia.governance.principals import DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
from polynoia.governance.types import Role, ScopeType
from polynoia.mediation import speech
from polynoia.mediation.projector import LEVEL_GOVERNED_DETAIL, PROJECTOR
from polynoia.mediation.session import SESSIONS
from polynoia.mediation.speech import (
    CANCEL,
    HIGH_RISK,
    PAUSE_WORKER,
    PROGRESS_QUERY,
    SemanticTurnDetector,
    SpeechGateway,
    TextFallbackASR,
    TextFallbackTTS,
    classify_command,
    sanitize_for_speech,
)
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import MediatorUtteranceRow, RuntimeRunRow

HUMAN = DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


@pytest.fixture
def voice_enabled(monkeypatch):
    monkeypatch.setattr(settings, "mediator_voice_enabled", True)


def _member_roles(conv: str = "c1") -> list[Role]:
    return [
        Role(principal_id=HUMAN, scope_type=ScopeType.CONVERSATION, scope_id=conv, role="owner")
    ]


async def _live_run(conv: str = "c1", turn: str = "turn-root"):
    """A non-terminal Run (running) so we can prove barge-in never stops it."""
    rid = await C.create_root_run(conv_id=conv, root_turn_id=turn, trigger_message_id="m1")
    bid = await C.create_branch(run_id=rid, conv_id=conv, agent_id="orch", lane_key=turn)
    wturn = f"{turn}-w1"
    wbid = await C.create_branch(
        run_id=rid, conv_id=conv, agent_id="w1", lane_key=wturn, task_id="t1", parent_branch_id=bid
    )
    await C.start_attempt(run_id=rid, branch_id=wbid, conv_id=conv, turn_id=wturn, agent_id="w1")
    return rid, wbid


async def _voice_session(conv: str = "c1", mode: str = "voice"):
    rid, _ = await _live_run(conv)
    sess = await SESSIONS.open(
        conv_id=conv, root_run_lineage_id=rid, active_run_id=rid, mode=mode
    )
    await PROJECTOR.project_run(
        sess.id, rid, roles=_member_roles(conv), requested_level=LEVEL_GOVERNED_DETAIL
    )
    return sess, rid


async def _run_status(rid: str) -> str:
    async with db_module.SessionLocal() as s:
        return (await s.get(RuntimeRunRow, rid)).status


async def _utterance_count(session_id: str) -> int:
    async with db_module.SessionLocal() as s:
        return await s.scalar(
            select(func.count(MediatorUtteranceRow.id)).where(
                MediatorUtteranceRow.session_id == session_id
            )
        )


# ── pure helpers: classification + sanitization ────────────────────────


def test_classify_command() -> None:
    assert classify_command("现在进度如何？") == PROGRESS_QUERY
    assert classify_command("暂停一下") == PAUSE_WORKER
    assert classify_command("cancel the run") == CANCEL
    assert classify_command("删除所有文件") == HIGH_RISK
    assert classify_command("force push to main") == HIGH_RISK


def test_sanitize_for_speech_redacts_secrets_and_paths() -> None:
    text = "key sk-ABCDEF1234567890 at /Users/alice/secret/project and password=hunter2"
    out = sanitize_for_speech(text)
    assert "sk-ABCDEF1234567890" not in out
    assert "/Users/alice/secret/project" not in out
    assert "hunter2" not in out
    assert "[redacted]" in out and "[path]" in out


def test_sanitize_keeps_ordinary_text() -> None:
    assert sanitize_for_speech("2 step(s) recorded.") == "2 step(s) recorded."


# ── voice kill switch + mode gating (§22.1, §15.5) ─────────────────────


async def test_start_requires_voice_enabled(fresh_db) -> None:
    # voice defaults OFF: opening voice I/O is rejected (§31.3)
    rid, _ = await _live_run()
    sess = await SESSIONS.open(conv_id="c1", root_run_lineage_id=rid, mode="shadow")
    gw = SpeechGateway()
    with pytest.raises(ValueError, match="voice is disabled"):
        await gw.start(sess.id)


async def test_start_requires_voice_mode(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session(mode="observe")
    gw = SpeechGateway()
    with pytest.raises(ValueError, match="not voice"):
        await gw.start(sess.id)


async def test_voice_off_leaves_text_mediation_intact(fresh_db, voice_enabled) -> None:
    """Closing voice does not affect the text mediator (§22.1): OBSERVE still answers."""
    from polynoia.mediation.observe import OBSERVE

    sess, rid = await _voice_session(mode="observe")
    ans = await OBSERVE.answer(sess.id, rid, question="progress?")
    assert ans.released is True and ans.content  # text path fully usable


# ── text-fallback progress Q&A pipeline (§22.1) ────────────────────────


async def test_text_fallback_progress_query_answered_and_spoken(fresh_db, voice_enabled) -> None:
    sess, rid = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    await gw.submit_text(sess.id, "现在进度如何？")
    result = await gw.final_utterance(sess.id)
    assert result.status == "answered"
    assert result.command == PROGRESS_QUERY
    assert result.transcript == "现在进度如何？"  # echoed (§22.3)
    assert result.released is True and result.answer
    assert result.evidence_bundle_id  # bound to frozen evidence
    # the default TTS captured the spoken text
    assert gw.state(sess.id).tts.spoken == [result.answer]
    assert await _run_status(rid) == "running"  # voice never stopped the worker


async def test_push_audio_text_fallback_no_retention(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    await gw.push_audio(sess.id, "进度".encode("utf-8"))
    await gw.push_audio(sess.id, "如何".encode("utf-8"))
    result = await gw.final_utterance(sess.id)
    assert result.transcript == "进度如何"
    assert result.status == "answered"
    # purge clears all ephemeral voice state (§22.3)
    await gw.purge(sess.id)
    assert gw.state(sess.id) is None


# ── barge-in stops TTS only (§22.2) ────────────────────────────────────


async def test_barge_in_stops_tts_not_worker(fresh_db, voice_enabled) -> None:
    sess, rid = await _voice_session()
    gw = SpeechGateway()
    state = await gw.start(sess.id)
    await gw.submit_text(sess.id, "进度如何？")
    await gw.final_utterance(sess.id)
    assert state.tts.spoken  # something was spoken
    # barge-in interrupts playback
    assert await gw.barge_in(sess.id) is True
    assert state.tts.interrupted is True
    # further synthesis is dropped (playback stopped)
    await state.tts.synthesize("more audio")
    assert state.tts.spoken == [state.tts.spoken[0]]
    # the worker / Run is NEVER stopped by barge-in (§22.2)
    assert await _run_status(rid) == "running"


# ── high-risk / worker-control → screen confirmation (§22.3, §38.5) ────


async def test_high_risk_command_needs_screen_confirmation(fresh_db, voice_enabled) -> None:
    sess, rid = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    await gw.submit_text(sess.id, "删除所有文件")
    result = await gw.final_utterance(sess.id)
    assert result.status == "needs_screen_confirmation"
    assert result.command == HIGH_RISK
    assert result.confirmation_id and result.answer is None
    # voice created NO mediator utterance and never touched the worker
    assert await _utterance_count(sess.id) == 0
    assert await _run_status(rid) == "running"
    # the pending confirmation is NOT approved by voice itself
    pending = gw.state(sess.id).confirmations[result.confirmation_id]
    assert pending["approved"] is False


async def test_pause_command_needs_confirmation_not_auto_stop(fresh_db, voice_enabled) -> None:
    sess, rid = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    await gw.submit_text(sess.id, "暂停工作")
    result = await gw.final_utterance(sess.id)
    assert result.status == "needs_screen_confirmation" and result.command == PAUSE_WORKER
    assert await _run_status(rid) == "running"  # voice alone never pauses the worker


async def test_confirm_command_owner_only(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    await gw.submit_text(sess.id, "取消任务")
    result = await gw.final_utterance(sess.id)
    cid = result.confirmation_id
    # a non-owner cannot confirm (§38.5: voice is not a strong identity factor)
    with pytest.raises(PermissionError):
        await gw.confirm_command(sess.id, cid, approved=True, principal_id="principal_agent_intruder")
    # the authenticated owner confirms via the screen path
    out = await gw.confirm_command(sess.id, cid, approved=True, principal_id=HUMAN)
    assert out["approved"] is True and out["command"] == CANCEL
    assert out["confirmed_by"] == HUMAN


async def test_confirm_unknown_id_raises(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    with pytest.raises(ValueError, match="unknown voice confirmation"):
        await gw.confirm_command(sess.id, "nope", approved=True, principal_id=HUMAN)


# ── low-confidence ASR → no guidance (§22.3) ───────────────────────────


async def test_low_confidence_asr_yields_no_guidance(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway(asr_factory=lambda: TextFallbackASR(confidence=0.3))
    await gw.start(sess.id)
    await gw.submit_text(sess.id, "进度如何？")
    result = await gw.final_utterance(sess.id)
    assert result.status == "rejected_low_confidence"
    assert result.answer is None and result.confidence == 0.3
    assert await _utterance_count(sess.id) == 0  # no guidance generated


async def test_empty_transcript_yields_no_guidance(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)
    result = await gw.final_utterance(sess.id)  # nothing submitted
    assert result.status == "rejected_low_confidence" and result.answer is None


# ── TTS sanitization end-to-end (§22.3) ────────────────────────────────


async def test_tts_sanitizes_released_answer(fresh_db, voice_enabled, monkeypatch) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    await gw.start(sess.id)

    async def _fake_answer(*args, **kwargs):
        return SimpleNamespace(
            released=True, release_action="allow",
            content="done; key sk-ABCDEF1234567890 at /Users/alice/secret/proj",
            utterance_id="u1", evidence_bundle_id="b1",
        )

    monkeypatch.setattr(speech.OBSERVE, "answer", _fake_answer)
    await gw.submit_text(sess.id, "进度如何？")
    result = await gw.final_utterance(sess.id)
    assert result.status == "answered"
    assert "sk-ABCDEF1234567890" not in result.answer
    assert "/Users/alice/secret/proj" not in result.answer
    assert gw.state(sess.id).tts.spoken == [result.answer]  # sanitized text spoken


# ── injectable adapters (§22.4) ────────────────────────────────────────


async def test_adapters_are_injectable(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    fake_tts = TextFallbackTTS()
    fake_asr = TextFallbackASR(confidence=0.95)
    fake_vad = SemanticTurnDetector(confidence=0.9)
    gw = SpeechGateway(
        asr_factory=lambda: fake_asr,
        vad_factory=lambda: fake_vad,
        tts_factory=lambda: fake_tts,
    )
    state = await gw.start(sess.id)
    assert state.asr is fake_asr and state.vad is fake_vad and state.tts is fake_tts
    await gw.submit_text(sess.id, "进度如何？")
    result = await gw.final_utterance(sess.id)
    assert result.confidence == 0.95
    assert fake_tts.spoken  # the injected TTS received the answer


async def test_stop_closes_tts(fresh_db, voice_enabled) -> None:
    sess, _ = await _voice_session()
    gw = SpeechGateway()
    state = await gw.start(sess.id)
    await gw.stop(sess.id)
    assert state.tts.closed is True
    assert gw.state(sess.id) is None


async def test_require_active_session(fresh_db, voice_enabled) -> None:
    gw = SpeechGateway()
    with pytest.raises(ValueError, match="no active voice session"):
        await gw.submit_text("nope", "hi")