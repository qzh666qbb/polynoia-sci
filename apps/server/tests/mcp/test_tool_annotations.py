"""Tool annotation hints (CogitoAgent P1-2): readOnlyHint / destructiveHint
DERIVED from approval_policy's risk classification, exposed via MCP for the host
CLI. Pins the single-source derivation (no forked danger list), the read-only
consistency with the runtime concurrency flag, and that hints are ADVISORY — the
approval gate (classify_tool with arguments) stays authoritative.
"""

from __future__ import annotations

from polynoia.approval_policy import (
    classify_tool,
    is_destructive_tool,
    is_read_only_tool,
    tool_annotation_hints,
)
from polynoia.mcp.tools import TOOL_REGISTRY

# The registered tools whose calls the approval classifier buckets as mutating /
# process-control / conflict-write. (kill is classified destructive too but is not
# a registered tool.) Pinned exactly so a drift in either direction is caught.
DESTRUCTIVE = {"write", "edit", "bash", "run_background", "resolve_conflict"}


def test_destructive_hint_set_is_exact():
    got = {n for n in TOOL_REGISTRY if is_destructive_tool(n)}
    assert got == DESTRUCTIVE, f"destructiveHint drift: {got ^ DESTRUCTIVE}"


def test_read_only_and_collaboration_tools_not_destructive():
    for n in ("read", "grep", "glob", "recall", "search_literature", "dispatch",
              "discuss", "vote", "submit_ballot", "report", "remember", "ask_user"):
        assert is_destructive_tool(n) is False, f"{n} wrongly flagged destructive"


def test_read_only_hint_matches_runtime_concurrency_flag():
    # No fork: the annotation read-only set == the per-tool is_concurrent_safe flag
    # that drives the readers-writer concurrency gate. If these drift, the host CLI
    # parallelization and the platform gate would disagree.
    for n, impl in TOOL_REGISTRY.items():
        assert is_read_only_tool(n) == impl.is_concurrent_safe, (
            f"{n}: readOnlyHint source ({is_read_only_tool(n)}) != "
            f"is_concurrent_safe ({impl.is_concurrent_safe})"
        )


def test_spec_emits_both_hints():
    w = TOOL_REGISTRY["write"].spec()
    assert w.annotations.destructiveHint is True
    assert w.annotations.readOnlyHint is False
    r = TOOL_REGISTRY["read"].spec()
    assert r.annotations.readOnlyHint is True
    assert r.annotations.destructiveHint is False
    # A read-only coordination lookup: readOnly True, destructive False.
    rec = TOOL_REGISTRY["recall"].spec()
    assert rec.annotations.readOnlyHint is True
    assert rec.annotations.destructiveHint is False


def test_annotation_hints_helper():
    assert tool_annotation_hints("bash") == {"readOnlyHint": False, "destructiveHint": True}
    assert tool_annotation_hints("read") == {"readOnlyHint": True, "destructiveHint": False}
    # Unknown tool: conservative — neither read-only nor destructive claimed.
    assert tool_annotation_hints("nonexistent") == {"readOnlyHint": False, "destructiveHint": False}


def test_hints_are_advisory_not_an_approval_boundary():
    # destructiveHint=True does NOT auto-approve or auto-deny: classify_tool with
    # arguments remains authoritative. bash is destructive-hinted, yet a simple
    # read-only ls is allowed in auto while a high-risk form asks in EVERY mode.
    assert is_destructive_tool("bash") is True
    assert classify_tool("auto", "bash", {"command": "ls -la"}).ask is False
    assert classify_tool("full_access", "bash", {"command": "rm -rf /"}).ask is True
    # write is destructive-hinted but still gated by mode (manual asks, auto allows).
    assert classify_tool("manual", "write", {"path": "a.txt"}).ask is True
    assert classify_tool("auto", "write", {"path": "a.txt"}).ask is False
    # A non-destructive-hinted coordination tool is still pre-authorized by its own
    # gates, not by the annotation.
    assert is_destructive_tool("recall") is False
    assert classify_tool("manual", "recall", {}).ask is False


def test_destructive_hint_derived_from_classifier_bucket():
    # The hint reads the SAME risk bucket the call classifier produces — proving
    # single-source derivation rather than a parallel hardcoded danger list.
    from polynoia.approval_policy import _classify_mode

    buckets = {"workspace_edit", "shell_command", "process_control", "conflict_write"}
    for n in TOOL_REGISTRY:
        reason = _classify_mode("manual", n, {}).reason
        assert is_destructive_tool(n) == (reason in buckets)