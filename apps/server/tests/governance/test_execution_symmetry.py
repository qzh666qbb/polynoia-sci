"""Governance execution-symmetry pins (CogitoAgent P1-3 audit).

These tests pin the invariants the P1-3 audit verified, so a future refactor
cannot silently re-open the "second execution path" asymmetry CogitoAgent warns
about (orchestrator sub-agents bypassing governance; a plugin runner bypassing
env sanitization). See 调研/CogitoAgent蒸馏与学习借鉴方案.md §7.2 P1-3.

Axis 2 (env chokepoints): the host CLI path uses the whitelist ``env_for_agent``;
model-controlled MCP shell children use ``_tool_child_env`` over the MCP process
env (itself derived from ``env_for_agent``). The audit found ONE gap — the
platform-injected ``PYTHONPATH`` survives ``_tool_child_env`` — handed to P1-1.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from polynoia.mcp.tools import _tool_child_env
from polynoia.sandbox import Sandbox


@pytest.mark.asyncio
async def test_env_for_agent_excludes_host_python_injection(tmp_path: Path, monkeypatch):
    """Host CLI env is whitelist-constructed: host PYTHON* never leaks in.

    PYTHONPATH/PYTHONSTARTUP/PYTHONNOUSERSITE/PYTHONHOME are classic injection
    surfaces for a host agent running scientific scripts; env_for_agent must not
    inherit them from the server process env.
    """
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path)
    monkeypatch.setenv("POLYNOIA_DIRECT_CREDS", "0")
    monkeypatch.setenv("PYTHONPATH", "/host/injected")
    monkeypatch.setenv("PYTHONSTARTUP", "/host/evil_startup.py")
    monkeypatch.setenv("PYTHONNOUSERSITE", "0")
    monkeypatch.setenv("PYTHONHOME", "/host/pythonhome")
    sb = await Sandbox.create("conv_py_inject")
    try:
        env = sb.env_for_agent()
        for key in ("PYTHONPATH", "PYTHONSTARTUP", "PYTHONNOUSERSITE", "PYTHONHOME"):
            assert key not in env, f"{key} must not leak into the host CLI env"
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


def test_tool_child_env_pythonpath_gap_characterization(monkeypatch):
    """CHARACTERIZATION of the P1-3 gap handed to P1-1 (not an endorsement).

    The MCP config injects PYTHONPATH=<server pkg root> for the MCP server's own
    imports (claude_code.py / acp.py / codex.py). _tool_child_env strips only
    POLYNOIA_*, so that platform PYTHONPATH currently survives into model-
    controlled shell children. P1-1 will tighten _tool_child_env to also strip
    platform-injected PYTHON*; this pin is updated when that fix lands.
    """
    monkeypatch.setenv("PYTHONPATH", "/opt/polynoia/server")
    monkeypatch.setenv("POLYNOIA_CONV_ID", "conv_x")
    env = _tool_child_env()
    assert "POLYNOIA_CONV_ID" not in env
    # Current (pre-P1-1) behavior: platform PYTHONPATH leaks through.
    assert env.get("PYTHONPATH") == "/opt/polynoia/server"