"""Conservative tool approval policy, NOT an OS security sandbox.

Unknown shell syntax/tools require human approval. A classifier is never used
as evidence that an arbitrary shell program cannot access the host or network.
Hard tool-role/path/host-process checks run separately, including in full access.
"""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

from polynoia.settings import settings

ApprovalMode = Literal["manual", "auto", "full_access"]
APPROVAL_MODES = {"manual", "auto", "full_access"}
APPROVAL_TTL_SECONDS = 600

# These are platform coordination operations, not arbitrary file/network APIs.
# Their existing membership and human decision gates are not bypassed here.
_COLLABORATION = {
    "dispatch", "discuss", "continue_discussion", "remember", "recall",
    "report", "ask_user", "request_project_access", "present", "search_literature",
    "set_stage", "vote", "submit_ballot", "record_run",
}
_READ_TOOLS = {"read", "grep", "glob", "wait", "check_metrics", "check_data_quality", "infer_schema", "run_etl", "check_figure", "plan_sweep", "diff_runs", "sweep_surface", "diff_traces", "generate_repro_script", "check_units", "search_benchmarks"}
_SENSITIVE_NAMES = {
    ".git", ".polynoia", ".ssh", ".aws", ".config", ".claude", ".codex",
    ".opencode", "credentials.json", "id_rsa", "id_ed25519", "AGENTS.md", "CLAUDE.md",
}


@dataclass(frozen=True)
class ApprovalDecision:
    ask: bool
    reason: str


def arguments_digest(tool: str, arguments: dict[str, Any]) -> str:
    payload = json.dumps(
        {"tool": tool, "args": arguments}, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def sensitive_path(value: str) -> bool:
    parts = PurePosixPath(value.replace("\\", "/")).parts
    return any(
        p in _SENSITIVE_NAMES or p.startswith(".env") or p.endswith((".pem", ".key"))
        for p in parts
    )


def _simple_read_command(command: str) -> bool:
    # Do not try to parse a programming language with keyword blacklists.
    # Only these literal forms are eligible. No expansion, redirects, pipelines,
    # assignments, absolute executable paths, chaining or interpreter invocations.
    if not command or re.search(r"[\n\r;&|<>`$(){}*?\[\]~\\]", command):
        return False
    try:
        argv = shlex.split(command)
    except ValueError:
        return False
    if argv in (["pwd"], ["pwd", "-P"], ["pwd", "-L"]):
        return True
    if not argv or argv[0] != "ls":
        return False
    for arg in argv[1:]:
        if arg == "--":
            continue
        if arg.startswith("-"):
            if not re.fullmatch(r"-[alhF]+", arg):
                return False
        elif (
            not re.fullmatch(r"[A-Za-z0-9_./ -]+", arg)
            or arg.startswith("/")
            or ".." in PurePosixPath(arg).parts
            or sensitive_path(arg)
        ):
            return False
    return True


def high_risk_shell(command: Any) -> str | None:
    """Deterministic §14.4 L3 floor for shell commands (U7 pre-effect gate).

    Recognizes literal irreversible / host-level / external-publish forms and
    returns a reason code. A risk classifier, NOT a security sandbox: unknown
    syntax is handled by the approval mode, never certified safe here.
    """
    if not isinstance(command, str) or not command.strip():
        return None
    low = command.lower()
    for segment in re.split(r"&&|\|\||[|;&\n]", low):
        tokens = segment.split()
        if tokens and tokens[0] == "rm":
            flags = "".join(t for t in tokens[1:] if t.startswith("-") and not t.startswith("--"))
            if ("r" in flags and "f" in flags) or (
                "--recursive" in tokens and "--force" in tokens
            ):
                return "recursive_force_delete"
    if re.search(r"\bgit\s+push\b", low):
        return "external_publish"
    if re.search(r"\bgit\s+reset\s+--hard\b", low):
        return "destructive_history_reset"
    if re.search(r"\bgit\s+clean\b[^|;&]*-[a-z]*f", low):
        return "destructive_worktree_clean"
    if re.search(r"\b(sudo|doas)\b", low):
        return "privilege_escalation"
    if re.search(r"\b(mkfs(\.\w+)?|shutdown|reboot|halt)\b", low):
        return "host_level_operation"
    if re.search(r"\bdd\b[^|;&]*\bof=/dev/", low):
        return "raw_device_write"
    if re.search(r"\b(curl|wget)\b[^|;&]*\|\s*(sudo\s+)?(ba|z|da)?sh\b", low):
        return "pipe_to_shell"
    if re.search(r"\b(drop\s+(table|database)|truncate\s+table)\b", low):
        return "destructive_sql"
    return None


def _classify_mode(mode: str, tool: str, arguments: dict[str, Any]) -> ApprovalDecision:
    if mode not in APPROVAL_MODES:
        raise ValueError("invalid approval mode")
    # U7 L3 floor (§14.4): irreversible / host-level / external-publish shell
    # forms require a human decision in EVERY mode, including full_access.
    # Kill switch: runtime_effect_guard_enabled=0 restores the prior behavior.
    if (
        tool in {"bash", "run_background"}
        and getattr(settings, "runtime_effect_guard_enabled", True)
        and (reason := high_risk_shell(arguments.get("command")))
    ):
        return ApprovalDecision(True, f"high_risk:{reason}")
    if mode == "full_access":
        return ApprovalDecision(False, "unrestricted")
    if tool in _COLLABORATION:
        return ApprovalDecision(False, "collaboration")
    path_args = [arguments.get("path", "")]
    if tool == "check_metrics":
        path_args += [arguments.get("contract_path", ""), arguments.get("metrics_path", "")]
    if tool == "check_data_quality":
        path_args += [arguments.get("data_path", ""), arguments.get("expectations_path", "")]
    if tool == "infer_schema":
        path_args += [arguments.get("data_path", ""), arguments.get("baseline_schema_path", "")]
    if tool == "run_etl":
        path_args += [arguments.get("data_path", "")]
    if tool == "check_figure":
        path_args += [arguments.get("figure_path", ""), arguments.get("sidecar_path", "")]
    if tool == "search_benchmarks":
        path_args += [arguments.get("verify_path", "")]
    if any(isinstance(p, str) and sensitive_path(p) for p in path_args):
        return ApprovalDecision(True, "sensitive_path")
    if tool in _READ_TOOLS:
        return ApprovalDecision(False, "read_only")
    if tool in {"write", "edit"}:
        return ApprovalDecision(mode == "manual", "workspace_edit")
    if tool == "bash":
        command = arguments.get("command")
        low_risk = isinstance(command, str) and _simple_read_command(command)
        return ApprovalDecision(mode == "manual" or not low_risk, "shell_command")
    if tool in {"run_background", "kill"}:
        return ApprovalDecision(True, "process_control")
    if tool == "resolve_conflict":
        return ApprovalDecision(True, "conflict_write")
    return ApprovalDecision(True, "unknown_tool")


def classify_tool(
    mode: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    untrusted_skill_active: bool = False,
) -> ApprovalDecision:
    """Classify a tool call, then apply the skill source-trust dimension.

    ``untrusted_skill_active`` means an untrusted-source skill is bound in this
    session (conservative session-level attribution). It ONLY TIGHTENS: the
    effective mode is capped at ``manual`` so a call that full_access/auto would
    have allowed now asks. It never loosens a decision, never bypasses the L3
    high-risk floor (which asks in every mode), and never touches the SHA256
    param binding (enforced separately in mcp/approval.py). The trust check
    wraps EVERY return path of the mode classifier — no early-return escape.
    """
    decision = _classify_mode(mode, tool, arguments)
    if not untrusted_skill_active or mode == "manual":
        return decision
    tightened = _classify_mode("manual", tool, arguments)
    if tightened.ask and not decision.ask:
        return ApprovalDecision(True, f"untrusted_skill:{tightened.reason}")
    return decision


# ── MCP annotation hints (CogitoAgent P1-2) ──────────────────────────────────
# ADVISORY metadata for the host CLI (MCP readOnlyHint / destructiveHint), NOT an
# approval boundary: classify_tool(mode, tool, arguments) above stays authoritative
# because a tool NAME alone cannot certify safety (arguments decide). The point of
# deriving destructiveHint here is to keep ONE danger taxonomy — the hint and the
# gate read the same risk buckets, so they cannot fork into two lists.

# The classifier's own mutating / process-control / conflict-write reason buckets.
_DESTRUCTIVE_BUCKETS = frozenset(
    {"workspace_edit", "shell_command", "process_control", "conflict_write"}
)
# Read-only / idempotent tools (no conflicting side effects). Mirrors the per-tool
# ``is_concurrent_safe`` runtime flag; a regression test pins the two sets equal so
# the annotation hint and the concurrency gate never drift apart. Note this is
# broader than _READ_TOOLS: read-only coordination lookups (recall / literature /
# templates / budget) are bucketed "collaboration" by the approval classifier yet
# are genuinely side-effect-free, so they belong here for parallelization.
_READ_ONLY_TOOLS = frozenset(
    {
        "read", "grep", "glob", "wait", "recall", "check_metrics",
        "check_data_quality", "infer_schema", "run_etl", "check_figure", "search_benchmarks", "search_literature",
        "plan_sweep", "diff_runs", "sweep_surface", "diff_traces", "generate_repro_script", "check_units",
        "verify_citations", "search_papers", "get_budget", "search_templates",
        "get_template",
    }
)


def is_destructive_tool(name: str) -> bool:
    """Name-level destructiveHint, DERIVED from the approval classifier's risk
    bucket (no parallel DANGEROUS list). Argument-sensitive high-risk shell forms
    are caught at call time by high_risk_shell, not by this static hint."""
    return _classify_mode("manual", name, {}).reason in _DESTRUCTIVE_BUCKETS


def is_read_only_tool(name: str) -> bool:
    """Name-level readOnlyHint source: side-effect-free / idempotent tools."""
    return name in _READ_ONLY_TOOLS


def tool_annotation_hints(name: str) -> dict[str, bool]:
    """The MCP annotation hints for a tool name (advisory, host-CLI facing)."""
    return {
        "readOnlyHint": is_read_only_tool(name),
        "destructiveHint": is_destructive_tool(name),
    }
