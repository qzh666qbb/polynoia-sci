"""#7d streaming pre-first-token gate — decision + controller + factory (§16.4).

Freeze the #7d exit conditions:
* decide_stream_mode maps context → LIVE / BUFFER / HOLD (deletion/high-sens outrank
  restricted memory).
* LIVE passes everything; HOLD withholds prose on BOTH live surfaces (emit + resume
  note) but passes non-text; BUFFER holds a window, scans, then flushes+goes live or
  escalates to HOLD (buffered prose discarded). flush resolves short answers.
* build_stream_controller returns None when OFF (legacy unchanged); derives HOLD from
  the deletion epoch and BUFFER from active conv-memory when enabled.
"""

from __future__ import annotations

import json

from polynoia.governance.release import DELETION_EPOCH
from polynoia.governance.stream_gate import (
    BUFFER,
    HOLD,
    LIVE,
    StreamContext,
    StreamController,
    build_stream_controller,
    decide_stream_mode,
)
from polynoia.settings import settings
from polynoia.storage import db as db_module
from polynoia.storage.models import ConversationRow
from polynoia.storage.repo.conv_memory import add_conv_memory


async def _mk_conv(conv_id: str = "conv1") -> None:
    async with db_module.SessionLocal() as s:
        s.add(ConversationRow(id=conv_id, title="t"))
        await s.commit()


def _text(delta: str, pid: str = "p1") -> tuple[str, dict]:
    payload = {"type": "text-delta", "id": pid, "delta": delta}
    return "data: " + json.dumps(payload) + "\n\n", payload


def _nontext(typ: str = "tool-call") -> tuple[str, dict]:
    payload = {"type": typ}
    return "data: " + json.dumps(payload) + "\n\n", payload


class _Sink:
    def __init__(self) -> None:
        self.emitted: list[str] = []
        self.noted: list[str] = []

    async def emit(self, frame: str) -> None:
        self.emitted.append(frame)

    def note(self, frame: str) -> None:
        self.noted.append(frame)


def _ctrl(mode: str, window: int = 10) -> tuple[StreamController, _Sink]:
    sink = _Sink()
    ctrl = StreamController(mode, buffer_window=window)
    ctrl.bind(sink.emit, sink.note)
    return ctrl, sink


# ── decide_stream_mode (pure §16.4 mapping) ────────────────────────────


def test_mode_default_live():
    assert decide_stream_mode(StreamContext()) == LIVE


def test_mode_restricted_memory_buffer():
    assert decide_stream_mode(StreamContext(restricted_memory=True)) == BUFFER


def test_mode_high_sensitivity_hold():
    assert decide_stream_mode(StreamContext(high_sensitivity=True)) == HOLD


def test_mode_deletion_hold():
    assert decide_stream_mode(StreamContext(deletion_related=True)) == HOLD


def test_mode_deletion_outranks_restricted():
    assert decide_stream_mode(StreamContext(restricted_memory=True, deletion_related=True)) == HOLD
    assert decide_stream_mode(StreamContext(restricted_memory=True, high_sensitivity=True)) == HOLD


# ── LIVE ───────────────────────────────────────────────────────────────


async def test_live_passes_everything():
    ctrl, sink = _ctrl(LIVE)
    t, tp = _text("hello")
    n, np = _nontext()
    await ctrl.emit(t, tp)
    await ctrl.emit(n, np)
    assert sink.emitted == [t, n]
    assert ctrl.allows_live(tp) is True
    assert ctrl.allows_live(np) is True
    await ctrl.flush()
    assert sink.emitted == [t, n]  # flush no-op


# ── HOLD ───────────────────────────────────────────────────────────────


async def test_hold_withholds_prose_passes_nontext():
    ctrl, sink = _ctrl(HOLD)
    t, tp = _text("secret prose")
    n, np = _nontext()
    await ctrl.emit(t, tp)
    await ctrl.emit(n, np)
    assert sink.emitted == [n]  # prose suppressed, non-text passes
    assert ctrl.allows_live(tp) is False  # resume cache also guarded
    assert ctrl.allows_live(np) is True
    await ctrl.flush()
    assert sink.emitted == [n]


# ── BUFFER ─────────────────────────────────────────────────────────────


async def test_buffer_clean_window_flushes_then_live():
    ctrl, sink = _ctrl(BUFFER, window=10)
    a, ap = _text("aaaa")  # 4 chars
    b, bp = _text("bbbbbb")  # 6 chars → total 10 ≥ window, benign
    await ctrl.emit(a, ap)
    assert sink.emitted == []  # still buffering
    assert ctrl.allows_live(ap) is False
    await ctrl.emit(b, bp)
    assert ctrl.mode == LIVE  # clean window resolved
    assert sink.emitted == [a, b]  # flushed in order
    assert sink.noted == [a, b]  # resume cache filled on flush
    c, cp = _text("ccc")
    await ctrl.emit(c, cp)
    assert sink.emitted == [a, b, c]  # subsequent prose live
    assert ctrl.allows_live(cp) is True


async def test_buffer_sensitive_window_escalates_to_hold():
    ctrl, sink = _ctrl(BUFFER, window=10)
    a, ap = _text("key sk-abcdefgh12345678")  # secret, ≥ window
    await ctrl.emit(a, ap)
    assert ctrl.mode == HOLD
    assert sink.emitted == []  # buffered prose discarded, never shown
    assert sink.noted == []
    b, bp = _text("more prose")
    await ctrl.emit(b, bp)
    assert sink.emitted == []  # HOLD suppresses subsequent prose
    assert ctrl.allows_live(bp) is False


async def test_buffer_nontext_passes_while_buffering():
    ctrl, sink = _ctrl(BUFFER, window=100)
    t, tp = _text("hi")
    n, np = _nontext()
    await ctrl.emit(t, tp)
    await ctrl.emit(n, np)
    assert sink.emitted == [n]  # non-text immediate, prose held
    assert ctrl.mode == BUFFER


async def test_flush_resolves_short_benign_answer():
    ctrl, sink = _ctrl(BUFFER, window=100)
    t, tp = _text("short")  # never reaches window
    await ctrl.emit(t, tp)
    assert sink.emitted == []
    await ctrl.flush()
    assert ctrl.mode == LIVE
    assert sink.emitted == [t]
    assert sink.noted == [t]


async def test_flush_resolves_short_sensitive_answer():
    ctrl, sink = _ctrl(BUFFER, window=100)
    t, tp = _text("sk-abcdefgh12345678")
    await ctrl.emit(t, tp)
    await ctrl.flush()
    assert ctrl.mode == HOLD
    assert sink.emitted == []  # discarded


async def test_buffer_injected_detector():
    class _Flag:
        detected = True

    ctrl, sink = _ctrl(BUFFER, window=5)
    ctrl._detector = lambda text: _Flag()
    t, tp = _text("benign")
    await ctrl.emit(t, tp)
    assert ctrl.mode == HOLD  # injected detector escalates regardless of text
    assert sink.emitted == []


# ── build_stream_controller (factory + signal derivation) ──────────────


async def test_factory_disabled_returns_none(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", False)
    assert await build_stream_controller(conv_id="conv1") is None


async def test_factory_enabled_no_signals_live(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", True)
    ctrl = await build_stream_controller(conv_id="conv1")
    assert ctrl is not None
    assert ctrl.mode == LIVE


async def test_factory_deletion_epoch_hold(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", True)
    await DELETION_EPOCH.advance("conversation", "conv1")
    ctrl = await build_stream_controller(conv_id="conv1")
    assert ctrl is not None
    assert ctrl.mode == HOLD


async def test_factory_memory_participation_buffer(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", True)
    await _mk_conv()
    async with db_module.SessionLocal() as s:
        await add_conv_memory(
            s, conv_id="conv1", author_agent_id="a1", kind="decision", content="remember X"
        )
        await s.commit()
    ctrl = await build_stream_controller(conv_id="conv1")
    assert ctrl is not None
    assert ctrl.mode == BUFFER


async def test_factory_explicit_high_sensitivity_hold(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", True)
    ctrl = await build_stream_controller(conv_id="conv1", high_sensitivity=True)
    assert ctrl is not None
    assert ctrl.mode == HOLD


async def test_factory_deletion_outranks_memory(fresh_db, monkeypatch):
    monkeypatch.setattr(settings, "release_stream_gate_enabled", True)
    await _mk_conv()
    await DELETION_EPOCH.advance("conversation", "conv1")
    async with db_module.SessionLocal() as s:
        await add_conv_memory(
            s, conv_id="conv1", author_agent_id="a1", kind="decision", content="remember X"
        )
        await s.commit()
    ctrl = await build_stream_controller(conv_id="conv1")
    assert ctrl is not None
    assert ctrl.mode == HOLD  # deletion wins over restricted memory
