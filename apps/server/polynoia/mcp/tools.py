"""Polynoia MCP tools: read / write / bash / grep / glob + dispatch / discuss /
remember / recall / report / ask_user / request_project_access / present.

`write` is the SOLE file-mutation tool (full-file content → one audit entry,
every change a complete reviewable write). It auto-commits to the sandbox's git
repo with the calling agent's identity in the commit message.

Read-class tools (read/grep/glob) and bash are read-mostly and don't commit.

Multi-agent delegation is `dispatch` (parallel burst) / `discuss` (round-table),
NOT a synchronous call.
"""

from __future__ import annotations

import asyncio
import contextlib
import csv
import difflib
import fnmatch
import json as _json
import logging
import os
import re
import signal
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import httpx
from mcp.types import Tool, ToolAnnotations

from polynoia.approval_policy import sensitive_path
from polynoia.research.ai_disclosure import SIDECAR_NAME, build_disclosure, render_sidecar
from polynoia.sandbox import PYTHON_INJECTION_VARS, Sandbox

log = logging.getLogger(__name__)


# Pre-write manual-mode gate (Phase A). MCP tool process posts a pending
# edit, long-polls /wait until user decides. POLYNOIA_API_BASE is set by
# the adapter when spawning the MCP server (claude_code.py / etc).
#
# Returns True if user accepted (or no gate needed — auto mode), False if
# rejected / timed out. Caller MUST check return value before proceeding
# with the actual file write.
async def _gate_via_pending_edit(
    ctx: ToolContext,
    *,
    kind: str,
    file_path: str,
    args: dict[str, Any],
) -> bool:
    _ = (ctx, kind, file_path, args)
    # Manual per-edit approval is no longer part of the product flow. Keep this
    # function as a compatibility shim so old tests/routes/imports survive, but
    # never block an agent write. User control now lives in auditable diff cards
    # plus revert-on-main, which is the stable path for multi-agent demos.
    return True


async def _require_edit_approval(
    ctx: ToolContext, *, kind: str, file_path: str, args: dict[str, Any]
) -> dict[str, Any] | None:
    """Compatibility shim for the retired manual edit approval gate."""
    approved = await _gate_via_pending_edit(ctx, kind=kind, file_path=file_path, args=args)
    if not approved:
        return {"error": "rejected by user", "kind": "rejected"}
    return None


# ── Context ────────────────────────────────────────────────────


@dataclass
class ToolContext:
    """Per-MCP-process context: which sandbox to operate on + who's calling."""

    conv_id: str
    agent_id: str
    #: per-turn worker ULID (vs agent_id = static adapter id). Used to attribute
    #: proactive diff cards to the right agent + lane. Falls back to agent_id.
    turn_agent_id: str = ""
    _sandbox: Sandbox | None = field(default=None, init=False)
    _file_locks: dict[str, asyncio.Lock] = field(default_factory=dict, init=False)

    async def ensure_sandbox(self) -> Sandbox:
        """Resolve the sandbox this MCP process should operate on.

        When the spawning adapter put the agent in a workspace worktree, it
        passes the EXACT worktree path via ``POLYNOIA_WORKTREE_ROOT`` (+ the
        shared ``POLYNOIA_WORKSPACE_ROOT``). We must open THAT — otherwise
        writes/commits land in a separate per-conv sandbox and never reach
        the agent's branch, so merge-to-main finds nothing (the bug that made
        the orchestrator report files "missing" + loop re-dispatching).

        Falls back to a per-conv ``Sandbox.create`` for non-workspace convs.
        """
        if self._sandbox is None:
            wt = os.environ.get("POLYNOIA_WORKTREE_ROOT")
            ws = os.environ.get("POLYNOIA_WORKSPACE_ROOT")
            if wt:
                self._sandbox = Sandbox(
                    root=Path(wt),
                    conv_id=self.conv_id,
                    workspace_root=(Path(ws) if ws else None),
                )
            else:
                self._sandbox = await Sandbox.create(self.conv_id)
        return self._sandbox

    @property
    def sandbox(self) -> Sandbox:
        if self._sandbox is None:
            raise RuntimeError("sandbox not initialized — call ensure_sandbox() first")
        return self._sandbox

    def file_lock(self, path: str) -> asyncio.Lock:
        """Get-or-create a per-file lock (resolved against sandbox root)."""
        # Resolve to canonical path so different inputs to the same file share a lock
        resolved = str(self._resolve(path))
        if resolved not in self._file_locks:
            self._file_locks[resolved] = asyncio.Lock()
        return self._file_locks[resolved]

    def append_audit(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append one audit event to <sandbox>/.polynoia/audit.jsonl.

        Records every tool call, agent invocation, and decision for later
        timeline reconstruction. Schema::

            {ts, agent_id, conv_id, event_type, payload}

        ``event_type`` is one of:
            tool.start / tool.end / tool.error
            agent.dispatch / agent.return / agent.error
            commit (auto-logged by git_commit)
        """
        path = self.sandbox.root / ".polynoia" / "audit.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "ts": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            "agent_id": self.agent_id,
            "conv_id": self.conv_id,
            "event_type": event_type,
            "payload": payload,
        }
        with path.open("a") as f:
            f.write(_json.dumps(entry, ensure_ascii=False) + "\n")

    def _resolve(self, path: str) -> Path:
        """Resolve a tool-input path against sandbox root.

        Rejects paths that escape the sandbox via .. or absolute paths outside.
        """
        p = Path(path)
        resolved = p.resolve() if p.is_absolute() else (self.sandbox.root / p).resolve()
        # Refuse escapes
        try:
            resolved.relative_to(self.sandbox.root.resolve())
        except ValueError as exc:
            raise PermissionError(
                f"path {path!r} resolves outside sandbox root {self.sandbox.root}"
            ) from exc
        return resolved

    def _resolve_read(self, path: str) -> Path:
        """Read-only resolve: allow anywhere under the WORKSPACE (sibling
        worktrees + the merged-main checkout), not just this agent's own
        worktree — so an orchestrator can read/grep teammates' MERGED
        deliverables to verify them (the read/grep "outside sandbox root"
        errors came from this). Writes stay confined to the worktree via
        _resolve(). For non-workspace convs this is identical to _resolve()."""
        p = Path(path)
        resolved = p.resolve() if p.is_absolute() else (self.sandbox.root / p).resolve()
        roots = [self.sandbox.root.resolve()]
        if self.sandbox.workspace_root is not None:
            roots.append(self.sandbox.workspace_root.resolve())
        for r in roots:
            try:
                resolved.relative_to(r)
                return resolved
            except ValueError:
                continue
        raise PermissionError(f"path {path!r} resolves outside sandbox/workspace")

    async def git_commit(self, *, turn_id: str | None, message_suffix: str) -> str | None:
        """Stage all changes and commit with this agent's identity.

        Returns commit SHA, or None if nothing was changed (no commit made).
        """
        # Stage everything
        rc, _, _ = await self._run_in_sandbox(["git", "add", "-A"])
        if rc != 0:
            return None
        # Check if anything to commit
        rc, status, _ = await self._run_in_sandbox(["git", "status", "--porcelain"])
        if not status.strip():
            return None
        # Compose commit message
        msg_lines = [
            f"agent:{self.agent_id}",
        ]
        if turn_id:
            msg_lines.append(f"turn:{turn_id}")
        msg_lines.append("")
        msg_lines.append(message_suffix)
        msg = "\n".join(msg_lines)
        # Author the commit as the PERSONA (turn_agent_id = the contact, e.g. 顾屿)
        # rather than the shared adapter id (claudeCode/codex/opencoder), so the
        # commit-history view attributes it to the right agent — findAgent matches
        # the author against agent.id. Falls back to the adapter id for legacy
        # turns that predate turn_agent_id.
        who = self.turn_agent_id or self.agent_id
        author = f"{who} <{who}@polynoia.local>"
        rc, _, err = await self._run_in_sandbox(
            [
                "git",
                "commit",
                "-q",
                "--author",
                author,
                "-m",
                msg,
            ]
        )
        if rc != 0:
            raise RuntimeError(f"git commit failed: {err}")
        # Read back the SHA + audit-log it
        rc, sha, _ = await self._run_in_sandbox(["git", "rev-parse", "HEAD"])
        sha_str = sha.strip() if rc == 0 else None
        if sha_str:
            self.append_audit(
                "commit",
                {
                    "sha": sha_str,
                    "turn_id": turn_id,
                    "message_suffix": message_suffix,
                },
            )
            if self.sandbox.workspace_id:
                from polynoia.storage import repo as storage_repo

                await storage_repo.record_workspace_event(
                    workspace_id=self.sandbox.workspace_id,
                    event_type="commit",
                    commit_sha=sha_str,
                    conv_id=self.conv_id,
                    turn_id=turn_id,
                    actor_id=who,
                    payload={
                        "branch": f"agent/{who}/conv-{self.conv_id}",
                        "message": message_suffix,
                    },
                )
        return sha_str

    async def _run_in_sandbox(self, cmd: list[str]) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(self.sandbox.root),
            env=_tool_child_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await proc.communicate()
        return (
            proc.returncode or 0,
            out.decode("utf-8", "replace"),
            err.decode("utf-8", "replace"),
        )


# ── Tool base ──────────────────────────────────────────────────


class _ToolBase:
    name: ClassVar[str]
    description: ClassVar[str]
    input_schema: ClassVar[dict[str, Any]]
    # Execution-timeout policy (enforced centrally in mcp/server.py):
    #  human_wait  — this tool legitimately blocks on the USER (approval gate /
    #                ask_user / project-access). Exempt from the timeout; its wait
    #                is capped on the human side. A 120s cancel would break HITL.
    #  self_timeout — this tool runs its OWN finer timeout + graceful cleanup
    #                (bash kills its subprocess). The wrapper only adds headroom as
    #                a backstop, so the tool's graceful path wins.
    human_wait: ClassVar[bool] = False
    self_timeout: ClassVar[bool] = False
    #  is_concurrent_safe — this tool has NO side effects that conflict with
    #  another tool running at the same time (read-only / idempotent). The model
    #  may run several of these in parallel; a non-safe tool acts as a barrier.
    #  Surfaced to runtimes two ways from this ONE flag:
    #   1. MCP `annotations.readOnlyHint` (below) → the claude_agent_sdk already
    #      runs read-only MCP tools CONCURRENTLY and serializes the rest, so claude
    #      gets isConcurrentSafe batching for free (keeps the Pro/CLI login — no
    #      manual loop / API key needed).
    #   2. The per-session concurrency gate in mcp/server.py (readers-writer lock)
    #      → for adapters that DO fire concurrent tool-call RPCs (opencode), unsafe
    #      tools become exclusive barriers so concurrent execution stays correct.
    #  Default False (assume a tool mutates state unless it declares otherwise).
    is_concurrent_safe: ClassVar[bool] = False

    def spec(self) -> Tool:
        from polynoia.approval_policy import is_destructive_tool

        # readOnlyHint reflects the runtime parallel-safety flag (is_concurrent_safe,
        # pinned equal to approval_policy.is_read_only_tool); destructiveHint is
        # DERIVED from approval_policy's risk buckets so the hint and the approval
        # gate share one danger taxonomy. Both are advisory — never a boundary.
        return Tool(
            name=self.name,
            description=self.description,
            inputSchema=self.input_schema,
            annotations=ToolAnnotations(
                readOnlyHint=self.is_concurrent_safe,
                destructiveHint=is_destructive_tool(self.name),
            ),
        )

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        raise NotImplementedError


# ── 9 tools ────────────────────────────────────────────────────


class _ReadTool(_ToolBase):
    name = "read"
    is_concurrent_safe = True  # read-only; safe to run in parallel
    description = (
        "Read a UTF-8 text file from the sandbox workspace. Returns numbered lines "
        "by default (1-indexed). Use `offset` and `limit` for paging. Errors if "
        "file does not exist or path escapes sandbox."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "description": "Path to file (relative to sandbox root, or absolute within sandbox)",
            },
            "offset": {
                "type": "integer",
                "minimum": 1,
                "description": "1-indexed line to start at",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "description": "Max lines to return (default 2000)",
            },
        },
        "required": ["path"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        path = ctx._resolve_read(args["path"])
        if not path.exists():
            return {"error": f"file not found: {args['path']}"}
        if path.is_dir():
            entries = sorted(p.name + ("/" if p.is_dir() else "") for p in path.iterdir())
            return {"kind": "directory", "entries": entries}
        offset = max(1, int(args.get("offset") or 1))
        limit = max(1, int(args.get("limit") or 2000))
        # Stream line-by-line — NEVER f.readlines(): a huge file would load wholly
        # into memory and OOM the agent subprocess. Materialize ONLY the requested
        # window (offset..offset+limit), truncate over-long lines, and stop adding
        # once the byte cap is hit — but keep iterating (cheap) to report total_lines.
        chunk: list[str] = []
        total = 0
        bytes_used = 0
        out_truncated = False  # window cut short by the byte cap (not the line limit)
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f, start=1):
                total = i
                if i < offset or len(chunk) >= limit or out_truncated:
                    continue
                if len(line) > _MAX_READ_LINE_CHARS:
                    line = line[:_MAX_READ_LINE_CHARS] + "… ⟪行过长已截断⟫\n"
                prefixed = f"{i:6d}→{line}"
                b = len(prefixed.encode("utf-8"))
                if chunk and bytes_used + b > _MAX_READ_BYTES:
                    out_truncated = True  # always return ≥1 line (the `chunk and`)
                    continue
                chunk.append(prefixed)
                bytes_used += b
        last = offset + len(chunk) - 1
        next_offset = (last + 1) if last < total else None
        result: dict[str, Any] = {
            "kind": "file",
            "path": str(path.relative_to(ctx.sandbox.root)),
            "content": "".join(chunk),
            "total_lines": total,
            "returned_lines": len(chunk),
        }
        if next_offset is not None:
            # Continue-cursor: page deterministically instead of dumping the file.
            result["next_offset"] = next_offset
            result["hint"] = (
                f"还有更多内容(共 {total} 行)。用 offset={next_offset} 继续读,"
                "或用 grep 直接定位目标行。"
            )
        if out_truncated:
            result["output_truncated"] = True
        return result


# Soft ceiling for a single file body (write content / post-edit result). Guards
# the agent subprocess from OOM/buffer blowups on a pathological huge file. A real
# edit of a large file should go through `edit` (a small splice), never `write`.
_MAX_FILE_BYTES = 10 * 1024 * 1024  # 10 MB
# Read-window output bounds (large-file safety): cap each returned line and the
# total returned body so one read can't blow the context budget; the agent pages
# the rest via the next_offset cursor.
_MAX_READ_LINE_CHARS = 2000  # truncate any single line past this
_MAX_READ_BYTES = 50_000  # cap total returned content per read


class _WriteTool(_ToolBase):
    name = "write"
    human_wait = False
    description = (
        "Create a NEW file, or fully REPLACE an existing one, with `content`. "
        "Creates parent dirs; auto-commits to sandbox git. "
        "For changing PART of an existing file, prefer `edit` (targeted "
        "old_string→new_string replacement) — do NOT rewrite the whole file. "
        "Rewriting a large file with write is slow and risks clobbering content "
        "outside your intended change."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "content": {"type": "string"},
            "turn_id": {"type": "string"},
        },
        "required": ["path", "content"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        if len(args.get("content", "").encode("utf-8")) > _MAX_FILE_BYTES:
            return {
                "kind": "error",
                "error": (
                    f"内容超过 {_MAX_FILE_BYTES // (1024 * 1024)}MB 单文件上限。"
                    "大文件请用 edit 做定向修改,不要整文件写入。"
                ),
            }
        if rejected := await _require_edit_approval(
            ctx, kind="write", file_path=args["path"], args=args
        ):
            return rejected
        path = ctx._resolve(args["path"])
        async with ctx.file_lock(args["path"]):
            path.parent.mkdir(parents=True, exist_ok=True)
            is_new = not path.exists()
            try:
                old = "" if is_new else path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                old = ""  # binary/unreadable → render as a full rewrite
            path.write_text(args["content"], encoding="utf-8")
            sha = await ctx.git_commit(
                turn_id=args.get("turn_id"),
                message_suffix=f"{'create' if is_new else 'overwrite'} {path.relative_to(ctx.sandbox.root)}",
            )
            rel = str(path.relative_to(ctx.sandbox.root))
            diff_text, adds, dels = _compute_unified_diff(old, args["content"], rel)
            await _emit_diff_card(ctx, rel, adds, dels, diff_text, sha)
            return {
                "kind": "wrote",
                "path": str(path.relative_to(ctx.sandbox.root)),
                "created": is_new,
                "bytes": len(args["content"].encode("utf-8")),
                "commit_sha": sha,
            }


class _EditTool(_ToolBase):
    name = "edit"
    human_wait = False
    description = (
        "Targeted in-place edit of an EXISTING file: replace `old_string` with "
        "`new_string`. PREFER THIS over `write` for changing part of a file — the "
        "cost is proportional to the change, not the file size, so it's the right "
        "tool for LARGE files (no whole-file rewrite). `old_string` must match the "
        "file EXACTLY (including indentation/whitespace) and be UNIQUE; include "
        "enough surrounding context to disambiguate, or set `replace_all=true` to "
        "replace every occurrence (e.g. a rename). To create a new file, use write."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "path": {"type": "string"},
            "old_string": {
                "type": "string",
                "description": "Exact text to find (must be unique unless replace_all). Copy it verbatim from a prior read — do NOT include the line-number prefix.",
            },
            "new_string": {"type": "string", "description": "Replacement text."},
            "replace_all": {
                "type": "boolean",
                "default": False,
                "description": "Replace ALL occurrences instead of requiring a unique match.",
            },
            "near_line": {
                "type": "integer",
                "description": "Optional tie-breaker for LARGE files: when old_string matches MULTIPLE places, edit the ONE nearest this line (e.g. the line grep gave you) instead of failing — saves widening old_string. Ignored when the match is already unique or replace_all is set.",
            },
            "turn_id": {"type": "string"},
        },
        "required": ["path", "old_string", "new_string"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        old_string = args.get("old_string", "")
        new_string = args.get("new_string", "")
        # Cheap pre-checks BEFORE asking the user to approve (don't surface an
        # approval card for a malformed edit).
        if old_string == "":
            return {"kind": "error", "error": "old_string 不能为空;新建文件请用 write。"}
        if old_string == new_string:
            return {"kind": "error", "error": "old_string 与 new_string 相同,无需编辑。"}
        # Same approval gate as write — args carry old_string/new_string so the
        # review card renders the snippet diff (web editToUnified handles kind=edit).
        if rejected := await _require_edit_approval(
            ctx, kind="edit", file_path=args["path"], args=args
        ):
            return rejected
        path = ctx._resolve(args["path"])  # write-confined (NOT _resolve_read)
        async with ctx.file_lock(args["path"]):
            if not path.exists():
                return {"kind": "error", "error": f"文件不存在: {args['path']}(新建请用 write)。"}
            if path.is_dir():
                return {"kind": "error", "error": f"是目录,不能编辑: {args['path']}。"}
            try:
                old = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                return {"kind": "error", "error": "文件无法按 UTF-8 读取(可能是二进制),不能 edit。"}
            # All occurrence start-offsets (non-overlapping), to support both the
            # uniqueness check and near_line disambiguation.
            occ: list[int] = []
            _s = 0
            while (_i := old.find(old_string, _s)) >= 0:
                occ.append(_i)
                _s = _i + len(old_string)
            n = len(occ)
            if n == 0:
                return {
                    "kind": "error",
                    "error": "未找到 old_string(需逐字匹配,含缩进与空白)。先 read 确认原文。",
                }
            replace_all = bool(args.get("replace_all"))
            near_line = args.get("near_line")
            if replace_all:
                new_content = old.replace(old_string, new_string)
                first_idx = occ[0]
                replacements = n
            elif n == 1:
                first_idx = occ[0]
                new_content = old[:first_idx] + new_string + old[first_idx + len(old_string) :]
                replacements = 1
            elif near_line is not None:
                # Tie-breaker (NOT a relaxation of safety): match still required;
                # among the N matches, edit the ONE on the line closest to near_line.
                def _line_of(idx: int) -> int:
                    return old.count("\n", 0, idx) + 1

                first_idx = min(occ, key=lambda i: abs(_line_of(i) - int(near_line)))
                new_content = old[:first_idx] + new_string + old[first_idx + len(old_string) :]
                replacements = 1
            else:
                lines = sorted(old.count("\n", 0, i) + 1 for i in occ)
                return {
                    "kind": "error",
                    "error": (
                        f"old_string 命中 {n} 处(行 {lines})。请增加上下文使其唯一,"
                        "或传 near_line 选最近的一处,或设 replace_all=true 全部替换。"
                    ),
                }
            if len(new_content.encode("utf-8")) > _MAX_FILE_BYTES:
                return {
                    "kind": "error",
                    "error": f"编辑后文件超过 {_MAX_FILE_BYTES // (1024 * 1024)}MB 上限。",
                }
            path.write_text(new_content, encoding="utf-8")
            rel = str(path.relative_to(ctx.sandbox.root))
            sha = await ctx.git_commit(turn_id=args.get("turn_id"), message_suffix=f"edit {rel}")
            # Diff is computed on FULL old vs FULL new (so the card's +/- counts
            # match write's), but only the small splice crossed the wire.
            diff_text, adds, dels = _compute_unified_diff(old, new_content, rel)
            await _emit_diff_card(ctx, rel, adds, dels, diff_text, sha)
            # preview: the changed region ±5 lines WITH new line numbers — lets the
            # agent confirm the edit landed right WITHOUT a follow-up read.
            _ch_line = new_content.count("\n", 0, first_idx)  # 0-indexed line of change
            _nl = new_content.split("\n")
            _lo = max(0, _ch_line - 5)
            _hi = min(len(_nl), _ch_line + new_string.count("\n") + 6)
            preview = "\n".join(f"{i + 1:6d}→{_nl[i]}" for i in range(_lo, _hi))
            return {
                "kind": "edited",
                "path": rel,
                "replacements": replacements,
                "commit_sha": sha,
                "preview": preview,
            }


# Best-effort host-safety guard for `bash`. P0 has NO process/namespace isolation
# (CLAUDE.md §6.2), so name-pattern / broadcast process kills escape the sandbox
# and hit HOST processes — an agent's `pkill -f vite` once killed the desktop's
# own dev server. We block those footguns; killing a specific PID the agent
# itself spawned still works. NOT a security boundary, just a footgun guard.
_BASH_DENY: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bpkill\b"), "pkill — kills host processes by name"),
    (re.compile(r"\bkillall\b"), "killall — kills host processes by name"),
    (re.compile(r"\b(shutdown|reboot|halt|poweroff)\b"), "shutdown/reboot/halt"),
    # `kill` whose TARGET (last arg) is a negative number → -1 = every process,
    # -<pgid> = a whole group. `kill -1 1234` (SIGHUP to a pid) stays allowed
    # because the last token there is positive.
    (
        re.compile(r"\bkill\b[^|;&\n]*\s-\d+\s*(?:$|[|;&\n])"),
        "kill of -1 / a process group (broadcast)",
    ),
]


def _bash_safety_block(cmd: str) -> str | None:
    """Return a reason string if the command matches a host-unsafe pattern, else
    None. Best-effort substring match on the raw command (obfuscation can evade
    it; the real fix is UID/namespace isolation — out of scope at P0)."""
    for pat, why in _BASH_DENY:
        if pat.search(cmd):
            return why
    return None


# PYTHON* injection surfaces are the canonical PYTHON_INJECTION_VARS set shared
# with sandbox.env_for_agent (CogitoAgent P1-1) — one source of truth, no fork.


def _tool_child_env() -> dict[str, str]:
    """Environment for model-controlled shell children.

    ``POLYNOIA_*`` values describe the controlled MCP process (callback
    capability, API address, conversation/agent identity and workspace
    internals), never arbitrary project commands. Strip the whole namespace so
    shell/git hooks cannot inherit the control-plane coordinates by accident.

    PYTHON* hardening (CogitoAgent P1-1): the MCP config injects
    ``PYTHONPATH=<server pkg root>`` for the MCP server's OWN imports; that
    control-plane coordinate must not leak into model-controlled Python scripts.
    Strip the canonical injection surfaces (PYTHONPATH/PYTHONHOME/PYTHONSTARTUP/
    PYTHONRC/VIRTUAL_ENV) and pin ``PYTHONNOUSERSITE=1`` (isolate from the host
    user's site-packages) + ``PYTHONHASHSEED=0`` (deterministic scientific
    scripts). The agent's own project venv is resolved locally by uv
    (UV_PROJECT_ENVIRONMENT), so dropping an inherited VIRTUAL_ENV activation
    does not break ``uv run``.

    Boundary: this covers only the platform's DIRECT spawn layer. Processes the
    host CLI re-spawns internally are beyond platform control; no scientificMode
    relaxation switch is introduced. PATH is intentionally NOT truncated (the
    agent toolchain — uv/node/git — must stay reachable) and there is no
    temp-script-write path here, so the borrowed O_EXCL guard does not apply.
    """

    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("POLYNOIA_") and key not in PYTHON_INJECTION_VARS
    }
    env["PYTHONNOUSERSITE"] = "1"
    env["PYTHONHASHSEED"] = "0"
    return env


_LISTEN_PORT_RE = re.compile(r":(\d+)\s*\(LISTEN\)")


@dataclass
class _BoundedStreamCapture:
    """Keep a bounded head/tail in memory while counting the full stream.

    Bash output is an arbitrary byte stream, not a line protocol.  Using
    ``StreamReader.readline()`` for a large no-newline payload raises a limit
    error and stops draining the child pipe, which can deadlock both the child
    and ``proc.wait()``.  Fixed-size reads feed this bounded capture while the
    complete bytes are spooled separately under ``.polynoia/tool-results``.
    """

    tail_limit: int
    head_limit: int = 1024
    head: str = ""
    tail: str = ""
    total_bytes: int = 0
    total_chars: int = 0

    def append(self, raw: bytes) -> str:
        text = raw.decode("utf-8", "replace")
        self.total_bytes += len(raw)
        self.total_chars += len(text)
        if len(self.head) < self.head_limit:
            self.head += text[: self.head_limit - len(self.head)]
        self.tail = (self.tail + text)[-self.tail_limit :]
        return text

    @property
    def truncated(self) -> bool:
        return self.total_chars > len(self.tail)


async def _pgid_listening_ports(pgid: int) -> list[int]:
    """Listening TCP ports held by ANY process in `pgid` — the most reliable
    "this is a long-running server" signal (uvicorn / vite / next dev / …). Used
    to auto-promote a long-running bash to background by OBSERVING runtime behavior
    rather than having the agent declare it. Best-effort: returns [] if lsof is
    unavailable or errors, so detection failure just falls back to plain waiting."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "lsof",
            "-nP",
            "-a",
            "-g",
            str(pgid),
            "-iTCP",
            "-sTCP:LISTEN",
            env=_tool_child_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
    except Exception:
        with contextlib.suppress(Exception):
            proc.kill()  # type: ignore[possibly-undefined]
        return []
    ports: set[int] = set()
    for line in out.decode("utf-8", "replace").splitlines():
        m = _LISTEN_PORT_RE.search(line)
        if m:
            ports.add(int(m.group(1)))
    return sorted(ports)


class _BashTool(_ToolBase):
    name = "bash"
    # bash enforces its own per-command timeout (arg `timeout`, default 30s) and
    # gracefully terminates the subprocess on hit → the central wrapper only backstops.
    self_timeout = True
    description = (
        "Run a shell command in the sandbox working directory. Returns stdout, "
        "stderr, and exit code. No git commit.\n\n"
        "TIMEOUT IS IDLE-BASED: `timeout` (default 30s) is the max seconds of NO "
        "OUTPUT before the command is killed — NOT a total wall-clock cap. A "
        "command that keeps printing progress (e.g. `npm install`, a build) runs "
        "as long as it's making progress and is NEVER killed for taking long; only "
        "a genuinely wedged command (silent for `timeout`s) is killed. So DON'T "
        "pipe a long install through `| tail` (that hides all progress → looks "
        "idle); run it directly. For an INTENTIONALLY silent long command (e.g. a "
        "`sleep`), raise `timeout` above its duration.\n\n"
        "Do NOT use pkill/killall or `kill -1` / `kill -<pgid>` — the sandbox "
        "shares the host process space, so name-pattern/broadcast kills hit the "
        "host (they're blocked). To stop something you started, save its PID "
        '(`mycmd & PID=$!`) and `kill "$PID"`.\n\n'
        "Just run the command — you do NOT decide blocking vs background. A "
        "persistent server (`npm run dev -- --host 0.0.0.0`, `pnpm dev`, "
        "`uvicorn ...`, a watcher) is detected automatically the moment it binds a "
        "LISTENING PORT (~8s) and promoted to a managed background process: it "
        "never blocks the turn or gets idle-killed, and you get back a "
        "`process_id` + port. Manage it from the right rail or with `wait`/`kill`; "
        "for a smoke test just `curl` the port in a later `bash`. Do NOT append "
        "`&` to background a server — it does not survive the tool's process model; "
        "auto-promotion handles it."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "timeout": {
                "type": "number",
                "default": 30,
                "description": "Max seconds of NO OUTPUT before kill (IDLE, not total). Streaming commands run as long as they're active; raise it for intentionally-silent long commands.",
            },
            "label": {
                "type": "string",
                "description": "Optional short human label, shown if the command is auto-promoted to a background process, e.g. 'Vue dev server'.",
            },
        },
        "required": ["command"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        cmd = args["command"]
        blocked = _bash_safety_block(cmd)
        if blocked:
            return {
                "kind": "blocked",
                "command": cmd,
                "reason": (
                    f"Refused — host-unsafe command ({blocked}). The sandbox "
                    "shares the host process space (no isolation at P0), so this "
                    "would hit processes outside the sandbox. To stop something "
                    "you started, save its PID and kill that: "
                    '`mycmd & PID=$!; ...; kill "$PID"`.'
                ),
            }
        timeout = float(args.get("timeout", 30))
        # No agent-supplied blocking flag — bash always runs adaptively: wait for
        # exit, but auto-promote to background the moment it binds a listening port
        # (see the wait loop). `bg` tracks that runtime state for the card's mode.
        bg = False
        label = str(args.get("label") or "").strip() or None
        base = os.environ.get("POLYNOIA_API_BASE")
        sender_id = ctx.turn_agent_id or ctx.agent_id
        term_id = "term-" + uuid.uuid4().hex
        process_id = term_id

        loop = asyncio.get_event_loop()
        last_activity = loop.time()  # reset on every output line → drives idle timeout
        proc = await asyncio.create_subprocess_shell(
            cmd,
            cwd=str(ctx.sandbox.root),
            env=_tool_child_env(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            # New session/process group so a kill takes down the WHOLE tree
            # (shell + npm + its children) instead of orphaning them — the prior
            # `proc.kill()` left runaway npm pids the agent had to hunt + kill.
            start_new_session=True,
        )
        # Capture the pgid ONCE right after spawn: os.getpgid(proc.pid) later can
        # raise ProcessLookupError if the child exits + is reaped between checks
        # (which would abort execute and skip the final card post).
        try:
            pgid = os.getpgid(proc.pid)
        except ProcessLookupError:
            pgid = proc.pid

        # Keep only bounded head/tail windows in memory.  Full stdout/stderr are
        # streamed to ignored Polynoia-internal files so a model can inspect a
        # large result deliberately without putting megabytes on ACP/WebSocket.
        out_capture = _BoundedStreamCapture(tail_limit=4096)
        err_capture = _BoundedStreamCapture(tail_limit=4096)
        combined_capture = _BoundedStreamCapture(tail_limit=16000)
        spill_dir = ctx.sandbox.root / ".polynoia" / "tool-results"
        spill_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = spill_dir / f"bash-{term_id}.stdout.log"
        stderr_path = spill_dir / f"bash-{term_id}.stderr.log"
        stdout_file = stdout_path.open("wb")
        stderr_file = stderr_path.open("wb")
        spools_closed = False
        lock = asyncio.Lock()
        dirty = asyncio.Event()

        def _spill_files() -> list[str]:
            files: list[str] = []
            if out_capture.truncated:
                files.append(str(stdout_path.relative_to(ctx.sandbox.root)))
            if err_capture.truncated:
                files.append(str(stderr_path.relative_to(ctx.sandbox.root)))
            return files

        def _close_spools() -> None:
            nonlocal spools_closed
            if spools_closed:
                return
            spools_closed = True
            for handle in (stdout_file, stderr_file):
                with contextlib.suppress(Exception):
                    handle.flush()
                    handle.close()
            # Small results stay inline and do not need permanent side files.
            if not out_capture.truncated:
                with contextlib.suppress(FileNotFoundError):
                    stdout_path.unlink()
            if not err_capture.truncated:
                with contextlib.suppress(FileNotFoundError):
                    stderr_path.unlink()

        async def _pump(
            stream: asyncio.StreamReader | None,
            capture: _BoundedStreamCapture,
            spool,
        ) -> None:
            nonlocal last_activity
            if stream is None:
                return
            while True:
                raw = await stream.read(64 * 1024)
                if not raw:
                    break
                async with lock:
                    capture.append(raw)
                    combined_capture.append(raw)
                    spool.write(raw)
                last_activity = loop.time()  # output → reset the idle clock
                dirty.set()

        # Monotonic per-card sequence: the server rejects snapshots whose seq is
        # older than the stored one, so an in-flight throttle/heartbeat
        # (running=true, possibly stale-empty output) that lands AFTER the final
        # running=false snapshot can no longer resurrect the card to 运行中 or
        # wipe its output/exit_code. This was the root cause of cards stuck at
        # 运行中 with empty output in long multi-agent runs.
        seq_counter = {"v": 0}

        async def _post_card(*, running: bool, exit_code: int | None, final: bool = False) -> None:
            # Best-effort live terminal card. NEVER fail the tool on a UI post —
            # except the FINAL snapshot, which is retried (it's the only thing
            # that closes the card live; losing it strands the UI at 运行中).
            if not base:
                return
            async with lock:
                output = combined_capture.tail
            seq_counter["v"] += 1
            body = {
                "term_id": term_id,
                "process_id": process_id,
                "command": cmd,
                "sender_id": sender_id,
                "output": output,
                "truncated": combined_capture.truncated,
                "output_bytes": combined_capture.total_bytes,
                "spill_files": _spill_files(),
                "running": running,
                "mode": "background" if bg else "blocking",
                "label": label,
                "pid": proc.pid,
                "pgid": pgid,
                "cwd": str(ctx.sandbox.root),
                "exit_code": exit_code,
                "seq": seq_counter["v"],
                "final": final,
            }
            attempts = 3 if final else 1
            for i in range(attempts):
                try:
                    async with httpx.AsyncClient(
                        base_url=base,
                        timeout=(20.0 if final else 10.0),
                        trust_env=False,
                    ) as client:
                        await client.post(
                            f"/api/conversations/{ctx.conv_id}/terminal-card",
                            json=body,
                        )
                    return
                except Exception:
                    if i + 1 < attempts:
                        await asyncio.sleep(1.0 * (i + 1))

        async def _throttle() -> None:
            # Push a snapshot at most ~2×/sec while output is flowing.
            try:
                while True:
                    await asyncio.sleep(0.5)
                    if dirty.is_set():
                        dirty.clear()
                        await _post_card(running=True, exit_code=None)
            except asyncio.CancelledError:
                pass

        # Card appears immediately (empty + running), then updates live.
        await _post_card(running=True, exit_code=None)
        pumps = [
            asyncio.create_task(_pump(proc.stdout, out_capture, stdout_file)),
            asyncio.create_task(_pump(proc.stderr, err_capture, stderr_file)),
        ]
        throttle = asyncio.create_task(_throttle())

        async def _monitor_background() -> None:
            # Heartbeats while a (promoted) background process runs. CRITICAL: on
            # CancelledError (the MCP session exits with the turn / idle eviction)
            # the process itself KEEPS RUNNING in its own session — posting a
            # final running=False / exit=-1 here would LIE (we shipped cards that
            # said "exit -1" while the dev server was actually alive serving).
            # Only post a final snapshot when the process has truly exited.
            try:
                while proc.returncode is None:
                    await asyncio.sleep(5)
                    await _post_card(running=True, exit_code=None)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.gather(*pumps), timeout=5)
                _close_spools()
            except asyncio.CancelledError:
                # Detached server outlives the MCP session — leave the card
                # running=true (truthful); the process panel manages it from here.
                throttle.cancel()
                raise
            finally:
                throttle.cancel()
                with contextlib.suppress(Exception):
                    await throttle
                if proc.returncode is not None:
                    await asyncio.shield(
                        _post_card(running=False, exit_code=proc.returncode, final=True)
                    )

        def _kill_tree() -> None:
            # Kill the whole process group (shell + npm + children), then the proc
            # as fallback — no orphaned installs left behind.
            with contextlib.suppress(Exception):
                os.killpg(pgid, signal.SIGKILL)
            with contextlib.suppress(Exception):
                proc.kill()

        timed_out = False
        promoted = False
        promoted_ports: list[int] = []
        wait_task = asyncio.ensure_future(proc.wait())
        _HEARTBEAT = 5.0  # while quiet, refresh the card / show liveness this often
        _GRACE_S = 8.0  # blocking grace before a server is auto-promoted to bg
        started = loop.time()
        try:
            while True:
                done, _ = await asyncio.wait({wait_task}, timeout=min(timeout, _HEARTBEAT))
                if wait_task in done:
                    break  # process finished on its own
                now = loop.time()
                # AUTO-PROMOTE a long-running server to background — do NOT trust the
                # agent's `blocking` flag (it's frequently wrong: agents run uvicorn /
                # dev servers blocking, or append `&` which doesn't survive). A process
                # that has bound a LISTENING PORT is a server: it won't exit, so block-
                # ing the turn is pointless and idle-killing it (below) is destructive.
                # Detach it instead. Grace-gated so quick commands never touch lsof.
                if now - started >= _GRACE_S:
                    promoted_ports = await _pgid_listening_ports(pgid)
                    if promoted_ports:
                        promoted = True
                        break
                # IDLE timeout: kill ONLY if no output for `timeout`s — a streaming
                # command (npm i, a build) keeps last_activity fresh and runs as long
                # as it's making progress. A quiet-but-alive SERVER (bound a port) is
                # promoted here, never killed.
                if now - last_activity >= timeout:
                    promoted_ports = await _pgid_listening_ports(pgid)
                    if promoted_ports:
                        promoted = True
                        break
                    timed_out = True
                    _kill_tree()
                    with contextlib.suppress(Exception):
                        await wait_task
                    break
                # Alive but quiet → heartbeat so the card + the connection show it's
                # running (esp. low-output long commands), not a frozen blank block.
                await _post_card(running=True, exit_code=None)
        except asyncio.CancelledError:
            _kill_tree()  # don't orphan the tree if the turn is aborted
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(asyncio.shield(wait_task), timeout=5)
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(asyncio.gather(*pumps), timeout=5)
            _close_spools()
            # The tree was just SIGKILLed → running=False is TRUTHFUL here. Post
            # it shielded so the card doesn't strand at 运行中 when a turn is
            # aborted / the 30-min backstop fires mid-command.
            with contextlib.suppress(BaseException):
                await asyncio.shield(_post_card(running=False, exit_code=-1, final=True))
            raise

        if promoted:
            # Hand control back to the agent: keep streaming + managed (process-run
            # panel) in the background. This is the ONLY way a bash goes background
            # now — auto-detected, never an agent flag.
            bg = True  # final card reflects background mode
            # Strong reference: asyncio only weakly holds create_task'd tasks; a
            # GC'd monitor would silently stop heartbeating/finalizing the card.
            _mon = asyncio.create_task(_monitor_background())
            _BG_MONITORS.add(_mon)
            _mon.add_done_callback(_BG_MONITORS.discard)
            await _post_card(running=True, exit_code=None)
            ports_str = ", ".join(str(p) for p in promoted_ports)
            return {
                "kind": "promoted_background",
                "command": cmd,
                "background": True,
                "process_id": process_id,
                "pid": proc.pid,
                "pgid": pgid,
                "ports": promoted_ports,
                "label": label,
                "note": (
                    f"检测到常驻服务(监听端口 {ports_str}),已自动转入后台托管,不再"
                    "阻塞本轮。可在右侧运行面板停止,或用 wait/kill 管理;联调请直接 "
                    "curl 该端口。请继续后续步骤。"
                ),
            }

        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.gather(*pumps), timeout=5)
        _close_spools()
        throttle.cancel()
        with contextlib.suppress(Exception):
            await throttle

        exit_code = proc.returncode if proc.returncode is not None else -1
        # Final card snapshot — running=False so the card stops pulsing. final=True
        # → retried with backoff; this is the only live close signal for the card.
        await _post_card(running=False, exit_code=(None if timed_out else exit_code), final=True)

        stdout_file_rel = (
            str(stdout_path.relative_to(ctx.sandbox.root)) if out_capture.truncated else None
        )
        stderr_file_rel = (
            str(stderr_path.relative_to(ctx.sandbox.root)) if err_capture.truncated else None
        )
        common_result = {
            "stdout": out_capture.tail,
            "stderr": err_capture.tail,
            "stdout_bytes": out_capture.total_bytes,
            "stderr_bytes": err_capture.total_bytes,
            "stdout_truncated": out_capture.truncated,
            "stderr_truncated": err_capture.truncated,
            "stdout_head": out_capture.head if out_capture.truncated else None,
            "stderr_head": err_capture.head if err_capture.truncated else None,
            "stdout_file": stdout_file_rel,
            "stderr_file": stderr_file_rel,
        }
        if timed_out:
            return {
                "kind": "timeout",
                "timed_out": True,
                "command": cmd,
                "timeout_s": timeout,
                **common_result,
            }
        return {
            "kind": "completed",
            "command": cmd,
            "exit_code": exit_code or 0,
            **common_result,
        }


# Strong refs to promoted-background monitor tasks (asyncio.create_task holds
# only a weak ref; a GC'd monitor silently stops heartbeating its card).
_BG_MONITORS: set[asyncio.Task] = set()

# Background-job registry for this MCP session (one subprocess per agent session).
# job_id → {pid, log}. Best-effort: `wait` is driven by the log's exit marker, so
# it still works if this is lost on a session respawn (it just can't report pid).
_BG_JOBS: dict[str, dict[str, Any]] = {}
_BG_EXIT_MARK = "__POLYNOIA_EXIT__="


class _RunBackgroundTool(_ToolBase):
    name = "run_background"
    description = (
        "Start a long-running command in the BACKGROUND and return immediately "
        "with a job_id — then poll it with `wait`. Use this for things that should "
        "keep running while you do other work (a dev server, a long build/install "
        "you don't want to block on). Stdout+stderr stream to a log file; `wait` "
        "tails it and reports when the job exits. This REPLACES hand-rolled "
        "`cmd & ... sleep N; kill -0 $PID` watchdogs — don't do those.\n\n"
        "(For a normal command that finishes on its own, just use `bash` — its "
        "timeout is idle-based, so a slow-but-streaming command isn't killed.)"
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "label": {"type": "string", "description": "Short label for logs/UI."},
        },
        "required": ["command"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        cmd = args["command"]
        blocked = _bash_safety_block(cmd)
        if blocked:
            return {"kind": "blocked", "command": cmd, "reason": blocked}
        job_id = "bg-" + uuid.uuid4().hex[:12]
        # Log under .polynoia/ (gitignored) so it never pollutes the worktree/diff.
        logdir = ctx.sandbox.root / ".polynoia" / "bg"
        with contextlib.suppress(Exception):
            logdir.mkdir(parents=True, exist_ok=True)
        log = logdir / f"{job_id}.log"
        rel_log = str(log.relative_to(ctx.sandbox.root))
        # Wrap so the log ends with an exit marker `wait` can detect even though the
        # job is detached (we can't waitpid a process in its own session).
        wrapped = f'( {cmd} ) > {log!s} 2>&1; echo "{_BG_EXIT_MARK}$?" >> {log!s}'
        proc = await asyncio.create_subprocess_shell(
            wrapped,
            cwd=str(ctx.sandbox.root),
            env=_tool_child_env(),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            stdin=asyncio.subprocess.DEVNULL,
            start_new_session=True,  # detach → survives this turn
        )
        _BG_JOBS[job_id] = {"pid": proc.pid, "log": str(log), "command": cmd}
        return {
            "kind": "started",
            "job_id": job_id,
            "pid": proc.pid,
            "log": rel_log,
            "hint": f'用 wait(job_id="{job_id}") 等它结束(或继续干别的)。',
        }


class _WaitTool(_ToolBase):
    name = "wait"
    is_concurrent_safe = True  # read-only log poll; no mutations
    # Manages its own poll deadline (returns 'running' at `timeout`); the central
    # wrapper must not cap it at the 60s default — give it the big backstop.
    self_timeout = True
    description = (
        "Wait for a `run_background` job to finish, polling its log. Returns when "
        "the job exits (with exit_code + log tail) OR when `timeout`s elapse while "
        "it's still running (so you can decide to keep waiting or move on). Never "
        "blocks the whole turn open-endedly."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "job_id": {"type": "string", "description": "The id returned by run_background."},
            "timeout": {
                "type": "number",
                "default": 120,
                "description": "Max seconds to wait this call before returning 'still running'.",
            },
        },
        "required": ["job_id"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        job_id = args.get("job_id", "")
        job = _BG_JOBS.get(job_id)
        # Log path is deterministic, so we can recover it even if the registry was
        # lost on a session respawn.
        log = Path(job["log"]) if job else (ctx.sandbox.root / ".polynoia" / "bg" / f"{job_id}.log")
        if not log.exists():
            return {"kind": "error", "error": f"未找到后台任务 {job_id}(日志不存在)。"}
        timeout = float(args.get("timeout", 120))
        loop = asyncio.get_event_loop()
        deadline = loop.time() + timeout
        while True:
            try:
                text = log.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            mark = text.rfind(_BG_EXIT_MARK)
            if mark >= 0:
                code_str = text[mark + len(_BG_EXIT_MARK) :].splitlines()[0].strip()
                with contextlib.suppress(ValueError):
                    _BG_JOBS.pop(job_id, None)
                    return {
                        "kind": "done",
                        "job_id": job_id,
                        "exit_code": int(code_str),
                        "output": text[:mark][-4096:],
                    }
            if loop.time() >= deadline:
                return {
                    "kind": "running",
                    "job_id": job_id,
                    "output": text[-2048:],
                    "hint": "仍在运行;可再 wait 一次,或先干别的。",
                }
            await asyncio.sleep(min(2.0, max(0.2, deadline - loop.time())))


class _GrepTool(_ToolBase):
    name = "grep"
    is_concurrent_safe = True  # read-only filesystem scan
    description = (
        "Recursive grep within sandbox using ripgrep semantics. Returns matches with file:line."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string"},
            "path": {"type": "string", "default": "."},
            "glob": {"type": "string", "description": "Filename glob filter"},
        },
        "required": ["pattern"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        base = ctx._resolve_read(args.get("path", "."))
        pattern = args["pattern"]
        glob = args.get("glob")
        matches: list[str] = []
        skipped_sensitive = 0
        rx = re.compile(pattern)

        def payload(truncated: bool) -> dict[str, Any]:
            out: dict[str, Any] = {
                "kind": "truncated" if truncated else "results",
                "matches": matches,
                "total": len(matches),
            }
            if skipped_sensitive:
                out["skipped_sensitive"] = skipped_sensitive
                out["note"] = (
                    f"Skipped {skipped_sensitive} sensitive file(s) (secrets/config). "
                    "grep never reads them; use read(path) to request approval for a "
                    "specific file."
                )
            return out

        for root, _dirs, files in os.walk(base):
            # skip .git and .polynoia
            if "/.git" in root or "/.polynoia" in root:
                continue
            for fn in files:
                if glob and not fnmatch.fnmatch(fn, glob):
                    continue
                fp = Path(root) / fn
                rel = fp.relative_to(base)
                # grep is auto-approved as read-only, so it must not become a
                # side channel around sensitive-path approval. Skip secret/config
                # files unconditionally (even in full access) and point the agent
                # at an explicit read(path), which IS approval-gated.
                if sensitive_path(str(rel)):
                    skipped_sensitive += 1
                    continue
                # Per-file boundary re-check: os.walk can yield symlinks whose
                # target escapes the sandbox/workspace — don't follow them.
                try:
                    ctx._resolve_read(str(fp))
                except PermissionError:
                    continue
                try:
                    text = fp.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    if rx.search(line):
                        matches.append(f"{rel}:{i}:{line}")
                        if len(matches) >= 200:
                            return payload(truncated=True)
        return payload(truncated=False)


class _GlobTool(_ToolBase):
    name = "glob"
    is_concurrent_safe = True  # read-only filesystem scan
    description = "Find files by glob pattern inside the sandbox."
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "e.g. '**/*.py' or 'src/**/*.ts'"},
        },
        "required": ["pattern"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        pattern = args["pattern"]
        matches = sorted(
            str(p.relative_to(ctx.sandbox.root))
            for p in ctx.sandbox.root.glob(pattern)
            if ".git" not in p.parts and ".polynoia" not in p.parts
        )
        # Explicit truncated flag (like grep) so the agent KNOWS the list is partial
        # and can narrow the pattern — silent slicing read as "complete".
        return {
            "kind": "results",
            "paths": matches[:500],
            "total": len(matches),
            "truncated": len(matches) > 500,
        }


async def _callback_server(
    path: str,
    *,
    method: str = "POST",
    json: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    label: str,
) -> dict[str, Any]:
    """Call back into the Polynoia FastAPI from inside an MCP tool subprocess.

    Shared scaffold for the dispatch / remember / recall / report tools:
    resolves POLYNOIA_API_BASE, bypasses inherited proxies (trust_env=False so
    the localhost callback works), and normalizes failures into the
    ``{"kind": "error", ...}`` envelope these tools hand back to the LLM.
    """
    base = os.environ.get("POLYNOIA_API_BASE")
    if not base:
        return {"kind": "error", "error": f"{label} unavailable (no API base in this context)"}
    # Retry TRANSIENT failures (transport error / 5xx) with backoff — but ONLY for
    # idempotent GET reads (recall / conflict read+list). A POST/PATCH callback
    # (dispatch / report / remember / present / resolve) is NOT idempotent:
    # retrying a 5xx-after-commit or an ambiguous transport error would DUPLICATE
    # the side effect (two bursts, a doubled verdict), so those get a single
    # attempt. A 4xx is a real client error → return immediately so the model
    # corrects rather than looping.
    attempts = 3 if method.upper() == "GET" else 1
    last_err = ""
    headers = {
        "X-Polynoia-Internal-Token": os.environ.get(
            "POLYNOIA_INTERNAL_CALLBACK_TOKEN", ""
        ),
        "X-Polynoia-Conv-ID": os.environ.get("POLYNOIA_CONV_ID", ""),
        "X-Polynoia-Agent-ID": os.environ.get("POLYNOIA_TURN_AGENT_ID", "")
        or os.environ.get("POLYNOIA_AGENT_ID", ""),
    }
    for attempt in range(attempts):
        try:
            async with httpx.AsyncClient(base_url=base, timeout=30.0, trust_env=False) as client:
                r = await client.request(
                    method,
                    path,
                    json=json,
                    params=params,
                    headers=headers,
                )
            if r.status_code == 200:
                return r.json()
            if r.status_code < 500:
                return {
                    "kind": "error",
                    "error": f"{label} endpoint returned {r.status_code}",
                    "detail": r.text[:300],
                }
            last_err = f"{label} endpoint returned {r.status_code}: {r.text[:200]}"
        except (httpx.RequestError, httpx.HTTPError) as e:
            last_err = f"{label} transport failure: {e}"
        if attempt < attempts - 1:
            await asyncio.sleep(0.5 * (attempt + 1))
    return {"kind": "error", "error": last_err or f"{label} failed after retries"}


def _compute_unified_diff(old: str, new: str, rel_path: str) -> tuple[str, int, int]:
    """Unified-diff text + (additions, deletions) for ``old`` → ``new``."""
    diff_lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True),
            new.splitlines(keepends=True),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            n=3,
        )
    )
    additions = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
    deletions = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
    return "".join(diff_lines), additions, deletions


async def _emit_diff_card(
    ctx: ToolContext,
    rel_path: str,
    additions: int,
    deletions: int,
    diff_text: str,
    commit_sha: str | None,
) -> None:
    """Best-effort: proactively push a ``diff`` card to the conv so the user SEES
    the edit in chat immediately (lands in the editing agent's burst lane). Pure
    UI — wrapped so a failed emit never breaks the edit (the tool result still
    returns to the LLM).
    """
    if not diff_text.strip():
        return
    # Attribute to the WORKER ULID (turn_agent_id), not the static adapter id,
    # so the card folds into this agent's burst lane.
    worker = ctx.turn_agent_id or ctx.agent_id
    try:
        await _callback_server(
            f"/api/conversations/{ctx.conv_id}/diff-card",
            json={
                "sender_id": worker,
                "file": rel_path,
                "additions": additions,
                "deletions": deletions,
                "diff": diff_text,
                "commit_sha": commit_sha,
            },
            label="diff-card",
        )
    except Exception:
        return


class _DispatchTool(_ToolBase):
    name = "dispatch"
    description = (
        "Dispatch parallel sub-tasks to your teammates — this is how you "
        "delegate work that should run in parallel (each teammate executes "
        "their task in their own worktree, merged back to main). For small or "
        "foundational work you may also just do it yourself with write/bash; "
        "dispatch is for what's worth parallelizing or has a clear owner.\n\n"
        "Each task is {agent, label, note}:\n"
        "  · agent — teammate's display name (e.g. 顾屿 / 沈昭 / 苏念)\n"
        "  · label — ≤20-char card label shown in the UI lane header\n"
        "  · note  — the COMPLETE, self-contained prompt for that teammate "
        "(they don't see your reasoning — spell out the spec)\n"
        "  · model_tier — optional 'cheap' to run this task on the teammate's "
        "configured cheap model (literature search / evidence summarizing / "
        "format checks). Omit or 'strong' for outline / writing / review work. "
        "If the teammate has no cheap model configured the platform falls back "
        "to their default model and marks the lane honestly.\n\n"
        "All tasks run CONCURRENTLY. This call returns immediately with "
        "task_ids (fire-and-forget) — do NOT wait for results; the "
        "teammates' work streams into the conversation as parallel lanes. "
        "After you dispatch, stop and let them work; you'll get a follow-up "
        "turn to verify. For a MULTI-PHASE plan set `need_continue: true` on "
        "every non-final batch — then that follow-up turn lets you dispatch the "
        "next phase (otherwise the follow-up is terminal: verify + present + "
        "summarize, no further dispatch). This is what makes a plan auto-advance "
        "instead of stalling after one phase.\n\n"
        "Do NOT call dispatch from inside a discussion/conclusion round. A "
        "discussion first closes with a `讨论结论:`; the platform then starts a "
        "separate normal coordinator turn where dispatch is allowed.\n\n"
        "When the sub-tasks must interoperate (shared API, field names, file "
        "paths, ports, data shapes), put that shared spec in `contract` — it "
        "is handed to EVERY teammate verbatim and is what you verify their "
        "deliverables against. The platform also auto-records this contract "
        "into shared memory for later turns, so do NOT call `remember` with "
        "`kind=contract` for the same batch. Lock it here once; don't let each "
        "teammate invent their own.\n\n"
        "⚠️ FORMAT — write `note` and `contract` as PLAIN PROSE. Describe "
        "interfaces in words, e.g. `fields: from, to, amount (int); route "
        "POST /settle`. Do NOT paste literal JSON objects with double-quoted "
        'keys like {"from": str} into them — those embedded quotes corrupt '
        "THIS tool call's own JSON and it gets rejected (you'll see "
        "'tasks is a required property'). Keep quotes out of note/contract."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "description": "Short title for the parallel batch (UI card header).",
            },
            "contract": {
                "type": "string",
                "maxLength": 8000,
                "description": (
                    "Optional shared contract ALL sub-tasks must honor verbatim: "
                    "interface / field names / routes / ports / data shapes. "
                    "Injected into every teammate's prompt and used for final "
                    "verification. Auto-recorded into shared memory; do NOT also "
                    "call remember(kind=contract) for this batch. Leave empty only "
                    "for truly independent tasks. "
                    "PLAIN PROSE only — name fields in words (from, to, amount: int), "
                    "do NOT embed quoted JSON literals; embedded quotes break this call."
                ),
            },
            "tasks": {
                "type": "array",
                "minItems": 1,
                "description": (
                    "REQUIRED — the actual assignments (this IS the point of "
                    "dispatch). One item per teammate, each {agent, note}. Always "
                    "an array, even for a single teammate. NOTE: `contract` and "
                    "`title` are extras — they do NOT replace `tasks`; you must "
                    "still list who does what here."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "agent": {"type": "string", "description": "Teammate display name"},
                        "label": {"type": "string", "description": "≤20-char UI label"},
                        "note": {
                            "type": "string",
                            "description": 'Complete self-contained prompt, PLAIN PROSE. Describe shapes in words (from/to/amount: int) — do NOT embed {"..."} JSON literals; the quotes break this call.',
                        },
                        "model_tier": {
                            "type": "string",
                            "enum": ["strong", "cheap"],
                            "description": (
                                "Optional model tier for THIS task. 'cheap' routes to "
                                "the teammate's configured cheap model — use it for "
                                "search / evidence summarizing / format checks. "
                                "Default 'strong' (outline / writing / review). Falls "
                                "back to the default model when no cheap model is set."
                            ),
                        },
                    },
                    "required": ["agent", "note"],
                },
            },
            "need_continue": {
                "type": "boolean",
                "description": (
                    "Set TRUE when this batch is NOT the final phase — i.e. after "
                    "it lands you intend to keep working (dispatch the next phase, "
                    "re-dispatch rework, or integrate). The platform then gives you "
                    "a follow-up turn in which you ARE allowed to dispatch again. "
                    "Leave FALSE/omit for the last phase: that follow-up turn is "
                    "terminal (verify + present + summarize, no dispatch)."
                ),
            },
        },
        "required": ["tasks"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        tasks = args.get("tasks") or []
        if not isinstance(tasks, list) or not tasks:
            return {"kind": "error", "error": "tasks must be a non-empty array of {agent, note}"}
        contract = str(args.get("contract") or "").strip()
        if len(contract) > 8_000:
            return {
                "kind": "error",
                "error": "contract must be <= 8000 characters",
            }
        caller = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit(
            "agent.dispatch",
            {
                "caller": caller,
                "count": len(tasks),
                "agents": [t.get("agent") for t in tasks if isinstance(t, dict)],
            },
        )
        return await _callback_server(
            f"/api/conversations/{ctx.conv_id}/dispatch",
            json={
                "title": args.get("title") or "",
                "contract": contract,
                "tasks": tasks,
                # True ⇒ this isn't the final phase; the post-burst turn should be
                # allowed to dispatch again (multi-phase auto-advance).
                "need_continue": bool(args.get("need_continue")),
                # Carry the dispatcher identity explicitly so the drain attributes
                # the batch to whoever actually called this tool — not to whichever
                # agent's turn happens to drain the per-conv queue (ADR-014).
                "author_agent_id": caller,
            },
            label="dispatch",
        )


class _DiscussTool(_ToolBase):
    name = "discuss"
    description = (
        "Open a free-form DISCUSSION among teammates — NOT parallel work. Use "
        "this when a question is better answered by several people thinking "
        "together (weighing options, reviewing a design, reaching consensus) "
        "rather than split into independent deliverables (that's `dispatch`).\n\n"
        "Give a `topic` and ≥2 `participants` (teammate display names). The "
        "platform posts an opening message and each participant joins the "
        "conversation; they can @mention each other to go back and forth. The "
        "discussion AUTO-CONVERGES (bounded — it won't loop forever) and ends "
        "with a single 讨论结论. This call returns immediately — after calling "
        "it, STOP and let them talk; you'll see the conclusion in a later turn.\n\n"
        "PLAIN PROSE for `topic`; do not embed quoted JSON."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "What the team should discuss (plain prose).",
            },
            "participants": {
                "type": "array",
                "minItems": 2,
                "description": "≥2 teammate display names who should weigh in.",
                "items": {"type": "string", "description": "Teammate display name"},
            },
        },
        "required": ["topic", "participants"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        topic = str(args.get("topic") or "").strip()
        participants = args.get("participants") or []
        if not topic:
            return {"kind": "error", "error": "topic is required"}
        if not isinstance(participants, list) or len(participants) < 2:
            return {"kind": "error", "error": "participants must list ≥2 teammates"}
        caller = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit(
            "agent.discuss",
            {
                "caller": caller,
                "participants": [p for p in participants if isinstance(p, str)],
            },
        )
        return await _callback_server(
            f"/api/conversations/{ctx.conv_id}/discuss",
            json={
                "topic": topic,
                "participants": participants,
                "author_agent_id": caller,
            },
            label="discuss",
        )


class _ContinueDiscussionTool(_ToolBase):
    name = "continue_discussion"
    description = (
        "Continue the CURRENT discussion for one more round on the same "
        "discussion card. Use ONLY when you are the coordinator deciding after a "
        "discussion round and the team still needs another pass before a final "
        "conclusion. Do not use `discuss` again for the same topic.\n\n"
        "If enough information is available, DO NOT call this tool; write the "
        "final `讨论结论:` instead. Do NOT dispatch in that conclusion round; "
        "the platform will open a separate normal coordinator turn for "
        "implementation work after the discussion card closes. "
        "The platform enforces a hard maximum of 10 rounds."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "description": (
                    "What the next round should clarify. Keep it concrete; this "
                    "will be sent to the selected discussion participants."
                ),
            },
            "participants": {
                "type": "array",
                "description": (
                    "Optional teammate display names for the next round. Omit or "
                    "pass [] to use the original discussion participants."
                ),
                "items": {"type": "string", "description": "Teammate display name"},
            },
        },
        "required": ["prompt"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        prompt = str(args.get("prompt") or "").strip()
        participants = args.get("participants") or []
        if not prompt:
            return {"kind": "error", "error": "prompt is required"}
        if not isinstance(participants, list):
            return {"kind": "error", "error": "participants must be a list"}
        caller = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit(
            "agent.continue_discussion",
            {
                "caller": caller,
                "participants": [p for p in participants if isinstance(p, str)],
            },
        )
        return await _callback_server(
            f"/api/conversations/{ctx.conv_id}/discussion/continue",
            json={
                "prompt": prompt,
                "participants": participants,
                "author_agent_id": caller,
            },
            label="continue_discussion",
        )


class _VoteTool(_ToolBase):
    name = "vote"
    description = (
        "Convene a structured REVIEW PANEL vote among teammates — the convergent "
        "sibling of `discuss`. Use it when a findings review needs a DECISION "
        "(is the evidence sufficient? how to resolve a contradiction? does a "
        "metric meet its contract?) rather than open-ended discussion. Each voter "
        "judges INDEPENDENTLY and in parallel (they do NOT see each other's "
        "ballots) and submits a structured {verdict, reason, confidence} via "
        "`submit_ballot`. The platform tallies deterministically: majority + "
        "minority opinions + abstentions are archived to the ledger.\n\n"
        "Give a `question` and 2-5 `voters` (teammate display names — pick review "
        "roles such as 审稿人 / 实验数据分析师). This call returns immediately; "
        "after calling it STOP and let the panel vote — the tally appears as a "
        "vote-result card in a later turn.\n\n"
        "⚠️ HONEST SCOPE: a panel vote is a MULTI-AGENT CONSENSUS SIGNAL, not a "
        "correctness proof. Ties / abstain-dominance are surfaced explicitly, "
        "never forced into a majority. Critical decisions (e.g. waiving a "
        "baseline) STILL require human approval — a vote is never authorization.\n\n"
        "PLAIN PROSE for `question`/`criteria`; do not embed quoted JSON."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "The decision the panel must judge (plain prose).",
            },
            "voters": {
                "type": "array",
                "minItems": 2,
                "maxItems": 5,
                "description": "2-5 teammate display names who vote independently.",
                "items": {"type": "string", "description": "Teammate display name"},
            },
            "criteria": {
                "type": "string",
                "maxLength": 4000,
                "description": (
                    "(optional) What to weigh: evidence sufficiency, metric "
                    "contract, contradiction resolution. Plain prose."
                ),
            },
        },
        "required": ["question", "voters"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        question = str(args.get("question") or "").strip()
        voters = args.get("voters") or []
        if not question:
            return {"kind": "error", "error": "question is required"}
        if not isinstance(voters, list) or not (2 <= len(voters) <= 5):
            return {"kind": "error", "error": "voters must list 2-5 teammates"}
        criteria = str(args.get("criteria") or "").strip()
        if len(criteria) > 4_000:
            return {"kind": "error", "error": "criteria must be <= 4000 characters"}
        caller = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit(
            "agent.vote",
            {"caller": caller, "voters": [v for v in voters if isinstance(v, str)]},
        )
        return await _callback_server(
            f"/api/conversations/{ctx.conv_id}/vote",
            json={
                "question": question,
                "voters": voters,
                "criteria": criteria,
                "author_agent_id": caller,
            },
            label="vote",
        )


class _SubmitBallotTool(_ToolBase):
    name = "submit_ballot"
    description = (
        "Submit YOUR independent vote in an active review panel (convened by "
        "`vote`). Call it ONCE at the end of your voter turn with your honest "
        "judgment. Judge on the evidence/criteria alone — you have NOT seen the "
        "other voters' ballots, so do not guess or anchor to them.\n\n"
        "verdict: 'support' (the claim/decision holds), 'oppose' (it does not), or "
        "'abstain' (insufficient evidence to judge — an honest abstain beats a "
        "forced vote). reason: your justification (archived verbatim, minority "
        "opinions included). confidence: optional 0..1 self-rated certainty. "
        "Remember: this is a consensus signal, not a correctness proof."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "verdict": {
                "type": "string",
                "enum": ["support", "oppose", "abstain"],
                "description": "Your independent judgment.",
            },
            "reason": {
                "type": "string",
                "maxLength": 2000,
                "description": "Why you vote this way (archived, minority included).",
            },
            "confidence": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
                "description": "(optional) Self-rated certainty 0..1.",
            },
        },
        "required": ["verdict", "reason"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research.voting import normalize_ballot

        voter = ctx.turn_agent_id or ctx.agent_id
        # Structured validation at the tool/adapter boundary (the anti-regex
        # piece): an invalid verdict/reason is rejected here, never scraped from
        # free text nor coerced into a vote.
        ballot = normalize_ballot(voter, args)
        if ballot is None:
            return {
                "kind": "error",
                "error": (
                    "ballot needs verdict in {support,oppose,abstain} "
                    "and a non-empty reason"
                ),
            }
        ctx.append_audit("handoff.ballot", {"author": voter, "verdict": ballot.verdict})
        return await _callback_server(
            f"/api/internal/conversations/{ctx.conv_id}/vote/ballot",
            json={
                "verdict": ballot.verdict,
                "reason": ballot.reason,
                "confidence": ballot.confidence,
            },
            label="submit_ballot",
        )


class _RememberTool(_ToolBase):
    name = "remember"
    description = (
        "Record a fact into the conversation's SHARED MEMORY — read by every "
        "teammate on every future turn (ADR-014). Use it to lock things the "
        "whole group must agree on:\n"
        "  · decision — a choice that constrains later work (e.g. '统一用内存存储,不接 DB')\n"
        "  · artifact — something you delivered (e.g. '顾屿 → api.py: GET/POST /todos')\n"
        "  · contract — a shared interface/spec ONLY when it is not part of a "
        "dispatch batch. For dispatch, put the shared spec in dispatch.contract; "
        "the platform records it automatically.\n"
        "  · finding — a reusable research conclusion backed by evidence "
        "(e.g. '官方验证集下指标才可比'). Attach confidence + evidence_paths + "
        "boundaries so later turns can judge and reuse it.\n"
        "  · episode — a debugging/experiment lesson worth not rediscovering "
        "(e.g. 'loss 不降是 metric 接线错了,不是学习率'). Record what was tried, "
        "what happened, and the evidence paths.\n\n"
        "Keep decision/artifact/contract entries one or two lines. finding/episode "
        "entries: context → observation → interpretation → boundary, with evidence. "
        "Don't dump full file contents or transient progress chatter."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["decision", "artifact", "contract", "finding", "episode"],
                "description": "What kind of shared fact this is.",
            },
            "content": {
                "type": "string",
                "maxLength": 8000,
                "description": "The fact. Decision / interface, or an evidence-backed finding/lesson.",
            },
            "supersedes_id": {
                "type": "string",
                "maxLength": 26,
                "description": (
                    "Optional active memory id returned by recall. Replaces it "
                    "immutably; omit kind to inherit the original kind."
                ),
            },
            "confidence": {
                "type": "string",
                "enum": ["low", "medium", "high"],
                "description": "finding/episode only: how strong the evidence is.",
            },
            "evidence_paths": {
                "type": "array",
                "items": {"type": "string", "maxLength": 512},
                "maxItems": 20,
                "description": (
                    "finding/episode only: workspace paths proving the claim "
                    "(run files, logs, figures, verification reports)."
                ),
            },
            "boundaries": {
                "type": "string",
                "maxLength": 1000,
                "description": (
                    "finding/episode only: where this conclusion does NOT apply "
                    "(dataset/setup/scope limits). Prevents over-generalization."
                ),
            },
            "retrieval_hints": {
                "type": "array",
                "items": {"type": "string", "maxLength": 128},
                "maxItems": 10,
                "description": "finding/episode only: keywords future turns would search by.",
            },
        },
        "required": ["content"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        raw_content = args.get("content")
        content = raw_content.strip() if isinstance(raw_content, str) else ""
        if not content:
            return {"kind": "error", "error": "content must be a non-empty string"}
        if len(content) > 8_000:
            return {"kind": "error", "error": "content must be <= 8000 characters"}
        raw_kind = args.get("kind")
        kind = raw_kind.strip() if isinstance(raw_kind, str) and raw_kind.strip() else None
        raw_supersedes_id = args.get("supersedes_id")
        supersedes_id = (
            raw_supersedes_id.strip() if isinstance(raw_supersedes_id, str) else ""
        )
        if len(supersedes_id) > 26:
            return {"kind": "error", "error": "supersedes_id must be <= 26 characters"}
        evidence: dict[str, Any] = {}
        for key in ("confidence", "boundaries"):
            value = args.get(key)
            if isinstance(value, str) and value.strip():
                evidence[key] = value.strip()
        for key in ("evidence_paths", "retrieval_hints"):
            value = args.get(key)
            if isinstance(value, list) and value:
                evidence[key] = value
        # Attribute to the WORKER ULID (turn_agent_id), not the static adapter id
        # ("claudeCode") — agent-level recall (ADR-019 list_agent_memory) filters
        # by the contact's real id, so rows authored as the adapter id were
        # invisible to every cross-conversation memory read.
        author = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit(
            "memory.remember",
            {
                "author": author,
                "kind": kind or ("inherit" if supersedes_id else "decision"),
                "supersedes_id": supersedes_id or None,
            },
        )
        return await _callback_server(
            f"/api/internal/conversations/{ctx.conv_id}/memory",
            json={
                "kind": kind,
                "content": content,
                "supersedes_id": supersedes_id or None,
                "evidence": evidence or None,
            },
            label="remember",
        )


class _RecallTool(_ToolBase):
    name = "recall"
    is_concurrent_safe = True  # idempotent GET of shared memory
    description = (
        "Read the conversation's SHARED MEMORY right now — the contracts, "
        "decisions, artifacts, findings and episodes your teammates have recorded "
        "(ADR-014). Use it MID-TASK to check whether the locked contract changed, "
        "what a teammate already delivered, or whether a finding/lesson already "
        "answers your question BEFORE repeating work, WITHOUT waiting for your "
        "next turn. Optionally filter by kind (contract / decision / artifact / "
        "finding / episode). finding/episode entries carry evidence paths and "
        "boundaries — respect the boundaries when reusing them."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["decision", "artifact", "contract", "finding", "episode"],
                "description": "Optional filter; omit to get everything.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        kind = (args.get("kind") or "").strip()
        author = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit("memory.recall", {"author": author, "kind": kind or "all"})
        return await _callback_server(
            f"/api/conversations/{ctx.conv_id}/memory",
            method="GET",
            params={"kind": kind} if kind else None,
            label="recall",
        )


class _CheckMetricsTool(_ToolBase):
    name = "check_metrics"
    is_concurrent_safe = True  # read-only validation of two JSON surfaces
    description = (
        "Validate an experiment's metrics against the frozen baseline metric "
        "contract (baselines/<id>/metric_contract.json). The contract's baseline "
        "must be human-confirmed (baseline.status=confirmed|waived + decision_ref) "
        "and the submission must report EVERY contract metric id with a finite "
        "numeric value; extra metrics are allowed. Returns a structured verdict: "
        "missing_metric_ids / non_numeric_metric_ids / contract_errors. Run this "
        "BEFORE report() on any main experiment — a submission that fails the "
        "contract is not a verified result. Do not edit the contract to make a "
        "submission pass; contract changes are human decisions (remember "
        "kind=decision)."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "contract_path": {
                "type": "string",
                "description": "Path to the baseline metric_contract.json in the workspace.",
            },
            "metrics": {
                "type": "object",
                "description": (
                    "Flat {metric_id: number} submission. Alternative to metrics_path."
                ),
            },
            "metrics_path": {
                "type": "string",
                "description": "Path to a JSON file holding the flat {metric_id: number} submission.",
            },
        },
        "required": ["contract_path"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research.metric_contract import validate_submission

        contract_path = args.get("contract_path")
        if not isinstance(contract_path, str) or not contract_path.strip():
            return {"kind": "error", "error": "contract_path must be a non-empty string"}
        inline_metrics = args.get("metrics")
        metrics_path = args.get("metrics_path")
        if inline_metrics is None and metrics_path is None:
            return {"kind": "error", "error": "provide metrics (object) or metrics_path (file)"}
        if inline_metrics is not None and metrics_path is not None:
            return {"kind": "error", "error": "provide only one of metrics / metrics_path"}

        def _load_json(raw_path: str) -> tuple[Any, str | None]:
            path = ctx._resolve_read(raw_path)
            if not path.is_file():
                return None, f"file not found: {raw_path}"
            if path.stat().st_size > 1_000_000:
                return None, f"file too large (>1MB): {raw_path}"
            try:
                return _json.loads(path.read_text(encoding="utf-8")), None
            except (ValueError, UnicodeDecodeError) as exc:
                return None, f"invalid JSON in {raw_path}: {exc}"

        contract, err = _load_json(contract_path)
        if err:
            return {"kind": "error", "error": err}
        if metrics_path is not None:
            if not isinstance(metrics_path, str) or not metrics_path.strip():
                return {"kind": "error", "error": "metrics_path must be a non-empty string"}
            metrics, err = _load_json(metrics_path)
            if err:
                return {"kind": "error", "error": err}
        else:
            metrics = inline_metrics
        verdict = validate_submission(contract, metrics)
        return {"kind": "metric_check", **verdict}


def _coerce_csv_cell(s: Any, *, numeric: bool = True) -> Any:
    """Conservative CSV typing (mirrors pandas default inference): blank → None,
    strict integer/float token → number, everything else stays a string. Numeric
    coercion is SKIPPED for columns declared kind=string, so identifier columns
    keep leading zeros / exact text instead of being silently turned into ints."""
    if s is None:
        return None
    if not isinstance(s, str):
        return s
    t = s.strip()
    if not t:
        return None
    if numeric:
        if re.fullmatch(r"[+-]?\d+", t):
            return int(t)
        if re.fullmatch(r"[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?", t):
            return float(t)
    return s


class _CheckDataQualityTool(_ToolBase):
    name = "check_data_quality"
    is_concurrent_safe = True  # read-only validation + profiling of a data surface
    description = (
        "Run the data-quality engine (GIGO defense) on a tabular data file BEFORE "
        "analysis: declarative expectations + single-pass profiling + dead-letter "
        "row isolation. data_path points at a .csv or .json (list of row objects) "
        "file in the workspace; or pass rows inline. expectations (object) or "
        "expectations_path (JSON file) declare per-column rules "
        "(required/kind/unique/minimum/maximum/allowed/pattern/severity) and "
        "composite unique_keys; omit them for a profile-only pass. Returns a "
        "quality report (issues with CAPPED row_indices but truthful row_count), "
        "a column profile (inferred kind + IQR outlier CANDIDATES — heuristic, not "
        "a deletion rule), and a split summary (rows quarantined ONLY on error "
        "evidence; warning rows stay accepted). This never edits or deletes data "
        "— outlier removal is a declared-contract human decision, not automatic."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "data_path": {
                "type": "string",
                "description": "Workspace path to a .csv or .json (list of row objects) data file.",
            },
            "rows": {
                "type": "array",
                "description": "Inline list of row objects. Alternative to data_path.",
                "items": {"type": "object"},
            },
            "expectations": {
                "type": "object",
                "description": "Inline {columns: [...], unique_keys: [[...]]} expectations.",
            },
            "expectations_path": {
                "type": "string",
                "description": "Workspace path to a JSON expectations file. Alternative to expectations.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research.data_quality import (
            ROW_INDEX_CAP,
            TableExpectations,
            evaluate_quality,
            expectations_from_dict,
            profile,
            split_rows,
        )

        data_path = args.get("data_path")
        inline_rows = args.get("rows")
        if (data_path is None) == (inline_rows is None):
            return {"kind": "error", "error": "provide exactly one of data_path / rows"}

        def _load_text(raw_path: str) -> tuple[str, str | None]:
            path = ctx._resolve_read(raw_path)
            if not path.is_file():
                return "", f"file not found: {raw_path}"
            if path.stat().st_size > 5_000_000:
                return "", f"file too large (>5MB): {raw_path}"
            try:
                return path.read_text(encoding="utf-8"), None
            except (OSError, UnicodeDecodeError) as exc:
                return "", f"cannot read {raw_path}: {exc}"

        inline_exp = args.get("expectations")
        exp_path = args.get("expectations_path")
        if inline_exp is not None and exp_path is not None:
            return {"kind": "error", "error": "provide only one of expectations / expectations_path"}
        if exp_path is not None:
            if not isinstance(exp_path, str) or not exp_path.strip():
                return {"kind": "error", "error": "expectations_path must be a non-empty string"}
            text, err = _load_text(exp_path)
            if err:
                return {"kind": "error", "error": err}
            try:
                inline_exp = _json.loads(text)
            except ValueError as exc:
                return {"kind": "error", "error": f"invalid JSON in {exp_path}: {exc}"}
        if inline_exp is None:
            expectations = TableExpectations()
        else:
            parsed = expectations_from_dict(inline_exp)
            if parsed.is_err:
                return {
                    "kind": "error",
                    "error": parsed.error.message,
                    "code": parsed.error.code.value,
                }
            expectations = parsed.unwrap()
        # Columns declared kind=string keep their raw CSV text (no numeric
        # coercion), so leading-zero identifiers survive instead of becoming ints.
        string_cols = {c.column for c in expectations.columns if c.kind == "string"}

        rows: Any
        if data_path is not None:
            if not isinstance(data_path, str) or not data_path.strip():
                return {"kind": "error", "error": "data_path must be a non-empty string"}
            text, err = _load_text(data_path)
            if err:
                return {"kind": "error", "error": err}
            lower = data_path.lower()
            if lower.endswith(".csv"):
                rows = [
                    {k: _coerce_csv_cell(v, numeric=k not in string_cols) for k, v in rec.items()}
                    for rec in csv.DictReader(text.splitlines())
                ]
            elif lower.endswith(".json"):
                try:
                    rows = _json.loads(text)
                except ValueError as exc:
                    return {"kind": "error", "error": f"invalid JSON in {data_path}: {exc}"}
            else:
                return {"kind": "error", "error": "data_path must end in .csv or .json"}
        else:
            rows = inline_rows
        if not isinstance(rows, list):
            return {"kind": "error", "error": "data must be a list of row objects"}
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                return {"kind": "error", "error": f"row[{i}] must be an object"}

        report = evaluate_quality(rows, expectations)
        prof = profile(rows)
        split = split_rows(rows, expectations)
        return {
            "kind": "data_quality",
            "row_count": prof.row_count,
            "ok": report.ok,
            "quality": report.to_dict(),
            "profile": prof.to_dict(),
            "split": {
                "accepted_count": split.accepted_count,
                "rejected_count": split.rejected_count,
                "rejected_sample": [r.to_dict() for r in split.rejected[:ROW_INDEX_CAP]],
                "rejected_sample_capped": split.rejected_count > ROW_INDEX_CAP,
            },
        }


class _InferSchemaTool(_ToolBase):
    name = "infer_schema"
    is_concurrent_safe = True  # read-only schema inference + drift comparison
    description = (
        "Infer a tabular data file's schema BEFORE analysis: 7 column types + "
        "regex fingerprints, primary-key candidates, functional-dependency A->B "
        "candidates (<=40 columns) and numeric Pearson>=0.7 correlation candidates, "
        "a JSON Schema draft-07 projection, and a suggested data contract (P0-5 "
        "expectations). data_path points at a .csv or .json (list of row objects) "
        "file in the workspace; or pass rows inline. Optionally pass "
        "baseline_schema_path (a prior schema report JSON) to diff 7 drift kinds "
        "graded info/warning/error. Types/keys/dependencies/correlations are "
        "HEURISTIC CANDIDATES for a human to confirm, not ground truth. CSV cells "
        "are kept as raw text so leading-zero identifiers are not silently lost. "
        "This never edits, deletes, or gates data."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "data_path": {
                "type": "string",
                "description": "Workspace path to a .csv or .json (list of row objects) data file.",
            },
            "rows": {
                "type": "array",
                "description": "Inline list of row objects. Alternative to data_path.",
                "items": {"type": "object"},
            },
            "baseline_schema_path": {
                "type": "string",
                "description": "Workspace path to a prior schema report JSON (with a columns list) to diff against.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import schema as sc

        data_path = args.get("data_path")
        inline_rows = args.get("rows")
        if (data_path is None) == (inline_rows is None):
            return {"kind": "error", "error": "provide exactly one of data_path / rows"}

        def _load_text(raw_path: str) -> tuple[str, str | None]:
            path = ctx._resolve_read(raw_path)
            if not path.is_file():
                return "", f"file not found: {raw_path}"
            if path.stat().st_size > 5_000_000:
                return "", f"file too large (>5MB): {raw_path}"
            try:
                return path.read_text(encoding="utf-8"), None
            except (OSError, UnicodeDecodeError) as exc:
                return "", f"cannot read {raw_path}: {exc}"

        rows: Any
        if data_path is not None:
            if not isinstance(data_path, str) or not data_path.strip():
                return {"kind": "error", "error": "data_path must be a non-empty string"}
            text, err = _load_text(data_path)
            if err:
                return {"kind": "error", "error": err}
            lower = data_path.lower()
            if lower.endswith(".csv"):
                # numeric=False keeps raw text: schema inference does its own
                # honest typing (and preserves leading-zero identifiers).
                rows = [
                    {k: _coerce_csv_cell(v, numeric=False) for k, v in rec.items()}
                    for rec in csv.DictReader(text.splitlines())
                ]
            elif lower.endswith(".json"):
                try:
                    rows = _json.loads(text)
                except ValueError as exc:
                    return {"kind": "error", "error": f"invalid JSON in {data_path}: {exc}"}
            else:
                return {"kind": "error", "error": "data_path must end in .csv or .json"}
        else:
            rows = inline_rows
        if not isinstance(rows, list):
            return {"kind": "error", "error": "data must be a list of row objects"}
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                return {"kind": "error", "error": f"row[{i}] must be an object"}

        report = sc.infer_schema(rows)
        result: dict[str, Any] = {
            "kind": "schema",
            "row_count": report.row_count,
            "schema": report.to_dict(),
            "json_schema": sc.to_json_schema(report),
            "contract": sc.contract_to_dict(sc.suggest_contract(report)),
        }

        baseline_path = args.get("baseline_schema_path")
        if baseline_path is not None:
            if not isinstance(baseline_path, str) or not baseline_path.strip():
                return {"kind": "error", "error": "baseline_schema_path must be a non-empty string"}
            text, err = _load_text(baseline_path)
            if err:
                return {"kind": "error", "error": err}
            try:
                baseline_obj = _json.loads(text)
            except ValueError as exc:
                return {"kind": "error", "error": f"invalid JSON in {baseline_path}: {exc}"}
            if not isinstance(baseline_obj, dict) or "columns" not in baseline_obj:
                return {
                    "kind": "error",
                    "error": "baseline must be a schema report (with a columns list), not a JSON Schema",
                }
            baseline = sc.SchemaReport.from_dict(baseline_obj)
            result["drift"] = sc.diff_schemas(baseline, report).to_dict()
        return result


class _RunEtlTool(_ToolBase):
    name = "run_etl"
    is_concurrent_safe = True  # read-only pure transform; the caller saves the output
    description = (
        "Run an AUDITABLE ETL step chain on a tabular data file INSTEAD OF opaque "
        "bash munging. data_path points at a .csv or .json (list of row objects) "
        "file in the workspace; or pass rows inline. steps is a list of serializable "
        "transforms: filter/map/reduce/join/groupBy/pivot/melt/impute/normalize/"
        "coerceType (each {kind, params, label?}). map expressions run in a RESTRICTED "
        "host evaluator (column refs + arithmetic/compare/boolean + a fixed math "
        "whitelist) — never eval/exec, no attribute access, no imports, no arbitrary "
        "calls. Returns the transformed rows (CAPPED preview, truthful row_count), a "
        "per-step trace (rows_in/rows_out/ms, ok/error), and exported pandas/R/SQL "
        "code. SQL is a CTE chain; pivot/melt emit honest PLACEHOLDERS (result column "
        "names depend on data values unknown at export). CSV cells stay raw text so "
        "leading-zero identifiers are not silently lost — cast types explicitly with "
        "coerceType. Save the result as analysis/etl-<name>.json and record_run "
        "(source=etl) so the chain feeds the lineage ledger. This never writes files."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "data_path": {
                "type": "string",
                "description": "Workspace path to a .csv or .json (list of row objects) data file.",
            },
            "rows": {
                "type": "array",
                "description": "Inline list of row objects. Alternative to data_path.",
                "items": {"type": "object"},
            },
            "steps": {
                "type": "array",
                "description": "Ordered list of {kind, params, label?} transform steps.",
                "items": {"type": "object"},
            },
            "export": {
                "type": "array",
                "description": "Code dialects to export (default pandas/r/sql). Pass [] to skip.",
                "items": {"type": "string", "enum": ["pandas", "r", "sql"]},
            },
            "row_cap": {
                "type": "integer",
                "description": "Max rows in the returned preview (default 500). row_count stays truthful.",
            },
        },
        "required": ["steps"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import etl

        steps_raw = args.get("steps")
        if steps_raw is None:
            return {"kind": "error", "error": "steps is required (a list of transform steps)"}
        parsed = etl.pipeline_from_dict(steps_raw)
        if parsed.is_err:
            return {"kind": "error", "error": parsed.error.message}
        steps = parsed.unwrap()

        data_path = args.get("data_path")
        inline_rows = args.get("rows")
        if (data_path is None) == (inline_rows is None):
            return {"kind": "error", "error": "provide exactly one of data_path / rows"}

        def _load_text(raw_path: str) -> tuple[str, str | None]:
            path = ctx._resolve_read(raw_path)
            if not path.is_file():
                return "", f"file not found: {raw_path}"
            if path.stat().st_size > 5_000_000:
                return "", f"file too large (>5MB): {raw_path}"
            try:
                return path.read_text(encoding="utf-8"), None
            except (OSError, UnicodeDecodeError) as exc:
                return "", f"cannot read {raw_path}: {exc}"

        rows: Any
        if data_path is not None:
            if not isinstance(data_path, str) or not data_path.strip():
                return {"kind": "error", "error": "data_path must be a non-empty string"}
            text, err = _load_text(data_path)
            if err:
                return {"kind": "error", "error": err}
            lower = data_path.lower()
            if lower.endswith(".csv"):
                # numeric=False keeps raw text: every type change is an explicit
                # coerceType step, so leading-zero identifiers are never lost.
                rows = [
                    {k: _coerce_csv_cell(v, numeric=False) for k, v in rec.items()}
                    for rec in csv.DictReader(text.splitlines())
                ]
            elif lower.endswith(".json"):
                try:
                    rows = _json.loads(text)
                except ValueError as exc:
                    return {"kind": "error", "error": f"invalid JSON in {data_path}: {exc}"}
            else:
                return {"kind": "error", "error": "data_path must end in .csv or .json"}
        else:
            rows = inline_rows
        if not isinstance(rows, list):
            return {"kind": "error", "error": "data must be a list of row objects"}
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                return {"kind": "error", "error": f"row[{i}] must be an object"}

        export = args.get("export")
        if export is None:
            dialects = ("pandas", "r", "sql")
        elif isinstance(export, list) and all(isinstance(d, str) for d in export):
            dialects = tuple(export)
        else:
            return {"kind": "error", "error": "export must be a list of dialect names (pandas/r/sql)"}

        cap = args.get("row_cap", etl.ROW_PREVIEW_CAP)
        if not isinstance(cap, int) or isinstance(cap, bool) or cap < 0:
            return {"kind": "error", "error": "row_cap must be a non-negative integer"}

        result = etl.run_pipeline(rows, steps)
        return etl.pipeline_artifact(steps, result, dialects=dialects, row_cap=cap)


class _CheckFigureTool(_ToolBase):
    name = "check_figure"
    is_concurrent_safe = True  # read-only precheck; never edits the figure or writes files
    description = (
        "Machine-decidable SUBMISSION PRECHECK for a publication figure + a venue "
        "matplotlib template. Reads a figure file (format from the extension; PNG "
        "dpi/pixel-size/color-mode parsed from the header at the boundary) and/or its "
        "JSON metadata sidecar (auto-discovered as <figure stem>.json, or pass "
        "sidecar_path), plus inline meta overrides. Runs four rule groups — image "
        "(format whitelist, raster dpi floor, color mode, column width), annotation "
        "(panel-count clamp 20, a/b/c labels, error-bar meaning + n, significance "
        "test), text (min font pt, PDF/EPS font embed, axis labels + units), metadata "
        "(run_id / source_data / script provenance, caption) — each failing item "
        "carrying a fix_key + locator so a UI can jump to the fix. template "
        "(ieee/elsevier/nature/generic or a custom config) also returns ready-to-paste "
        "host matplotlib code exporting TRUE VECTOR PDF with embedded fonts "
        "(pdf.fonttype=42) + the Okabe-Ito colorblind-safe cycle. caption_stats drafts "
        "a caption from the given numbers (NO LLM, invents nothing). HONEST: only "
        "machine-decidable over the metadata given — an absent field is *_unknown "
        "(INFO), NEVER a fabricated pass; ok means no ERROR-grade defect (warnings/info "
        "advise, never gate delivery); journal widths/thresholds are advisory starting "
        "points to confirm against the venue's CURRENT guidelines. This never edits the "
        "figure or writes files. Save the artifact as analysis/figure-check-<name>.json; "
        "record_run(source=figure) binds the figure to the lineage ledger."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "figure_path": {
                "type": "string",
                "description": "Workspace path to the figure (.pdf/.svg/.eps/.png/.tiff/.jpg). Format from the extension; PNG header gives dpi/size/color.",
            },
            "sidecar_path": {
                "type": "string",
                "description": "Workspace path to the figure's JSON metadata sidecar. Auto-discovered as <figure stem>.json when omitted.",
            },
            "meta": {
                "type": "object",
                "description": "Inline metadata overrides (highest precedence): dpi, width_mm, min_font_pt, fonts_embedded, color_mode, panel_count, panel_labels, has_error_bars, error_bar_kind, n, significance_marked, significance_test, axis_labels_present, units_present, run_id, source_data, script, caption, art_kind, pdf_is_raster.",
            },
            "template": {
                "type": ["string", "object"],
                "description": "Venue name (ieee/elsevier/nature/generic) or a custom config object. When given, also returns matplotlib template code + rcParams.",
            },
            "columns": {
                "type": "integer",
                "enum": [1, 2],
                "description": "Single (1) or double (2) column layout for the matplotlib template (default 1).",
            },
            "caption_stats": {
                "type": "object",
                "description": "Stats to narrate into a caption (mean/sd/sem/ci/n/groups/test/p/trend). NO LLM — only the given numbers.",
            },
            "caption_label": {
                "type": "string",
                "description": "Figure/panel label for the drafted caption (e.g. '1' or '2a').",
            },
            "caption_title": {
                "type": "string",
                "description": "Short title for the drafted caption.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import figure_check as fc

        figure_path = args.get("figure_path")
        sidecar_path = args.get("sidecar_path")
        inline_raw = args.get("meta")
        if inline_raw is not None and not isinstance(inline_raw, dict):
            return {"kind": "error", "error": "meta must be an object"}
        inline = inline_raw or {}
        if figure_path is None and sidecar_path is None and inline_raw is None:
            return {"kind": "error", "error": "provide figure_path, sidecar_path, or inline meta"}

        # ── figure file: format from the real extension; PNG header facts ──────
        file_derived: dict[str, Any] = {}
        ext: str | None = None
        path = None
        if figure_path is not None:
            if not isinstance(figure_path, str) or not figure_path.strip():
                return {"kind": "error", "error": "figure_path must be a non-empty string"}
            path = ctx._resolve_read(figure_path)
            if not path.is_file():
                return {"kind": "error", "error": f"figure file not found: {figure_path}"}
            ext = path.suffix.lower().lstrip(".")
            file_derived["format"] = ext
            if ext == "png":
                try:
                    with path.open("rb") as fh:
                        head = fh.read(65536)  # header chunks precede IDAT; bounded read
                except OSError as exc:
                    return {"kind": "error", "error": f"cannot read {figure_path}: {exc}"}
                file_derived.update(fc.png_metadata(head))

        def _read_sidecar(raw_path: str) -> tuple[dict[str, Any] | None, str | None]:
            sp = ctx._resolve_read(raw_path)
            if not sp.is_file():
                return None, f"sidecar not found: {raw_path}"
            if sp.stat().st_size > 5_000_000:
                return None, f"sidecar too large (>5MB): {raw_path}"
            try:
                obj = _json.loads(sp.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                return None, f"cannot read sidecar {raw_path}: {exc}"
            if not isinstance(obj, dict):
                return None, f"sidecar must be a JSON object: {raw_path}"
            return obj, None

        # ── sidecar: explicit, else auto-discover <figure stem>.json ───────────
        sidecar_meta: dict[str, Any] = {}
        used_sidecar: str | None = None
        if sidecar_path is not None:
            if not isinstance(sidecar_path, str) or not sidecar_path.strip():
                return {"kind": "error", "error": "sidecar_path must be a non-empty string"}
            obj, e = _read_sidecar(sidecar_path)
            if e:
                return {"kind": "error", "error": e}
            sidecar_meta, used_sidecar = obj, sidecar_path
        elif path is not None:
            auto = path.with_suffix(".json")
            if auto.is_file():
                obj, e = _read_sidecar(str(auto))
                if e:
                    return {"kind": "error", "error": e}
                sidecar_meta, used_sidecar = obj, str(auto)

        # precedence: inline > sidecar > file-derived; the real extension is the
        # authoritative format (a sidecar cannot claim pdf for a .png on disk).
        meta: dict[str, Any] = {**file_derived, **sidecar_meta, **inline}
        if ext is not None:
            meta["format"] = ext

        template = args.get("template")
        if template is not None and not isinstance(template, (str, dict)):
            return {"kind": "error", "error": "template must be a venue name string or a config object"}
        columns = args.get("columns", 1)
        if not isinstance(columns, int) or isinstance(columns, bool) or columns not in (1, 2):
            return {"kind": "error", "error": "columns must be 1 (single) or 2 (double)"}

        result = fc.check_figure(meta, template=template)

        caption: str | None = None
        caption_stats = args.get("caption_stats")
        if caption_stats is not None:
            if not isinstance(caption_stats, dict):
                return {"kind": "error", "error": "caption_stats must be an object"}
            label = args.get("caption_label")
            title = args.get("caption_title")
            if label is not None and not isinstance(label, str):
                return {"kind": "error", "error": "caption_label must be a string"}
            if title is not None and not isinstance(title, str):
                return {"kind": "error", "error": "caption_title must be a string"}
            caption = fc.draft_caption(caption_stats, label=label, title=title)
        elif isinstance(meta.get("caption"), str):
            caption = meta["caption"]

        artifact = fc.figure_artifact(meta, result, caption=caption)
        if used_sidecar is not None:
            artifact["sidecar_path"] = used_sidecar
        # An unknown template name is advisory (check_figure reports template_unknown
        # INFO + generic fallback), so skip code generation rather than fail the call.
        if template is not None:
            rc = fc.matplotlib_rcparams(template, columns=columns)
            if not rc.is_err:
                artifact["rcparams"] = rc.unwrap()
                code = fc.matplotlib_template_code(template, columns=columns)
                if not code.is_err:
                    artifact["template_code"] = code.unwrap()
        return artifact


class _PlanSweepTool(_ToolBase):
    name = "plan_sweep"
    is_concurrent_safe = True  # read-only planning; generates param combos, never executes
    description = (
        "Expand a parameter-sweep PLAN into keyed cells (read-only; this DESIGNS a "
        "sweep, it does not run one). method=grid: axes=[{name,values}] full cartesian "
        "product. method=list: cells=[{param:value}] explicit combinations. method=lhs: "
        "axes=[{name,low,high}] + n + optional seed (default 0) — seeded stratified "
        "latin-hypercube, exactly one sample per stratum per axis with a random "
        "cross-axis pairing (NOT a space-filling/maximin optimized design). Each cell "
        "carries a cell_key (content hash of its params) so a sweep can RESUME: pass "
        "done_keys (cell keys already recorded in the ledger) to get the pending subset. "
        "Mixing specs (grid+cells, list+axes, lhs+cells) is rejected; exceeding 10000 "
        "cells is an explicit error, never a silent truncation. HONEST: an LLM-per-cell "
        "sweep costs one run per cell — check get_budget and freeze caps (G6) BEFORE "
        "dispatching an LLM sweep; prefer deterministic host compute. Save the artifact "
        "as analysis/sweep-plan-<name>.json; experiment-run executes each cell and "
        "record_run(source=experiment) binds it to the lineage ledger."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "method": {
                "type": "string",
                "enum": ["grid", "list", "lhs"],
                "description": "Expansion method (default grid).",
            },
            "axes": {
                "type": "array",
                "description": "grid: [{name, values:[...]}]. lhs: [{name, low, high}] numeric ranges (low < high).",
            },
            "cells": {
                "type": "array",
                "description": "list method only: explicit param objects [{param: value}, ...].",
            },
            "n": {
                "type": "integer",
                "description": "lhs only: number of samples (positive integer).",
            },
            "seed": {
                "type": "integer",
                "description": "lhs only: RNG seed for reproducible sampling (default 0).",
            },
            "done_keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Cell keys already done (from the ledger) — the plan returns the pending subset for breakpoint resume.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import sweep as sw

        plan_spec = {k: args[k] for k in ("method", "axes", "cells", "n", "seed") if k in args}
        res = sw.expand_plan(plan_spec)
        if res.is_err:
            return {"kind": "error", "error": res.error.message}
        plan = res.unwrap()
        done_raw = args.get("done_keys")
        done_keys: list[str] = []
        if done_raw is not None:
            if not isinstance(done_raw, list) or any(not isinstance(k, str) for k in done_raw):
                return {"kind": "error", "error": "done_keys must be a list of cell-key strings"}
            done_keys = done_raw
        pending = sw.resume_cells(plan.cells, done_keys)
        artifact: dict[str, Any] = {"kind": "sweep_plan", **plan.to_dict()}
        artifact["resume"] = {
            "n_done": len(plan.cells) - len(pending),
            "n_pending": len(pending),
            "pending": [c.to_dict() for c in pending],
        }
        return artifact


class _DiffRunsTool(_ToolBase):
    name = "diff_runs"
    is_concurrent_safe = True  # read-only structural comparison of two run surfaces
    description = (
        "Structural A/B diff of two runs' params + metrics (read-only). Pass a and b "
        "as run objects (e.g. from the lineage ledger, or just {params:{...}, "
        "metrics:{...}}). Returns the key-set UNION sorted per section, each entry "
        "tagged same / changed / added (only in b) / removed (only in a), with a "
        "numeric delta (b-a) ONLY when both sides are finite numbers. HONEST: this is "
        "a STRUCTURAL comparison, not a statistical-significance test — a changed "
        "number is not evidence of a real effect. Use it to see WHAT differs between "
        "two recorded runs before deciding whether the difference matters."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "a": {
                "type": "object",
                "description": "Reference run: {params:{...}, metrics:{...}} (extra run fields are ignored).",
            },
            "b": {
                "type": "object",
                "description": "Comparison run: {params:{...}, metrics:{...}}.",
            },
        },
        "required": ["a", "b"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import sweep as sw

        a, b = args.get("a"), args.get("b")
        if not isinstance(a, dict) or not isinstance(b, dict):
            return {"kind": "error", "error": "a and b must both be run objects"}
        return {"kind": "run_diff", **sw.diff_runs(a, b).to_dict()}


class _SweepSurfaceTool(_ToolBase):
    name = "sweep_surface"
    is_concurrent_safe = True  # read-only mean aggregation over recorded cells
    description = (
        "Aggregate recorded sweep cells into a response surface (read-only). cells = "
        "[{params:{...}, metrics:{...}}]; x_axis (required) and optional y_axis name "
        "param keys; metric names a metric key. 1-axis → a mean line [{x, mean, n, "
        "min, max}]; 2-axis → a mean heat grid [{x, y, mean, n, min, max}]. A cell is "
        "used ONLY when its axis param(s) are present AND its metric is a finite "
        "number; otherwise it is skipped (n_skipped), never coerced. HONEST: this is "
        "the MEAN of recorded values per sampled combination — NOT a fitted / "
        "interpolated / extrapolated surface. Combinations never sampled stay absent. "
        "Save the artifact as analysis/sweep-surface-<name>.json for the Runs view."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "cells": {
                "type": "array",
                "description": "Recorded cells: [{params:{...}, metrics:{...}}, ...].",
            },
            "x_axis": {
                "type": "string",
                "description": "Param key for the x axis.",
            },
            "y_axis": {
                "type": "string",
                "description": "Optional param key for the y axis (2-axis heat grid).",
            },
            "metric": {
                "type": "string",
                "description": "Metric key to aggregate (mean per combination).",
            },
        },
        "required": ["cells", "x_axis", "metric"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import sweep as sw

        cells = args.get("cells")
        if not isinstance(cells, list):
            return {"kind": "error", "error": "cells must be a list of {params, metrics} objects"}
        y_axis = args.get("y_axis")
        if y_axis is not None and not isinstance(y_axis, str):
            return {"kind": "error", "error": "y_axis must be a string or omitted"}
        res = sw.response_surface(
            cells, x_axis=args.get("x_axis"), metric=args.get("metric"), y_axis=y_axis
        )
        if res.is_err:
            return {"kind": "error", "error": res.error.message}
        return {"kind": "sweep_surface", **res.unwrap().to_dict()}


class _DiffTracesTool(_ToolBase):
    name = "diff_traces"
    is_concurrent_safe = True  # read-only event-level differential of two traces
    description = (
        "Event-level A/B differential of two execution traces (read-only). baseline "
        "and candidate are event lists; each event is an object with kind/event_type "
        "(channel), payload/facts (values), occurred_at/t_ms (time), status/error/closed "
        "(lifecycle), causation_event_id (causal parent). Aligns the sequences (banded "
        "edit distance; run-specific keys + sub-precision numbers ignored), masks "
        "configurable agent noise (LLM retry / poll / approval wait / idle gap after a "
        "closed event), and reports STRUCTURAL divergences (error-introduced / "
        "stack-change / event-inserted / event-missing / channel-sequence) with a "
        "severity score and an honest cause/effect/AMBIGUOUS blame classification. "
        "HONEST: by DEFAULT only structural changes report — LLM value jitter is NOT a "
        "regression (structural_only=false to include it, a human choice); ambiguous "
        "stays ambiguous (never forced); blame confidence is an INFERENCE capped at "
        "0.95, not an observed fact; similarity is a normalized edit-distance ratio, "
        "NOT statistical significance; a band-budget overflow degrades the tail to "
        "gaps and is flagged (named lossy, never silent). Complements diff_runs (run "
        "params/metrics key-sets) — this compares the execution EVENT sequence. "
        "severity is advisory: a baseline may declare a human-approved "
        "metric_contract.regression.max_severity budget, but it never gates a verdict. "
        "Save the artifact as analysis/trace-diff-<name>.json for the Trace diff panel."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "baseline": {
                "type": "array",
                "description": "Reference trace: a list of event objects.",
            },
            "candidate": {
                "type": "array",
                "description": "Comparison trace: a list of event objects.",
            },
            "structural_only": {
                "type": "boolean",
                "description": (
                    "Default true: report only structural changes (LLM value jitter is "
                    "not a regression). false also reports significant value jitter."
                ),
            },
            "regression": {
                "type": "boolean",
                "description": (
                    "Default true: enable the noise pipeline (mask LLM retry/poll/"
                    "approval wait + idle gaps). false treats every event as signal."
                ),
            },
        },
        "required": ["baseline", "candidate"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import trace_diff as td

        structural_only = args.get("structural_only", True)
        regression = args.get("regression", True)
        if not isinstance(structural_only, bool) or not isinstance(regression, bool):
            return {"kind": "error", "error": "structural_only and regression must be booleans"}
        res = td.diff_traces(
            args.get("baseline"), args.get("candidate"),
            structural_only=structural_only, regression=regression,
        )
        if res.is_err:
            return {"kind": "error", "error": res.error.message}
        return res.unwrap().to_dict()


class _GenerateReproScriptTool(_ToolBase):
    name = "generate_repro_script"
    is_concurrent_safe = True  # read-only pure generator; renders a script, never executes
    description = (
        "Generate a runnable Python repro scaffold from an execution trace (read-only; "
        "this RENDERS a script artifact, it does not run one). events is a list of event "
        "objects (kind/event_type, payload/facts, occurred_at/t_ms, duration_ms). It "
        "selects the slowest operations first + fills the temporal tail (cap max_events, "
        "default 2000), truncates context (12 keys / 500 chars per value / 2000 per "
        "object), and emits ONE valid Python 3 module with offsets RELATIVE to the first "
        "event (never raw epoch ms). Each step is classified: compute (payload carries an "
        "executable command/code AND is deterministic) is re-run only under --execute; "
        "replay (an LLM step or anything marked non_deterministic) becomes a recorded-output "
        "placeholder NEVER re-executed; context (no executable payload) replays recorded "
        "context/timing only. HONEST: this reproduces ONLY deterministic compute, is NOT "
        "bit-level replay, and metric reproduction is repro_lock's tolerance compare — not "
        "this script. The script is DRY by default (executes nothing); the tool runs an "
        "in-process compile() smoke (compile_ok). Save the script as analysis/repro-<run_id>.py, "
        "then run the returned smoke_command (python ... --check) through bash (approval-"
        "governed) to validate runnability before any --execute. Complements repro_lock "
        "(locks inputs + contract); this produces the executable artifact."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "events": {
                "type": "array",
                "description": "Execution trace: a list of event objects (same shape diff_traces consumes).",
            },
            "run_id": {
                "type": "string",
                "description": "Optional run id — labels the script and shapes the suggested artifact path.",
            },
            "max_events": {
                "type": "integer",
                "description": "Selection cap (default 2000); slowest-first + tail-fill, overflow flagged.",
            },
            "tail_reserve": {
                "type": "integer",
                "description": "Temporal tail always kept when truncating (default 20).",
            },
            "script_path": {
                "type": "string",
                "description": "Optional artifact path used only to shape the suggested smoke_command.",
            },
        },
        "required": ["events"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import repro_script as rs

        events = args.get("events")
        if not isinstance(events, list):
            return {"kind": "error", "error": "events must be a list of event objects"}
        run_id = args.get("run_id")
        if run_id is not None and not isinstance(run_id, str):
            return {"kind": "error", "error": "run_id must be a string or omitted"}
        max_events = args.get("max_events", rs.DEFAULT_MAX_EVENTS)
        tail_reserve = args.get("tail_reserve", rs.TAIL_RESERVE)
        if not isinstance(max_events, int) or isinstance(max_events, bool):
            return {"kind": "error", "error": "max_events must be an integer"}
        if not isinstance(tail_reserve, int) or isinstance(tail_reserve, bool):
            return {"kind": "error", "error": "tail_reserve must be an integer"}
        script_path = args.get("script_path")
        if script_path is not None and not isinstance(script_path, str):
            return {"kind": "error", "error": "script_path must be a string or omitted"}
        res = rs.generate_repro_script(
            events, run_id=run_id, max_events=max_events,
            tail_reserve=tail_reserve, script_path=script_path,
        )
        if res.is_err:
            return {"kind": "error", "error": res.error.message}
        return res.unwrap().to_dict()


class _CheckUnitsTool(_ToolBase):
    name = "check_units"
    is_concurrent_safe = True  # read-only dimensional validation / conversion
    description = (
        "Validate unit expressions + catch dimensional errors (read-only). expr: a "
        "unit expression to parse ('J/(mol·K)', 'm/s^2', 'km', 'mg'). Optional "
        "compatible_with: another expression — reports whether they share the same "
        "SI dimension (J/(mol·K) is molar entropy / heat capacity, NOT energy). "
        "Optional value + to: convert a quantity (linear, multiplicative only). "
        "difference=true treats value as a Δ so temperature INTERVALS convert "
        "(Δ°F = 5/9·ΔK, Δ°C = ΔK); ABSOLUTE °C/°F offset conversion is intentionally "
        "REFUSED — an additive offset is incompatible with linear dimensional "
        "algebra, so the conversion returns an honest EUNSUPPORTED, never a fake "
        "number. Optional sigfigs: a WRITTEN numeric string → its significant-figure "
        "count (trailing zeros significant only with a decimal point: '100'→1, "
        "'100.'→3, '1.2300'→5). HONEST: linear dimensional algebra over the 7 SI "
        "base exponents [m,kg,s,A,K,mol,cd]; exact SI conversion factors; never "
        "fabricates a conversion or precision a float already lost."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "expr": {
                "type": "string",
                "description": "Unit expression to parse, e.g. 'J/(mol·K)', 'm/s^2', 'km'.",
            },
            "compatible_with": {
                "type": "string",
                "description": "Another unit expression; report dimensional compatibility with expr.",
            },
            "value": {
                "type": "number",
                "description": "A quantity magnitude in expr units; with 'to', converts it.",
            },
            "to": {
                "type": "string",
                "description": "Target unit expression for conversion (requires value).",
            },
            "difference": {
                "type": "boolean",
                "description": "Treat value as a Δ (difference) — allows °C/°F interval conversion. Default false.",
            },
            "sigfigs": {
                "type": "string",
                "description": "A written numeric string to count significant figures, e.g. '1.2300'.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import units as un

        expr = args.get("expr")
        sig = args.get("sigfigs")
        if expr is None and sig is None:
            return {
                "kind": "error",
                "error": "provide expr (a unit expression) and/or sigfigs (a numeric string)",
            }
        out: dict[str, Any] = {"kind": "unit_check"}
        if expr is not None:
            parsed = un.parse_unit(expr)
            if parsed.is_err:
                return {"kind": "error", "error": parsed.error.message}
            unit = parsed.unwrap()
            out["unit"] = unit.to_dict()
            cw = args.get("compatible_with")
            if cw is not None:
                other = un.parse_unit(cw)
                if other.is_err:
                    return {"kind": "error", "error": other.error.message}
                out["compatible_with"] = other.unwrap().to_dict()
                out["compatible"] = un.compatible(unit, other.unwrap())
            to = args.get("to")
            value = args.get("value")
            if (to is None) != (value is None):
                return {"kind": "error", "error": "conversion requires both 'value' and 'to'"}
            if to is not None and value is not None:
                target = un.parse_unit(to)
                if target.is_err:
                    return {"kind": "error", "error": target.error.message}
                tu = target.unwrap()
                diff = bool(args.get("difference", False))
                conv = (
                    un.convert_difference(value, unit, tu)
                    if diff
                    else un.convert(value, unit, tu)
                )
                if conv.is_err:
                    out["conversion"] = {
                        "ok": False, "code": conv.error.code.value,
                        "error": conv.error.message, "difference": diff,
                    }
                else:
                    out["conversion"] = {
                        "ok": True, "value": value, "from": unit.symbol,
                        "to": tu.symbol, "result": conv.unwrap(), "difference": diff,
                    }
        if sig is not None:
            sf = un.sigfigs(sig)
            if sf.is_err:
                return {"kind": "error", "error": sf.error.message}
            out["sigfigs"] = {"input": sig, "count": sf.unwrap()}
        out["label"] = un.UNITS_LABEL
        return out


class _RecordRunTool(_ToolBase):
    name = "record_run"
    # Mutating ledger write — a concurrency barrier (like report/remember), NOT
    # read-only. Recording never gates the experiment: it logs an outcome that
    # already happened, and a failure returns an honest error, never a crash.
    description = (
        "Record ONE scientific run into the project's structured experiment ledger "
        "— the file→run→file lineage source of truth — INSTEAD OF writing "
        "runs/ledger.csv. Call after EVERY run, including failed/killed ones "
        "(failures stay in the audit trail; never selectively drop a run). Required: "
        "run_id, source (experiment|analysis|figure|etl|import|manual), label (the "
        "intent / what changed). Map the old CSV columns: 数据版本→inputs (file refs), "
        "产物路径→outputs, 配置→params, seed→seed, 指标结果→metrics, parent_run, "
        "代码commit→code_commit, 状态→status (ok|failed|killed|superseded), 备注→note. "
        "Each file ref is {file_id, path, sha256?}; sha256 is OPTIONAL — omit it and "
        "the ledger honestly marks it 'unknown' (NEVER fabricate a hash). Re-recording "
        "the same run_id upserts in place (cross-session reentry). The lineage DAG, "
        "impact analysis and repro.lock all derive from this one ledger."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "run_id": {"type": "string", "description": "Unique run id within the project (e.g. R-001)."},
            "source": {
                "type": "string",
                "enum": ["experiment", "analysis", "figure", "etl", "import", "manual"],
                "description": "What kind of run produced this record.",
            },
            "label": {"type": "string", "description": "Intent: which hypothesis / what changed."},
            "status": {
                "type": "string",
                "enum": ["ok", "failed", "killed", "superseded"],
                "description": "Outcome. A failed run is recorded too (with error).",
            },
            "inputs": {
                "type": "array",
                "description": "Input file refs (data version). Each {file_id, path, sha256?}.",
                "items": {
                    "type": "object",
                    "properties": {
                        "file_id": {"type": "string"},
                        "path": {"type": "string"},
                        "sha256": {"type": "string"},
                    },
                    "required": ["file_id", "path"],
                },
            },
            "outputs": {
                "type": "array",
                "description": "Output artifact refs (logs/models/figures). Each {file_id, path, sha256?}.",
                "items": {
                    "type": "object",
                    "properties": {
                        "file_id": {"type": "string"},
                        "path": {"type": "string"},
                        "sha256": {"type": "string"},
                    },
                    "required": ["file_id", "path"],
                },
            },
            "params": {"type": "object", "description": "Frozen configuration (hyperparameters etc.)."},
            "metrics": {"type": "object", "description": "Flat {metric_id: number} results — report ALL contract metrics."},
            "seed": {"type": "string", "description": "Random seed (as text)."},
            "error": {"type": "string", "description": "Failure reason when status != ok."},
            "parent_run": {"type": "string", "description": "run_id this run iterates on."},
            "code_commit": {"type": "string", "description": "Worktree commit SHA whose message contains run_id."},
            "note": {"type": "string", "description": "Free-text caveat / summary."},
        },
        "required": ["run_id", "source", "label"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research.lineage import run_record_from_dict

        record = run_record_from_dict(args)
        if record is None:
            return {
                "kind": "error",
                "error": (
                    "invalid run record: run_id/source/label are required, source must be "
                    "one of experiment|analysis|figure|etl|import|manual, status one of "
                    "ok|failed|killed|superseded"
                ),
            }
        ctx.append_audit(
            "lineage.record",
            {"run_id": record.run_id, "source": record.source, "status": record.status},
        )
        return await _callback_server(
            f"/api/internal/conversations/{ctx.conv_id}/lineage/runs",
            json=record.as_dict(),
            label="record-run",
        )


class _SearchBenchmarksTool(_ToolBase):
    name = "search_benchmarks"
    is_concurrent_safe = True  # read-only catalog scan + device-fit advice
    description = (
        "Search the BENCHMARK TASK catalog (科研任务目录) before fixing an "
        "experiment plan. One YAML = one task; entries carry time_band, "
        "difficulty, resource minimums and risk flags. Recommendations are "
        "filtered against THIS machine (CPU/RAM auto-detected; GPU assumed 0 "
        "unless you pass gpu_count) and your time budget, and entries with "
        "risk_flags/risk_notes are NEVER recommended — surface them to the "
        "user instead of silently picking them. Pass id for the full entry "
        "(task_description, environment, download); add verify_path to check "
        "a downloaded file against the entry's download.sha256. Empty result "
        "= honest miss: design a custom task with the user instead of forcing "
        "a bad fit. The catalog is advisory — downloads/runs still go through "
        "bash with normal approval."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Keyword over name/description/tags, e.g. 'text classification'.",
            },
            "id": {
                "type": "string",
                "description": "Entry id from a previous search — returns the FULL entry.",
            },
            "max_hours": {
                "type": "number",
                "description": "Wall-clock budget in hours; tasks whose minimum estimate exceeds it are excluded.",
            },
            "difficulty": {
                "type": "string",
                "enum": ["easy", "medium", "hard", "expert"],
                "description": "Restrict to one difficulty level.",
            },
            "gpu_count": {
                "type": "integer",
                "description": "GPUs actually available (default 0 — only pass what the user confirmed).",
            },
            "limit": {
                "type": "integer",
                "description": "Max results (1-20, default 10).",
            },
            "verify_path": {
                "type": "string",
                "description": "With id: workspace path of a downloaded archive to sha256-verify.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.research import bench_catalog

        entry_id = str(args.get("id") or "").strip()
        verify_path = args.get("verify_path")
        if verify_path is not None and not entry_id:
            return {"kind": "error", "error": "verify_path requires id"}
        catalog = bench_catalog.load_catalog()
        entries, invalid = catalog["entries"], catalog["invalid"]

        if entry_id:
            entry = next((e for e in entries if e["id"] == entry_id), None)
            if entry is None:
                return {
                    "kind": "error",
                    "error": f"benchmark {entry_id!r} not found ({len(entries)} entries loaded)",
                }
            ctx.append_audit("bench.get", {"id": entry_id})
            result: dict[str, Any] = {"kind": "benchmark", "entry": entry}
            if verify_path is not None:
                if not isinstance(verify_path, str) or not verify_path.strip():
                    return {"kind": "error", "error": "verify_path must be a non-empty string"}
                path = ctx._resolve_read(verify_path)
                if not path.is_file():
                    return {"kind": "error", "error": "file not found: " + verify_path}
                expected = (entry.get("download") or {}).get("sha256") or ""
                result["verification"] = bench_catalog.verify_sha256(path, expected)
            return result

        difficulty = args.get("difficulty")
        if difficulty is not None and difficulty not in bench_catalog.DIFFICULTIES:
            return {"kind": "error", "error": f"difficulty must be one of {bench_catalog.DIFFICULTIES}"}
        max_minutes: int | None = None
        if args.get("max_hours") is not None:
            try:
                hours = float(args["max_hours"])
            except (TypeError, ValueError):
                return {"kind": "error", "error": "max_hours must be a number"}
            if hours <= 0:
                return {"kind": "error", "error": "max_hours must be positive"}
            max_minutes = int(hours * 60)
        specs = bench_catalog.device_specs(gpu_count=int(args.get("gpu_count") or 0))
        query = str(args.get("query") or "").strip()
        ctx.append_audit("bench.search", {"query": query[:120], "difficulty": difficulty})
        rec = bench_catalog.recommend(
            entries,
            query=query,
            max_minutes=max_minutes,
            difficulty=difficulty,
            specs=specs,
            limit=min(max(int(args.get("limit") or 10), 1), 20),
        )
        return {
            "kind": "benchmark_matches",
            "count": len(rec["results"]),
            "invalid_entries": len(invalid),
            **rec,
        }


class _SearchLiteratureTool(_ToolBase):
    name = "search_literature"
    is_concurrent_safe = True  # read-only semantic query over the paper index
    description = (
        "Semantic search (RAG) over the project's literature library. Returns the "
        "most relevant paper passages with title, authors, year, page number and "
        "a cosine relevance score. When an evidence model is configured, hits also "
        "carry a model-judged relevance_score (0-1) and a grounded evidence_summary "
        "(RCS-style) — prefer high-relevance evidence blocks when writing. Use it "
        "to GROUND literature reviews, related-work sections and answers in the "
        "actual uploaded papers before writing. Every empirical claim you write "
        "should bind to a hit's chunk_id (evidence block = paper + page + chunk); "
        "cite title + page, and mark unsupported claims [待补证据]. Hits carry a "
        "kind (text|ocr|figure|table); figure/table hits include asset_path and a "
        "model-generated caption — treat captions as leads, re-check the original "
        "image/table before citing any number. Set "
        "detect_contradictions=true for an optional conflicting-evidence pass. "
        "Searches the current project by default; set all_projects=true for the "
        "whole library. Requires a built vector index (literature view → RAG "
        "settings); if the response says the index is empty or stale, tell the "
        "user to upload papers / rebuild it."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "Natural-language question or topic, e.g. 'how does "
                    "self-attention replace recurrence'. Match the papers' language."
                ),
            },
            "top_k": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "Max passages to return (default 5).",
            },
            "all_projects": {
                "type": "boolean",
                "description": "Search every project's library, not just the current one.",
            },
            "with_evidence": {
                "type": "boolean",
                "description": (
                    "Force evidence scoring/summaries on or off. Omit to annotate "
                    "automatically when an evidence model is configured."
                ),
            },
            "detect_contradictions": {
                "type": "boolean",
                "description": (
                    "Also run the optional contradiction pass over the hits "
                    "(requires a configured evidence model)."
                ),
            },
        },
        "required": ["query"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        query = (args.get("query") or "").strip()
        if not query:
            return {"kind": "error", "error": "query must be a non-empty string"}
        top_k = min(max(int(args.get("top_k") or 5), 1), 20)
        workspace_id: str | None = None
        if not args.get("all_projects"):
            conv = await _callback_server(
                f"/api/conversations/{ctx.conv_id}", method="GET", label="search-literature"
            )
            if isinstance(conv, dict) and conv.get("kind") != "error":
                workspace_id = conv.get("workspace_id")
        payload: dict[str, Any] = {
            "query": query,
            "workspace_id": workspace_id,
            "top_k": top_k,
        }
        if args.get("with_evidence") is not None:
            payload["with_evidence"] = bool(args["with_evidence"])
        if args.get("detect_contradictions"):
            payload["detect_contradictions"] = True
        result = await _callback_server(
            "/api/research/search",
            json=payload,
            label="search-literature",
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        hits = (result or {}).get("results", [])
        out: dict[str, Any] = {
            "kind": "literature_hits",
            "count": len(hits),
            "results": hits,
            "evidence_enabled": bool((result or {}).get("evidence_enabled")),
        }
        if "contradictions" in (result or {}):
            out["contradictions"] = result["contradictions"]
            if result.get("contradictions_note"):
                out["contradictions_note"] = result["contradictions_note"]
        return out


class _VerifyCitationsTool(_ToolBase):
    name = "verify_citations"
    is_concurrent_safe = True  # read-only external lookups (cached server-side)
    description = (
        "Verify that references REALLY exist before delivering any academic text. "
        "Checks each citation against Crossref / Semantic Scholar: DOI path "
        "(resolve + title/year/author match) with a bibliographic title-search "
        "fallback for sources without DOI (humanities). Primary sources "
        "(史料/访谈/档案, source_type='primary') are NOT force-fitted into DOI "
        "lookup — they return manual_review with their provenance recorded. "
        "Optionally pass inline_keys (citation keys actually used in the body) "
        "to check body-vs-reference-list consistency. Verdicts: verified / "
        "matched / mismatch / not_found / manual_review / error. Run this on "
        "the final reference list; fix or flag every mismatch/not_found, and "
        "surface manual_review items to the user. NEVER invent references."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "citations": {
                "type": "array",
                "maxItems": 50,
                "description": "Reference list entries to verify.",
                "items": {
                    "type": "object",
                    "properties": {
                        "key": {
                            "type": "string",
                            "description": "Citation key used in the body (e.g. BibTeX key).",
                        },
                        "doi": {"type": "string"},
                        "title": {"type": "string"},
                        "authors": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Author names (family name last or 'Family, Given').",
                        },
                        "year": {"type": "integer"},
                        "venue": {"type": "string"},
                        "source_type": {
                            "type": "string",
                            "enum": ["secondary", "primary"],
                            "description": "primary = 一手材料 (texts/archives/interviews).",
                        },
                        "provenance": {
                            "type": "string",
                            "description": "For primary sources: 版本/馆藏/访谈编号 etc.",
                        },
                    },
                },
            },
            "inline_keys": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Citation keys actually cited in the body, for consistency check.",
            },
        },
        "required": ["citations"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        cites = args.get("citations")
        if not isinstance(cites, list) or not cites:
            return {"kind": "error", "error": "citations must be a non-empty array"}
        if len(cites) > 50:
            return {"kind": "error", "error": "一次最多核验 50 条引用, 请分批"}
        payload: dict[str, Any] = {"citations": cites}
        if args.get("inline_keys") is not None:
            payload["inline_keys"] = args["inline_keys"]
        ctx.append_audit("citations.verify", {"count": len(cites)})
        result = await _callback_server(
            "/api/research/verify-citations", json=payload, label="verify-citations"
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "citation_verification", **(result or {})}


class _SearchPapersTool(_ToolBase):
    name = "search_papers"
    is_concurrent_safe = True  # read-only external lookups
    description = (
        "Search EXTERNAL academic sources (arXiv / multi-source paper search / "
        "the user's Zotero library) to complement search_literature (the local "
        "library). Only sources the user has explicitly enabled are queried; "
        "each result carries its source id, title, authors, year, DOI/URL and "
        "abstract. Use it to discover candidate papers, then import/verify "
        "before citing — external metadata is a lead, NOT verified evidence. "
        "If no source is enabled the result says so; fall back to "
        "search_literature and tell the user external search can be enabled in "
        "research settings. NEVER cite a paper you only saw here without "
        "verify_citations."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Search query (topic, keywords, or paper title).",
            },
            "limit": {
                "type": "integer",
                "description": "Max results per source (1-25, default 10).",
            },
            "sources": {
                "type": "array",
                "items": {"type": "string", "enum": ["arxiv", "paper-search", "zotero"]},
                "description": "Restrict to these sources (default: all enabled).",
            },
        },
        "required": ["query"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"kind": "error", "error": "query is required"}
        payload: dict[str, Any] = {"query": query}
        if args.get("limit") is not None:
            payload["limit"] = args["limit"]
        if args.get("sources") is not None:
            payload["sources"] = args["sources"]
        ctx.append_audit("literature.search_external", {"query": query[:120]})
        result = await _callback_server(
            "/api/research/search-external", json=payload, label="search-external"
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "external_papers", **(result or {})}


class _SetBudgetTool(_ToolBase):
    name = "set_budget"
    description = (
        "Freeze a COMPUTE BUDGET ceiling for this conversation's current batch "
        "(spec 19.2). Call it right after the user approves the budget at the "
        "G6 gate, alongside freezing the batch contract — the budget IS part of "
        "the contract. Caps: token_cap (total tokens), wall_clock_cap_s (ACTIVE "
        "compute seconds, not idle human think-time), run_cap (number of agent "
        "turns). 0 = unlimited for that dimension; set at least one positive "
        "cap. When any cap is hit the platform STOPS auto-dispatching and forces "
        "you to ask the user (stop / approve extra); a human top-up re-arms "
        "advance. Consumption is ledgered per turn for the cost report. Setting "
        "a budget RESETS usage to zero — set it once per batch, not mid-batch."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "scope": {
                "type": "string",
                "description": "What this budget covers, e.g. '消融批次A' / 'module:experiment'.",
            },
            "token_cap": {
                "type": "integer",
                "description": "Total token ceiling (0 = unlimited).",
            },
            "wall_clock_cap_s": {
                "type": "integer",
                "description": "Active compute seconds ceiling (0 = unlimited).",
            },
            "run_cap": {
                "type": "integer",
                "description": "Agent-turn count ceiling (0 = unlimited).",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        def _cap(name: str) -> int:
            try:
                return max(int(args.get(name, 0)), 0)
            except (TypeError, ValueError):
                return 0

        payload = {
            "scope": str(args.get("scope") or "").strip(),
            "token_cap": _cap("token_cap"),
            "wall_clock_cap_s": _cap("wall_clock_cap_s"),
            "run_cap": _cap("run_cap"),
        }
        if not any((payload["token_cap"], payload["wall_clock_cap_s"], payload["run_cap"])):
            return {
                "kind": "error",
                "error": "set at least one positive cap (token_cap / wall_clock_cap_s / run_cap)",
            }
        ctx.append_audit("budget.set", dict(payload))
        result = await _callback_server(
            f"/api/conversations/{ctx.conv_id}/budget",
            method="PUT",
            json=payload,
            label="set_budget",
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "budget_set", **(result or {})}


class _GetBudgetTool(_ToolBase):
    name = "get_budget"
    is_concurrent_safe = True  # read-only budget status
    description = (
        "Read this conversation's COMPUTE BUDGET status: caps, consumed "
        "(tokens / cost_usd / active wall-clock seconds / runs), remaining, and "
        "the per-turn consumption ledger. Use it to report cost in the analysis "
        "/ conclusion report (spec 14) or to check headroom before dispatching "
        "another batch. Returns {active:false} when no budget is set."
    )
    input_schema: ClassVar[dict[str, Any]] = {"type": "object", "properties": {}}

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        ctx.append_audit("budget.get", {})
        result = await _callback_server(
            f"/api/conversations/{ctx.conv_id}/budget",
            method="GET",
            label="get_budget",
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "budget", **(result or {})}


class _SetStageTool(_ToolBase):
    name = "set_stage"
    description = (
        "Set this conversation's RESEARCH STAGE hint after a human-confirmed "
        "stage handoff (literature / design / experiment / analysis / writing / "
        "delivery). The stage biases which shared-memory kinds surface first: "
        "experiment/analysis favor findings+episodes (reusable research "
        "knowledge); writing/delivery favor the artifact evidence index. Pass "
        "an empty string to clear. Coordination decision: orchestrator or solo "
        "builder only, and only AFTER the human approves the handoff — never "
        "auto-advance the stage on your own."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "stage": {
                "type": "string",
                "description": (
                    "One of literature/design/experiment/analysis/writing/delivery; "
                    "empty string clears the hint."
                ),
            },
        },
        "required": ["stage"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        from polynoia.storage.repo import CONVERSATION_STAGES

        stage = args.get("stage")
        if not isinstance(stage, str):
            return {"kind": "error", "error": "stage must be a string"}
        stage = stage.strip()
        if stage and stage not in CONVERSATION_STAGES:
            return {
                "kind": "error",
                "error": (
                    f"invalid stage {stage!r}; expected one of "
                    f"{sorted(CONVERSATION_STAGES)} or '' to clear"
                ),
            }
        ctx.append_audit("stage.set", {"stage": stage or None})
        result = await _callback_server(
            f"/api/conversations/{ctx.conv_id}/stage",
            method="PUT",
            json={"stage": stage or None},
            label="set_stage",
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "stage_set", "stage": stage or None}


class _SearchTemplatesTool(_ToolBase):
    name = "search_templates"
    is_concurrent_safe = True  # read-only match over the confirmed template library
    description = (
        "Search the VENUE TEMPLATE library (刊物模版库) for a frozen writing "
        "template BEFORE drafting for a journal / conference / school. Matches "
        "confirmed templates by ISSN (exact) → venue name/alias → semantic "
        "fallback. The library is user-level GLOBAL: a template frozen in one "
        "project is reusable in another with NO re-upload. Each hit carries id, "
        "venue, year_edition, version, match_type, score and a year-mismatch "
        "warning. EMPTY result = honest miss: tell the user no template exists "
        "for this venue and guide them to upload one — NEVER silently substitute "
        "a near venue. On a hit, present a T2 reuse card and ask_user before "
        "applying; if year_edition differs from the target, surface the warning."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "Venue name or alias, e.g. 'ACL' / 'NeurIPS' / '计算机学报'.",
            },
            "issn": {
                "type": "string",
                "description": "ISSN for exact matching (optional).",
            },
            "year_edition": {
                "type": "string",
                "description": "Target year edition, e.g. '2026' — mismatches raise a warning.",
            },
            "top_k": {
                "type": "integer",
                "description": "Max matches to return (1-20, default 5).",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        issn = str(args.get("issn") or "").strip()
        if not query and not issn:
            return {"kind": "error", "error": "query or issn is required"}
        # Include this project's private templates alongside the global library.
        workspace_id: str | None = None
        conv = await _callback_server(
            f"/api/conversations/{ctx.conv_id}", method="GET", label="search-templates"
        )
        if isinstance(conv, dict) and conv.get("kind") != "error":
            workspace_id = conv.get("workspace_id")
        params: dict[str, Any] = {
            "q": query,
            "workspace_id": workspace_id,
            "top_k": min(max(int(args.get("top_k") or 5), 1), 20),
        }
        if issn:
            params["issn"] = issn
        if args.get("year_edition"):
            params["year_edition"] = str(args["year_edition"])
        params = {k: v for k, v in params.items() if v is not None}
        ctx.append_audit("templates.search", {"query": query[:120], "issn": issn})
        result = await _callback_server(
            "/api/templates/search", method="GET", params=params, label="search-templates"
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        matches = (result or {}).get("results", [])
        return {"kind": "template_matches", "count": len(matches), "results": matches}


class _GetTemplateTool(_ToolBase):
    name = "get_template"
    is_concurrent_safe = True  # read-only profile fetch
    description = (
        "Fetch a venue template's frozen PROFILE by id (from search_templates). "
        "Returns profile_json (skeleton / hard limits / citation system / required "
        "sections / render assets / review deltas / extraction metadata), the "
        "on-disk profile.md path and the original-file list. Put the profile path "
        "+ key hard constraints into the dispatch contract so writers follow the "
        "venue rules; for a long profile reference the path rather than inlining "
        "everything. Only CONFIRMED templates should feed a writing contract, and "
        "reuse still requires a T2 ask_user approval."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "template_id": {
                "type": "string",
                "description": "Template id returned by search_templates.",
            },
        },
        "required": ["template_id"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        template_id = str(args.get("template_id") or "").strip()
        if not template_id:
            return {"kind": "error", "error": "template_id is required"}
        ctx.append_audit("templates.get", {"template_id": template_id})
        result = await _callback_server(
            f"/api/templates/{template_id}", method="GET", label="get-template"
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "template", **(result or {})}


class _SaveTemplateTool(_ToolBase):
    name = "save_template"
    description = (
        "Write or revise a venue template's extracted PROFILE and set it to DRAFT "
        "(spec 08 §8.4). Call it after the template-extractor skill produces a "
        "profile from an uploaded template. Pass template_id to revise an existing "
        "draft (creates a NEW version), or omit it with venue_name to create a "
        "profile-only entry. profile_json is the structured eight-block profile "
        "(02 §2.4); profile_md is the human-readable version. NEVER fabricate "
        "fields — mark unknowns 'unknown' and list open questions with evidence. "
        "Saving does NOT freeze: a human must approve at T1, then confirm "
        "(POST /api/templates/{id}/confirm) and remember(kind=decision). "
        "Orchestrator / builder only."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "template_id": {
                "type": "string",
                "description": "Existing template id to revise (omit to create a new one).",
            },
            "venue_name": {"type": "string", "description": "Venue / journal / school name."},
            "aliases": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Aliases / abbreviations for matching (e.g. 'ACL').",
            },
            "publisher": {"type": "string"},
            "issn": {"type": "string"},
            "template_type": {
                "type": "string",
                "enum": ["latex", "docx", "pdf-guideline", "sample-paper", "csl"],
            },
            "year_edition": {"type": "string", "description": "e.g. '2026' / '2025-06'."},
            "profile_json": {
                "type": "object",
                "description": "Structured eight-block profile (02 §2.4).",
            },
            "profile_md": {
                "type": "string",
                "description": "Human-readable profile markdown.",
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        template_id = str(args.get("template_id") or "").strip()
        payload: dict[str, Any] = {}
        for key in (
            "venue_name",
            "aliases",
            "publisher",
            "issn",
            "template_type",
            "year_edition",
            "profile_json",
            "profile_md",
        ):
            if args.get(key) is not None:
                payload[key] = args[key]
        if not template_id and not str(payload.get("venue_name") or "").strip():
            return {
                "kind": "error",
                "error": "template_id (revise) or venue_name (create) is required",
            }
        ctx.append_audit(
            "templates.save",
            {"template_id": template_id, "venue_name": str(payload.get("venue_name") or "")[:120]},
        )
        if template_id:
            result = await _callback_server(
                f"/api/templates/{template_id}",
                method="PATCH",
                json=payload,
                label="save-template",
            )
        else:
            result = await _callback_server(
                "/api/templates", method="POST", json=payload, label="save-template"
            )
        if isinstance(result, dict) and result.get("kind") == "error":
            return result
        return {"kind": "template_saved", **(result or {})}


class _ReportTool(_ToolBase):
    name = "report"
    description = (
        "Acknowledge completion of YOUR assigned task with an explicit, recorded "
        "verdict — this is the closed-loop handoff back to the orchestrator. Call "
        "it at the END of a dispatched subtask: state what you delivered, whether "
        "it satisfies the shared contract, and any caveats. The orchestrator reads "
        "these verdicts to VERIFY the burst instead of guessing, the verdict shows "
        "on your lane, and it survives a refresh. Be honest: if you couldn't fully "
        "comply, say status='partial' or 'failed' and explain in notes."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "status": {
                "type": "string",
                "enum": ["ok", "partial", "failed"],
                "description": "Your honest self-assessment of the task outcome.",
            },
            "deliverables": {
                "type": "string",
                "maxLength": 6000,
                "description": "What you actually produced — file names + one line each.",
            },
            "contract_ok": {
                "type": "boolean",
                "description": "Does your work conform to the shared/locked contract?",
            },
            "notes": {
                "type": "string",
                "maxLength": 1500,
                "description": "(optional) caveats, risks, or what's still missing.",
            },
        },
        "required": ["status", "deliverables"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        raw_deliverables = args.get("deliverables")
        deliverables = (
            raw_deliverables.strip() if isinstance(raw_deliverables, str) else ""
        )
        if not deliverables:
            return {"kind": "error", "error": "deliverables must be a non-empty string"}
        if len(deliverables) > 6_000:
            return {"kind": "error", "error": "deliverables must be <= 6000 characters"}
        raw_notes = args.get("notes")
        notes = raw_notes.strip() if isinstance(raw_notes, str) else ""
        if len(notes) > 1_500:
            return {"kind": "error", "error": "notes must be <= 1500 characters"}
        raw_status = args.get("status")
        status = raw_status.strip() if isinstance(raw_status, str) else "ok"
        if status not in {"ok", "partial", "failed"}:
            return {"kind": "error", "error": "invalid report status"}
        author = ctx.turn_agent_id or ctx.agent_id
        ctx.append_audit("handoff.report", {"author": author, "status": status})
        return await _callback_server(
            f"/api/internal/conversations/{ctx.conv_id}/report",
            json={
                "status": status,
                "deliverables": deliverables,
                "contract_ok": bool(args.get("contract_ok", False)),
                "notes": notes,
            },
            label="report",
        )


def _short_id() -> str:
    import uuid

    return uuid.uuid4().hex[:12]


# ── Registry ────────────────────────────────────────────────────


class _AskUserTool(_ToolBase):
    name = "ask_user"
    human_wait = True  # blocks waiting for the user's answer — never time it out
    description = (
        "Ask the human USER a question and BLOCK until they answer. Use this "
        "whenever you need a decision only the user can make (scope, a choice "
        "between options, an approval). It SUSPENDS your turn and returns their "
        "answer, so you continue in the SAME turn with the decision in hand — "
        "prefer this over guessing or writing '等用户指令'. Returns "
        "{kind:'answered', answer:'…'}. Don't overuse it; ≤4 questions per call."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Short title for the question card."},
            "questions": {
                "type": "array",
                "minItems": 1,
                "description": "1–4 questions for the user.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string", "description": "short unique id"},
                        "label": {"type": "string", "description": "the question text"},
                        "kind": {"type": "string", "enum": ["single", "multi", "fill"]},
                        "options": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "value": {"type": "string"},
                                    "label": {"type": "string"},
                                    "desc": {"type": "string"},
                                },
                                "required": ["value", "label"],
                            },
                        },
                        "optional": {"type": "boolean"},
                        "placeholder": {"type": "string", "description": "for kind=fill"},
                    },
                    "required": ["id", "label", "kind"],
                },
            },
        },
        "required": ["questions"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        questions = args.get("questions") or []
        if not isinstance(questions, list) or not questions:
            return {"kind": "error", "error": "questions must be a non-empty array"}
        reg = await _callback_server(
            f"/api/conversations/{ctx.conv_id}/ask",
            json={
                "agent_id": ctx.turn_agent_id or ctx.agent_id,
                "title": args.get("title", ""),
                "questions": questions,
            },
            label="ask_user",
        )
        ask_id = reg.get("ask_id")
        if not ask_id:
            return {"kind": "error", "error": reg.get("error", "failed to register question")}
        ctx.append_audit("tool.ask", {"ask_id": ask_id, "n": len(questions)})
        # Block this turn: poll until the user answers — for as long as it takes.
        # No timeout: a question to the human should wait indefinitely (the idle
        # watchdog in routes.py exempts conversations with an open ask_user, so
        # the turn is never killed for being "silent" here). The user can still
        # abort the turn from the UI if they want to bail.
        while True:
            await asyncio.sleep(2)
            poll = await _callback_server(
                f"/api/conversations/{ctx.conv_id}/ask/{ask_id}",
                method="GET",
                label="ask_user",
            )
            if poll.get("answered"):
                return {"kind": "answered", "answer": poll.get("answer", "")}


class _RequestProjectAccessTool(_ToolBase):
    name = "request_project_access"
    human_wait = True  # blocks on the user granting access — never time it out
    description = (
        "Request the USER's approval to work inside one of their PROJECTS. Use "
        "this ONLY when you're in a private 1:1 (you have your own private "
        "workspace but cannot see any project's code) and the user asks you to "
        "work on a project. It SUSPENDS your turn, shows the user an approval "
        "card (they pick which project + 批准/拒绝), and returns the result. On "
        "approval the project is mounted with write access on your NEXT turn — "
        "tell the user it's granted and to send the task again. Returns "
        "{kind:'granted', workspace_id} or {kind:'denied'}."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "reason": {
                "type": "string",
                "description": "Why you need project access — what you intend to do.",
            },
        },
        "required": ["reason"],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        reason = (args.get("reason") or "").strip()
        base = os.environ.get("POLYNOIA_API_BASE")
        if not base:
            return {"kind": "error", "error": "no API base — cannot request access"}
        ctx.append_audit("tool.request_project_access", {"reason": reason[:120]})
        try:
            async with httpx.AsyncClient(base_url=base, timeout=70.0, trust_env=False) as client:
                r = await client.post(
                    "/api/pending-access",
                    json={
                        "conv_id": ctx.conv_id,
                        "agent_id": ctx.turn_agent_id or ctx.agent_id,
                        "reason": reason,
                    },
                )
                if r.status_code != 200:
                    return {"kind": "error", "error": f"create failed {r.status_code}"}
                pid = r.json().get("id")
                if not pid:
                    return {"kind": "error", "error": "no pending id"}
                # Wait for the user's decision for as long as it takes — no
                # deadline. The idle watchdog (routes.py) exempts conversations
                # with a pending project-access request, so the turn isn't killed
                # while the user decides. They can abort from the UI to bail.
                while True:
                    r = await client.get(
                        f"/api/pending-access/{pid}/wait",
                        params={"timeout": 60},
                    )
                    if r.status_code != 200:
                        return {"kind": "error", "error": "wait poll failed"}
                    row = r.json()
                    st = row.get("status")
                    if st == "accepted":
                        return {
                            "kind": "granted",
                            "workspace_id": row.get("workspace_id"),
                            "note": "项目已授权,但要在你的下一轮才会挂载——请用户把任务再发一次。",
                        }
                    if st in ("rejected", "timeout"):
                        return {"kind": "denied"}
        except (httpx.RequestError, httpx.HTTPError) as e:
            return {"kind": "error", "error": f"transport failure: {e}"}


class _PresentTool(_ToolBase):
    name = "present"
    description = (
        "Show the user-facing DELIVERABLES you produced as ONE panel in the chat — "
        "a one-line note plus a list of file rows (preview / download) and/or "
        "external link rows (open / download).\n\n"
        "Present only what the USER actually opens to consume the result:\n"
        "  · a runnable/standalone HTML page (a demo, a report, a slide deck)\n"
        "  · documents — Markdown / PPTX / DOCX / XLSX / PDF / CSV\n"
        "  · images / diagrams / generated data files\n"
        "  · a local dev URL for a running app/API that the user can click "
        "(React/Vite, Vue, FastAPI docs, etc.)\n"
        "  · a download URL (a built zip the user can fetch)\n"
        "Do NOT present the SOURCE TREE of a code project — the user builds/runs "
        "that locally, and the per-file diff cards already show every code change. "
        "For a code deliverable, present AT MOST the README + the single runnable "
        "entry (e.g. a built index.html) — or for a framework project that can't "
        "be opened by clicking the HTML, start the dev server and present its "
        "local URL as a link instead. Listing 20 .ts/.py source files is noise.\n\n"
        "Pass `paths` (a list) to bundle the SELECTED deliverables into one panel "
        "and/or `links` for external URLs; `path` is accepted for one file. "
        "`message` is the one-line hand-off note. Paths are relative to your "
        "working dir. At least one of paths/links is required. Call this ONCE "
        "(not per file). Prefer it over pasting file contents into your reply.\n\n"
        "URL hand-off rule: if a preview/deploy/start command prints a URL such as "
        "`http://127.0.0.1:7788/`, `http://127.0.0.1:8000/docs`, "
        "`http://127.0.0.1:8770/index.html`, do NOT merely paste that URL in "
        "normal text. Call "
        "`present(links=[{url,label,kind}], message=...)` so the chat shows a "
        "clickable deliverable panel.\n\n"
        "Few-shot examples:\n"
        "  · Static file: after writing + reading `index.html`, call "
        '`present(paths=["index.html"], message="页面已完成")`.\n'
        "  · Preview URL: after a server prints `http://127.0.0.1:8770/index.html`, "
        'call `present(links=[{"url":"http://127.0.0.1:8770/index.html",'
        '"label":"打开预览","kind":"web"}], message="预览已就绪")`.\n'
        "  · Full-stack local app: after Vite/FastAPI are running, call "
        '`present(links=[{"url":"http://127.0.0.1:7788/",'
        '"label":"打开前端","kind":"web"},{"url":"http://127.0.0.1:8000/docs",'
        '"label":"查看 API","kind":"api"}], message="前后端已启动")`.\n'
        "This tool is for solo/direct agents and group orchestrators. Regular "
        "group members do not receive it; they should `report` produced files so "
        "the coordinator can validate the main result and present once."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "paths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Workspace-relative file paths to bundle into one panel",
            },
            "path": {"type": "string", "description": "A single workspace-relative file path"},
            "links": {
                "type": "array",
                "description": (
                    "External URLs to show alongside files: a deployed preview/container "
                    "URL (kind=web, opens in browser) or a download URL (kind=download, "
                    "triggers a download)."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": "The link target (http(s) URL or absolute /api/... path)",
                        },
                        "label": {
                            "type": "string",
                            "description": "Human label, e.g. '预览(临时 30 分钟)' or 'source.zip'",
                        },
                        "kind": {
                            "type": "string",
                            "enum": ["web", "download"],
                            "description": "web = clickable, opens new tab; download = triggers file download",
                        },
                        "bytes": {
                            "type": "integer",
                            "description": "Download size in bytes, when known",
                        },
                        "note": {
                            "type": "string",
                            "description": "Short hint, e.g. 'container · port 8080'",
                        },
                    },
                    "required": ["url"],
                },
            },
            "message": {
                "type": "string",
                "description": "One-line note to the user shown above the entries (what was delivered)",
            },
            "ai_disclosure": {
                "description": (
                    "AI-generation disclosure (blueprint §9). DEFAULT-ON for manuscript "
                    "documents (.docx/.pdf/.tex/.md/.odt/.rtf): a disclosure record is "
                    "attached to the panel and an AI-DISCLOSURE.md sidecar is written next "
                    "to the files. Pass `false` to OPT OUT (e.g. presenting a README or "
                    "non-manuscript doc). Pass an object to customize — notably "
                    "`human_review`: {status:'approved'|'pending'|'rejected'|'unspecified', "
                    "ref:'G14/W9 or decision id', note:'...'} — fill `approved`+`ref` from "
                    "the final-approval ask_user gate when presenting the final manuscript. "
                    "Also accepts `scope` and `note`. Omit for the default-on behavior."
                ),
            },
        },
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        # Accept a single `path` or a list `paths` (or both) — present one or many.
        raw: list[Any] = []
        if isinstance(args.get("paths"), list):
            raw.extend(args["paths"])
        elif args.get("paths"):
            raw.append(args["paths"])
        if args.get("path"):
            raw.append(args["path"])
        rels: list[str] = []
        for p in raw:
            r = str(p or "").strip().lstrip("/")
            if r and r not in rels:
                rels.append(r)
        # Validate links (forwarded as-is; server re-validates).
        raw_links = args.get("links") or []
        links: list[dict[str, Any]] = []
        if isinstance(raw_links, list):
            for entry in raw_links:
                if not isinstance(entry, dict):
                    continue
                url = str(entry.get("url") or "").strip()
                if not url:
                    continue
                link: dict[str, Any] = {"url": url}
                if entry.get("label"):
                    link["label"] = str(entry["label"])
                kind = str(entry.get("kind") or "web").lower()
                link["kind"] = kind if kind in ("web", "download") else "web"
                if isinstance(entry.get("bytes"), int) and entry["bytes"] > 0:
                    link["bytes"] = entry["bytes"]
                if entry.get("note"):
                    link["note"] = str(entry["note"])
                links.append(link)
        if not rels and not links:
            return {"error": "paths or links required"}
        # AI-generation disclosure (blueprint §9, 默认开·可关). Compute from the
        # ORIGINAL bundle; the sidecar is committed to the repo (travels with the
        # export) but NOT added to `rels`, so the presented file list is unchanged.
        disclosure = build_disclosure(
            paths=rels,
            agent_id=ctx.turn_agent_id or ctx.agent_id,
            override=args.get("ai_disclosure"),
        )
        # Verify each file exists in this agent's sandbox before showing.
        if rels:
            missing = [
                r
                for r in rels
                if not (ctx._resolve_read(r).exists() and not ctx._resolve_read(r).is_dir())
            ]
            if missing:
                return {"error": f"file not found: {', '.join(missing)}"}
            # Write the disclosure sidecar BEFORE the commit so it rides into main
            # alongside the manuscript (auditable, travels with the export). Never
            # let a sidecar write failure break delivery.
            if disclosure:
                with contextlib.suppress(Exception):
                    (ctx.sandbox.root / SIDECAR_NAME).write_text(
                        render_sidecar(disclosure), encoding="utf-8"
                    )
            # Capture in git BEFORE emitting cards. Untracked side-products (e.g. a
            # CSV produced via bash) would otherwise stay in the worktree, never
            # merge to main, and the card's src URL would 404 because the download
            # endpoint reads from main. No-op if nothing pending.
            with contextlib.suppress(Exception):
                await ctx.git_commit(turn_id=None, message_suffix=f"present {', '.join(rels)}")
        # Workspace address: a project workspace_id when in one, else the contact's
        # private per-conv sandbox (conv:<conv_id>) — matches the preview pane.
        ws_id = os.environ.get("POLYNOIA_WORKSPACE_ID") or f"conv:{ctx.conv_id}"
        base = os.environ.get("POLYNOIA_API_BASE")
        if not base:
            return {"presented": False, "note": "no API base (standalone run)"}
        try:
            async with httpx.AsyncClient(base_url=base, timeout=30.0, trust_env=False) as client:
                r = await client.post(
                    "/api/present",
                    json={
                        "conv_id": ctx.conv_id,
                        # turn_agent_id = the CONTACT's ULID (not the static adapter id
                        # "claudeCode") so the file card attributes to 顾屿 etc., not a
                        # generic "Agent / BOT".
                        "agent_id": ctx.turn_agent_id or ctx.agent_id,
                        "ws": ws_id,
                        "paths": rels,
                        "links": links,
                        "message": args.get("message") or args.get("caption"),
                        # Raw override (False/True/dict/None); the server is the
                        # canonical durable chokepoint that re-normalizes + stamps
                        # the disclosure into the persisted FilesPayload.
                        "ai_disclosure": args.get("ai_disclosure"),
                    },
                )
                r.raise_for_status()
                data = r.json()
        except (httpx.RequestError, httpx.HTTPError) as e:
            return {"presented": False, "error": str(e)}
        # Mid-burst worker: the server deferred the card(s) to the coordinator's
        # post-merge summary (orchestrator-presents). The files are already
        # committed to this branch, so they merge to main and get shown there.
        if data.get("deferred"):
            return {"presented": False, "deferred": True, "note": data.get("note"), "paths": rels}
        # ReleaseGate blocked the publish: the endpoint answers HTTP 200 with
        # ok:True + blocked:True, so raise_for_status() above does NOT catch it.
        # The card never reached the user — report failure honestly instead of
        # letting the agent believe it delivered (and skip the success audit).
        if data.get("blocked"):
            return {
                "presented": False,
                "blocked": True,
                "reason_codes": data.get("reason_codes"),
                "paths": rels,
            }
        ctx.append_audit(
            "agent.present", {"paths": rels, "links": [l.get("url") for l in links], "ws": ws_id}
        )
        return {"presented": True, "paths": rels, "links": [l.get("url") for l in links]}


# Markers that must NEVER survive into a resolution — a left-over conflict
# marker means the merge isn't actually resolved. Checked client-side here to
# save a round-trip; conclude_merge re-validates server-side (_core.py).
_CONFLICT_MARKERS = ("<<<<<<<", ">>>>>>>", "|||||||")


class _ResolveConflictTool(_ToolBase):
    name = "resolve_conflict"
    description = (
        "Resolve an OPEN merge conflict and land it in main. In a GROUP you are the "
        "orchestrator + neutral arbiter (you hold the dispatch contract + every "
        "member's intent), resolving a teammate's branch. In a SOLO/DM chat you are "
        "the branch author resolving your OWN conflict against main (no orchestrator "
        "exists; the user does NOT pick sides). Call this when a conflict "
        "card appears (you'll be given the conflict_id + each file's three sides). "
        "Decide per the batch contract first, then provide a per-file decision via "
        "ONE OR MORE of:\n"
        "  • resolutions: {path: full_merged_text} — the complete file content with "
        "ALL conflict markers (<<<<<<< ======= >>>>>>>) removed. Use for text "
        "conflicts you can merge.\n"
        "  • sides: {path: 'ours'|'theirs'} — take one whole side verbatim. 'ours' = "
        "main's version, 'theirs' = the member's branch version. Use for binary "
        "files or when one side wins outright.\n"
        "  • deletions: [path] — remove the file (for modify/delete conflicts where "
        "deletion is correct).\n"
        "Cover EVERY conflicting file or the merge will abort. If two intents truly "
        "can't be reconciled, do NOT guess — say so in 1-2 lines and ask the user "
        "how to proceed."
    )
    input_schema: ClassVar[dict[str, Any]] = {
        "type": "object",
        "properties": {
            "conflict_id": {
                "type": "string",
                "description": "The conflict's id (given in the fix request). "
                "Omit only if you have exactly one open conflict on your branch.",
            },
            "resolutions": {
                "type": "object",
                "description": "path → complete merged file text (no conflict markers)",
                "additionalProperties": {"type": "string"},
            },
            "sides": {
                "type": "object",
                "description": "path → 'ours' (main) or 'theirs' (your branch)",
                "additionalProperties": {"type": "string", "enum": ["ours", "theirs"]},
            },
            "deletions": {
                "type": "array",
                "items": {"type": "string"},
                "description": "paths to delete",
            },
        },
        "required": [],
    }

    async def execute(self, ctx: ToolContext, args: dict[str, Any]) -> dict[str, Any]:
        base = os.environ.get("POLYNOIA_API_BASE")
        if not base:
            # Standalone / test context — no server to land the merge into.
            return {"resolved": False, "note": "standalone (no API base)"}

        resolutions = args.get("resolutions") or {}
        sides = args.get("sides") or {}
        deletions = args.get("deletions") or []
        if not (resolutions or sides or deletions):
            return {
                "resolved": False,
                "error": "give at least one of resolutions / sides / deletions",
            }

        # Client-side guard: a resolution still carrying conflict markers is a
        # mistake — bounce it back so the LLM rewrites rather than burning a
        # server round-trip that conclude_merge would reject anyway.
        for p, text in resolutions.items():
            if any(m in text for m in _CONFLICT_MARKERS):
                return {
                    "resolved": False,
                    "error": (
                        f"resolution for {p} still contains conflict markers "
                        "(<<<<<<< / ======= / >>>>>>>). Return the fully merged "
                        "file with all markers removed."
                    ),
                }

        # Resolve the conflict id. The fix prompt normally supplies it; the
        # branch-inference fallback covers the agent omitting it when it has a
        # single open conflict. The branch carries the per-turn (contact) id.
        conflict_id = args.get("conflict_id")
        if not conflict_id:
            mine = ctx.turn_agent_id or ctx.agent_id
            listing = await _callback_server(
                f"/api/conversations/{ctx.conv_id}/conflicts",
                method="GET",
                params={"status": "open"},
                label="list-conflicts",
            )
            if isinstance(listing, dict) and listing.get("kind") == "error":
                return {"resolved": False, "error": listing.get("error", "lookup failed")}
            rows = listing if isinstance(listing, list) else []
            candidates = [r for r in rows if r.get("agent_id") == mine]
            if len(candidates) != 1:
                return {
                    "resolved": False,
                    "error": (
                        f"could not infer conflict_id ({len(candidates)} open "
                        "conflicts on your branch) — pass conflict_id explicitly"
                    ),
                }
            conflict_id = candidates[0]["id"]

        result = await _callback_server(
            f"/api/conflicts/{conflict_id}/resolve",
            json={
                "resolutions": resolutions,
                "sides": sides,
                "deletions": deletions,
                # Attribute the resolution to the acting agent (contact ULID), so
                # the conv-memory decision note + card show who fixed it.
                "resolved_by": ctx.turn_agent_id or ctx.agent_id,
            },
            label="resolve-conflict",
        )
        if isinstance(result, dict) and result.get("kind") == "error":
            return {"resolved": False, "error": result.get("error", "resolve failed")}
        ok = bool(result.get("ok")) if isinstance(result, dict) else False
        # Best-effort telemetry: this tool is pure-HTTP and may run before any
        # sandbox is materialized (audit writes to the sandbox), so never let an
        # uninitialized sandbox break the resolve.
        with contextlib.suppress(Exception):
            ctx.append_audit(
                "agent.resolve_conflict",
                {"conflict_id": conflict_id, "ok": ok, "sha": (result or {}).get("sha", "")},
            )
        if ok:
            return {"resolved": True, "sha": result.get("sha", ""), "conflict_id": conflict_id}
        return {
            "resolved": False,
            "error": (result or {}).get("error", "merge did not land"),
            "conflict_id": conflict_id,
        }


TOOL_REGISTRY: dict[str, _ToolBase] = {
    cls.name: cls()
    for cls in [
        _ReadTool,
        _WriteTool,
        _EditTool,
        _RunBackgroundTool,
        _WaitTool,
        _BashTool,
        _GrepTool,
        _GlobTool,
        _DispatchTool,
        _DiscussTool,
        _ContinueDiscussionTool,
        _VoteTool,
        _SubmitBallotTool,
        _RememberTool,
        _RecallTool,
        _CheckMetricsTool,
        _CheckDataQualityTool,
        _InferSchemaTool,
        _RunEtlTool,
        _CheckFigureTool,
        _PlanSweepTool,
        _DiffRunsTool,
        _SweepSurfaceTool,
        _DiffTracesTool,
        _GenerateReproScriptTool,
        _CheckUnitsTool,
        _RecordRunTool,
        _SearchBenchmarksTool,
        _SearchLiteratureTool,
        _VerifyCitationsTool,
        _SearchPapersTool,
        _SetBudgetTool,
        _GetBudgetTool,
        _SetStageTool,
        _SearchTemplatesTool,
        _GetTemplateTool,
        _SaveTemplateTool,
        _ReportTool,
        _AskUserTool,
        _RequestProjectAccessTool,
        _PresentTool,
        _ResolveConflictTool,
    ]
}


# Role → tool-name subset. Drives which polynoia MCP tools the running agent can
# list/call. Runtime roles are structural, not persona labels:
#   · orchestrator — designated group coordinator
#   · group_member — non-coordinator member inside a group
#   · generalist   — direct / solo agent
#
# Persona differences (writer/designer/backend/etc.) live in system prompts,
# capabilities, and project responsibilities. They do NOT create separate tool
# roles; otherwise the UI implies a false permission model.
#
# ── Capability axes (atomic tool groups) ────────────────────────
_RETRIEVE = {"read", "grep", "glob"}  # look at the sandbox — everyone
_RECALL = {"recall"}  # READ shared memory — everyone
_LITERATURE = {"search_literature", "verify_citations", "search_papers"}  # READ paper library + verify refs + external search — everyone
# READ-ONLY experiment validation — everyone who can run an experiment must be
# able to check its submission against the frozen baseline contract (check_metrics),
# its raw data against declarative quality expectations (check_data_quality),
# infer its schema + drift vs a baseline (infer_schema), tidy its data through
# an auditable, code-exporting step chain (run_etl) instead of opaque bash,
# precheck a publication figure against venue submission rules (check_figure),
# design/compare parameter sweeps (plan_sweep / diff_runs / sweep_surface —
# inline-only planning + structural A/B + mean response surface, never executes),
# diff two execution traces at the EVENT level (diff_traces — banded align + noise
# mask + structural divergences + advisory severity, read-only, never executes),
# render a runnable repro scaffold from a trace (generate_repro_script — slowest-first
# selection + relative timing + deterministic-compute-only, read-only, never executes;
# the host smoke run is a separate approval-governed bash call),
# and validate units / dimensions + significant figures (check_units — linear
# dimensional algebra, °C/°F difference-only, never executes).
_METRICS = {"check_metrics", "check_data_quality", "infer_schema", "run_etl", "check_figure", "plan_sweep", "diff_runs", "sweep_surface", "diff_traces", "generate_repro_script", "check_units"}
# WRITE the structured experiment ledger (record_run) — everyone who can run an
# experiment must be able to record it (the lineage source of truth). A mutating
# barrier, but a benign platform-internal write (like remember/report), so it rides
# ALL tiers rather than being orchestrator-only.
_LINEAGE = {"record_run"}
# READ-ONLY benchmark-task catalog — task selection advice is open to everyone
# who can design/run an experiment (picking a task is still a human decision).
_BENCH = {"search_benchmarks"}
_REMEMBER = {"remember"}  # WRITE shared memory (ADR-014)
_ASK = {"ask_user"}  # block + ask the user a question
_MUTATE = {"write", "edit"}  # file-mutation: full write + targeted edit
_SHELL = {"bash", "run_background", "wait"}  # shell: run + background jobs
_WORKER = {"report", "request_project_access", "submit_ballot"}  # worker hand-off: verdict + join-project ask + review-panel ballot
# delegate to teammates. Orchestrator-only — workers don't sub-delegate.
_ORCHESTRATE = {"dispatch", "discuss", "continue_discussion", "vote"}
# research-stage hint (memory-injection bias). A coordination decision made at
# human-confirmed stage handoffs: orchestrator + solo builder, NOT group workers
# (same stance as _TEMPLATES_WRITE).
_STAGE = {"set_stage"}
# compute budget (spec 19.2). Freezing the ceiling is a coordination decision
# (orchestrator-only, paired with the batch contract after the G6 approval gate);
# reading status/ledger is read-only and also open to builders for cost reporting.
_BUDGET_WRITE = {"set_budget"}
_BUDGET_READ = {"get_budget"}
# venue template library (spec 02 / 08). Reading/matching templates is open to
# everyone (like the literature library). Writing/freezing a profile is a
# coordination decision (orchestrator + solo builder, paired with the T1 gate),
# NOT a group worker: the dispatched extractor produces profile files + reports,
# and the coordinator persists them via save_template after human approval.
_TEMPLATES_READ = {"search_templates", "get_template"}
_TEMPLATES_WRITE = {"save_template"}
# resolve merge conflicts. Manual user side-picking is retired, so conflicts are
# ALWAYS resolved by an agent: a GROUP routes to its orchestrator (the neutral
# arbiter holding the contract + every member's intent); a SOLO/DM agent resolves
# its OWN branch (no orchestrator exists). Group WORKERS still never self-resolve
# (judge-and-party) — their conflict goes to the orchestrator. So _RESOLVE lives on
# the orchestrator + solo builder tiers, and is subtracted from group_member.
_RESOLVE = {"resolve_conflict"}
# `present` (surface deliverables as a card) is available to direct/solo builders
# and orchestrators. Group members do not get it: they report files and the
# coordinator validates + presents the canonical main result.
_DELIVER = {"present"}
# Note: `report` is for WORKERS (the orchestrator CONSUMES verdicts, doesn't
# self-report). resolve_conflict: group orchestrator OR solo/DM self-resolve (not
# group workers — see _RESOLVE). The
# removed edit/apply_patch/revert/call_agent tools are gone for good — `write` is
# the single audited write path, and delegation is dispatch/discuss not a blocking call.

# ── Functional tiers (role names map onto these) ────────────────
_TIER_ORCHESTRATOR = (
    _RETRIEVE
    | _RECALL
    | _LITERATURE
    | _METRICS
    | _LINEAGE
    | _BENCH
    | _REMEMBER
    | _ASK
    | _MUTATE
    | _SHELL
    | _ORCHESTRATE
    | _STAGE
    | _RESOLVE
    | _BUDGET_WRITE
    | _BUDGET_READ
    | _TEMPLATES_READ
    | _TEMPLATES_WRITE
)
# Solo/DM builders DO resolve their own conflicts (no orchestrator exists, manual
# user side-picking is retired). Group WORKERS do NOT (judge-and-party) — their
# conflict escalates to the orchestrator; _RESOLVE is subtracted from group_member.
_TIER_BUILDER = (
    _RETRIEVE
    | _RECALL
    | _LITERATURE
    | _METRICS
    | _LINEAGE
    | _BENCH
    | _REMEMBER
    | _ASK
    | _MUTATE
    | _SHELL
    | _WORKER
    | _STAGE
    | _RESOLVE
    | _BUDGET_READ
    | _TEMPLATES_READ
    | _TEMPLATES_WRITE
)
_TIER_ORCHESTRATOR = _TIER_ORCHESTRATOR | _DELIVER
_TIER_BUILDER = _TIER_BUILDER | _DELIVER
_TIER_GROUP_MEMBER = _TIER_BUILDER - _DELIVER - _RESOLVE - _TEMPLATES_WRITE - _STAGE
ROLE_TOOLS: dict[str, set[str]] = {
    "orchestrator": _TIER_ORCHESTRATOR,
    "generalist": _TIER_BUILDER,
    "group_member": _TIER_GROUP_MEMBER,  # runtime-only: group workers report, coordinator presents
}


def tools_for_role(role: str | None, allow: set[str] | None = None) -> dict[str, _ToolBase]:
    """Return the filtered TOOL_REGISTRY subset visible to ``role``.

    Empty role → generalist (back-compat for agents created before the role
    field existed). UNKNOWN role → hard error. A typo in tool_role must be
    visible immediately; silently downgrading to a read-only role hides a broken
    configuration and makes agent failures hard to diagnose.

    ``allow`` is a legacy narrowing hook. When non-empty it can only NARROW the
    role's set (``role ∩ allow``); it never grants a tool the role doesn't have.
    """
    if not role:
        allowed = ROLE_TOOLS["generalist"]
    elif role in ROLE_TOOLS:
        allowed = ROLE_TOOLS[role]
    else:
        raise ValueError(f"unknown tool_role {role!r}; expected one of {sorted(ROLE_TOOLS)}")
    if allow:
        allowed = allowed & allow  # narrow only — never upgrade
    return {name: impl for name, impl in TOOL_REGISTRY.items() if name in allowed}
