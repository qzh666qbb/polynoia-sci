"""Polynoia pure-API ACP bridge.

A bundled ACP *agent* (no third-party host CLI) that connects directly to an
LLM API — OpenAI-compatible or Anthropic — and drives an agent loop whose only
tools are the injected Polynoia MCP server. Polynoia stays the ACP client; this
process is the ACP agent, so the existing ``GenericAcpAdapter`` lifecycle, PAP
translation and permission machinery are reused unchanged.

Tool approval is enforced server-side by the Polynoia MCP gate
(``ToolApproval`` -> FastAPI ``classify_tool``), exactly like the host-CLI
adapters. This bridge exposes no native tool surface and relaxes nothing: every
tool frame carries the controlled ``polynoia-mcp-only`` provenance envelope.

Run as: ``python -m polynoia.adapters.api_bridge``.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import acp
from acp import PROTOCOL_VERSION, RequestError, run_agent
from acp.schema import (
    AgentCapabilities,
    Implementation,
    InitializeResponse,
    McpCapabilities,
    McpServerStdio,
    NewSessionResponse,
    PromptCapabilities,
    PromptResponse,
)
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

# Hard ceiling on tool rounds in one turn so a model that never stops calling
# tools cannot spin forever. Reaching it is reported honestly as a stop reason.
_MAX_TOOL_ROUNDS = 40
_DEFAULT_MAX_TOKENS = 8192
# The MCP gate waits on a human for effectful tools; the client read timeout
# must outlast that wait (mirrors the controlled DeepSeek bridge's 30 min).
_MCP_READ_TIMEOUT = timedelta(seconds=1800)

_TOOL_KINDS = {
    "read": "read",
    "recall": "read",
    "grep": "search",
    "glob": "search",
    "write": "edit",
    "edit": "edit",
    "resolve_conflict": "edit",
    "bash": "execute",
    "run_background": "execute",
    "wait": "execute",
}


def _sanitize_proxy_env(env: dict[str, str] | None = None) -> None:
    """Unbracket IPv6 hosts in NO_PROXY so httpx can build its proxy mounts.

    Some hosts ship ``NO_PROXY=...,[::1],...``; this httpx version mis-parses the
    bracketed form and raises InvalidURL when a proxy is also set. Normalizing to
    ``::1`` preserves the exclusion semantics and the user's egress policy.
    """
    target = os.environ if env is None else env
    for key in ("NO_PROXY", "no_proxy"):
        value = target.get(key)
        if not value:
            continue
        target[key] = ",".join(
            token.strip().strip("[]") for token in value.split(",") if token.strip()
        )


def _infer_provider(model: str, base_url: str | None) -> str:
    # A custom endpoint is OpenAI-compatible by default. Model names are NOT a
    # reliable protocol signal — OpenAI-compatible gateways routinely serve
    # claude-named models — so only the endpoint host (or an explicit override)
    # selects the Anthropic wire. The model-name fallback applies solely to the
    # native Anthropic API (no custom base URL).
    if "anthropic" in (base_url or "").lower():
        return "anthropic"
    if not base_url and (model or "").lower().startswith("claude"):
        return "anthropic"
    return "openai"


@dataclass(frozen=True)
class BridgeConfig:
    provider: str
    model: str
    api_key: str
    base_url: str | None
    max_tokens: int
    temperature: float | None

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> BridgeConfig:
        source = os.environ if env is None else env
        model = (source.get("POLYNOIA_LLM_MODEL") or "").strip()
        api_key = (source.get("POLYNOIA_LLM_API_KEY") or "").strip()
        base_url = (source.get("POLYNOIA_LLM_API_BASE_URL") or "").strip() or None
        provider = (source.get("POLYNOIA_LLM_PROVIDER") or "").strip().lower()
        if provider not in ("openai", "anthropic"):
            provider = _infer_provider(model, base_url)
        if not model:
            raise RuntimeError("POLYNOIA_LLM_MODEL is required for the API bridge")
        if not api_key:
            raise RuntimeError("POLYNOIA_LLM_API_KEY is required for the API bridge")
        try:
            max_tokens = int(source.get("POLYNOIA_LLM_MAX_TOKENS") or _DEFAULT_MAX_TOKENS)
        except ValueError:
            max_tokens = _DEFAULT_MAX_TOKENS
        raw_temp = source.get("POLYNOIA_LLM_TEMPERATURE")
        temperature: float | None = None
        if raw_temp:
            with contextlib.suppress(ValueError):
                temperature = float(raw_temp)
        return cls(
            provider=provider,
            model=model,
            api_key=api_key,
            base_url=base_url,
            max_tokens=max(1, max_tokens),
            temperature=temperature,
        )


@dataclass
class _Session:
    id: str
    cwd: str
    config: BridgeConfig
    mcp_stack: contextlib.AsyncExitStack
    mcp: ClientSession
    client: Any
    tools: list[Any]
    tool_names: set[str]
    cancel: asyncio.Event
    system: str | None = None
    system_sent: bool = False
    history: list[dict[str, Any]] = field(default_factory=list)


def _split_system_prompt(blocks: list[Any]) -> tuple[str | None, list[Any]]:
    """Extract the ``[SYSTEM]...[USER]`` framing Polynoia prepends on turn one.

    ACP has no native system field, so ``GenericAcpSession`` embeds the persona in
    the first user message. Split it back out into a proper LLM system message.
    """
    for index, block in enumerate(blocks):
        if getattr(block, "type", None) != "text":
            continue
        text = getattr(block, "text", "") or ""
        if not text.startswith("[SYSTEM]\n"):
            break
        rest = text[len("[SYSTEM]\n"):]
        marker = "\n\n[USER]\n"
        cut = rest.find(marker)
        if cut < 0:
            break
        system = rest[:cut]
        user_text = rest[cut + len(marker):]
        updated = list(blocks)
        updated[index] = acp.text_block(user_text)
        return system, updated
    return None, blocks


def _render_mcp_result(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", None) or []:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append(getattr(block, "text", "") or "")
        elif kind == "resource":
            resource = getattr(block, "resource", None)
            text = getattr(resource, "text", None)
            parts.append(text if isinstance(text, str) else "[embedded resource]")
        else:
            parts.append(f"[{kind or 'unknown'} content omitted]")
    return "\n".join(parts)


def _blocks_to_openai(blocks: list[Any]) -> Any:
    parts: list[dict[str, Any]] = []
    for block in blocks:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append({"type": "text", "text": getattr(block, "text", "") or ""})
        elif kind == "image":
            mime = getattr(block, "mime_type", None) or "image/png"
            data = getattr(block, "data", "") or ""
            parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}})
        elif kind == "resource_link":
            name = getattr(block, "name", None) or "attachment"
            uri = getattr(block, "uri", "") or ""
            parts.append({"type": "text", "text": f"[附件: {name} ({uri})]"})
        else:
            parts.append({"type": "text", "text": f"[{kind or 'unknown'} 附件]"})
    if parts and all(part["type"] == "text" for part in parts):
        return "\n".join(part["text"] for part in parts)
    return parts


def _blocks_to_anthropic(blocks: list[Any]) -> Any:
    parts: list[dict[str, Any]] = []
    for block in blocks:
        kind = getattr(block, "type", None)
        if kind == "text":
            parts.append({"type": "text", "text": getattr(block, "text", "") or ""})
        elif kind == "image":
            mime = getattr(block, "mime_type", None) or "image/png"
            data = getattr(block, "data", "") or ""
            parts.append(
                {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
            )
        elif kind == "resource_link":
            name = getattr(block, "name", None) or "attachment"
            uri = getattr(block, "uri", "") or ""
            parts.append({"type": "text", "text": f"[附件: {name} ({uri})]"})
        else:
            parts.append({"type": "text", "text": f"[{kind or 'unknown'} 附件]"})
    if parts and all(part["type"] == "text" for part in parts):
        return "\n".join(part["text"] for part in parts)
    return parts


def _mcp_tool_schema(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "inputSchema", None)
    if not isinstance(schema, dict) or not schema:
        schema = {"type": "object", "properties": {}}
    return schema


class PolynoiaApiBridge:
    """ACP agent backed by a direct LLM API call and the Polynoia MCP tools."""

    def __init__(self, config: BridgeConfig | None = None) -> None:
        self._config = config or BridgeConfig.from_env()
        self._sessions: dict[str, _Session] = {}
        self._conn: Any = None

    # ── ACP agent surface ───────────────────────────────────

    def on_connect(self, conn: Any) -> None:
        self._conn = conn

    async def initialize(
        self,
        protocol_version: int,
        client_capabilities: Any = None,
        client_info: Any = None,
        **kwargs: Any,
    ) -> InitializeResponse:
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(
                load_session=False,
                prompt_capabilities=PromptCapabilities(
                    image=True, audio=False, embedded_context=True
                ),
                mcp_capabilities=McpCapabilities(http=False, sse=False, acp=False),
            ),
            agent_info=Implementation(
                name="polynoia-api-bridge",
                title="Polynoia API Bridge",
                version="0.1.0",
            ),
        )

    async def new_session(
        self,
        cwd: str,
        additional_directories: list[str] | None = None,
        mcp_servers: list[Any] | None = None,
        **kwargs: Any,
    ) -> NewSessionResponse:
        server = next(
            (
                item
                for item in (mcp_servers or [])
                if isinstance(item, McpServerStdio) and item.name == "polynoia"
            ),
            None,
        )
        if server is None:
            raise RequestError.invalid_params(
                "exactly one stdio MCP server named 'polynoia' is required"
            )
        env = {item.name: item.value for item in (server.env or [])}
        params = StdioServerParameters(
            command=server.command,
            args=list(server.args or []),
            env=env,
            cwd=cwd,
        )
        stack = contextlib.AsyncExitStack()
        try:
            read_stream, write_stream = await stack.enter_async_context(stdio_client(params))
            mcp = await stack.enter_async_context(ClientSession(read_stream, write_stream))
            await mcp.initialize()
            tools = await self._list_all_tools(mcp)
        except Exception:
            await stack.aclose()
            raise
        client = self._build_llm_client(self._config)
        session = _Session(
            id=uuid.uuid4().hex,
            cwd=cwd,
            config=self._config,
            mcp_stack=stack,
            mcp=mcp,
            client=client,
            tools=tools,
            tool_names={tool.name for tool in tools},
            cancel=asyncio.Event(),
        )
        self._sessions[session.id] = session
        return NewSessionResponse(session_id=session.id)

    async def close_session(self, session_id: str, **kwargs: Any) -> None:
        session = self._sessions.pop(session_id, None)
        if session is not None:
            session.cancel.set()
            await self._dispose_session(session)
        return None

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        session = self._sessions.get(session_id)
        if session is not None:
            session.cancel.set()

    async def prompt(
        self, session_id: str, prompt: list[Any], **kwargs: Any
    ) -> PromptResponse:
        session = self._sessions.get(session_id)
        if session is None:
            raise RequestError.invalid_params(f"unknown session {session_id!r}")
        session.cancel.clear()
        blocks = list(prompt)
        if not session.system_sent:
            system, blocks = _split_system_prompt(blocks)
            if system:
                session.system = system
            session.system_sent = True
        if session.config.provider == "anthropic":
            stop_reason = await self._anthropic_turn(session, blocks)
        else:
            stop_reason = await self._openai_turn(session, blocks)
        return PromptResponse(stop_reason=stop_reason)

    # ── LLM clients ─────────────────────────────────────────

    @staticmethod
    def _build_llm_client(config: BridgeConfig) -> Any:
        if config.provider == "anthropic":
            from anthropic import AsyncAnthropic

            return AsyncAnthropic(api_key=config.api_key, base_url=config.base_url)
        from openai import AsyncOpenAI

        return AsyncOpenAI(api_key=config.api_key, base_url=config.base_url)

    @staticmethod
    async def _list_all_tools(mcp: ClientSession) -> list[Any]:
        tools: list[Any] = []
        cursor: str | None = None
        while True:
            page = await mcp.list_tools(cursor=cursor)
            tools.extend(page.tools)
            cursor = getattr(page, "nextCursor", None)
            if not cursor:
                return tools

    @staticmethod
    async def _dispose_session(session: _Session) -> None:
        with contextlib.suppress(Exception):
            await session.client.close()
        with contextlib.suppress(Exception):
            await session.mcp_stack.aclose()

    # ── notification helpers (controlled polynoia-mcp-only envelope) ──

    async def _emit_text(self, session_id: str, message_id: str, text: str) -> None:
        if not text:
            return
        chunk = acp.update_agent_message_text(text)
        chunk.message_id = message_id
        await self._conn.session_update(session_id, chunk)

    def _tool_meta(self, name: str) -> dict[str, Any]:
        return {
            "is_mcp_tool_call": True,
            "toolName": name,
            "polynoia": {
                "source": "mcp",
                "provider": "api-bridge",
                "server": "polynoia",
                "tool": name,
            },
        }

    async def _emit_tool_start(
        self, session_id: str, call_id: str, name: str, args: dict[str, Any]
    ) -> None:
        frame = acp.start_tool_call(
            call_id,
            name,
            kind=_TOOL_KINDS.get(name, "other"),
            status="in_progress",
            raw_input={**args, "server": "polynoia", "tool": name},
        )
        frame.field_meta = self._tool_meta(name)
        await self._conn.session_update(session_id, frame)

    async def _emit_tool_done(
        self, session_id: str, call_id: str, name: str, result_text: str, is_error: bool
    ) -> None:
        frame = acp.update_tool_call(
            call_id,
            status="failed" if is_error else "completed",
            content=[acp.tool_content(acp.text_block(result_text))],
            raw_output={"server": "polynoia", "tool": name},
        )
        frame.field_meta = self._tool_meta(name)
        await self._conn.session_update(session_id, frame)

    async def _call_tool(
        self, session: _Session, name: str, args: dict[str, Any]
    ) -> tuple[str, bool]:
        if name not in session.tool_names:
            return json.dumps({"error": f"tool {name!r} is not available"}), True
        try:
            result = await session.mcp.call_tool(
                name, args, read_timeout_seconds=_MCP_READ_TIMEOUT
            )
        except Exception as exc:  # tool transport failure -> retryable result
            return json.dumps({"error": f"{type(exc).__name__}: {exc}"}), True
        return _render_mcp_result(result), bool(getattr(result, "isError", False))

    # ── OpenAI-compatible agent loop ────────────────────────

    async def _openai_turn(self, session: _Session, blocks: list[Any]) -> str:
        session.history.append({"role": "user", "content": _blocks_to_openai(blocks)})
        tools = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": getattr(tool, "description", None) or "",
                    "parameters": _mcp_tool_schema(tool),
                },
            }
            for tool in session.tools
        ]
        rounds = 0
        while True:
            if session.cancel.is_set():
                return "cancelled"
            rounds += 1
            if rounds > _MAX_TOOL_ROUNDS:
                return "max_turn_requests"
            message_id = uuid.uuid4().hex
            messages = (
                [{"role": "system", "content": session.system}] if session.system else []
            ) + session.history
            request: dict[str, Any] = {
                "model": session.config.model,
                "messages": messages,
                "stream": True,
                "max_tokens": session.config.max_tokens,
            }
            if tools:
                request["tools"] = tools
            if session.config.temperature is not None:
                request["temperature"] = session.config.temperature
            stream = await session.client.chat.completions.create(**request)
            text_acc, calls = await self._consume_openai_stream(session, stream, message_id)
            if session.cancel.is_set():
                return "cancelled"
            if not calls:
                session.history.append({"role": "assistant", "content": text_acc})
                return "end_turn"
            ordered = [
                (call["id"] or f"call_{uuid.uuid4().hex[:12]}", call["name"], call["args"] or "{}")
                for _, call in sorted(calls.items())
            ]
            session.history.append(
                {
                    "role": "assistant",
                    "content": text_acc or None,
                    "tool_calls": [
                        {"id": cid, "type": "function", "function": {"name": nm, "arguments": ar}}
                        for cid, nm, ar in ordered
                    ],
                }
            )
            for call_id, name, raw_args in ordered:
                if session.cancel.is_set():
                    return "cancelled"
                args = _parse_tool_args(raw_args)
                await self._emit_tool_start(session.id, call_id, name, args)
                result_text, is_error = await self._call_tool(session, name, args)
                await self._emit_tool_done(session.id, call_id, name, result_text, is_error)
                session.history.append(
                    {"role": "tool", "tool_call_id": call_id, "content": result_text}
                )

    async def _consume_openai_stream(
        self, session: _Session, stream: Any, message_id: str
    ) -> tuple[str, dict[int, dict[str, str]]]:
        text_acc = ""
        calls: dict[int, dict[str, str]] = {}

        async def _pump() -> None:
            nonlocal text_acc
            async for chunk in stream:
                if session.cancel.is_set():
                    return
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                if getattr(delta, "content", None):
                    text_acc += delta.content
                    await self._emit_text(session.id, message_id, delta.content)
                for tool_call in getattr(delta, "tool_calls", None) or []:
                    acc = calls.setdefault(
                        tool_call.index, {"id": "", "name": "", "args": ""}
                    )
                    if tool_call.id:
                        acc["id"] = tool_call.id
                    function = getattr(tool_call, "function", None)
                    if function is not None:
                        if getattr(function, "name", None):
                            acc["name"] += function.name
                        if getattr(function, "arguments", None):
                            acc["args"] += function.arguments

        await self._race_cancel(session, _pump(), stream)
        return text_acc, calls

    # ── Anthropic agent loop ────────────────────────────────

    async def _anthropic_turn(self, session: _Session, blocks: list[Any]) -> str:
        session.history.append({"role": "user", "content": _blocks_to_anthropic(blocks)})
        tools = [
            {
                "name": tool.name,
                "description": getattr(tool, "description", None) or "",
                "input_schema": _mcp_tool_schema(tool),
            }
            for tool in session.tools
        ]
        rounds = 0
        while True:
            if session.cancel.is_set():
                return "cancelled"
            rounds += 1
            if rounds > _MAX_TOOL_ROUNDS:
                return "max_turn_requests"
            message_id = uuid.uuid4().hex
            request: dict[str, Any] = {
                "model": session.config.model,
                "messages": session.history,
                "max_tokens": session.config.max_tokens,
            }
            if session.system:
                request["system"] = session.system
            if tools:
                request["tools"] = tools
            if session.config.temperature is not None:
                request["temperature"] = session.config.temperature
            async with session.client.messages.stream(**request) as stream:
                await self._race_cancel(
                    session, self._pump_anthropic(session, stream, message_id), stream
                )
                if session.cancel.is_set():
                    return "cancelled"
                final = await stream.get_final_message()
            content = [block.model_dump(exclude_none=True) for block in final.content]
            session.history.append({"role": "assistant", "content": content})
            tool_uses = [block for block in final.content if block.type == "tool_use"]
            if not tool_uses:
                return "end_turn"
            results: list[dict[str, Any]] = []
            for tool_use in tool_uses:
                if session.cancel.is_set():
                    return "cancelled"
                args = tool_use.input if isinstance(tool_use.input, dict) else {}
                await self._emit_tool_start(session.id, tool_use.id, tool_use.name, args)
                result_text, is_error = await self._call_tool(session, tool_use.name, args)
                await self._emit_tool_done(
                    session.id, tool_use.id, tool_use.name, result_text, is_error
                )
                results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": tool_use.id,
                        "content": result_text,
                        "is_error": is_error,
                    }
                )
            session.history.append({"role": "user", "content": results})

    async def _pump_anthropic(self, session: _Session, stream: Any, message_id: str) -> None:
        async for event in stream:
            if session.cancel.is_set():
                return
            if getattr(event, "type", None) != "content_block_delta":
                continue
            delta = getattr(event, "delta", None)
            if getattr(delta, "type", None) == "text_delta":
                await self._emit_text(session.id, message_id, delta.text)

    # ── shared cancel race ──────────────────────────────────

    @staticmethod
    async def _race_cancel(session: _Session, coro: Any, stream: Any) -> None:
        """Run the stream pump, aborting promptly if the turn is cancelled."""
        pump = asyncio.ensure_future(coro)
        waiter = asyncio.ensure_future(session.cancel.wait())
        try:
            done, _ = await asyncio.wait(
                {pump, waiter}, return_when=asyncio.FIRST_COMPLETED
            )
            if pump not in done:
                pump.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await pump
                with contextlib.suppress(Exception):
                    await stream.close()
            else:
                pump.result()
        finally:
            waiter.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await waiter


def _parse_tool_args(raw: str) -> dict[str, Any]:
    if not raw or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _amain() -> None:
    _sanitize_proxy_env()
    await run_agent(PolynoiaApiBridge())


def main() -> None:
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()