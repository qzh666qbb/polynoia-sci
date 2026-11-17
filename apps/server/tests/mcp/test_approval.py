"""Approval workflow regressions: no real host shell/network or live database."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from polynoia.approval_policy import arguments_digest, classify_tool
from polynoia.mcp import approval as module
from polynoia.mcp.approval import ApprovalDeniedError, ToolApproval, preflight
from polynoia.mcp.server import _ConcurrencyGate, _execute_with_approval, _wrap_result
from polynoia.mcp.tools import ToolContext
from polynoia.sandbox import Sandbox


@pytest.mark.parametrize("mode,tool,args,ask", [
    ("manual", "read", {"path": "results.csv"}, False),
    ("manual", "write", {"path": "results.csv"}, True),
    ("manual", "bash", {"command": "pwd"}, True),
    ("auto", "write", {"path": "results.csv"}, False),
    ("auto", "bash", {"command": "pwd"}, False),
    ("auto", "bash", {"command": "ls -lah src"}, False),
    ("auto", "bash", {"command": "python analysis.py"}, True),
    ("auto", "bash", {"command": "curl https://example.com"}, True),
    ("auto", "read", {"path": ".env.local"}, True),
    ("auto", "edit", {"path": ".git/hooks/pre-commit"}, True),
    ("auto", "write", {"path": "CLAUDE.md"}, True),
    ("auto", "network", {"url": "https://example.com"}, True),
    ("manual", "dispatch", {}, False),
    ("manual", "ask_user", {}, False),
    ("manual", "check_figure", {"figure_path": "analysis/fig1.pdf"}, False),
    ("auto", "check_figure", {"figure_path": ".ssh/fig.png"}, True),
    ("auto", "check_figure", {"sidecar_path": "creds/key.pem"}, True),
    ("manual", "plan_sweep", {"method": "grid", "axes": [{"name": "lr", "values": [0.1, 0.2]}]}, False),
    ("manual", "diff_runs", {"a": {"params": {}}, "b": {"params": {}}}, False),
    ("manual", "sweep_surface", {"cells": [], "x_axis": "x", "metric": "m"}, False),
    ("manual", "check_units", {"expr": "J/(mol·K)"}, False),
    ("full_access", "write", {"path": ".env"}, False),
    ("full_access", "bash", {"command": "python analysis.py"}, False),
])
def test_modes(mode, tool, args, ask):
    assert classify_tool(mode, tool, args).ask is ask


@pytest.mark.parametrize("command", [
    "ls; curl https://example.com", "ls && rm file", "ls | sh", "ls > file",
    "ls $(id)", "ls `id`", "ls\nrm file", "ls /etc", "ls ../", "ls ~/.ssh",
    "ls .env", "ls --ignore='$(id)'", "ls *", "A=1 ls", "/tmp/ls", "ls -R",
    "python -c 'print(1)'", "git -c core.fsmonitor=evil status", "git status",
    "sudo ls", "eval ls", "ls \\\nfile", "ls 'unterminated", "ls -- /tmp",
])
def test_unknown_shell_is_never_silently_approved(command):
    assert classify_tool("auto", "bash", {"command": command}).ask


def test_digest_binds_exact_arguments_and_tool():
    assert arguments_digest("write", {"a": 1, "b": 2}) == arguments_digest("write", {"b": 2, "a": 1})
    assert arguments_digest("write", {"a": 1}) != arguments_digest("write", {"a": 2})
    assert arguments_digest("write", {"a": 1}) != arguments_digest("edit", {"a": 1})
    with pytest.raises(ValueError):
        arguments_digest("bash", {"timeout": float("nan")})
    with pytest.raises(ValueError):
        classify_tool("typo", "bash", {})


# ── Skill source-trust tightening (CogitoAgent P0-1) ────────────────────


@pytest.mark.parametrize("mode,tool,args,ask", [
    ("full_access", "write", {"path": "results.csv"}, True),
    ("full_access", "edit", {"path": "results.csv"}, True),
    ("full_access", "bash", {"command": "python analysis.py"}, True),
    ("full_access", "bash", {"command": "pwd"}, True),
    ("full_access", "run_background", {"command": "python x.py"}, True),
    ("full_access", "read", {"path": "results.csv"}, False),
    ("full_access", "dispatch", {}, False),
    ("auto", "write", {"path": "results.csv"}, True),
    ("auto", "bash", {"command": "ls -lah src"}, True),
    ("auto", "read", {"path": "results.csv"}, False),
])
def test_untrusted_skill_tightens_to_manual(mode, tool, args, ask):
    assert classify_tool(mode, tool, args, untrusted_skill_active=True).ask is ask


def test_untrusted_skill_never_loosens_or_bypasses_l3():
    # manual is already the strictest mode; the flag changes nothing there.
    for tool, args in [
        ("write", {"path": "x"}), ("read", {"path": "x"}), ("bash", {"command": "pwd"}),
    ]:
        assert classify_tool("manual", tool, args, untrusted_skill_active=True) == classify_tool(
            "manual", tool, args
        )
    # The L3 high-risk floor still asks in full_access, with its own reason.
    dec = classify_tool("full_access", "bash", {"command": "rm -rf /"}, untrusted_skill_active=True)
    assert dec.ask is True
    assert dec.reason.startswith("high_risk:")


def test_untrusted_skill_reason_is_attributed_and_default_unchanged():
    dec = classify_tool("full_access", "write", {"path": "results.csv"}, untrusted_skill_active=True)
    assert dec.ask is True
    assert dec.reason == "untrusted_skill:workspace_edit"
    # Without the flag, full_access still allows — no regression to the base path.
    assert classify_tool("full_access", "write", {"path": "results.csv"}).ask is False


@pytest.fixture
def ctx(tmp_path):
    context = ToolContext(conv_id="conv-a", agent_id="adapter", turn_agent_id="agent-a")
    context._sandbox = Sandbox(root=tmp_path, conv_id="conv-a")
    context.append_audit = lambda *args: None
    return context


@pytest.mark.parametrize("tool,args", [
    ("write", {"path": "../outside"}),
    ("read", {"path": "/etc/passwd"}),
    ("grep", {"path": "../", "pattern": "x"}),
    ("glob", {"path": "../", "pattern": "*"}),
    ("bash", {"command": "pkill python"}),
    ("run_background", {"command": "shutdown now"}),
    ("check_figure", {"figure_path": "../outside.png"}),
    ("check_figure", {"sidecar_path": "/etc/passwd"}),
])
def test_hard_preflight_never_depends_on_approval_mode(ctx, tool, args):
    with pytest.raises((ApprovalDeniedError, PermissionError)):
        preflight(ctx, tool, args)


@pytest.mark.asyncio
async def test_missing_service_or_identity_fails_closed(ctx, monkeypatch):
    monkeypatch.delenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", raising=False)
    impl = SimpleNamespace(execute=AsyncMock(return_value={"kind": "wrote"}))
    result = await _execute_with_approval(impl, ctx, {"path": "ok"}, "write", _ConcurrencyGate())
    assert result["kind"] == "rejected"
    impl.execute.assert_not_awaited()
    assert _wrap_result(result).isError

    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    callback = AsyncMock(return_value={"kind": "error", "error": "offline"})
    monkeypatch.setattr(module, "_callback_server", callback)
    result = await _execute_with_approval(impl, ctx, {"path": "ok"}, "write", _ConcurrencyGate())
    assert result["kind"] == "rejected"
    impl.execute.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("decision", ["approved", "rejected", "expired", "cancelled"])
async def test_wait_before_execute_and_outside_lock(ctx, monkeypatch, decision):
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    waiting = asyncio.Event()
    decide = asyncio.Event()
    request_id = None
    consumed = False

    async def callback(path, *, method="POST", json=None, **kwargs):
        nonlocal request_id, consumed
        if path.endswith("/tool-approvals"):
            request_id = json["id"]
            return {"id": request_id, "status": "pending", "mode": "manual"}
        if path.endswith("/wait"):
            waiting.set()
            await decide.wait()
            return {"id": request_id, "status": decision}
        if path.endswith("/consume"):
            consumed = True
            return {"id": request_id, "status": "consumed"}
        return {"id": request_id, "status": "cancelled"}

    monkeypatch.setattr(module, "_callback_server", callback)
    impl = SimpleNamespace(execute=AsyncMock(return_value={"kind": "wrote"}))
    gate = _ConcurrencyGate()
    task = asyncio.create_task(_execute_with_approval(impl, ctx, {"path": "ok"}, "write", gate))
    await asyncio.wait_for(waiting.wait(), 1)
    impl.execute.assert_not_awaited()
    # Other calls can acquire the gate while this one waits for a human.
    await asyncio.wait_for(gate.acquire(writer=True), 1)
    await gate.release(writer=True)
    decide.set()
    result = await asyncio.wait_for(task, 1)
    if decision == "approved":
        assert consumed and result["kind"] == "wrote"
        impl.execute.assert_awaited_once()
    else:
        assert not consumed and result["kind"] == "rejected"
        impl.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_consumption_failure_never_executes(ctx, monkeypatch):
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    async def callback(path, *, json=None, **kwargs):
        if path.endswith("/tool-approvals"):
            return {"id": json["id"], "status": "approved"}
        return {"kind": "error", "error": "mode changed or already consumed"}
    monkeypatch.setattr(module, "_callback_server", callback)
    impl = SimpleNamespace(execute=AsyncMock())
    result = await _execute_with_approval(impl, ctx, {"path": "ok"}, "write", _ConcurrencyGate())
    assert result["kind"] == "rejected"
    impl.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_approval_cannot_be_reused_for_changed_args(ctx, monkeypatch):
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    arguments = {"path": "ok", "content": "reviewed"}
    approval = ToolApproval(ctx, "write", arguments)
    callback = AsyncMock(return_value={"id": approval.id, "status": "approved"})
    monkeypatch.setattr(module, "_callback_server", callback)
    await approval.prepare()
    arguments["content"] = "not reviewed"
    with pytest.raises(ApprovalDeniedError, match="arguments changed"):
        await approval.consume()
    assert callback.await_count == 1


@pytest.mark.asyncio
async def test_symlink_escape_is_rechecked_after_wait(ctx, tmp_path, monkeypatch):
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    approval = ToolApproval(ctx, "write", {"path": "link/file"})
    callback = AsyncMock(return_value={"id": approval.id, "status": "approved"})
    monkeypatch.setattr(module, "_callback_server", callback)
    await approval.prepare()
    (tmp_path / "link").symlink_to(tmp_path.parent, target_is_directory=True)
    with pytest.raises(PermissionError):
        await approval.consume()
    assert callback.await_count == 1


@pytest.mark.asyncio
async def test_abort_retires_pending_request(ctx, monkeypatch):
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "test-token")
    waiting = asyncio.Event()
    cancelled = asyncio.Event()
    async def callback(path, *, json=None, **kwargs):
        if path.endswith("/tool-approvals"):
            return {"id": json["id"], "status": "pending"}
        if path.endswith("/wait"):
            waiting.set()
            await asyncio.Event().wait()
        cancelled.set()
        return {"status": "cancelled"}
    monkeypatch.setattr(module, "_callback_server", callback)
    impl = SimpleNamespace(execute=AsyncMock())
    task = asyncio.create_task(_execute_with_approval(impl, ctx, {"path": "ok"}, "write", _ConcurrencyGate()))
    await asyncio.wait_for(waiting.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert cancelled.is_set()
    impl.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_cancelled_execution_queue_does_not_deadlock():
    gate = _ConcurrencyGate()
    await gate.acquire(writer=True)
    queued = asyncio.create_task(gate.acquire(writer=True))
    # Let acquire enter its waiter queue without timing-dependent sleeps.
    ready = asyncio.Event()
    asyncio.get_running_loop().call_soon(ready.set)
    await ready.wait()
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    await gate.release(writer=True)
    await asyncio.wait_for(gate.acquire(writer=True), 1)
    await gate.release(writer=True)
