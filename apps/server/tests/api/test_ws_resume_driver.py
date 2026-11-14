"""WS resume-driver tests (§13.4 live integration).

The conversation's WS connection consumes durable recovery resume intents by
re-driving the orphaned turn through the SAME retry primitive — exactly once
(atomic claim), never when the kill switch is off, never on a live turn.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi import WebSocketDisconnect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import polynoia.storage.db as db_module
from polynoia.api import routes
from polynoia.api import ws_conv as ws_module
from polynoia.api.execution import RUNTIME
from polynoia.domain.entities import Conversation, new_ulid
from polynoia.runtime import resume
from polynoia.runtime.coordinator import COORDINATOR as C
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.models import RuntimeRunRow


class ScriptedWebSocket:
    """Small same-loop WebSocket driver; no TestClient thread or real network."""

    _DISCONNECT = object()

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[str | object] = asyncio.Queue()
        self.sent: list[str] = []
        self.accepted = False

    async def accept(self) -> None:
        self.accepted = True

    async def receive_text(self) -> str:
        item = await self.incoming.get()
        if item is self._DISCONNECT:
            raise WebSocketDisconnect()
        assert isinstance(item, str)
        return item

    async def send_text(self, frame: str) -> None:
        self.sent.append(frame)

    async def disconnect(self) -> None:
        await self.incoming.put(self._DISCONNECT)


@pytest.fixture
async def ws_env(monkeypatch, tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/ws-resume.db",
        connect_args={"check_same_thread": False},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "SessionLocal", sessions)
    monkeypatch.setattr(routes, "SessionLocal", sessions)
    monkeypatch.setattr(ws_module, "SessionLocal", sessions)

    async def no_workspace_head(_conv_id: str) -> None:
        return None

    monkeypatch.setattr(ws_module, "_workspace_head_for_conv", no_workspace_head)
    async with engine.begin() as conn:
        await conn.run_sync(db_module.Base.metadata.create_all)

    conv_id = new_ulid()
    async with sessions() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="WS resume", members=["you"], direct=True),
        )
        await db.commit()

    yield conv_id, sessions

    for task in list(RUNTIME.dispatchers.get(conv_id, set())):
        if not task.done():
            task.cancel()
    for task in list(RUNTIME.inflight.get(conv_id, set())):
        if not task.done():
            task.cancel()
    await asyncio.gather(
        *list(RUNTIME.dispatchers.get(conv_id, set())),
        *list(RUNTIME.inflight.get(conv_id, set())),
        return_exceptions=True,
    )
    RUNTIME.maybe_prune_conv(conv_id)
    await engine.dispose()


async def _seed_intent(
    sessions, conv_id: str, *, turn_status: str = "failed"
) -> tuple[str, str]:
    """A terminal legacy turn + its ledgered Run carrying a resume intent."""
    turn_id = f"turn-{uuid.uuid4().hex[:12]}"
    await storage_repo.create_polynoia_turn(
        turn_id=turn_id,
        conv_id=conv_id,
        agent_id="agent-a",
        user_message_id="user-original",
        input_json={"text": "orphaned work"},
    )
    if turn_status != "running":
        await storage_repo.finish_polynoia_turn(turn_id, status=turn_status)
    rid = await C.create_root_run(conv_id=conv_id, root_turn_id=turn_id)
    async with sessions() as db:
        run = await db.get(RuntimeRunRow, rid)
        # Mirror the post-recovery state: the scanner finalized the Run back to
        # running and the resume hook left the intent.
        run.status = "running"
        run.resume_requested_at = datetime.now(UTC).replace(tzinfo=None)
        await db.commit()
    return rid, turn_id


def _capture(monkeypatch, conv_id: str) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    class FakePool:
        async def close_session(self, agent_id: str, requested_conv_id: str) -> None:
            captured["closed"] = (agent_id, requested_conv_id)

    def capture_dispatch(requested_conv_id: str, coro):
        assert requested_conv_id == conv_id
        assert coro.cr_frame is not None
        captured.update(coro.cr_frame.f_locals)
        coro.close()
        return object()

    monkeypatch.setattr(ws_module, "_spawn_dispatcher", capture_dispatch)
    monkeypatch.setattr(ws_module, "get_pool", lambda: FakePool())
    return captured


async def _connect_and_settle(ws: ScriptedWebSocket, conv_id: str) -> None:
    handler = asyncio.create_task(ws_module.ws_conv(ws, conv_id))
    try:
        # The resume driver runs before the receive loop; give it a moment.
        await asyncio.sleep(0.1)
    finally:
        await ws.disconnect()
        await asyncio.wait_for(handler, timeout=2.0)


async def test_connect_drives_resume_intent(ws_env, monkeypatch) -> None:
    conv_id, sessions = ws_env
    rid, turn_id = await _seed_intent(sessions, conv_id)
    captured = _capture(monkeypatch, conv_id)

    await _connect_and_settle(ScriptedWebSocket(), conv_id)

    assert captured.get("retry_of_turn_id") == turn_id
    assert captured.get("agent_id") == "agent-a"
    assert captured.get("text") == "orphaned work"
    assert captured.get("user_message_id") == "user-original"
    assert captured.get("closed") == ("agent-a", conv_id)
    async with sessions() as db:
        run = await db.get(RuntimeRunRow, rid)
        assert run.resume_requested_at is None  # intent consumed


async def test_second_connection_does_not_redrive(ws_env, monkeypatch) -> None:
    conv_id, sessions = ws_env
    rid, _turn_id = await _seed_intent(sessions, conv_id)
    captured = _capture(monkeypatch, conv_id)

    await _connect_and_settle(ScriptedWebSocket(), conv_id)
    assert "retry_of_turn_id" in captured
    first_turn = captured["turn_id_override"]

    captured.clear()
    await _connect_and_settle(ScriptedWebSocket(), conv_id)
    assert captured == {}  # claim CAS already consumed the intent
    async with sessions() as db:
        run = await db.get(RuntimeRunRow, rid)
        assert run.resume_requested_at is None
    assert first_turn  # sanity: the first drive really minted a new turn id


async def test_claimed_intent_not_driven(ws_env, monkeypatch) -> None:
    conv_id, sessions = ws_env
    rid, _turn_id = await _seed_intent(sessions, conv_id)
    assert await resume.claim_resume(rid) is True  # another tab won the claim
    captured = _capture(monkeypatch, conv_id)

    await _connect_and_settle(ScriptedWebSocket(), conv_id)
    assert captured == {}


async def test_resume_kill_switch_leaves_intent(ws_env, monkeypatch) -> None:
    conv_id, sessions = ws_env
    rid, _turn_id = await _seed_intent(sessions, conv_id)
    monkeypatch.setattr(settings, "runtime_resume_enabled", False)
    captured = _capture(monkeypatch, conv_id)

    await _connect_and_settle(ScriptedWebSocket(), conv_id)
    assert captured == {}
    async with sessions() as db:
        run = await db.get(RuntimeRunRow, rid)
        assert run.resume_requested_at is not None  # untouched


async def test_live_turn_not_redriven(ws_env, monkeypatch) -> None:
    conv_id, sessions = ws_env
    rid, _turn_id = await _seed_intent(sessions, conv_id, turn_status="running")
    captured = _capture(monkeypatch, conv_id)

    await _connect_and_settle(ScriptedWebSocket(), conv_id)
    assert captured == {}  # _replay_turn refuses a running turn
    async with sessions() as db:
        run = await db.get(RuntimeRunRow, rid)
        assert run.resume_requested_at is None  # claimed, then skipped


async def test_status_query_drives_intent_left_while_open(ws_env, monkeypatch) -> None:
    """Recovery may leave an intent while the WS is already connected."""
    conv_id, sessions = ws_env
    captured = _capture(monkeypatch, conv_id)

    ws = ScriptedWebSocket()
    handler = asyncio.create_task(ws_module.ws_conv(ws, conv_id))
    try:
        rid, turn_id = await _seed_intent(sessions, conv_id)
        await ws.incoming.put(json.dumps({"kind": "agent_status_query"}))
        for _ in range(200):
            if "retry_of_turn_id" in captured:
                break
            await asyncio.sleep(0.01)
        assert captured.get("retry_of_turn_id") == turn_id
        async with sessions() as db:
            run = await db.get(RuntimeRunRow, rid)
            assert run.resume_requested_at is None
    finally:
        await ws.disconnect()
        await asyncio.wait_for(handler, timeout=2.0)