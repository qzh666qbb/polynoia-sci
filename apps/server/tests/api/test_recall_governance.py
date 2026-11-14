"""U1 recall governance口径 tests (系统总体设计 §15.2, §36.2).

Proves the recall read path and the Context Composer share ONE authorization:
* the user-facing Inspector (no internal headers) resolves to the local human
  owner and sees the active board + full audit history;
* an agent recall (scoped internal callback headers) is authorized by conv
  membership — a member sees the active board, a NON-member with a valid token
  still sees nothing (membership is enforced by Policy, not just the token);
* the HTTP path works (FastAPI injects the optional Request).
"""

from __future__ import annotations

import httpx
import pytest
from starlette.requests import Request

from polynoia.api.conversations_routes import _recall_principal, get_conv_memory
from polynoia.api.execution import RUNTIME
from polynoia.domain.entities import Conversation, new_ulid
from polynoia.governance.principals import (
    DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID,
    agent_principal_id,
)
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'recall-governance.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


def _request(conv_id: str, actor: str) -> Request:
    token = RUNTIME.issue_internal_callback_capability(conv_id, actor)
    headers = {
        "x-polynoia-internal-token": token,
        "x-polynoia-conv-id": conv_id,
        "x-polynoia-agent-id": actor,
    }
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


async def _setup(conv_id: str) -> str:
    async with SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="recall governance",
                members=["you", "alice", "bob"],
                group=True,
                orchestrator_member_id="alice",
            ),
        )
        await storage_repo.add_conv_memory(
            db, conv_id=conv_id, author_agent_id="alice", kind="contract", content="ACTIVE-CONTRACT"
        )
        revoked = await storage_repo.add_conv_memory(
            db, conv_id=conv_id, author_agent_id="bob", kind="decision", content="REVOKED-FACT"
        )
        await storage_repo.revoke_conv_memory(db, conv_id=conv_id, memory_id=revoked)
        await db.commit()
    return conv_id


# ── Principal resolution ──────────────────────────────────────────────


def test_no_request_resolves_local_human(fresh_db) -> None:
    principal, purpose = _recall_principal(None, "conv1")
    assert principal.id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID
    assert purpose == "inspect"


def test_valid_agent_header_resolves_agent(fresh_db) -> None:
    principal, purpose = _recall_principal(_request("conv1", "alice"), "conv1")
    assert principal.id == agent_principal_id("alice")
    assert purpose == "work"


def test_conv_mismatch_falls_back_to_human(fresh_db) -> None:
    # A token scoped to conv1 presented for conv2 must not identify the agent.
    principal, _ = _recall_principal(_request("conv1", "alice"), "conv2")
    assert principal.id == DEFAULT_LOCAL_HUMAN_PRINCIPAL_ID


# ── Direct-call authorization口径 ─────────────────────────────────────


@pytest.mark.asyncio
async def test_human_inspector_sees_active_board(fresh_db) -> None:
    conv_id = await _setup(new_ulid())
    result = await get_conv_memory(conv_id)
    contents = [e["content"] for e in result["entries"]]
    assert "ACTIVE-CONTRACT" in contents
    assert "REVOKED-FACT" not in contents


@pytest.mark.asyncio
async def test_member_agent_recall_sees_active_board(fresh_db) -> None:
    conv_id = await _setup(new_ulid())
    result = await get_conv_memory(conv_id, request=_request(conv_id, "alice"))
    contents = [e["content"] for e in result["entries"]]
    assert "ACTIVE-CONTRACT" in contents
    assert "REVOKED-FACT" not in contents


@pytest.mark.asyncio
async def test_non_member_agent_recall_denied_even_with_valid_token(fresh_db) -> None:
    conv_id = await _setup(new_ulid())
    # eve has a valid scoped callback token but is NOT a conv member.
    result = await get_conv_memory(conv_id, request=_request(conv_id, "eve"))
    assert result["entries"] == []


@pytest.mark.asyncio
async def test_history_view_keeps_revoked_for_owner(fresh_db) -> None:
    conv_id = await _setup(new_ulid())
    history = await get_conv_memory(conv_id, include_inactive=True)
    statuses = {e["status"] for e in history["entries"]}
    assert "revoked" in statuses
    assert "active" in statuses


# ── HTTP path: FastAPI injects the optional Request ───────────────────


@pytest.mark.asyncio
async def test_http_recall_honors_agent_identity(fresh_db) -> None:
    from polynoia.main import app

    conv_id = await _setup(new_ulid())
    token = RUNTIME.issue_internal_callback_capability(conv_id, "alice")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Agent member recall via real HTTP → FastAPI injects Request → sees board.
        r = await client.get(
            f"/api/conversations/{conv_id}/memory",
            headers={
                "X-Polynoia-Internal-Token": token,
                "X-Polynoia-Conv-ID": conv_id,
                "X-Polynoia-Agent-ID": "alice",
            },
        )
        assert r.status_code == 200
        assert "ACTIVE-CONTRACT" in [e["content"] for e in r.json()["entries"]]
        # No headers → local human owner → still sees the active board.
        r2 = await client.get(f"/api/conversations/{conv_id}/memory")
        assert r2.status_code == 200
        assert "ACTIVE-CONTRACT" in [e["content"] for e in r2.json()["entries"]]