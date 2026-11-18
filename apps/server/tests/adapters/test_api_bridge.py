"""Pure-API ACP bridge: agent loop, controlled provenance, cancel, both wires.

These tests inject a fake LLM client and a fake MCP session so the loop runs
without network or subprocesses. They assert the bridge emits the exact
``polynoia-mcp-only`` envelope the generic adapter's fail-closed policy accepts,
feeds tool results back to the model, and honours cancellation. Approval itself
is the MCP server's job (covered by tests/mcp + tests/api); the bridge relaxes
nothing and adds no native tool surface.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any

import acp
import pytest
from acp import PROTOCOL_VERSION, RequestError, connect_to_agent, run_agent
from acp._transport import memory_transport_pair
from acp.schema import ClientCapabilities, Implementation, McpServerStdio

import polynoia.adapters.api_bridge as bridge_mod
from polynoia.adapters.acp import (
    _explicit_polynoia_mcp_call_id,
    _mcp_only_policy_violation,
)
from polynoia.adapters.api_bridge import (
    BridgeConfig,
    PolynoiaApiBridge,
    _infer_provider,
    _Session,
)


def test_infer_provider_is_endpoint_driven_not_model_name() -> None:
    # A custom OpenAI-compatible gateway serving a claude-named model must still
    # use the OpenAI wire — the model name is not a protocol signal.
    assert _infer_provider("claude-3-5-sonnet", "https://gateway.example/v1") == "openai"
    assert _infer_provider("gpt-4o", "https://gateway.example/v1") == "openai"
    # Only an Anthropic endpoint host selects the Anthropic wire.
    assert _infer_provider("anything", "https://api.anthropic.com/v1") == "anthropic"
    # With no custom base URL, a claude model name implies the native Anthropic API.
    assert _infer_provider("claude-3-5-sonnet", None) == "anthropic"
    assert _infer_provider("gpt-4o", None) == "openai"


def test_bridge_config_from_env_maps_neutral_names() -> None:
    cfg = BridgeConfig.from_env(
        {
            "POLYNOIA_LLM_MODEL": "gpt-5.4-mini",
            "POLYNOIA_LLM_API_KEY": "sk-x",
            "POLYNOIA_LLM_API_BASE_URL": "https://proxy.example/v1",
        }
    )
    assert cfg.model == "gpt-5.4-mini"
    assert cfg.api_key == "sk-x"
    assert cfg.base_url == "https://proxy.example/v1"
    assert cfg.provider == "openai"


def test_bridge_config_explicit_provider_override_wins() -> None:
    cfg = BridgeConfig.from_env(
        {
            "POLYNOIA_LLM_PROVIDER": "anthropic",
            "POLYNOIA_LLM_MODEL": "claude-3-5-sonnet",
            "POLYNOIA_LLM_API_KEY": "sk-x",
            "POLYNOIA_LLM_API_BASE_URL": "https://gateway.example/v1",
        }
    )
    # Explicit override beats endpoint inference (which would say openai here).
    assert cfg.provider == "anthropic"


def test_bridge_config_requires_model_and_key() -> None:
    with pytest.raises(RuntimeError, match="POLYNOIA_LLM_MODEL"):
        BridgeConfig.from_env({"POLYNOIA_LLM_API_KEY": "sk-x"})
    with pytest.raises(RuntimeError, match="POLYNOIA_LLM_API_KEY"):
        BridgeConfig.from_env({"POLYNOIA_LLM_MODEL": "gpt-4o"})


def _config(provider: str = "openai") -> BridgeConfig:
    return BridgeConfig(
        provider=provider,
        model="claude-3-5-sonnet" if provider == "anthropic" else "gpt-4o",
        api_key="test-key",
        base_url=None,
        max_tokens=1024,
        temperature=None,
    )


def _tool(name: str = "read") -> Any:
    return SimpleNamespace(
        name=name,
        description="Read a file",
        inputSchema={"type": "object", "properties": {"path": {"type": "string"}}},
    )


class _FakeConn:
    def __init__(self) -> None:
        self.updates: list[tuple[str, Any]] = []

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.updates.append((session_id, update))

    def wire_updates(self) -> list[dict[str, Any]]:
        return [
            update.model_dump(mode="json", by_alias=True, exclude_none=True)
            for _, update in self.updates
        ]


class _FakeMCP:
    def __init__(self, *, is_error: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._is_error = is_error

    async def call_tool(
        self, name: str, args: dict[str, Any], read_timeout_seconds: Any = None
    ) -> Any:
        self.calls.append((name, args))
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text=json.dumps({"ok": True, "path": args.get("path")}))],
            isError=self._is_error,
        )


def _text_chunk(text: str) -> Any:
    return SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text, tool_calls=None))])


def _tool_chunk(index: int, call_id: str, name: str, arguments: str) -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            index=index,
                            id=call_id,
                            function=SimpleNamespace(name=name, arguments=arguments),
                        )
                    ],
                )
            )
        ]
    )


class _FakeStream:
    def __init__(self, chunks: list[Any]) -> None:
        self._chunks = chunks
        self.closed = False

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            for chunk in self._chunks:
                yield chunk

        return gen()

    async def close(self) -> None:
        self.closed = True


class _FakeOpenAIClient:
    def __init__(self, streams: list[Any]) -> None:
        self._streams = list(streams)
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _Completions:
            async def create(self, **kwargs: Any) -> Any:
                outer.requests.append(kwargs)
                return outer._streams.pop(0)

        self.chat = SimpleNamespace(completions=_Completions())

    async def close(self) -> None:
        pass


def _make_bridge(
    provider: str, client: Any, mcp: Any, tools: list[Any] | None = None
) -> tuple[PolynoiaApiBridge, _Session, _FakeConn]:
    config = _config(provider)
    bridge = PolynoiaApiBridge(config)
    conn = _FakeConn()
    bridge._conn = conn
    tool_list = tools if tools is not None else [_tool()]
    session = _Session(
        id="s1",
        cwd="/tmp/worktree",
        config=config,
        mcp_stack=contextlib.AsyncExitStack(),
        mcp=mcp,
        client=client,
        tools=tool_list,
        tool_names={tool.name for tool in tool_list},
        cancel=asyncio.Event(),
    )
    bridge._sessions["s1"] = session
    return bridge, session, conn


async def test_openai_loop_streams_text_calls_mcp_and_ends_turn() -> None:
    stream1 = _FakeStream([_tool_chunk(0, "call_1", "read", '{"path":"a.txt"}')])
    stream2 = _FakeStream([_text_chunk("All "), _text_chunk("done.")])
    client = _FakeOpenAIClient([stream1, stream2])
    mcp = _FakeMCP()
    bridge, session, conn = _make_bridge("openai", client, mcp)

    response = await bridge.prompt(
        "s1", [acp.text_block("[SYSTEM]\nBe concise.\n\n[USER]\nRead a.txt")]
    )

    assert response.stop_reason == "end_turn"
    assert session.system == "Be concise."
    assert mcp.calls == [("read", {"path": "a.txt"})]
    # System persona is delivered as a proper system message on every round.
    assert client.requests[0]["messages"][0] == {"role": "system", "content": "Be concise."}
    # Tool result is fed back to the model before the second round.
    assert {"role": "tool", "tool_call_id": "call_1", "content": json.dumps({"ok": True, "path": "a.txt"})} in session.history

    updates = conn.wire_updates()
    kinds = [u.get("sessionUpdate") for u in updates]
    assert "tool_call" in kinds and "tool_call_update" in kinds
    text_chunks = [u for u in updates if u.get("sessionUpdate") == "agent_message_chunk"]
    assert text_chunks, "expected streamed assistant text"
    # All text deltas of the final assistant message share one stable messageId.
    assert len({u["messageId"] for u in text_chunks}) == 1
    assert "".join(u["content"]["text"] for u in text_chunks) == "All done."


async def test_tool_frames_satisfy_mcp_only_policy() -> None:
    stream1 = _FakeStream([_tool_chunk(0, "call_42", "bash", '{"command":"ls"}')])
    stream2 = _FakeStream([_text_chunk("ok")])
    client = _FakeOpenAIClient([stream1, stream2])
    bridge, session, conn = _make_bridge("openai", client, _FakeMCP(), tools=[_tool("bash")])

    await bridge.prompt("s1", [acp.text_block("list files")])

    allowed: set[str] = set()
    tool_frames = [
        u for u in conn.wire_updates() if u.get("sessionUpdate") in {"tool_call", "tool_call_update"}
    ]
    assert tool_frames
    for update in tool_frames:
        notification = {"method": "session/update", "params": {"sessionId": "s1", "update": update}}
        assert _mcp_only_policy_violation(notification, allowed_call_ids=allowed) is None
    start = next(u for u in tool_frames if u["sessionUpdate"] == "tool_call")
    assert _explicit_polynoia_mcp_call_id(start) == "call_42"
    assert start["_meta"]["polynoia"]["source"] == "mcp"
    assert start["_meta"]["polynoia"]["server"] == "polynoia"
    assert start["rawInput"]["server"] == "polynoia"
    assert start["rawInput"]["tool"] == "bash"
    done = next(u for u in tool_frames if u["sessionUpdate"] == "tool_call_update")
    assert done["status"] == "completed"


async def test_tool_error_marks_frame_failed() -> None:
    stream1 = _FakeStream([_tool_chunk(0, "call_e", "read", '{"path":"x"}')])
    stream2 = _FakeStream([_text_chunk("handled")])
    client = _FakeOpenAIClient([stream1, stream2])
    bridge, session, conn = _make_bridge("openai", client, _FakeMCP(is_error=True))

    await bridge.prompt("s1", [acp.text_block("read x")])

    done = next(
        u for u in conn.wire_updates() if u.get("sessionUpdate") == "tool_call_update"
    )
    assert done["status"] == "failed"


async def test_unknown_tool_returns_error_without_calling_mcp() -> None:
    stream1 = _FakeStream([_tool_chunk(0, "call_u", "not_a_tool", "{}")])
    stream2 = _FakeStream([_text_chunk("sorry")])
    client = _FakeOpenAIClient([stream1, stream2])
    mcp = _FakeMCP()
    bridge, session, conn = _make_bridge("openai", client, mcp)

    response = await bridge.prompt("s1", [acp.text_block("do something")])

    assert response.stop_reason == "end_turn"
    assert mcp.calls == []
    tool_msg = next(m for m in session.history if m.get("role") == "tool")
    assert "not available" in tool_msg["content"]


async def test_cancel_aborts_stalled_stream() -> None:
    class _StallingStream:
        def __init__(self) -> None:
            self.closed = False

        def __aiter__(self) -> Any:
            async def gen() -> Any:
                yield _text_chunk("partial")
                await asyncio.sleep(3600)

            return gen()

        async def close(self) -> None:
            self.closed = True

    stream = _StallingStream()
    client = _FakeOpenAIClient([stream])
    bridge, session, conn = _make_bridge("openai", client, _FakeMCP())

    task = asyncio.create_task(bridge.prompt("s1", [acp.text_block("hi")]))
    await asyncio.sleep(0.05)
    session.cancel.set()
    response = await asyncio.wait_for(task, timeout=2)

    assert response.stop_reason == "cancelled"
    assert stream.closed


async def test_max_tool_rounds_guard() -> None:
    # A model that always calls a tool must stop at the round ceiling.
    streams = [_FakeStream([_tool_chunk(0, f"c{i}", "read", "{}")]) for i in range(60)]
    client = _FakeOpenAIClient(streams)
    bridge, session, conn = _make_bridge("openai", client, _FakeMCP())

    response = await bridge.prompt("s1", [acp.text_block("loop")])

    assert response.stop_reason == "max_turn_requests"


class _Block:
    def __init__(self, **kwargs: Any) -> None:
        self.__dict__.update(kwargs)

    def model_dump(self, exclude_none: bool = False) -> dict[str, Any]:
        return {
            key: value
            for key, value in self.__dict__.items()
            if not (exclude_none and value is None)
        }


class _FakeAnthropicStream:
    def __init__(self, events: list[Any], final: Any) -> None:
        self._events = events
        self._final = final
        self.closed = False

    def __aiter__(self) -> Any:
        async def gen() -> Any:
            for event in self._events:
                yield event

        return gen()

    async def get_final_message(self) -> Any:
        return self._final

    async def close(self) -> None:
        self.closed = True

    async def __aenter__(self) -> "_FakeAnthropicStream":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False


class _FakeAnthropicClient:
    def __init__(self, streams: list[Any]) -> None:
        self._streams = list(streams)
        self.requests: list[dict[str, Any]] = []
        outer = self

        class _Messages:
            def stream(self, **kwargs: Any) -> Any:
                outer.requests.append(kwargs)
                return outer._streams.pop(0)

        self.messages = _Messages()

    async def close(self) -> None:
        pass


async def test_anthropic_loop_streams_text_calls_mcp_and_ends_turn() -> None:
    events1 = [
        SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="Reading."))
    ]
    final1 = SimpleNamespace(content=[_Block(type="text", text="Reading."), _Block(type="tool_use", id="tu_1", name="read", input={"path":"a"})])
    events2 = [
        SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text="Finished."))
    ]
    final2 = SimpleNamespace(content=[_Block(type="text", text="Finished.")])
    client = _FakeAnthropicClient(
        [_FakeAnthropicStream(events1, final1), _FakeAnthropicStream(events2, final2)]
    )
    mcp = _FakeMCP()
    bridge, session, conn = _make_bridge("anthropic", client, mcp)

    response = await bridge.prompt(
        "s1", [acp.text_block("[SYSTEM]\nBe nice.\n\n[USER]\nRead a")]
    )

    assert response.stop_reason == "end_turn"
    assert session.system == "Be nice."
    assert client.requests[0]["system"] == "Be nice."
    assert mcp.calls == [("read", {"path": "a"})]
    updates = conn.wire_updates()
    start = next(u for u in updates if u.get("sessionUpdate") == "tool_call")
    assert _explicit_polynoia_mcp_call_id(start) == "tu_1"
    # Anthropic tool results are appended as a user turn of tool_result blocks.
    tool_turn = next(
        m for m in session.history
        if m["role"] == "user" and isinstance(m["content"], list)
    )
    assert tool_turn["content"][0]["type"] == "tool_result"
    assert tool_turn["content"][0]["tool_use_id"] == "tu_1"


# ── real JSON-RPC wire (in-memory transport through build_agent_router) ──
#
# The tests above call bridge methods directly. These drive the bridge through
# the actual ACP agent router and (de)serialization, proving the method
# signatures, capability declaration and notification envelope survive the wire
# the GenericAcpAdapter speaks — without a subprocess, network or real MCP.


class _WireClient:
    def __init__(self) -> None:
        self.notifications: list[Any] = []

    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        self.notifications.append(update)


@contextlib.asynccontextmanager
async def _fake_stdio_client(params: Any):
    yield object(), object()


class _FakeMcpSession:
    def __init__(self, read: Any, write: Any) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __aenter__(self) -> "_FakeMcpSession":
        return self

    async def __aexit__(self, *args: Any) -> bool:
        return False

    async def initialize(self) -> None:
        return None

    async def list_tools(self, cursor: str | None = None) -> Any:
        return SimpleNamespace(tools=[_tool("read")], nextCursor=None)

    async def call_tool(
        self, name: str, args: dict[str, Any], read_timeout_seconds: Any = None
    ) -> Any:
        self.calls.append((name, args))
        return SimpleNamespace(
            content=[SimpleNamespace(type="text", text='{"ok":true}')], isError=False
        )


async def test_real_acp_wire_handshake_session_and_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder: dict[str, Any] = {}

    class _Mcp(_FakeMcpSession):
        def __init__(self, read: Any, write: Any) -> None:
            super().__init__(read, write)
            holder["mcp"] = self

    monkeypatch.setattr(bridge_mod, "stdio_client", _fake_stdio_client)
    monkeypatch.setattr(bridge_mod, "ClientSession", _Mcp)
    llm = _FakeOpenAIClient(
        [
            _FakeStream([_tool_chunk(0, "call_w", "read", '{"path":"a.txt"}')]),
            _FakeStream([_text_chunk("Done.")]),
        ]
    )
    monkeypatch.setattr(
        PolynoiaApiBridge, "_build_llm_client", staticmethod(lambda config: llm)
    )

    bridge = PolynoiaApiBridge(_config("openai"))
    agent_transport, client_transport = memory_transport_pair()
    agent_task = asyncio.create_task(run_agent(bridge, agent_transport))
    wire = _WireClient()
    try:
        conn = connect_to_agent(wire, client_transport)
        init = await conn.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="polynoia-test", version="0.1.0"),
        )
        assert init.protocol_version == PROTOCOL_VERSION
        caps = init.agent_capabilities.model_dump(by_alias=True, exclude_none=True)
        assert caps["loadSession"] is False
        assert caps["promptCapabilities"]["image"] is True
        assert caps["mcpCapabilities"]["acp"] is False

        session = await conn.new_session(
            cwd="/tmp/worktree",
            mcp_servers=[
                McpServerStdio(
                    name="polynoia", command="python", args=["-m", "polynoia.mcp"], env=[]
                )
            ],
        )
        assert session.session_id
        assert holder["mcp"].calls == []

        response = await conn.prompt(
            session_id=session.session_id,
            prompt=[acp.text_block("[SYSTEM]\nBe brief.\n\n[USER]\nRead a.txt")],
        )
        assert response.stop_reason == "end_turn"
        assert holder["mcp"].calls == [("read", {"path": "a.txt"})]
        assert llm.requests[0]["messages"][0] == {"role": "system", "content": "Be brief."}

        updates = [
            note.model_dump(mode="json", by_alias=True, exclude_none=True)
            for note in wire.notifications
        ]
        allowed: set[str] = set()
        tool_frames = [
            u for u in updates if u.get("sessionUpdate") in {"tool_call", "tool_call_update"}
        ]
        assert tool_frames
        for update in tool_frames:
            notification = {
                "method": "session/update",
                "params": {"sessionId": session.session_id, "update": update},
            }
            assert _mcp_only_policy_violation(notification, allowed_call_ids=allowed) is None
        text_frames = [u for u in updates if u.get("sessionUpdate") == "agent_message_chunk"]
        assert "".join(u["content"]["text"] for u in text_frames) == "Done."
    finally:
        await client_transport.close()
        await asyncio.wait_for(agent_task, timeout=5)


async def test_real_acp_wire_new_session_requires_polynoia_mcp() -> None:
    bridge = PolynoiaApiBridge(_config("openai"))
    agent_transport, client_transport = memory_transport_pair()
    agent_task = asyncio.create_task(run_agent(bridge, agent_transport))
    try:
        conn = connect_to_agent(_WireClient(), client_transport)
        await conn.initialize(
            protocol_version=PROTOCOL_VERSION,
            client_capabilities=ClientCapabilities(),
            client_info=Implementation(name="polynoia-test", version="0.1.0"),
        )
        with pytest.raises(RequestError) as excinfo:
            await conn.new_session(cwd="/tmp/worktree", mcp_servers=[])
        assert excinfo.value.code == -32602
        assert "polynoia" in str(excinfo.value.data)
    finally:
        await client_transport.close()
        await asyncio.wait_for(agent_task, timeout=5)