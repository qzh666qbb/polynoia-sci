"""Governance execution-symmetry pins (CogitoAgent P1-3 audit + P1-1 hardening).

These tests pin the invariants the P1-3 audit verified, so a future refactor
cannot silently re-open the "second execution path" asymmetry CogitoAgent warns
about (orchestrator sub-agents bypassing governance; a plugin runner bypassing
env sanitization). See 调研/CogitoAgent蒸馏与学习借鉴方案.md §7.2 P1-3 / P1-1.

Axis 2 (env chokepoints): the host CLI path uses the whitelist ``env_for_agent``;
model-controlled MCP shell children use ``_tool_child_env`` over the MCP process
env. The audit found ONE gap — the platform-injected ``PYTHONPATH`` survived
``_tool_child_env``. P1-1 CLOSED it: both chokepoints now strip the canonical
``PYTHON_INJECTION_VARS`` set (single source of truth in sandbox._core), and
``_tool_child_env`` pins PYTHONNOUSERSITE=1 / PYTHONHASHSEED=0.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from polynoia.mcp import tools as mcp_tools
from polynoia.mcp.tools import _tool_child_env
from polynoia.sandbox import PYTHON_INJECTION_VARS, Sandbox


def test_python_injection_vars_single_source():
    """Both chokepoints share ONE canonical set — no forked copy (P1-2 spirit).

    mcp.tools imports the set from sandbox, so the module attribute must be the
    very same object, and it must cover the full borrowed secureEnv checklist
    (including PYTHONRC, the IPython startup vector).
    """
    assert mcp_tools.PYTHON_INJECTION_VARS is PYTHON_INJECTION_VARS
    assert {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONRC",
        "VIRTUAL_ENV",
    } <= PYTHON_INJECTION_VARS


@pytest.mark.asyncio
async def test_env_for_agent_excludes_host_python_injection(tmp_path: Path, monkeypatch):
    """Host CLI env is whitelist-constructed: host PYTHON* never leaks in.

    Every canonical injection surface plus PYTHONNOUSERSITE is set on the host
    process env; env_for_agent must inherit NONE of them (the base is built from
    a safe whitelist, not os.environ).
    """
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    monkeypatch.setenv("POLYNOIA_DIRECT_CREDS", "0")
    for key in PYTHON_INJECTION_VARS:
        monkeypatch.setenv(key, "/host/injected")
    monkeypatch.setenv("PYTHONNOUSERSITE", "0")
    sb = await Sandbox.create("conv_py_inject")
    try:
        env = sb.env_for_agent()
        for key in (*PYTHON_INJECTION_VARS, "PYTHONNOUSERSITE"):
            assert key not in env, f"{key} must not leak into the host CLI env"
    finally:
        await sb.cleanup()


@pytest.mark.asyncio
async def test_env_for_agent_strips_python_injection_from_extra(tmp_path: Path, monkeypatch):
    """P1-1 defensive strip: ``extra`` is the sole residual PYTHON* injection path.

    A caller passing host PYTHON* via extra must NOT inject it into the host CLI
    env, while ordinary extra keys (ANTHROPIC_API_KEY / PATH) still win.
    """
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    monkeypatch.setenv("POLYNOIA_DIRECT_CREDS", "0")
    sb = await Sandbox.create("conv_py_extra")
    try:
        extra = {key: "/evil" for key in PYTHON_INJECTION_VARS}
        extra["ANTHROPIC_API_KEY"] = "sk-ok"
        extra["PATH"] = "/ok/bin"
        env = sb.env_for_agent(extra=extra)
        for key in PYTHON_INJECTION_VARS:
            assert key not in env, f"{key} must be stripped from extra"
        assert env["ANTHROPIC_API_KEY"] == "sk-ok"  # ordinary extra still wins
        assert env["PATH"] == "/ok/bin"
    finally:
        await sb.cleanup()


def test_tool_child_env_strips_polynoia_control_plane(monkeypatch):
    """Model-controlled shell children must not inherit POLYNOIA_* control coords.

    The callback capability / API address / conv identity are control-plane
    secrets; a shell or git hook spawned by a tool must never see them.
    """
    monkeypatch.setenv("POLYNOIA_INTERNAL_CALLBACK_TOKEN", "secret-capability")
    monkeypatch.setenv("POLYNOIA_API_BASE", "http://127.0.0.1:9000")
    monkeypatch.setenv("POLYNOIA_CONV_ID", "conv_x")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = _tool_child_env()
    assert not any(k.startswith("POLYNOIA_") for k in env)
    assert env.get("PATH") == "/usr/bin:/bin"  # ordinary env still passes through


def test_tool_child_env_strips_python_injection(monkeypatch):
    """P1-1 INVARIANT (was the P1-3 gap characterization, now fixed).

    The MCP config injects PYTHONPATH=<server pkg root> for the MCP server's own
    imports. _tool_child_env must strip EVERY canonical injection surface so that
    platform coordinate never reaches model-controlled Python scripts, and pin
    PYTHONNOUSERSITE=1 (override any host value) + PYTHONHASHSEED=0.
    """
    for key in PYTHON_INJECTION_VARS:
        monkeypatch.setenv(key, "/opt/polynoia/injected")
    monkeypatch.setenv("PYTHONNOUSERSITE", "0")  # host value must be overridden
    monkeypatch.setenv("POLYNOIA_CONV_ID", "conv_x")
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    env = _tool_child_env()
    for key in PYTHON_INJECTION_VARS:
        assert key not in env, f"{key} must be stripped from shell children"
    assert "POLYNOIA_CONV_ID" not in env
    assert env["PYTHONNOUSERSITE"] == "1"
    assert env["PYTHONHASHSEED"] == "0"
    assert env["PATH"] == "/usr/bin:/bin"  # PATH intentionally NOT truncated