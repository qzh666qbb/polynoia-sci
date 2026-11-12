"""``polynoia chat`` — thin HTTP/WebSocket client of a RUNNING Polynoia backend.

This CLI no longer spawns adapters in-process. It talks to the running backend
(REST + the per-conv WebSocket), so the backend owns the ``ConversationRow`` and
signs every tool-approval capability with ITS runtime secret — MCP tool calls
work exactly like they do from the browser.

**A running backend server is required.** Start one first, e.g.::

    uv run --directory apps/server python -m polynoia    # serves on :7780

Usage::

    # Single message
    uv run python -m polynoia.cli.chat --agent claudeCode --conv test01 "你好"

    # REPL mode (multi-turn over one WebSocket)
    uv run python -m polynoia.cli.chat --agent opencoder --repl

    # Raw UIMessageChunk JSON output (for debugging the protocol)
    uv run python -m polynoia.cli.chat --agent codex --raw "hello"

    # Different backend / unattended adapter testing (skips approval prompts)
    uv run python -m polynoia.cli.chat --agent codex \
        --server http://127.0.0.1:7780 --mode full_access "run the tests"

The server URL defaults to ``$POLYNOIA_API_BASE`` or ``http://127.0.0.1:7780``.
While a turn streams, pending tool approvals are surfaced as NOTICE lines on
stderr — approve them in the web UI (or via the decide endpoint). ``--mode
full_access`` skips the prompts for unattended runs; it is NOT an OS sandbox.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from contextlib import suppress
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
import websockets
from websockets.exceptions import WebSocketException

DEFAULT_SERVER = "http://127.0.0.1:7780"
# Seconds between tool-permissions polls while a turn is streaming.
APPROVAL_POLL_INTERVAL = 1.0

DIM = "\033[2m"
RESET = "\033[0m"


class BackendError(Exception):
    """The backend answered, but the request could not be completed."""


def _server_base(args: argparse.Namespace) -> str:
    return (args.server or os.environ.get("POLYNOIA_API_BASE") or DEFAULT_SERVER).rstrip("/")


def _ws_url(base: str, conv_id: str) -> str:
    """http(s) base → ws(s) URL of the per-conv WebSocket."""
    parts = urlsplit(base)
    scheme = {"http": "ws", "https": "wss"}.get(parts.scheme, parts.scheme)
    path = parts.path.rstrip("/") + f"/ws/conv/{conv_id}"
    return urlunsplit((scheme, parts.netloc, path, "", ""))


def _parse_frame(frame: str | bytes) -> dict | None:
    """Decode one SSE-style WS text frame (``data: {JSON}\\n\\n``) into a chunk."""
    if isinstance(frame, bytes):
        frame = frame.decode("utf-8", errors="replace")
    text = frame.strip()
    if text.startswith("data:"):
        text = text[len("data:"):].strip()
    if not text or text == "[DONE]":
        return None
    try:
        chunk = json.loads(text)
    except json.JSONDecodeError:
        return None
    return chunk if isinstance(chunk, dict) else None


def _brief(value: Any, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text[:limit] + ("…" if len(text) > limit else "")


class _Renderer:
    """Pretty-print UIMessageChunks, tracking any open streaming-delta line."""

    def __init__(self) -> None:
        self._in_delta = False

    def close_line(self) -> None:
        if self._in_delta:
            sys.stdout.write("\n")
            self._in_delta = False

    def feed(self, chunk: dict) -> None:
        t = chunk.get("type", "")
        if t in ("text-delta", "reasoning-delta"):
            delta = chunk.get("delta", "")
            sys.stdout.write(f"{DIM}{delta}{RESET}" if t == "reasoning-delta" else delta)
            sys.stdout.flush()
            self._in_delta = True
            return
        self.close_line()
        if t == "text-start":
            label = chunk.get("sender_label") or chunk.get("sender_id") or "agent"
            print(f"┌─ {label}")
        elif t in ("text-end", "reasoning-end", "start", "start-step", "finish-step",
                   "message-metadata"):
            pass  # lifecycle noise; close_line() already ended any delta run
        elif t == "reasoning-start":
            print(f"{DIM}┌─ thinking{RESET}")
        elif t in ("tool-input-available", "tool-output-available") or t.startswith("tool-"):
            self._tool(chunk, t)
        elif t == "data-user-message-ack":
            if (chunk.get("data") or {}).get("duplicate"):
                print("│  · duplicate message ignored")
        elif t == "data-agent-status":
            print(f"│  · agent status: {(chunk.get('data') or {}).get('status', '?')}")
        elif t.startswith("data-"):
            print(f"│  · {t[len('data-'):]}: {_brief(chunk.get('data'))}")
        else:
            print(f"│  ? unknown chunk type {t!r}")

    @staticmethod
    def _tool(chunk: dict, t: str) -> None:
        call_id = chunk.get("tool_call_id", "?")
        if "input" in chunk:
            name = chunk.get("tool_name") or t.removeprefix("tool-")
            print(f"│  ┌ tool {name} ({call_id}) input={_brief(chunk.get('input'))}")
        elif "output" in chunk:
            print(f"│  └ tool ({call_id}) output={_brief(chunk.get('output'))}")


async def _poll_approvals(http: httpx.AsyncClient, conv_id: str, seen: set[str]) -> None:
    """Best-effort NOTICE printer for newly pending tool approvals during a turn.

    Runs as a background task; never blocks or breaks the stream. Notices are
    de-duplicated by approval id (``seen`` is shared across REPL turns).
    """
    while True:
        # Cancellation still propagates: CancelledError is a BaseException.
        with suppress(Exception):
            resp = await http.get(f"/api/conversations/{conv_id}/tool-permissions")
            if resp.status_code == 200:
                for item in resp.json().get("pending") or []:
                    approval_id = item.get("id")
                    if not approval_id or approval_id in seen:
                        continue
                    seen.add(approval_id)
                    print(
                        f"NOTICE: pending tool approval {approval_id} — "
                        f"tool={item.get('tool_name')} agent={item.get('agent_id')} "
                        f"reason={item.get('reason')}\n"
                        f"  approve it in the web UI, or POST "
                        f"/api/conversations/{conv_id}/tool-approvals/{approval_id}/decide "
                        f'with {{"decision": "approve"}}',
                        file=sys.stderr,
                        flush=True,
                    )
        await asyncio.sleep(APPROVAL_POLL_INTERVAL)


async def _run_turn(
    ws: Any,
    http: httpx.AsyncClient,
    conv_id: str,
    *,
    agent: str,
    text: str,
    raw: bool,
    seen: set[str],
) -> bool:
    """Send one user_message and render chunks until ``finish``/``error``.

    Returns True only when the turn finished cleanly.
    """
    if not raw:
        print(f"\n> {text}")
    await ws.send(json.dumps(
        {"kind": "user_message", "text": text, "members": [agent]},
        ensure_ascii=False,
    ))
    poller = asyncio.create_task(_poll_approvals(http, conv_id, seen))
    renderer = _Renderer()
    try:
        async for frame in ws:
            chunk = _parse_frame(frame)
            if chunk is None:
                continue
            t = chunk.get("type", "")
            if raw:
                print(json.dumps(chunk, ensure_ascii=False), flush=True)
            if t == "data-user-message-nack":
                data = chunk.get("data") or {}
                print(
                    f"ERROR: message rejected: {data.get('reason', 'unknown reason')} "
                    f"(retryable={bool(data.get('retryable'))})",
                    file=sys.stderr,
                )
                return False
            if t == "error":
                print(f"ERROR: turn failed: {chunk.get('error_text', '')}", file=sys.stderr)
                return False
            if t == "finish":
                if not raw:
                    renderer.close_line()
                    print("└─ turn finished")
                return True
            if not raw:
                renderer.feed(chunk)
        print("ERROR: connection closed before the turn finished", file=sys.stderr)
        return False
    finally:
        poller.cancel()
        with suppress(asyncio.CancelledError):
            await poller


async def _validate_agent(http: httpx.AsyncClient, agent: str) -> bool:
    resp = await http.get("/api/agents")
    if resp.status_code != 200:
        raise BackendError(f"GET /api/agents → HTTP {resp.status_code}: {_brief(resp.text)}")
    ids = [a.get("id") for a in resp.json() if isinstance(a, dict) and a.get("id")]
    if agent in ids:
        return True
    print(f"ERROR: unknown agent '{agent}'. Available: {', '.join(ids)}", file=sys.stderr)
    return False


async def _ensure_conversation(http: httpx.AsyncClient, conv_id: str, agent: str) -> None:
    """GET first, POST only on 404 — POSTing a duplicate id 500s (IntegrityError)."""
    resp = await http.get(f"/api/conversations/{conv_id}")
    if resp.status_code == 200:
        return
    if resp.status_code != 404:
        raise BackendError(
            f"GET /api/conversations/{conv_id} → HTTP {resp.status_code}: {_brief(resp.text)}"
        )
    resp = await http.post("/api/conversations", json={
        "id": conv_id,
        "title": f"CLI · {agent}",
        "members": ["you", agent],
        "direct": True,
    })
    if resp.status_code >= 400:
        raise BackendError(f"POST /api/conversations → HTTP {resp.status_code}: {_brief(resp.text)}")


async def _apply_mode(http: httpx.AsyncClient, conv_id: str, mode: str) -> None:
    resp = await http.patch(
        f"/api/conversations/{conv_id}/tool-permissions",
        json={"mode": mode, "confirm_full_access": mode == "full_access"},
    )
    if resp.status_code >= 400:
        raise BackendError(
            f"PATCH /api/conversations/{conv_id}/tool-permissions → "
            f"HTTP {resp.status_code}: {_brief(resp.text)}"
        )
    if mode == "full_access":
        print(
            "WARNING: full_access mode — tool approval prompts are SKIPPED for this "
            "conversation. This is NOT an OS sandbox: tools still run with your user "
            "permissions inside the conv workspace.",
            file=sys.stderr,
        )


async def _repl(
    ws: Any,
    http: httpx.AsyncClient,
    conv_id: str,
    args: argparse.Namespace,
    seen: set[str],
) -> int:
    print("REPL mode — type a message, Ctrl-D to exit")
    while True:
        try:
            line = input("\n> ")
        except (EOFError, KeyboardInterrupt):
            print("\n[polynoia chat] exiting")
            return 0
        if not line.strip():
            continue
        await _run_turn(
            ws, http, conv_id, agent=args.agent, text=line, raw=args.raw, seen=seen,
        )


async def main_async(args: argparse.Namespace) -> int:
    if not args.repl and not args.message:
        print("ERROR: provide a message or use --repl", file=sys.stderr)
        return 4

    base = _server_base(args)
    conv_id = args.conv or f"cli-{int(time.time())}"
    print(f"[polynoia chat] server={base} agent={args.agent} conv={conv_id}", file=sys.stderr)
    seen_approvals: set[str] = set()

    try:
        # trust_env=False: never route localhost through HTTP(S)_PROXY.
        async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=30.0) as http:
            if not await _validate_agent(http, args.agent):
                return 2
            await _ensure_conversation(http, conv_id, args.agent)
            if args.mode:
                await _apply_mode(http, conv_id, args.mode)
            async with websockets.connect(_ws_url(base, conv_id), max_size=None) as ws:
                if args.repl:
                    return await _repl(ws, http, conv_id, args, seen_approvals)
                ok = await _run_turn(
                    ws, http, conv_id,
                    agent=args.agent, text=args.message, raw=args.raw, seen=seen_approvals,
                )
                return 0 if ok else 1
    except BackendError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 3
    except (httpx.HTTPError, OSError, WebSocketException) as exc:
        print(
            f"ERROR: cannot reach the Polynoia backend at {base} ({exc}).\n"
            "This CLI is a thin client and needs a running backend. Start one first "
            "(e.g. `uv run --directory apps/server python -m polynoia`), or point "
            "--server / POLYNOIA_API_BASE at a running instance.",
            file=sys.stderr,
        )
        return 3


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="polynoia.cli.chat",
        description=(
            "Thin HTTP/WebSocket client of a RUNNING Polynoia backend for "
            "end-to-end adapter testing (no browser needed)."
        ),
        epilog=(
            "The backend must be running (default http://127.0.0.1:7780); start it "
            "with `uv run --directory apps/server python -m polynoia`. Adapters are "
            "spawned by the backend, which owns the conversation row and signs "
            "tool-approval capabilities, so MCP tools work exactly as in the web "
            "UI. Pending approvals are printed as NOTICEs — approve them in the "
            "web UI, or use --mode full_access for unattended runs (skips prompts; "
            "NOT an OS sandbox)."
        ),
    )
    p.add_argument(
        "--agent",
        required=True,
        help="agent id as listed by GET /api/agents (e.g. claudeCode, opencoder, codex)",
    )
    p.add_argument(
        "--conv",
        help="conv id to reuse; created if missing (default: cli-<timestamp>)",
    )
    p.add_argument(
        "--server",
        help="backend base URL (default: $POLYNOIA_API_BASE or http://127.0.0.1:7780)",
    )
    p.add_argument(
        "--mode",
        choices=["manual", "auto", "full_access"],
        help="set the conv tool-approval mode (default: leave the existing mode untouched)",
    )
    p.add_argument(
        "--repl", action="store_true", help="multi-turn interactive REPL over one WebSocket"
    )
    p.add_argument(
        "--raw",
        action="store_true",
        help="print each received UIMessageChunk as a raw JSON line instead of pretty output",
    )
    p.add_argument(
        "message", nargs="?", help="message to send (omit if using --repl)"
    )
    return p


def main() -> int:
    args = _build_parser().parse_args()
    try:
        return asyncio.run(main_async(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
