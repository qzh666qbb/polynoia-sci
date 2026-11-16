"""Conversation-wide MCP approval workflow (not a host security boundary).

The existing product has no global user authentication. Callback capabilities
scope agent requests; they are explicitly not accepted for user decisions. This
does NOT protect the public UI API from arbitrary host code/anonymous clients.
OS sandboxing and authenticated user sessions are a separate deployment concern.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import weakref
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update

from polynoia.api.execution import RUNTIME
from polynoia.approval_policy import (
    APPROVAL_TTL_SECONDS,
    ApprovalMode,
    arguments_digest,
    classify_tool,
)
from polynoia.skills import session_has_untrusted_bound_skill, untrusted_installed_names
from polynoia.storage.db import SessionLocal
from polynoia.storage.models import AgentRow, ConversationRow, ToolApprovalRow
from polynoia.storage.repo.tool_approvals import cancel_tool_approvals, expire_tool_approvals

router = APIRouter()
# Serializes prepare/mode-change/decision/consume within the supported single
# backend process; status transitions also use conditional database updates.
_locks: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


class ModeUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: ApprovalMode
    confirm_full_access: bool = False


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    tool_name: str = Field(min_length=1, max_length=64)
    args: dict[str, Any]


class ApprovalChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "reject"]


class ApprovalConsume(BaseModel):
    model_config = ConfigDict(extra="forbid")
    args_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def _actor(request: Request, conv_id: str) -> tuple[str, str]:
    token = request.headers.get("X-Polynoia-Internal-Token", "")
    agent_id = request.headers.get("X-Polynoia-Agent-ID", "")
    if request.headers.get("X-Polynoia-Conv-ID") != conv_id or not (
        RUNTIME.verify_internal_callback_capability(token, conv_id=conv_id, agent_id=agent_id)
    ):
        raise HTTPException(403, "invalid internal callback identity")
    return agent_id, hashlib.sha256(token.encode()).hexdigest()


def _user_action(request: Request) -> None:
    # Prevent accidental use of a controlled MCP identity on UI-only routes.
    # Not authentication: a host process can omit these headers (see module doc).
    if any(key in request.headers for key in (
        "X-Polynoia-Internal-Token", "X-Polynoia-Agent-ID", "X-Polynoia-Conv-ID",
    )):
        raise HTTPException(403, "tool callbacks cannot change modes or approve requests")


async def _conversation(session, conv_id: str, actor: str | None = None) -> ConversationRow:
    conv = await session.get(ConversationRow, conv_id)
    if conv is None:
        raise HTTPException(404, "conversation not found")
    if actor is not None and actor not in (conv.members or []):
        raise HTTPException(403, "agent is not a conversation member")
    return conv


async def _session_untrusted_skill(session, conv: ConversationRow) -> bool:
    """Conservative source-trust attribution (CogitoAgent P0-1): any untrusted
    skill bound among the conversation's member agents tightens the session.
    The fast path skips the DB when no untrusted skill is installed at all, so
    builtin/local-only setups see zero extra reads on the approval hot path."""
    if not conv.members or not untrusted_installed_names():
        return False
    rows = (await session.execute(
        select(AgentRow.skills).where(AgentRow.id.in_(conv.members))
    )).scalars().all()
    bound = [
        s.get("name")
        for skills in rows
        for s in (skills or [])
        if isinstance(s, dict) and s.get("name")
    ]
    return session_has_untrusted_bound_skill(bound)


def _view(row: ToolApprovalRow, *, include_args: bool = True) -> dict:
    return {
        "id": row.id, "conv_id": row.conv_id, "agent_id": row.agent_id,
        "tool_name": row.tool_name, "args": row.args_json if include_args else {},
        "mode": row.mode, "reason": row.reason, "status": row.status,
        "created_at": row.created_at.isoformat() + "Z",
        "expires_at": row.expires_at.isoformat() + "Z",
    }


async def _snapshot(session, conv: ConversationRow) -> dict:
    await expire_tool_approvals(session, conv.id)
    rows = (await session.execute(select(ToolApprovalRow).where(
        ToolApprovalRow.conv_id == conv.id, ToolApprovalRow.status == "pending",
    ).order_by(ToolApprovalRow.created_at))).scalars().all()
    return {"mode": conv.approval_mode, "sandbox": "workspace-only",
            "pending": [_view(row) for row in rows]}


async def _owned(session, request: Request, conv_id: str, approval_id: str) -> ToolApprovalRow:
    actor, capability_hash = _actor(request, conv_id)
    await _conversation(session, conv_id, actor)
    await expire_tool_approvals(session, conv_id)
    row = await session.get(ToolApprovalRow, approval_id)
    if row is None or row.conv_id != conv_id:
        raise HTTPException(404, "tool approval not found")
    if row.agent_id != actor or row.capability_hash != capability_hash:
        raise HTTPException(403, "tool approval belongs to another callback identity")
    return row


@router.get("/api/conversations/{conv_id}/tool-permissions")
async def get_tool_permissions(conv_id: str):
    async with SessionLocal() as session:
        result = await _snapshot(session, await _conversation(session, conv_id))
        await session.commit()
        return result


@router.patch("/api/conversations/{conv_id}/tool-permissions")
async def update_tool_permissions(conv_id: str, body: ModeUpdate, request: Request):
    _user_action(request)
    async with _lock(), SessionLocal() as session:
        conv = await _conversation(session, conv_id)
        if conv.approval_mode != body.mode:
            if body.mode == "full_access" and not body.confirm_full_access:
                raise HTTPException(400, "full access requires explicit confirmation")
            conv.approval_mode = body.mode
            # A mode switch never silently grants already-pending work. Cancel
            # even previously approved requests that have not begun execution.
            await cancel_tool_approvals(session, conv_id)
        result = await _snapshot(session, conv)
        await session.commit()
        return result


@router.post("/api/internal/conversations/{conv_id}/tool-approvals")
async def prepare_tool_approval(conv_id: str, body: ApprovalRequest, request: Request):
    actor, capability_hash = _actor(request, conv_id)
    try:
        digest = arguments_digest(body.tool_name, body.args)
        if len(json.dumps(body.args, ensure_ascii=False).encode()) > 12 * 1024 * 1024:
            raise HTTPException(413, "tool arguments too large for approval")
    except (TypeError, ValueError) as exc:
        raise HTTPException(400, "tool arguments must be finite JSON values") from exc
    async with _lock(), SessionLocal() as session:
        conv = await _conversation(session, conv_id, actor)
        await expire_tool_approvals(session, conv_id)
        row = await session.get(ToolApprovalRow, body.id)
        if row is not None:
            if (row.conv_id, row.agent_id, row.capability_hash, row.args_hash) != (
                conv_id, actor, capability_hash, digest,
            ):
                raise HTTPException(409, "approval id already bound to another request")
            # Retrying preparation never resurrects rejected/consumed requests.
        else:
            verdict = classify_tool(
                conv.approval_mode, body.tool_name, body.args,
                untrusted_skill_active=await _session_untrusted_skill(session, conv),
            )
            now = datetime.utcnow()
            row = ToolApprovalRow(
                id=body.id, conv_id=conv_id, agent_id=actor,
                capability_hash=capability_hash, tool_name=body.tool_name,
                args_hash=digest,
                # Keep reviewable originals only when a human must review them;
                # avoid duplicating every read result/file write in the database.
                args_json=body.args if verdict.ask else {}, mode=conv.approval_mode,
                reason=verdict.reason, status="pending" if verdict.ask else "approved",
                created_at=now, expires_at=now + timedelta(seconds=APPROVAL_TTL_SECONDS),
                decided_at=None if verdict.ask else now,
            )
            session.add(row)
        await session.commit()
        return _view(row, include_args=False)


@router.get("/api/internal/conversations/{conv_id}/tool-approvals/{approval_id}/wait")
async def wait_tool_approval(conv_id: str, approval_id: str, request: Request, timeout: float = 20):
    deadline = asyncio.get_running_loop().time() + min(max(timeout, 0), 25)
    while True:
        async with SessionLocal() as session:
            row = await _owned(session, request, conv_id, approval_id)
            result = _view(row, include_args=False)
            await session.commit()
        if result["status"] != "pending" or asyncio.get_running_loop().time() >= deadline:
            return result
        await asyncio.sleep(0.5)


@router.post("/api/conversations/{conv_id}/tool-approvals/{approval_id}/decide")
async def decide_tool_approval(
    conv_id: str, approval_id: str, body: ApprovalChoice, request: Request,
):
    _user_action(request)
    async with _lock(), SessionLocal() as session:
        await _conversation(session, conv_id)
        await expire_tool_approvals(session, conv_id)
        row = await session.get(ToolApprovalRow, approval_id)
        if row is None or row.conv_id != conv_id:
            raise HTTPException(404, "tool approval not found")
        await session.execute(update(ToolApprovalRow).where(
            ToolApprovalRow.id == approval_id, ToolApprovalRow.status == "pending",
        ).values(status="approved" if body.decision == "approve" else "rejected",
                 decided_at=datetime.utcnow()))
        await session.commit()
        await session.refresh(row)
        return _view(row)


@router.post("/api/internal/conversations/{conv_id}/tool-approvals/{approval_id}/consume")
async def consume_tool_approval(
    conv_id: str, approval_id: str, body: ApprovalConsume, request: Request,
):
    async with _lock(), SessionLocal() as session:
        row = await _owned(session, request, conv_id, approval_id)
        if row.args_hash != body.args_hash:
            raise HTTPException(409, "tool arguments changed after approval")
        result = await session.execute(update(ToolApprovalRow).where(
            ToolApprovalRow.id == approval_id,
            ToolApprovalRow.status == "approved",
            ToolApprovalRow.expires_at > datetime.utcnow(),
        ).values(status="consumed"))
        consumed = result.rowcount == 1
        await session.commit()
        if not consumed:
            raise HTTPException(409, "tool approval is not valid for execution")
        return {"status": "consumed", "id": approval_id}


@router.post("/api/internal/conversations/{conv_id}/tool-approvals/{approval_id}/cancel")
async def cancel_tool_approval(conv_id: str, approval_id: str, request: Request):
    async with _lock(), SessionLocal() as session:
        row = await _owned(session, request, conv_id, approval_id)
        await session.execute(update(ToolApprovalRow).where(
            ToolApprovalRow.id == approval_id,
            ToolApprovalRow.status.in_(("pending", "approved")),
        ).values(status="cancelled", decided_at=datetime.utcnow()))
        await session.commit()
        await session.refresh(row)
        return {"id": approval_id, "status": row.status}
