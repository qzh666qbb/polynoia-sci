"""U8 Voice framework (系统总体设计 §22 / Jarvis §22, §30 U8).

Voice is replaceable I/O, NOT a fact layer (Jarvis §22.1). The pipeline is:

    Microphone → streaming ASR → semantic end-of-turn / barge-in
      → text UserUtterance → Mediator Gateway (OBSERVE) → text MediatorUtterance
      → streaming TTS → Speaker

Every durable fact (the progress answer) is written by the SAME governed mediator
pipeline as text (``observe.OBSERVE``); voice only adds the audio front/back ends.
Turning voice off (``mediator_voice_enabled=0``, the default) leaves text mediation
fully usable and evaluable (§22.1, §31.3).

Honest boundary: NO real audio provider ships here. The default adapters are a
text fallback — ``TextFallbackASR`` treats the input channel as UTF-8 text rather
than transcribing microphone audio, and ``TextFallbackTTS`` captures the sanitized
text that WOULD be spoken instead of playing it. Real ASR / semantic-VAD / TTS
adapters are injected via the factory hooks (the §22.4 protocols); the safety
invariants below hold regardless of which adapter is plugged in.

Safety invariants (§22.2-22.3, §38.5):
* barge-in stops TTS ONLY — never the worker. Stopping the worker is an explicit
  command that requires an authenticated SCREEN confirmation.
* A high-risk / worker-control voice command is NEVER auto-executed; it surfaces a
  pending screen confirmation (voice is not a strong identity factor).
* Low-confidence ASR produces no guidance.
* The ASR transcript is echoed before any command runs.
* No raw audio is retained by default; ``purge`` clears ephemeral voice state and
  durable transcripts follow the governed deletion chain (the mediator utterances).
* TTS never reads secrets or full filesystem paths (``sanitize_for_speech``).
"""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, field
from typing import Protocol

from polynoia.mediation.observe import OBSERVE
from polynoia.mediation.session import SESSIONS
from polynoia.runtime.events import new_id
from polynoia.settings import settings

logger = logging.getLogger(__name__)

VOICE_MODEL_ID = "voice-text-fallback"
# §22.3: below this ASR confidence the transcript yields no guidance.
LOW_CONFIDENCE_THRESHOLD = 0.6

PROGRESS_QUERY = "progress_query"
PAUSE_WORKER = "pause_worker"
CANCEL = "cancel"
HIGH_RISK = "high_risk"
_WORKER_CONTROL = frozenset({PAUSE_WORKER, CANCEL, HIGH_RISK})


# ── Adapter contracts (§22.4) — replaceable, injectable ────────────────


@dataclass(frozen=True)
class ASRResult:
    text: str
    confidence: float
    is_final: bool = False


@dataclass(frozen=True)
class TurnSignal:
    end_of_turn: bool = False
    interruption: bool = False
    confidence: float = 1.0


class ASRAdapter(Protocol):
    """Streaming speech-to-text. ``push`` consumes an audio chunk; ``finalize``
    closes the utterance. A real provider replaces the text-fallback default."""

    async def push(self, chunk: bytes) -> ASRResult: ...
    async def finalize(self) -> ASRResult: ...
    def reset(self) -> None: ...


class TurnDetector(Protocol):
    """Semantic VAD / turn-taking (§22.2). Decides end-of-turn vs interruption."""

    def observe(self, audio: bytes | None, transcript: str) -> TurnSignal: ...


class TTSAdapter(Protocol):
    """Streaming text-to-speech. ``interrupt`` is barge-in (stops playback only)."""

    async def synthesize(self, text: str) -> None: ...
    async def interrupt(self) -> None: ...
    async def close(self) -> None: ...


# ── Default text-fallback adapters (no real audio provider) ────────────


class TextFallbackASR:
    """Text fallback (§22.1): the input channel is UTF-8 text, NOT microphone audio.

    This does not transcribe real sound — it lets the whole voice pipeline run and
    be evaluated over text when no ASR provider is configured. ``confidence`` is
    injectable so the low-confidence guard can be exercised.
    """

    def __init__(self, *, confidence: float = 1.0) -> None:
        self._confidence = confidence
        self._buffer: list[str] = []

    async def push(self, chunk: bytes) -> ASRResult:
        text = chunk.decode("utf-8", errors="replace") if isinstance(chunk, bytes) else str(chunk)
        self._buffer.append(text)
        return ASRResult(text="".join(self._buffer), confidence=self._confidence, is_final=False)

    async def finalize(self) -> ASRResult:
        return ASRResult(text="".join(self._buffer).strip(), confidence=self._confidence, is_final=True)

    def reset(self) -> None:
        self._buffer.clear()


class SemanticTurnDetector:
    """Default turn-taking. Without a real semantic VAD, end-of-turn is signaled
    explicitly by ``finalize`` and interruption by ``barge_in`` — the conservative
    behavior (never auto-end a turn from noise)."""

    def __init__(self, *, confidence: float = 1.0) -> None:
        self._confidence = confidence

    def observe(self, audio: bytes | None, transcript: str) -> TurnSignal:
        return TurnSignal(end_of_turn=False, interruption=False, confidence=self._confidence)


class TextFallbackTTS:
    """Text fallback (§22.1): captures the sanitized text that WOULD be spoken.

    ``interrupted`` models barge-in — once interrupted, further synthesis is dropped
    (playback stopped). A real TTS adapter streams audio and cancels playback here.
    """

    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.interrupted = False
        self.closed = False

    async def synthesize(self, text: str) -> None:
        if self.interrupted:
            return  # barge-in stopped playback (§22.2)
        self.spoken.append(text)

    async def interrupt(self) -> None:
        self.interrupted = True

    async def close(self) -> None:
        self.closed = True


# ── TTS sanitization (§22.3: no secrets / full paths) ──────────────────

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+", re.IGNORECASE),
    re.compile(r"(?i)(password|passwd|secret|api[_-]?key|token)\s*[=:]\s*\S+"),
)
_PATH_PATTERN = re.compile(r"(?:/[\w.\-]+){2,}|[A-Za-z]:\\[\w.\-\\]+")


def sanitize_for_speech(text: str) -> str:
    """Redact secrets and full filesystem paths before TTS (§22.3)."""
    out = text
    for pat in _SECRET_PATTERNS:
        out = pat.sub("[redacted]", out)
    return _PATH_PATTERN.sub("[path]", out)


# ── Deterministic command classification (honest placeholder) ──────────
#
# A real implementation uses semantic understanding; this keyword classifier is a
# conservative placeholder. The SAFETY invariant does not depend on its accuracy:
# ANY worker-control / high-risk command requires screen confirmation, and an
# unrecognized command is treated as a progress query (read-only, never a side effect).

_HIGH_RISK_WORDS = ("删除", "delete", "覆盖", "overwrite", "force push", "强制推送", "rm -rf")
_PAUSE_WORDS = ("暂停", "停一下", "pause", "停止工作", "stop working")
_CANCEL_WORDS = ("取消", "cancel", "中止", "abort")


def classify_command(text: str) -> str:
    t = text.lower().strip()
    if any(w in t for w in _HIGH_RISK_WORDS):
        return HIGH_RISK
    if any(w in t for w in _PAUSE_WORDS):
        return PAUSE_WORKER
    if any(w in t for w in _CANCEL_WORDS):
        return CANCEL
    return PROGRESS_QUERY


# ── Voice turn result + ephemeral session state ────────────────────────


@dataclass(frozen=True)
class VoiceTurnResult:
    session_id: str
    transcript: str  # echoed ASR transcript (§22.3)
    confidence: float
    command: str
    # answered | needs_screen_confirmation | rejected_low_confidence | shadow | denied
    status: str
    answer: str | None  # sanitized spoken text; None when not released
    utterance_id: str | None = None
    evidence_bundle_id: str | None = None
    confirmation_id: str | None = None
    released: bool = False


@dataclass
class _VoiceState:
    session_id: str
    conv_id: str
    run_id: str
    asr: ASRAdapter
    vad: TurnDetector
    tts: TTSAdapter
    transcript: str = ""
    confidence: float = 1.0
    # pending screen confirmations: voice NEVER sets approved=True itself.
    confirmations: dict[str, dict] = field(default_factory=dict)


class SpeechGateway:
    """Replaceable voice I/O around the governed text mediator (§22)."""

    def __init__(
        self,
        *,
        asr_factory=None,
        vad_factory=None,
        tts_factory=None,
    ) -> None:
        self._asr_factory = asr_factory or TextFallbackASR
        self._vad_factory = vad_factory or SemanticTurnDetector
        self._tts_factory = tts_factory or TextFallbackTTS
        self._states: dict[str, _VoiceState] = {}
        self._lock = asyncio.Lock()

    def _require(self, session_id: str) -> _VoiceState:
        state = self._states.get(session_id)
        if state is None:
            raise ValueError(f"no active voice session {session_id!r}; call start() first")
        return state

    async def start(self, session_id: str) -> _VoiceState:
        """Open voice I/O for a voice-mode session. Requires the voice kill switch."""
        if not settings.mediator_voice_enabled:
            raise ValueError("voice is disabled (POLYNOIA_MEDIATOR_VOICE_ENABLED=0)")
        sess = await SESSIONS.get(session_id)
        if sess is None:
            raise ValueError(f"unknown mediator session {session_id!r}")
        if sess.mode != "voice":
            raise ValueError(f"session {session_id!r} mode {sess.mode!r} is not voice (§15.5)")
        if sess.status != "active":
            raise ValueError(f"mediator session {session_id!r} is not active")
        async with self._lock:
            state = _VoiceState(
                session_id=session_id,
                conv_id=sess.conv_id,
                run_id=sess.active_run_id or sess.root_run_lineage_id,
                asr=self._asr_factory(),
                vad=self._vad_factory(),
                tts=self._tts_factory(),
            )
            self._states[session_id] = state
        return state

    async def push_audio(self, session_id: str, chunk: bytes) -> ASRResult:
        """Consume an audio chunk. §22.3: NO raw audio is retained — the chunk is
        transcribed and discarded; only the running transcript is kept."""
        state = self._require(session_id)
        result = await state.asr.push(chunk)
        state.transcript = result.text
        state.confidence = result.confidence
        state.vad.observe(chunk, result.text)
        return result

    async def submit_text(self, session_id: str, text: str) -> ASRResult:
        """Text fallback channel (§22.1): feed text directly, bypassing microphone ASR."""
        state = self._require(session_id)
        state.asr.reset()
        result = await state.asr.push(text.encode("utf-8"))
        state.transcript = result.text
        state.confidence = result.confidence
        return result

    async def final_utterance(self, session_id: str) -> VoiceTurnResult:
        """Close the turn: echo the transcript, then route it. A progress query goes
        to the governed mediator and is spoken (sanitized); a worker-control /
        high-risk command surfaces a screen confirmation and is NEVER auto-executed;
        low-confidence ASR yields no guidance (§22.3)."""
        state = self._require(session_id)
        final = await state.asr.finalize()
        transcript, confidence = final.text, final.confidence
        state.asr.reset()
        state.transcript, state.confidence = "", 1.0

        if not transcript or confidence < LOW_CONFIDENCE_THRESHOLD:
            return VoiceTurnResult(
                session_id=session_id, transcript=transcript, confidence=confidence,
                command=PROGRESS_QUERY, status="rejected_low_confidence", answer=None,
            )

        command = classify_command(transcript)
        if command in _WORKER_CONTROL:
            # §22.2/§38.5: stopping the worker / high-risk needs an authenticated
            # SCREEN confirmation. Voice creates the pending request only.
            conf_id = new_id("voice_confirmation")
            state.confirmations[conf_id] = {
                "command": command, "transcript": transcript, "approved": False,
            }
            return VoiceTurnResult(
                session_id=session_id, transcript=transcript, confidence=confidence,
                command=command, status="needs_screen_confirmation", answer=None,
                confirmation_id=conf_id,
            )

        ans = await OBSERVE.answer(
            state.session_id, state.run_id, question=transcript, kind="progress_query"
        )
        if ans is None:
            return VoiceTurnResult(
                session_id=session_id, transcript=transcript, confidence=confidence,
                command=command, status="shadow", answer=None,
            )
        spoken = sanitize_for_speech(ans.content) if ans.released and ans.content else None
        if spoken:
            await state.tts.synthesize(spoken)
        return VoiceTurnResult(
            session_id=session_id, transcript=transcript, confidence=confidence,
            command=command,
            status="answered" if ans.released else ("denied" if ans.release_action == "deny" else "shadow"),
            answer=spoken, utterance_id=ans.utterance_id,
            evidence_bundle_id=ans.evidence_bundle_id, released=ans.released,
        )

    async def barge_in(self, session_id: str) -> bool:
        """§22.2: interrupt TTS playback ONLY. Never touches the worker / Run."""
        state = self._require(session_id)
        await state.tts.interrupt()
        return True

    async def confirm_command(
        self, session_id: str, confirmation_id: str, *, approved: bool, principal_id: str
    ) -> dict:
        """Authenticated SCREEN confirmation of a worker-control / high-risk command.

        This is the second factor (§22.3, §38.5): voice itself can never approve.
        The gateway records the decision and returns the command; the UI then drives
        the actual Runtime pause/cancel or the governed checkpoint approval — voice
        is I/O, not the authority that stops the worker.
        """
        state = self._require(session_id)
        sess = await SESSIONS.get(session_id)
        if sess is None or principal_id != sess.principal_id:
            raise PermissionError("only the session owner may confirm a voice command")
        pending = state.confirmations.get(confirmation_id)
        if pending is None:
            raise ValueError(f"unknown voice confirmation {confirmation_id!r}")
        pending["approved"] = bool(approved)
        pending["confirmed_by"] = principal_id
        return {"confirmation_id": confirmation_id, **pending}

    async def stop(self, session_id: str) -> None:
        async with self._lock:
            state = self._states.pop(session_id, None)
        if state is not None:
            await state.tts.close()
            state.asr.reset()

    async def purge(self, session_id: str) -> None:
        """Retention/deletion hook (§22.3): clear ALL ephemeral voice state. Raw audio
        was never retained; running transcripts and pending confirmations are dropped
        here. Durable mediator utterances follow the governed deletion chain separately."""
        await self.stop(session_id)

    def state(self, session_id: str) -> _VoiceState | None:
        return self._states.get(session_id)


# Process-wide voice gateway singleton (text-fallback adapters by default).
SPEECH = SpeechGateway()