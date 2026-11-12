"""CLI thin-client regressions: no real backend, adapters, or network.

HTTP is served by ``httpx.MockTransport``; the WebSocket is an in-memory fake
scripted with SSE-style ``data: {...}\\n\\n`` frames (see ``FakeWS``).
"""
from __future__ import annotations

import asyncio
import json
import sys
from types import SimpleNamespace

import httpx
import pytest
import websockets

from polynoia.cli import chat


def _frame(chunk: dict) -> str:
    return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"


def _default_frames() -> list[str]:
    return [
        _frame({"type": "data-user-message-ack", "id": "m1", "data": {"duplicate": False}}),
        _frame({"type": "text-start", "id": "p1", "sender_label": "Claude Code",
                "sender_id": "claudeCode"}),
        _frame({"type": "text-delta", "id": "p1", "delta": "Hel"}),
        _frame({"type": "text-delta", "id": "p1", "delta": "lo"}),
        _frame({"type": "text-end", "id": "p1"}),
        _frame({"type": "finish"}),
    ]


class FakeWS:
    """In-memory stand-in for a websockets client connection.

    ``send`` records decoded frames; iteration replays the scripted frames
    (once per turn, so REPL tests can reuse the same script).
    """

    def __init__(self, frames: list[str] | None = None):
        self.frames = list(frames) if frames is not None else _default_frames()
        self.sent: list[dict] = []
        self.frame_delay = 0.0
        self._recv_queue = list(self.frames)

    async def send(self, payload: str) -> None:
        self.sent.append(json.loads(payload))

    async def recv(self) -> str:
        if not self._recv_queue:
            raise websockets.exceptions.ConnectionClosedOK(None, None)
        return self._recv_queue.pop(0)

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for frame in self.frames:
            if self.frame_delay:
                await asyncio.sleep(self.frame_delay)
            yield frame


class FakeConnect:
    """Replacement for ``websockets.connect``: records URLs, yields the FakeWS."""

    def __init__(self, ws: FakeWS):
        self.ws = ws
        self.urls: list[str] = []
        self.error: Exception | None = None

    def __call__(self, url, **kwargs):
        self.urls.append(url)
        return self

    async def __aenter__(self):
        if self.error is not None:
            raise self.error
        return self.ws

    async def __aexit__(self, *exc):
        return False


class FakeBackend:
    """Route-level stand-in for the FastAPI backend (via httpx.MockTransport)."""

    def __init__(self):
        self.agents = [
            {"id": "claudeCode", "name": "Claude Code",
             "setup": {"adapter_id": "claudeCode"}, "online": True},
            {"id": "codex", "name": "Codex", "setup": {"adapter_id": "codex"}, "online": False},
        ]
        self.convs: dict[str, dict] = {}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.urls: list[str] = []
        self.pending: list[dict] = []
        self.mode = "manual"
        self.agents_status = 200
        self.http_error: Exception | None = None

    def snapshot(self) -> dict:
        return {"mode": self.mode, "sandbox": "workspace-only", "pending": self.pending}

    def paths(self, method: str) -> list[str]:
        return [p for m, p, _ in self.requests if m == method]

    def bodies(self, method: str, path: str) -> list[dict]:
        return [b for m, p, b in self.requests if m == method and p == path]

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.http_error is not None:
            raise self.http_error
        method, path = request.method, request.url.path
        body = json.loads(request.content) if request.content else None
        self.requests.append((method, path, body))
        self.urls.append(str(request.url))
        if method == "GET" and path == "/api/agents":
            return httpx.Response(self.agents_status, json=self.agents)
        if method == "POST" and path == "/api/conversations":
            if body["id"] in self.convs:
                # The real endpoint does session.add+flush → IntegrityError → 500.
                return httpx.Response(500, text="IntegrityError: duplicate conv id")
            self.convs[body["id"]] = body
            return httpx.Response(200, json=body)
        if path.startswith("/api/conversations/"):
            conv_id = path.split("/")[3]
            if path.endswith("/tool-permissions"):
                if method == "GET":
                    return httpx.Response(200, json=self.snapshot())
                if method == "PATCH":
                    if body["mode"] == "full_access" and not body.get("confirm_full_access"):
                        return httpx.Response(
                            400, json={"detail": "full access requires explicit confirmation"},
                        )
                    self.mode = body["mode"]
                    return httpx.Response(200, json=self.snapshot())
            if method == "GET":
                if conv_id in self.convs:
                    return httpx.Response(200, json=self.convs[conv_id])
                return httpx.Response(404, json={"detail": "conversation not found"})
        return httpx.Response(404, json={"detail": f"no fake route for {method} {path}"})


@pytest.fixture
def rig(monkeypatch):
    backend = FakeBackend()
    ws = FakeWS()
    connect = FakeConnect(ws)
    real_client = httpx.AsyncClient

    def client_factory(**kwargs):
        kwargs["transport"] = httpx.MockTransport(backend.handler)
        return real_client(**kwargs)

    monkeypatch.setattr(chat.httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(chat.websockets, "connect", connect)
    monkeypatch.setattr(chat, "APPROVAL_POLL_INTERVAL", 0.01)
    monkeypatch.delenv("POLYNOIA_API_BASE", raising=False)
    return SimpleNamespace(backend=backend, ws=ws, connect=connect)


async def run_cli(*argv: str) -> int:
    args = chat._build_parser().parse_args(list(argv))
    return await chat.main_async(args)


# ── agent validation ─────────────────────────────────────────────


async def test_unknown_agent_exits_2(rig, capsys):
    rc = await run_cli("--agent", "nope", "--conv", "c1", "hi")
    assert rc == 2
    err = capsys.readouterr().err
    assert "nope" in err and "claudeCode" in err and "codex" in err
    assert rig.connect.urls == []
    assert rig.backend.paths("POST") == []


async def test_agents_endpoint_failure_exits_3(rig, capsys):
    rig.backend.agents_status = 500
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc == 3
    assert "/api/agents" in capsys.readouterr().err


# ── conversation ensure (GET first, POST only on 404) ────────────


async def test_creates_conv_when_missing(rig, capsys):
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 0
    backend = rig.backend
    assert ("GET", "/api/conversations/c1", None) in backend.requests
    posts = backend.bodies("POST", "/api/conversations")
    assert len(posts) == 1
    assert posts[0]["id"] == "c1"
    assert posts[0]["members"] == ["you", "claudeCode"]
    assert posts[0]["direct"] is True
    assert posts[0]["title"]
    # GET must precede POST (duplicate POST would 500).
    methods = [m for m, p, _ in backend.requests if p in ("/api/conversations/c1", "/api/conversations")]
    assert methods == ["GET", "POST"]
    assert rig.ws.sent == [{"kind": "user_message", "text": "hello", "members": ["claudeCode"]}]
    assert rig.connect.urls == ["ws://127.0.0.1:7780/ws/conv/c1"]
    assert "Hello" in capsys.readouterr().out


async def test_reuses_existing_conv_without_post(rig):
    rig.backend.convs["c1"] = {"id": "c1", "title": "existing", "members": ["you", "claudeCode"]}
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 0
    assert rig.backend.paths("POST") == []
    assert ("GET", "/api/conversations/c1", None) in rig.backend.requests


async def test_default_conv_id_is_cli_timestamp(rig):
    rc = await run_cli("--agent", "codex", "hi")
    assert rc == 0
    posts = rig.backend.bodies("POST", "/api/conversations")
    assert len(posts) == 1
    assert posts[0]["id"].startswith("cli-")


# ── --mode / tool-permissions PATCH ──────────────────────────────


async def test_mode_full_access_sends_confirm_and_warns(rig, capsys):
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "--mode", "full_access", "hi")
    assert rc == 0
    patches = rig.backend.bodies("PATCH", "/api/conversations/c1/tool-permissions")
    assert patches == [{"mode": "full_access", "confirm_full_access": True}]
    err = capsys.readouterr().err
    assert "full_access" in err and "sandbox" in err.lower()


async def test_mode_auto_sends_confirm_false(rig):
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "--mode", "auto", "hi")
    assert rc == 0
    patches = rig.backend.bodies("PATCH", "/api/conversations/c1/tool-permissions")
    assert patches == [{"mode": "auto", "confirm_full_access": False}]


async def test_mode_omitted_leaves_permissions_untouched(rig):
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc == 0
    assert rig.backend.paths("PATCH") == []


# ── streaming / turn lifecycle ───────────────────────────────────


async def test_single_shot_streams_deltas_and_stops_at_finish(rig, capsys):
    rig.ws.frames.append(_frame({"type": "text-delta", "id": "p2", "delta": "AFTER-FINISH"}))
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 0
    out = capsys.readouterr().out
    assert "Hello" in out
    assert "AFTER-FINISH" not in out


async def test_error_chunk_is_nonzero(rig, capsys):
    rig.ws.frames = [_frame({"type": "error", "error_text": "adapter exploded"})]
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc != 0
    assert "adapter exploded" in capsys.readouterr().err


async def test_nack_prints_reason_and_ends_turn(rig, capsys):
    rig.ws.frames = [
        _frame({"type": "data-user-message-nack", "id": "m1",
                "data": {"reason": "agent busy", "retryable": True}}),
        _frame({"type": "text-delta", "id": "p1", "delta": "NEVER"}),
    ]
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc != 0
    captured = capsys.readouterr()
    assert "agent busy" in captured.err
    assert "NEVER" not in captured.out


async def test_raw_prints_json_lines(rig, capsys):
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "--raw", "hello")
    assert rc == 0
    out = capsys.readouterr().out
    chunks = [json.loads(line) for line in out.splitlines() if line.strip()]
    assert [c["type"] for c in chunks] == [
        "data-user-message-ack", "text-start", "text-delta", "text-delta", "text-end", "finish",
    ]
    assert "┌" not in out


async def test_done_sentinel_and_garbage_ignored(rig, capsys):
    rig.ws.frames = ["data: [DONE]\n\n", "not json", *_default_frames()]
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc == 0
    assert "Hello" in capsys.readouterr().out


async def test_tool_and_data_cards_render(rig, capsys):
    rig.ws.frames = [
        _frame({"type": "tool-input-available", "tool_call_id": "t1",
                "tool_name": "bash", "input": {"command": "ls"}}),
        _frame({"type": "tool-output-available", "tool_call_id": "t1",
                "output": {"stdout": "file.txt"}}),
        _frame({"type": "data-agent-status", "data": {"status": "running"}}),
        _frame({"type": "finish"}),
    ]
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc == 0
    out = capsys.readouterr().out
    assert "bash" in out and "t1" in out and "running" in out


async def test_ws_closed_without_finish_is_nonzero(rig, capsys):
    rig.ws.frames = [_frame({"type": "text-delta", "id": "p1", "delta": "partial"})]
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc != 0
    assert "closed" in capsys.readouterr().err


# ── pending-approval poller ──────────────────────────────────────


async def test_pending_approval_notice_printed_once(rig, capsys):
    rig.backend.pending = [{
        "id": "appr-1", "conv_id": "c1", "agent_id": "claudeCode", "tool_name": "bash",
        "args": {"command": "ls"}, "mode": "manual", "reason": "shell command needs approval",
        "status": "pending", "created_at": "2026-01-01T00:00:00Z",
        "expires_at": "2026-01-01T00:05:00Z",
    }]
    # Let the ~10ms poller observe the pending row while the turn streams.
    rig.ws.frame_delay = 0.05
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 0
    err = capsys.readouterr().err
    notices = [line for line in err.splitlines() if line.startswith("NOTICE:")]
    assert len(notices) == 1  # de-duplicated by approval id across polls
    assert "appr-1" in notices[0]
    assert "bash" in notices[0]
    assert "claudeCode" in notices[0]
    assert "shell command needs approval" in notices[0]
    assert "/tool-approvals/appr-1/decide" in err  # actionable hint


# ── connection / usage errors ────────────────────────────────────


async def test_backend_down_exits_3_with_hint(rig, capsys):
    rig.backend.http_error = httpx.ConnectError("connection refused")
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 3
    err = capsys.readouterr().err
    assert "--server" in err and "backend" in err.lower()


async def test_ws_refused_exits_3(rig, capsys):
    rig.connect.error = ConnectionRefusedError("ws refused")
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hello")
    assert rc == 3
    assert "--server" in capsys.readouterr().err


async def test_no_message_no_repl_exits_4(rig, capsys):
    rc = await run_cli("--agent", "claudeCode")
    assert rc == 4
    assert "message" in capsys.readouterr().err
    assert rig.connect.urls == []
    assert rig.backend.requests == []


# ── server URL resolution ────────────────────────────────────────


async def test_server_flag_strips_slash_and_swaps_scheme(rig):
    rc = await run_cli(
        "--agent", "claudeCode", "--server", "https://example.com/", "--conv", "c1", "hi",
    )
    assert rc == 0
    assert rig.connect.urls == ["wss://example.com/ws/conv/c1"]
    assert all(u.startswith("https://example.com/") for u in rig.backend.urls)


async def test_env_base_url_used_when_no_flag(rig, monkeypatch):
    monkeypatch.setenv("POLYNOIA_API_BASE", "http://127.0.0.1:9999/")
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "hi")
    assert rc == 0
    assert rig.connect.urls == ["ws://127.0.0.1:9999/ws/conv/c1"]
    assert all(u.startswith("http://127.0.0.1:9999/") for u in rig.backend.urls)


# ── REPL ─────────────────────────────────────────────────────────


async def test_repl_two_turns_one_connection(rig, monkeypatch, capsys):
    lines = iter(["first", "second"])

    def fake_input(prompt=""):
        try:
            return next(lines)
        except StopIteration:
            raise EOFError from None

    monkeypatch.setattr("builtins.input", fake_input)
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "--repl")
    assert rc == 0
    assert len(rig.connect.urls) == 1
    assert [m["text"] for m in rig.ws.sent] == ["first", "second"]
    assert capsys.readouterr().out.count("Hello") == 2


async def test_repl_ctrl_c_at_prompt_exits_cleanly(rig, monkeypatch):
    def fake_input(prompt=""):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", fake_input)
    rc = await run_cli("--agent", "claudeCode", "--conv", "c1", "--repl")
    assert rc == 0


# ── main() wrapper ───────────────────────────────────────────────


def test_main_keyboardinterrupt_returns_130(monkeypatch):
    async def boom(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(chat, "main_async", boom)
    monkeypatch.setattr(sys, "argv", ["chat", "--agent", "claudeCode", "hi"])
    assert chat.main() == 130