"""HTTP regressions for the MCP approval workflow, not login or OS isolation.

Every test owns a tmp SQLite engine and a real, independently keyed runtime.
Do not reuse the global-engine/drop_all fixtures from other API test modules.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from polynoia.api import tool_permissions as api
from polynoia.api.execution import ConversationRuntime
from polynoia.domain.entities import Conversation
from polynoia.storage.db import Base
from polynoia.storage.models import ConversationRow, ToolApprovalRow
from polynoia.storage.repo import conversations as conversation_repo
from polynoia.storage.repo import tool_approvals as approval_repo

CONV = "approval-conv-a"
OTHER_CONV = "approval-conv-b"
ACTOR = "alice"
OTHER_ACTOR = "bob"
TOKEN_HEADER = "X-Polynoia-Internal-Token"
ACTOR_HEADER = "X-Polynoia-Agent-ID"
CONV_HEADER = "X-Polynoia-Conv-ID"
WRITE_ARGS = {"path": "src/example.txt", "content": "待审批内容"}
# Mirrors apps/web/src/lib/api.ts: ToolApproval / ToolPermissionsSnapshot.
APPROVAL_FIELDS = {
    "id", "conv_id", "agent_id", "tool_name", "args", "mode", "reason",
    "status", "created_at", "expires_at",
}
STATUSES = {"pending", "approved", "rejected", "expired", "cancelled", "consumed"}


def permissions_url(conv: str = CONV) -> str:
    return f"/api/conversations/{conv}/tool-permissions"


def internal_url(conv: str = CONV, suffix: str = "") -> str:
    return f"/api/internal/conversations/{conv}/tool-approvals{suffix}"


def decision_url(approval_id: str, conv: str = CONV) -> str:
    return f"/api/conversations/{conv}/tool-approvals/{approval_id}/decide"


def request_body(tool: str = "write", args: dict | None = None) -> dict:
    return {"id": uuid4().hex, "tool_name": tool, "args": WRITE_ARGS if args is None else args}


def digest(body: dict) -> str:
    # Independent wire-format oracle: include BOTH the tool name and arguments.
    payload = json.dumps(
        {"tool": body["tool_name"], "args": body["args"]},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def ok(response: Response, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json()


def assert_approval(view: dict, body: dict, *, status: str, mode: str,
                    args: dict, conv: str = CONV, actor: str = ACTOR) -> None:
    assert set(view) == APPROVAL_FIELDS
    assert view["id"] == body["id"]
    assert view["conv_id"] == conv
    assert view["agent_id"] == actor
    assert view["tool_name"] == body["tool_name"]
    assert view["status"] == status and status in STATUSES
    assert view["mode"] == mode
    assert view["args"] == args
    assert isinstance(view["reason"], str) and view["reason"]
    for key in ("created_at", "expires_at"):
        assert view[key].endswith("Z")
        assert datetime.fromisoformat(view[key]).utcoffset() == timedelta(0)
    assert (datetime.fromisoformat(view["expires_at"])
            - datetime.fromisoformat(view["created_at"])) == timedelta(minutes=10)


@dataclass
class ApprovalAPI:
    client: AsyncClient
    sessions: async_sessionmaker[AsyncSession]
    runtime: ConversationRuntime
    app: FastAPI

    def headers(self, conv: str = CONV, actor: str = ACTOR) -> dict[str, str]:
        return {
            TOKEN_HEADER: self.runtime.issue_internal_callback_capability(conv, actor),
            CONV_HEADER: conv,
            ACTOR_HEADER: actor,
        }

    async def mode(self, mode: str, conv: str = CONV) -> dict:
        return ok(await self.client.patch(
            permissions_url(conv), json={"mode": mode, "confirm_full_access": mode == "full_access"},
        ))

    async def prepare(self, body: dict, conv: str = CONV, actor: str = ACTOR) -> dict:
        return ok(await self.client.post(internal_url(conv), json=body,
                                         headers=self.headers(conv, actor)))

    async def wait(self, body: dict, conv: str = CONV, actor: str = ACTOR) -> dict:
        return ok(await self.client.get(
            internal_url(conv, f"/{body['id']}/wait"), params={"timeout": 0},
            headers=self.headers(conv, actor),
        ))

    async def decide(self, body: dict, decision: str = "approve", conv: str = CONV) -> dict:
        return ok(await self.client.post(decision_url(body["id"], conv), json={"decision": decision}))

    async def consume(self, body: dict, conv: str = CONV, status: int = 200) -> dict:
        return ok(await self.client.post(
            internal_url(conv, f"/{body['id']}/consume"), json={"args_hash": digest(body)},
            headers=self.headers(conv),
        ), status)

    async def cancel(self, body: dict, conv: str = CONV) -> dict:
        return ok(await self.client.post(
            internal_url(conv, f"/{body['id']}/cancel"), headers=self.headers(conv),
        ))

    async def row(self, body: dict) -> ToolApprovalRow:
        async with self.sessions() as session:
            row = await session.get(ToolApprovalRow, body["id"])
            assert row is not None
            return row


@pytest.fixture
async def approval_db(tmp_path, monkeypatch):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tool-permissions.sqlite'}")

    @event.listens_for(engine.sync_engine, "connect")
    def foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(api, "SessionLocal", sessions)
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with sessions() as session:
            session.add_all([
                ConversationRow(id=CONV, title="Approval A", members=[ACTOR, OTHER_ACTOR],
                                merge_mode="manual"),
                ConversationRow(id=OTHER_CONV, title="Approval B", members=[ACTOR, OTHER_ACTOR]),
            ])
            await session.commit()
        yield engine, sessions
    finally:
        await engine.dispose()


@pytest.fixture
async def approval_api(approval_db, monkeypatch):
    _, sessions = approval_db
    runtime = ConversationRuntime()
    # Use the real issuer/verifier, but never mutate the shared process runtime.
    monkeypatch.setattr(api, "RUNTIME", runtime)
    app = FastAPI()
    app.include_router(api.router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://approval.test") as client:
        yield ApprovalAPI(client, sessions, runtime, app)


@pytest.fixture
def clock(monkeypatch):
    class Clock(datetime):
        now_value = datetime(2026, 1, 2, 3, 4, 5)

        @classmethod
        def utcnow(cls):
            return cls.now_value

        @classmethod
        def advance(cls, **kwargs):
            cls.now_value += timedelta(**kwargs)

    monkeypatch.setattr(api, "datetime", Clock)
    monkeypatch.setattr(approval_repo, "datetime", Clock)
    return Clock


async def in_state(h: ApprovalAPI, status: str, conv: str = CONV) -> dict:
    """Create through HTTP; only expiry setup adjusts the isolated DB clock."""
    await h.mode("manual", conv)
    body = request_body()
    assert (await h.prepare(body, conv))["status"] == "pending"
    if status in {"approved", "consumed"}:
        await h.decide(body, conv=conv)
    if status == "consumed":
        await h.consume(body, conv)
    elif status == "rejected":
        await h.decide(body, "reject", conv)
    elif status == "cancelled":
        await h.cancel(body, conv)
    elif status == "expired":
        async with h.sessions() as session:
            row = await session.get(ToolApprovalRow, body["id"])
            row.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
            await session.commit()
    assert (await h.wait(body, conv))["status"] == status
    return body


async def test_get_defaults_to_auto_independently_of_legacy_merge_mode(approval_api):
    h = approval_api
    assert ok(await h.client.get(permissions_url())) == {
        "mode": "auto", "sandbox": "workspace-only", "pending": [],
    }
    async with h.sessions() as session:
        row = await session.get(ConversationRow, CONV)
        assert row.approval_mode == "auto"
        assert row.merge_mode == "manual"
    assert Conversation(title="new conversation", merge_mode="manual").approval_mode == "auto"


@pytest.mark.parametrize("mode", ["manual", "auto", "full_access"])
async def test_patch_persists_frontend_snapshot_without_changing_merge_mode(approval_api, mode):
    h = approval_api
    expected = {"mode": mode, "sandbox": "workspace-only", "pending": []}
    assert await h.mode(mode) == expected
    assert ok(await h.client.get(permissions_url())) == expected
    async with h.sessions() as session:
        conv = await conversation_repo.get_conversation(session, CONV)
        assert conv.approval_mode == mode
        assert conv.model_dump(mode="json")["approval_mode"] == mode
        assert conv.merge_mode == "manual"
    assert ok(await h.client.get(permissions_url(OTHER_CONV)))["mode"] == "auto"


async def test_full_access_requires_explicit_confirmation_and_leaves_pending_intact(approval_api):
    h = approval_api
    body = await in_state(h, "pending")
    before = await h.wait(body)
    for update in ({"mode": "full_access"}, {"mode": "full_access", "confirm_full_access": False}):
        response = await h.client.patch(permissions_url(), json=update)
        assert ok(response, 400)["detail"] == "full access requires explicit confirmation"
        assert await h.wait(body) == before
        assert ok(await h.client.get(permissions_url()))["mode"] == "manual"
    assert (await h.mode("full_access"))["mode"] == "full_access"
    assert (await h.wait(body))["status"] == "cancelled"


@pytest.mark.parametrize("body", [
    {}, {"mode": "invalid"}, {"mode": "AUTO"}, {"mode": None}, {"mode": 1},
    {"mode": "auto", "approval_mode": "full_access"},
    {"mode": "auto", "confirm_full_access": "not-a-boolean"},
])
async def test_invalid_mode_requests_are_422_and_do_not_mutate(approval_api, body):
    h = approval_api
    ok(await h.client.patch(permissions_url(), json=body), 422)
    assert ok(await h.client.get(permissions_url()))["mode"] == "auto"


@pytest.mark.parametrize("header", [TOKEN_HEADER, ACTOR_HEADER, CONV_HEADER, "all"])
@pytest.mark.parametrize("empty", [False, True])
async def test_callback_headers_cannot_approve_reject_or_change_mode(approval_api, header, empty):
    h = approval_api
    body = await in_state(h, "pending")
    headers = h.headers() if header == "all" else {header: h.headers()[header]}
    if empty:
        headers = dict.fromkeys(headers, "")
    ok(await h.client.patch(permissions_url(), headers=headers,
                            json={"mode": "full_access", "confirm_full_access": True}), 403)
    for decision in ("approve", "reject"):
        response = await h.client.post(decision_url(body["id"]), headers=headers,
                                       json={"decision": decision})
        assert "callbacks" in ok(response, 403)["detail"]
    assert (await h.wait(body))["status"] == "pending"
    assert ok(await h.client.get(permissions_url()))["mode"] == "manual"


async def internal_response(h, operation, body, *, conv=CONV, headers=None):
    if operation == "prepare":
        return await h.client.post(internal_url(conv), headers=headers, json=body)
    suffix = f"/{body['id']}/{operation}"
    if operation == "wait":
        return await h.client.get(internal_url(conv, suffix), headers=headers, params={"timeout": 0})
    kwargs = {"json": {"args_hash": digest(body)}} if operation == "consume" else {}
    return await h.client.post(internal_url(conv, suffix), headers=headers, **kwargs)


@pytest.mark.parametrize("case", [
    "none", "forged", "missing-token", "missing-agent", "missing-conv", "empty-token",
    "spoof-agent", "spoof-conv", "foreign-runtime", "root-secret",
])
async def test_every_internal_route_requires_a_real_scoped_capability(approval_api, case):
    h = approval_api
    body = await in_state(h, "approved")
    headers = h.headers()
    if case == "none":
        headers = {}
    elif case == "forged":
        headers[TOKEN_HEADER] = "f" * 64
    elif case.startswith("missing-"):
        headers.pop({"missing-token": TOKEN_HEADER, "missing-agent": ACTOR_HEADER,
                     "missing-conv": CONV_HEADER}[case])
    elif case == "empty-token":
        headers[TOKEN_HEADER] = ""
    elif case == "spoof-agent":
        headers[ACTOR_HEADER] = OTHER_ACTOR
    elif case == "spoof-conv":
        headers[CONV_HEADER] = OTHER_CONV
    elif case == "foreign-runtime":
        headers[TOKEN_HEADER] = ConversationRuntime().issue_internal_callback_capability(CONV, ACTOR)
    elif case == "root-secret":
        headers[TOKEN_HEADER] = h.runtime.internal_callback_secret.hex()
    for operation in ("prepare", "wait", "consume", "cancel"):
        response = await internal_response(h, operation, body, headers=headers)
        assert ok(response, 403)["detail"] == "invalid internal callback identity"
    assert (await h.wait(body))["status"] == "approved"


async def test_internal_conversation_and_membership_validation(approval_api):
    h = approval_api
    body = await in_state(h, "approved")
    for operation in ("prepare", "wait", "consume", "cancel"):
        missing = "nonexistent-conv"
        response = await internal_response(h, operation, body, conv=missing, headers=h.headers(missing))
        assert ok(response, 404)["detail"] == "conversation not found"
        response = await internal_response(h, operation, body, headers=h.headers(actor="outsider"))
        assert ok(response, 403)["detail"] == "agent is not a conversation member"
    # A formerly valid capability is not sufficient once membership is removed.
    async with h.sessions() as session:
        conv = await session.get(ConversationRow, CONV)
        conv.members = [OTHER_ACTOR]
        await session.commit()
    for operation in ("prepare", "wait", "consume", "cancel"):
        response = await internal_response(h, operation, body, headers=h.headers())
        assert ok(response, 403)["detail"] == "agent is not a conversation member"
    assert (await h.row(body)).status == "approved"


async def test_missing_user_resources_and_approval_ids_return_404(approval_api):
    h = approval_api
    body = request_body()
    missing = "nonexistent-conv"
    ok(await h.client.get(permissions_url(missing)), 404)
    ok(await h.client.patch(permissions_url(missing), json={"mode": "manual"}), 404)
    for conv in (CONV, missing):
        ok(await h.client.post(decision_url(body["id"], conv), json={"decision": "approve"}), 404)
    for operation in ("wait", "consume", "cancel"):
        ok(await internal_response(h, operation, body, headers=h.headers()), 404)


@pytest.mark.parametrize("mode", ["manual", "auto", "full_access"])
@pytest.mark.parametrize("tool,args,reason,manual,auto", [
    pytest.param("write", WRITE_ARGS, "workspace_edit", "pending", "approved", id="write"),
    pytest.param("bash", {"command": "python -c 'print(1)'"}, "shell_command",
                 "pending", "pending", id="bash"),
    pytest.param("bash", {"command": "pwd"}, "shell_command", "pending", "approved", id="pwd"),
    pytest.param("read", {"path": "src/example.txt"}, "read_only", "approved", "approved", id="read"),
    pytest.param(
        "check_metrics",
        {"contract_path": "baselines/b1/metric_contract.json", "metrics": {"accuracy": 0.9}},
        "read_only", "approved", "approved", id="check_metrics",
    ),
    pytest.param(
        "check_data_quality",
        {"data_path": "uploads/data.csv", "expectations": {"columns": [{"column": "x", "required": True}]}},
        "read_only", "approved", "approved", id="check_data_quality",
    ),
    pytest.param(
        "search_benchmarks",
        {"query": "text classification", "max_hours": 2},
        "read_only", "approved", "approved", id="search_benchmarks",
    ),
    pytest.param(
        "record_run",
        {"run_id": "R-1", "source": "experiment", "label": "train", "metrics": {"acc": 0.9}},
        "collaboration", "approved", "approved", id="record_run",
    ),
])
async def test_three_mode_matrix_through_prepare_wait_consume(
    approval_api, mode, tool, args, reason, manual, auto,
):
    h = approval_api
    await h.mode(mode)
    body = request_body(tool, args)
    status = {"manual": manual, "auto": auto, "full_access": "approved"}[mode]
    prepared = await h.prepare(body)
    assert_approval(prepared, body, status=status, mode=mode, args={})
    assert prepared["reason"] == ("unrestricted" if mode == "full_access" else reason)
    assert await h.wait(body) == prepared
    snapshot = ok(await h.client.get(permissions_url()))
    assert set(snapshot) == {"mode", "sandbox", "pending"}
    assert snapshot["mode"] == mode and snapshot["sandbox"] == "workspace-only"
    row = await h.row(body)
    assert row.args_hash == digest(body)
    assert row.capability_hash == hashlib.sha256(h.headers()[TOKEN_HEADER].encode()).hexdigest()
    assert row.args_json == (args if status == "pending" else {})
    if status == "pending":
        assert len(snapshot["pending"]) == 1
        assert_approval(snapshot["pending"][0], body, status=status, mode=mode, args=args)
        await h.consume(body, status=409)
        assert (await h.row(body)).status == "pending"
        decided = await h.decide(body)
        assert_approval(decided, body, status="approved", mode=mode, args=args)
        assert (await h.wait(body))["status"] == "approved"
    else:
        assert snapshot["pending"] == []
    assert await h.consume(body) == {"status": "consumed", "id": body["id"]}
    await h.consume(body, status=409)
    assert (await h.wait(body))["status"] == "consumed"
    assert ok(await h.client.get(permissions_url()))["pending"] == []


@pytest.mark.parametrize("tool,args,reason", [
    ("read", {"path": ".env.local"}, "sensitive_path"),
    ("check_metrics", {"contract_path": ".env.local", "metrics": {"accuracy": 0.9}}, "sensitive_path"),
    ("check_data_quality", {"data_path": ".env.local"}, "sensitive_path"),
    (
        "check_metrics",
        {"contract_path": "contract.json", "metrics_path": "secrets/id_rsa"},
        "sensitive_path",
    ),
    (
        "search_benchmarks",
        {"id": "tabular.iris", "verify_path": ".env.local"},
        "sensitive_path",
    ),
    ("write", {"path": "AGENTS.md", "content": "instructions"}, "sensitive_path"),
    ("unrecognized_tool", {}, "unknown_tool"),
])
async def test_auto_conservatively_queues_sensitive_and_unknown_tools(approval_api, tool, args, reason):
    prepared = await approval_api.prepare(request_body(tool, args))
    assert prepared["status"] == "pending"
    assert prepared["reason"] == reason


async def test_snapshot_includes_all_members_in_order_but_only_current_conversation_pending(
    approval_api, clock,
):
    h = approval_api
    await h.mode("manual")
    await h.mode("manual", OTHER_CONV)
    first, second, approved, foreign = (request_body() for _ in range(4))
    await h.prepare(first, actor=OTHER_ACTOR)
    clock.advance(seconds=1)
    await h.prepare(second)
    await h.prepare(approved)
    await h.decide(approved)
    await h.prepare(foreign, OTHER_CONV)
    snapshot = ok(await h.client.get(permissions_url()))
    assert [row["id"] for row in snapshot["pending"]] == [first["id"], second["id"]]
    for view, body, actor in zip(snapshot["pending"], [first, second], [OTHER_ACTOR, ACTOR], strict=True):
        assert_approval(view, body, status="pending", mode="manual", args=body["args"], actor=actor)
    assert [row["id"] for row in ok(await h.client.get(permissions_url(OTHER_CONV)))["pending"]] == [foreign["id"]]


@pytest.mark.parametrize("decision,status,opposite", [
    ("approve", "approved", "reject"), ("reject", "rejected", "approve"),
])
async def test_decisions_are_idempotent_and_first_decision_wins(approval_api, clock, decision, status, opposite):
    h = approval_api
    body = await in_state(h, "pending")
    first = await h.decide(body, decision)
    assert first["status"] == status
    decided_at = (await h.row(body)).decided_at
    clock.advance(seconds=1)
    assert await h.decide(body, decision) == first
    assert await h.decide(body, opposite) == first
    assert (await h.row(body)).decided_at == decided_at
    if status == "rejected":
        await h.consume(body, status=409)
    else:
        await h.consume(body)


async def test_concurrent_approve_reject_has_one_winning_transition(approval_api):
    h = approval_api
    body = await in_state(h, "pending")
    responses = await asyncio.gather(*[
        h.client.post(decision_url(body["id"]), json={"decision": decision})
        for decision in ["approve", "reject"] * 6
    ])
    views = [ok(response) for response in responses]
    winner = views[0]["status"]
    assert winner in {"approved", "rejected"}
    assert all(view == views[0] for view in views)
    assert (await h.row(body)).status == winner
    await h.consume(body, status=200 if winner == "approved" else 409)


async def test_concurrent_consumption_executes_at_most_once(approval_api):
    h = approval_api
    body = await in_state(h, "approved")
    responses = await asyncio.gather(*[
        internal_response(h, "consume", body, headers=h.headers()) for _ in range(8)
    ])
    assert sorted(response.status_code for response in responses) == [200] + [409] * 7
    assert (await h.wait(body))["status"] == "consumed"


async def test_concurrent_preparation_of_same_id_creates_one_request(approval_api):
    h = approval_api
    await h.mode("manual")
    body = request_body()
    prepared = await asyncio.gather(*[h.prepare(body) for _ in range(8)])
    assert all(view == prepared[0] for view in prepared)
    async with h.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ToolApprovalRow)) == 1


async def test_wait_long_poll_observes_a_concurrent_human_decision(approval_api, monkeypatch):
    h = approval_api
    body = await in_state(h, "pending")
    polled = asyncio.Event()
    original = api._owned

    async def observed(*args, **kwargs):
        row = await original(*args, **kwargs)
        polled.set()
        return row

    monkeypatch.setattr(api, "_owned", observed)
    waiter = asyncio.create_task(h.client.get(
        internal_url(suffix=f"/{body['id']}/wait"), params={"timeout": 2}, headers=h.headers(),
    ))
    try:
        await asyncio.wait_for(polled.wait(), timeout=2)
        assert not waiter.done()
        await h.decide(body)
        response = await asyncio.wait_for(waiter, timeout=3)
        assert ok(response)["status"] == "approved"
    finally:
        if not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


async def test_arguments_and_tool_are_immutable_but_json_key_order_is_not(approval_api):
    h = approval_api
    await h.mode("manual")
    body = request_body(args={"path": "src/测试.txt", "content": "原文", "options": {"b": 2, "a": [1, True, None]}})
    prepared = await h.prepare(body)
    reordered = {**body, "args": {"options": {"a": [1, True, None], "b": 2},
                                   "content": "原文", "path": "src/测试.txt"}}
    assert await h.prepare(reordered) == prepared
    await h.decide(body)
    for changed in (
        {**body, "args": {**body["args"], "content": "replacement"}},
        {**body, "tool_name": "read"},
        {**body, "args": {**body["args"], "path": "src/different.txt"}},
    ):
        response = await h.client.post(internal_url(), json=changed, headers=h.headers())
        assert ok(response, 409)["detail"] == "approval id already bound to another request"
        response = await h.client.post(internal_url(suffix=f"/{body['id']}/consume"),
                                       json={"args_hash": digest(changed)}, headers=h.headers())
        assert ok(response, 409)["detail"] == "tool arguments changed after approval"
    row = await h.row(body)
    assert row.args_json == body["args"] and row.args_hash == digest(body)
    assert row.status == "approved"
    await h.consume(reordered)
    await h.consume(body, status=409)


@pytest.mark.parametrize("initial,target", [
    ("manual", "auto"), ("manual", "full_access"),
    ("auto", "manual"), ("auto", "full_access"),
    ("full_access", "manual"), ("full_access", "auto"),
])
async def test_mode_switch_cancels_all_unconsumed_requests_but_not_other_conversations(
    approval_api, initial, target,
):
    h = approval_api
    rejected = await in_state(h, "rejected")
    consumed = await in_state(h, "consumed")
    await h.mode(initial)
    sensitive = request_body("read", {"path": ".env"})
    approved = request_body("read", {"path": "README.txt"})
    await h.prepare(sensitive, actor=OTHER_ACTOR)
    await h.prepare(approved)
    foreign = await in_state(h, "pending", OTHER_CONV)
    assert (await h.wait(sensitive, actor=OTHER_ACTOR))["status"] == (
        "approved" if initial == "full_access" else "pending"
    )
    assert await h.mode(target) == {"mode": target, "sandbox": "workspace-only", "pending": []}
    for body, actor in ((sensitive, OTHER_ACTOR), (approved, ACTOR)):
        view = await h.wait(body, actor=actor)
        assert view["status"] == "cancelled" and view["mode"] == initial
        assert await h.prepare(body, actor=actor) == view
        response = await internal_response(h, "consume", body, headers=h.headers(actor=actor))
        ok(response, 409)
    assert (await h.wait(rejected))["status"] == "rejected"
    assert (await h.wait(consumed))["status"] == "consumed"
    assert (await h.wait(foreign, OTHER_CONV))["status"] == "pending"


@pytest.mark.parametrize("mode", ["manual", "auto", "full_access"])
async def test_patching_same_mode_does_not_cancel_or_reset_requests(approval_api, mode):
    h = approval_api
    await h.mode(mode)
    bodies = [request_body("read", {"path": path}) for path in (".env", "src/file.txt")]
    before = [await h.prepare(body) for body in bodies]
    await h.mode(mode)
    assert [await h.wait(body) for body in bodies] == before


@pytest.mark.parametrize("status", ["pending", "approved"])
@pytest.mark.parametrize("trigger", ["wait", "snapshot", "decide", "consume", "prepare"])
async def test_ten_minute_expiry_boundary_is_persisted_and_cannot_be_approved_or_consumed(
    approval_api, clock, status, trigger,
):
    h = approval_api
    body = await in_state(h, status)
    prepared = await h.wait(body)
    assert_approval(prepared, body, status=status, mode="manual", args={})
    clock.advance(seconds=599, microseconds=999999)
    assert (await h.wait(body))["status"] == status
    clock.advance(microseconds=1)
    if trigger == "snapshot":
        assert ok(await h.client.get(permissions_url()))["pending"] == []
    elif trigger == "decide":
        assert (await h.decide(body))["status"] == "expired"
    elif trigger == "consume":
        await h.consume(body, status=409)
    elif trigger == "prepare":
        assert (await h.prepare(body))["status"] == "expired"
    else:
        assert (await h.wait(body))["status"] == "expired"
    # Read storage before another API call can lazily expire the row.
    assert (await h.row(body)).status == "expired"
    for decision in ("approve", "reject"):
        assert (await h.decide(body, decision))["status"] == "expired"
    await h.consume(body, status=409)
    retried = await h.prepare(body)
    assert retried["status"] == "expired"
    assert retried["created_at"] == prepared["created_at"]
    assert retried["expires_at"] == prepared["expires_at"]


@pytest.mark.parametrize("status", ["pending", "approved"])
async def test_cancel_is_idempotent_and_blocks_decisions_and_execution(approval_api, status):
    h = approval_api
    body = await in_state(h, status)
    expected = {"id": body["id"], "status": "cancelled"}
    assert await h.cancel(body) == expected
    decided_at = (await h.row(body)).decided_at
    assert await h.cancel(body) == expected
    assert (await h.row(body)).decided_at == decided_at
    for decision in ("approve", "reject"):
        assert (await h.decide(body, decision))["status"] == "cancelled"
    await h.consume(body, status=409)
    assert ok(await h.client.get(permissions_url()))["pending"] == []


@pytest.mark.parametrize("status", ["rejected", "expired", "consumed"])
async def test_cancel_terminal_request_reports_its_actual_persisted_status(approval_api, status):
    h = approval_api
    body = await in_state(h, status)
    response = await h.cancel(body)
    # A late/best-effort cancellation must not claim that execution was cancelled
    # if the request already reached an immutable terminal state.
    assert (await h.row(body)).status == status
    assert response == {"id": body["id"], "status": status}


@pytest.mark.parametrize("status", sorted(STATUSES))
async def test_identical_request_id_retry_never_resurrects_or_extends_lifetime(approval_api, status):
    h = approval_api
    body = await in_state(h, status)
    before = await h.wait(body)
    row = await h.row(body)
    for _ in range(2):
        assert await h.prepare(body) == before
    after = await h.row(body)
    assert (after.created_at, after.expires_at, after.decided_at) == (
        row.created_at, row.expires_at, row.decided_at,
    )
    assert after.status == status
    async with h.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ToolApprovalRow)) == 1
    if status in {"rejected", "expired", "cancelled", "consumed"}:
        await h.consume(body, status=409)


@pytest.mark.parametrize("case", ["other-agent", "other-conversation", "spoof-conversation"])
async def test_callback_ownership_prevents_cross_agent_and_cross_conversation_access(approval_api, case):
    h = approval_api
    body = await in_state(h, "approved")
    conv = OTHER_CONV if case != "other-agent" else CONV
    headers = h.headers(conv, OTHER_ACTOR if case == "other-agent" else ACTOR)
    if case == "spoof-conversation":
        headers[TOKEN_HEADER] = h.headers()[TOKEN_HEADER]
    expected = 404 if case == "other-conversation" else 403
    for operation in ("wait", "consume", "cancel"):
        ok(await internal_response(h, operation, body, conv=conv, headers=headers), expected)
    ok(await internal_response(h, "prepare", body, conv=conv, headers=headers),
       403 if case == "spoof-conversation" else 409)
    # UI decisions must also honor the conversation in the URL.
    ok(await h.client.post(decision_url(body["id"], OTHER_CONV), json={"decision": "reject"}), 404)
    assert ok(await h.client.get(permissions_url(OTHER_CONV)))["pending"] == []
    assert (await h.wait(body))["status"] == "approved"
    await h.consume(body)


async def test_approval_is_bound_to_capability_not_just_conversation_and_agent(approval_api, monkeypatch):
    h = approval_api
    body = await in_state(h, "approved")
    old_headers = h.headers()
    new_runtime = ConversationRuntime()
    monkeypatch.setattr(api, "RUNTIME", new_runtime)
    new_headers = {**old_headers, TOKEN_HEADER: new_runtime.issue_internal_callback_capability(CONV, ACTOR)}
    for operation in ("prepare", "wait", "consume", "cancel"):
        ok(await internal_response(h, operation, body, headers=old_headers), 403)
        response = await internal_response(h, operation, body, headers=new_headers)
        ok(response, 409 if operation == "prepare" else 403)
    assert (await h.row(body)).status == "approved"


@pytest.mark.parametrize("patch", [
    {"id": "short"}, {"id": "x" * 65}, {"id": "invalid/slash/identifier"},
    {"tool_name": ""}, {"tool_name": "x" * 65}, {"args": []},
    {"mode": "full_access"}, {"agent_id": OTHER_ACTOR}, {"status": "approved"},
])
async def test_prepare_validates_http_payload_and_forbids_privilege_fields(approval_api, patch):
    h = approval_api
    ok(await h.client.post(internal_url(), headers=h.headers(), json={**request_body(), **patch}), 422)
    async with h.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ToolApprovalRow)) == 0


async def test_decision_and_consume_body_validation_does_not_mutate(approval_api):
    h = approval_api
    body = await in_state(h, "pending")
    for payload in ({}, {"decision": "allow"}, {"decision": "approve", "args": {}}):
        ok(await h.client.post(decision_url(body["id"]), json=payload), 422)
    assert (await h.wait(body))["status"] == "pending"
    await h.decide(body)
    for payload in ({}, {"args_hash": "a" * 63}, {"args_hash": "A" * 64},
                    {"args_hash": digest(body), "args": body["args"]}):
        ok(await h.client.post(internal_url(suffix=f"/{body['id']}/consume"),
                               headers=h.headers(), json=payload), 422)
    assert (await h.wait(body))["status"] == "approved"


async def test_startup_lifespan_reaps_only_pending_and_approved_idempotently(approval_api, monkeypatch):
    # Exercise the actual startup hook, but never seed/dispose the global DB or
    # suspend real adapters. All reapers receive this test's independent session.
    from polynoia import main
    from polynoia.adapters import pool

    h = approval_api
    bodies = {}
    for conv in (CONV, OTHER_CONV):
        for status in sorted(STATUSES):
            bodies[conv, status] = await in_state(h, status, conv)
    before = {key: await h.row(body) for key, body in bodies.items()}
    monkeypatch.setattr(main, "SessionLocal", h.sessions)
    monkeypatch.setattr(main, "bootstrap_db", AsyncMock())
    monkeypatch.setattr(main, "dispose_engine", AsyncMock())
    adapter_pool = AsyncMock()
    monkeypatch.setattr(pool, "get_pool", lambda: adapter_pool)
    for _ in range(2):
        async with main.lifespan(h.app):
            for (conv, status), body in bodies.items():
                expected = "cancelled" if status in {"pending", "approved"} else status
                assert (await h.wait(body, conv))["status"] == expected
                assert (await h.prepare(body, conv))["status"] == expected
                await h.consume(body, conv, status=409)
                if status not in {"pending", "approved"}:
                    assert (await h.row(body)).decided_at == before[conv, status].decided_at
    assert adapter_pool.suspend_all.await_count == 2


@pytest.mark.parametrize("mode", ["auto", "manual", "full_access"])
async def test_domain_storage_roundtrip_preserves_independent_approval_mode(approval_api, mode):
    h = approval_api
    conv = Conversation(title="Roundtrip", members=[ACTOR], merge_mode="manual", approval_mode=mode)
    async with h.sessions() as session:
        await conversation_repo.create_conversation(session, conv)
        await session.commit()
    async with h.sessions() as session:
        loaded = await conversation_repo.get_conversation(session, conv.id)
        assert loaded.approval_mode == mode
        assert loaded.merge_mode == "manual"
    assert ok(await h.client.get(permissions_url(conv.id)))["mode"] == mode


async def test_old_schema_migrates_to_auto_without_changing_legacy_merge_mode(approval_db, approval_api, monkeypatch):
    from polynoia.storage import bootstrap

    engine, sessions = approval_db
    # Simulate the old schema on THIS test's database, never on storage.db.engine.
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE conversations DROP COLUMN approval_mode"))
        await connection.run_sync(ToolApprovalRow.__table__.drop)
    monkeypatch.setattr(bootstrap, "engine", engine)
    # These are the production bootstrap's schema steps, without seed/home I/O.
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    await bootstrap._apply_schema_patches()
    await bootstrap._apply_schema_patches()
    async with sessions() as session:
        migrated = await session.get(ConversationRow, CONV)
        assert migrated.approval_mode == "auto"
        assert migrated.merge_mode == "manual"
    assert ok(await approval_api.client.get(permissions_url())) == {
        "mode": "auto", "sandbox": "workspace-only", "pending": [],
    }
    body = request_body()
    assert (await approval_api.prepare(body))["status"] == "approved"
    await approval_api.consume(body)
