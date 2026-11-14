"""#7d streaming pre-first-token release gate (OpenRath §16.4, additive default-OFF).

The legacy path streams every token live (``ephemeral_delta``) and gates only the
durable final text (U5 ReleaseGate). §16.4 forbids bare-streaming high-sensitivity
output and checking after the fact. This additive hook admits the live stream
BEFORE the first token, choosing one of three modes from the turn's context:

* ``LIVE``   — low-risk: stream live (the legacy behavior).
* ``BUFFER`` — restricted memory participates: hold a window of text deltas, scan
  it with the deterministic entity detector, then flush + go live; if the window
  is sensitive, escalate to HOLD (the buffered prose is never shown).
* ``HOLD``   — high-sensitivity / deletion-related: never stream prose live. The
  candidate completes and the durable ReleaseGate (U5) gates the whole text.

OFF by default (``release_stream_gate_enabled=0``): :func:`build_stream_controller`
returns ``None`` and the legacy live stream is byte-for-byte unchanged. The hook
only NARROWS live disclosure — it never widens it, and the durable ReleaseGate
remains the final authority in every mode. Both live surfaces are guarded: the WS
``emit`` AND the reconnect-resume cache note (``allows_live``), so a HOLD turn
cannot leak prose through a refresh either.

Honest boundary: the BUFFER window scan uses the deterministic detector (the same
pure supplement as #7a); it is not a live-LLM groundedness score. ``deletion_related``
is derived from the deletion epoch and ``restricted_memory`` from active conv-memory
participation today; ``high_sensitivity`` is a pluggable context input (no conv-level
sensitivity flag exists yet).
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from polynoia.governance.entity_detector import detect_entities
from polynoia.settings import settings

LIVE = "live"
BUFFER = "buffer"
HOLD = "hold"

DEFAULT_BUFFER_WINDOW = 200

Emit = Callable[[str], Awaitable[None]]
Note = Callable[[str], None]
Detector = Callable[[str], object]


@dataclass(frozen=True)
class StreamContext:
    """Turn-level sensitivity inputs that select the live-stream mode (§16.4)."""

    restricted_memory: bool = False
    high_sensitivity: bool = False
    deletion_related: bool = False


def decide_stream_mode(ctx: StreamContext) -> str:
    """Pure §16.4 mapping. Deletion / high-sensitivity outrank restricted memory."""
    if ctx.high_sensitivity or ctx.deletion_related:
        return HOLD
    if ctx.restricted_memory:
        return BUFFER
    return LIVE


def _parse_chunk(chunk: str) -> dict | None:
    if not chunk.startswith("data:"):
        return None
    try:
        payload = json.loads(chunk[len("data:") :].strip())
    except (TypeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _text_delta(payload: dict | None) -> str | None:
    """The prose carried by a text/reasoning delta, else None (non-text chunk)."""
    if not payload:
        return None
    if payload.get("type") in ("text-delta", "reasoning-delta"):
        delta = payload.get("delta")
        if isinstance(delta, str):
            return delta
    return None


class StreamController:
    """Per-turn live-stream admission. Bind the WS ``emit`` + resume ``note`` once.

    ``detector`` is injectable (default: the pure #7a entity detector) so the
    BUFFER window scan is testable offline. The controller mutates BUFFER→LIVE
    (clean window flushed) or BUFFER→HOLD (sensitive window discarded) once the
    window resolves; LIVE and HOLD are terminal.
    """

    def __init__(
        self,
        mode: str,
        *,
        detector: Detector = detect_entities,
        buffer_window: int = DEFAULT_BUFFER_WINDOW,
    ) -> None:
        self._mode = mode
        self._detector = detector
        self._window = buffer_window
        self._buffer: list[str] = []
        self._buffer_text: list[str] = []
        self._emit: Emit | None = None
        self._note: Note | None = None

    def bind(self, emit: Emit, note: Note | None = None) -> None:
        self._emit = emit
        self._note = note

    @property
    def mode(self) -> str:
        return self._mode

    def allows_live(self, payload: dict | None) -> bool:
        """Whether a chunk may enter the reconnect-resume live cache.

        Mirrors :meth:`emit`: prose is withheld in HOLD and while BUFFER is
        unresolved, so a refresh cannot replay ungated text. Non-text frames
        (envelopes, tool cards, permissions) always pass.
        """
        return self._mode == LIVE or _text_delta(payload) is None

    async def emit(self, chunk: str, payload: dict | None) -> None:
        assert self._emit is not None, "bind() before emit()"
        delta = _text_delta(payload)
        if self._mode == LIVE:
            await self._emit(chunk)
            return
        if self._mode == HOLD:
            if delta is None:
                await self._emit(chunk)
            return
        # BUFFER: non-text passes; prose is held until the window resolves.
        if delta is None:
            await self._emit(chunk)
            return
        self._buffer.append(chunk)
        self._buffer_text.append(delta)
        if sum(map(len, self._buffer_text)) >= self._window:
            await self._resolve()

    async def _resolve(self) -> None:
        assert self._emit is not None
        text = "".join(self._buffer_text)
        detected = bool(getattr(self._detector(text), "detected", False))
        buffered = self._buffer
        self._buffer = []
        self._buffer_text = []
        if detected:
            self._mode = HOLD  # discard the buffered prose; durable gate decides
            return
        self._mode = LIVE
        for frame in buffered:
            await self._emit(frame)
            if self._note is not None:
                self._note(frame)

    async def flush(self) -> None:
        """Turn end: resolve a still-pending BUFFER window (short answers)."""
        if self._mode == BUFFER and self._buffer:
            await self._resolve()


async def build_stream_controller(
    *,
    conv_id: str,
    restricted_memory: bool | None = None,
    high_sensitivity: bool = False,
    deletion_related: bool | None = None,
) -> StreamController | None:
    """Return a bound-mode controller, or ``None`` when the gate is OFF (legacy).

    Concrete signals wired today: ``deletion_related`` from the conversation
    deletion epoch (>0), ``restricted_memory`` from active conv-memory participation
    (count>0, a conservative proxy). ``high_sensitivity`` is a pluggable input.
    """
    if not settings.release_stream_gate_enabled:
        return None
    if deletion_related is None:
        from polynoia.governance.release import DELETION_EPOCH

        deletion_related = await DELETION_EPOCH.current("conversation", conv_id) != "0"
    if restricted_memory is None:
        from polynoia.storage import db as db_module
        from polynoia.storage.repo.conv_memory import count_conv_memory

        async with db_module.SessionLocal() as session:
            restricted_memory = await count_conv_memory(session, conv_id) > 0
    ctx = StreamContext(
        restricted_memory=restricted_memory,
        high_sensitivity=high_sensitivity,
        deletion_related=deletion_related,
    )
    return StreamController(
        decide_stream_mode(ctx), buffer_window=settings.release_stream_buffer_window
    )
