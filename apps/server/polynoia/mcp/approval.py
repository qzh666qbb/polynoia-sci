"""MCP-side preflight and single-use approval handshake.

Human waiting happens BEFORE execution locks/timeouts. Decisions are read from
FastAPI on every call, not from cached provider/session settings. A failed or
missing callback fails closed, including when the previous mode was full access.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from typing import Any

from polynoia.approval_policy import APPROVAL_TTL_SECONDS, arguments_digest
from polynoia.mcp.tools import ToolContext, _bash_safety_block, _callback_server


class ApprovalDeniedError(Exception):
    pass


def preflight(ctx: ToolContext, name: str, args: dict[str, Any]) -> None:
    """Existing hard restrictions apply even when user approval is disabled.

    Re-run immediately before consumption/execution because symlinks may have
    changed while waiting. This is still not an OS sandbox/TOCTOU guarantee.
    """
    if name in {"write", "edit"}:
        path = args.get("path")
        if not isinstance(path, str) or not path:
            raise ApprovalDeniedError("a non-empty file path is required")
        ctx._resolve(path)
    elif name in {"read", "grep", "glob"}:
        path = args.get("path", ".")
        if not isinstance(path, str):
            raise ApprovalDeniedError("file path must be a string")
        ctx._resolve_read(path)
    elif name == "check_metrics":
        for key in ("contract_path", "metrics_path"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ApprovalDeniedError(f"{key} must be a non-empty file path")
                ctx._resolve_read(value)
    elif name == "check_data_quality":
        for key in ("data_path", "expectations_path"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ApprovalDeniedError(f"{key} must be a non-empty file path")
                ctx._resolve_read(value)
    elif name == "infer_schema":
        for key in ("data_path", "baseline_schema_path"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ApprovalDeniedError(f"{key} must be a non-empty file path")
                ctx._resolve_read(value)
    elif name == "run_etl":
        value = args.get("data_path")
        if value is not None:
            if not isinstance(value, str) or not value:
                raise ApprovalDeniedError("data_path must be a non-empty file path")
            ctx._resolve_read(value)
    elif name == "check_figure":
        for key in ("figure_path", "sidecar_path"):
            value = args.get(key)
            if value is not None:
                if not isinstance(value, str) or not value:
                    raise ApprovalDeniedError(f"{key} must be a non-empty file path")
                ctx._resolve_read(value)
    elif name in {"bash", "run_background"}:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            raise ApprovalDeniedError("a non-empty shell command is required")
        if reason := _bash_safety_block(command):
            raise ApprovalDeniedError(f"host-unsafe command: {reason}")


class ToolApproval:
    def __init__(self, ctx: ToolContext, name: str, args: dict[str, Any]):
        self.ctx = ctx
        self.name = name
        self.args = args
        self.id = uuid.uuid4().hex
        self.digest = arguments_digest(name, args)
        self.base = f"/api/internal/conversations/{ctx.conv_id}/tool-approvals"
        self.created = False
        self.consumed = False

    async def _request(self, method: str, suffix: str = "", **kwargs) -> dict:
        result = await _callback_server(
            self.base + suffix, method=method, label="tool approval", **kwargs,
        )
        if not isinstance(result, dict) or result.get("kind") == "error":
            raise ApprovalDeniedError("approval service unavailable; tool was not executed")
        return result

    async def prepare(self) -> None:
        if not os.environ.get("POLYNOIA_INTERNAL_CALLBACK_TOKEN"):
            raise ApprovalDeniedError("approval callback identity is missing; tool was not executed")
        preflight(self.ctx, self.name, self.args)
        # Mark attempted creation before I/O: cancellation after the server
        # commits but before its response must still attempt to retire this id.
        self.created = True
        result = await self._request("POST", json={
            "id": self.id, "tool_name": self.name, "args": self.args,
        })
        self.ctx.append_audit("tool.approval", {
            "tool": self.name, "request_id": self.id, "args_hash": self.digest,
            "mode": result.get("mode"), "reason": result.get("reason"),
            "status": result.get("status"),
        })
        if result.get("id") != self.id:
            raise ApprovalDeniedError("approval response does not match this request")
        async with asyncio.timeout(APPROVAL_TTL_SECONDS):
            while result.get("status") == "pending":
                result = await self._request("GET", f"/{self.id}/wait", params={"timeout": 20})
                if result.get("id") != self.id:
                    raise ApprovalDeniedError("approval response does not match this request")
        if result.get("status") != "approved":
            raise ApprovalDeniedError(f"tool not approved ({result.get('status', 'unknown')}); do not retry without new user direction")

    async def consume(self) -> None:
        # A call is authorized for exactly the arguments the user reviewed.
        if arguments_digest(self.name, self.args) != self.digest:
            raise ApprovalDeniedError("tool arguments changed after approval")
        preflight(self.ctx, self.name, self.args)
        result = await self._request("POST", f"/{self.id}/consume", json={"args_hash": self.digest})
        if result.get("status") != "consumed" or result.get("id") != self.id:
            raise ApprovalDeniedError("approval could not be consumed; tool was not executed")
        self.consumed = True
        self.ctx.append_audit("tool.approval.consumed", {"tool": self.name, "request_id": self.id})

    async def cancel(self) -> None:
        if self.created and not self.consumed:
            # Best effort; persisted expiry and turn/restart cleanup are the
            # backstops when the callback service is unavailable.
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3):
                    await self._request("POST", f"/{self.id}/cancel")
