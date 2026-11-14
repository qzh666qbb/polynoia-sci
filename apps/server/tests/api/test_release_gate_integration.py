"""U5-b/c ReleaseGate waist integration tests (§17, §30 U5, §33.2).

Freeze the U5 exit conditions at the real publish waists (not the gate core,
which is frozen in tests/governance/test_release_gate.py):

* Every user-visible output waist records a ReleaseDecision — coverage (§33.2).
* Legitimate local-owner content is never over-denied (§17.3 local single-user).
* An unauthorized decision blocks the publish: the candidate never reaches the
  store even though it entered candidacy (§U5 退出条件「未授权内容即使进入候选
  也不能发布」).
* Field-level redaction is applied to the published body (§17.3 redact).
* The kill switch (§31.3) falls back to the U1 rule and still audits — never
  fail-open.

artifact_publish / agent_handoff decide BEFORE the target write, so a deny is
committed as an audit row while the target is never written. memory_write decides
inside the write transaction, so a deny aborts the whole transaction atomically.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import polynoia.storage.db as db_module
from polynoia.api import conversations_routes, routes
from polynoia.domain.entities import Conversation, new_ulid
from polynoia.governance.release import RELEASE_GATE, ReleaseDecision
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo


@pytest.fixture
async def gate_db(monkeypatch, tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/release-gate-integration.db",
        echo=False,
        future=True,
        connect_args={"check_same_thread": False},
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", sessions)
    monkeypatch.setattr(routes, "SessionLocal", sessions)
    monkeypatch.setattr(conversations_routes, "SessionLocal", sessions)
    async with engine.begin() as conn:
        await conn.run_sync(db_module.Base.metadata.create_all)
    try:
        yield sessions
    finally:
        await engine.dispose()


async def _make_conv(members: list[str], *, direct: bool = True) -> str:
    conv_id = new_ulid()
    async with db_module.SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(id=conv_id, title="gate", members=members, direct=direct, group=False),
        )
        await db.commit()
    return conv_id


async def _files_messages(conv_id: str) -> list[dict]:
    async with db_module.SessionLocal() as db:
        msgs, _ = await storage_repo.list_messages(db, conv_id, limit=50)
    return [m for m in msgs if m["payload"].get("kind") == "files"]


async def _memories(conv_id: str) -> list:
    async with db_module.SessionLocal() as db:
        return await storage_repo.list_conv_memory(db, conv_id=conv_id)


def _fake_evaluate(action: str, *, redacted_content=None):
    """Replace the gate with a controlled decision to freeze the WAIST contract.

    The gate's own deny/redact logic is unit-tested elsewhere; here we assert the
    waist correctly enforces whatever decision the gate returns.
    """

    async def _evaluate(**kwargs):
        principal = kwargs.get("principal")
        return ReleaseDecision(
            conv_id=kwargs["conv_id"],
            channel=kwargs["channel"],
            principal_id=principal.id if principal else "",
            purpose=kwargs["purpose"],
            candidate_ref=kwargs["candidate_ref"],
            candidate_hash="fake",
            action=action,
            redacted_content=redacted_content,
            reason_codes=[f"fake_{action}"],
        )

    return _evaluate


# ── artifact_publish (routes.present_file) ───────────────────────────────────


@pytest.mark.asyncio
async def test_artifact_publish_records_allow_decision(gate_db) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": "agent-a",
            "ws": "conv:direct",
            "path": "demo.html",
            "message": "demo ready",
        }
    )
    assert res["ok"] is True and "message_id" in res

    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="artifact_publish")
    assert len(decisions) == 1
    assert decisions[0]["action"] == "allow"
    assert decisions[0]["principal_id"] == "principal_local_you"
    files = await _files_messages(conv_id)
    assert len(files) == 1
    assert files[0]["payload"]["message"] == "demo ready"


@pytest.mark.asyncio
async def test_artifact_publish_blocks_unauthorized(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    # Strip the human's conv role → policy default-deny → the gate denies. This
    # is a REAL end-to-end deny through the policy core, not a mocked decision.
    monkeypatch.setattr("polynoia.governance.memory.conv_membership_roles", lambda *a, **k: [])

    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": "agent-a",
            "ws": "conv:direct",
            "path": "demo.html",
            "message": "secret",
        }
    )
    assert res["ok"] is True and res["blocked"] is True
    assert res["reason_codes"]

    # The candidate entered candidacy but was NEVER appended.
    assert await _files_messages(conv_id) == []
    # The deny is still audited (decide-before-write commits the decision).
    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="artifact_publish")
    assert len(decisions) == 1 and decisions[0]["action"] == "deny"


@pytest.mark.asyncio
async def test_artifact_publish_applies_redaction(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    monkeypatch.setattr(
        RELEASE_GATE, "evaluate", _fake_evaluate("redact", redacted_content="[REDACTED]")
    )
    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": "agent-a",
            "ws": "conv:direct",
            "path": "demo.html",
            "message": " sensitive body ",
        }
    )
    assert res["ok"] is True
    files = await _files_messages(conv_id)
    assert len(files) == 1
    assert files[0]["payload"]["message"] == "[REDACTED]"


@pytest.mark.asyncio
async def test_artifact_publish_fallback_still_audits(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    monkeypatch.setattr(settings, "release_gate_enabled", False)
    res = await routes.present_file(
        {
            "conv_id": conv_id,
            "agent_id": "agent-a",
            "ws": "conv:direct",
            "path": "demo.html",
            "message": "fallback ok",
        }
    )
    assert res["ok"] is True and "message_id" in res
    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="artifact_publish")
    assert len(decisions) == 1
    assert decisions[0]["action"] == "allow"
    assert decisions[0]["detector_versions"]["gate"] == "fallback-u1"
    assert len(await _files_messages(conv_id)) == 1


# ── agent_handoff (routes._record_handoff_report) ────────────────────────────


@pytest.mark.asyncio
async def test_handoff_records_allow_decision(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-w"])

    async def _noop_finish(**kwargs):
        return None

    monkeypatch.setattr(conversations_routes, "_finish_memory_mutation", _noop_finish)
    out = await routes._record_handoff_report(
        conv_id,
        {"deliverables": "built the parser", "status": "ok", "contract_ok": True},
        author="agent-w",
    )
    assert out["kind"] == "reported"
    assert out["verdict"] == {"status": "ok", "contract_ok": True}

    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="agent_handoff")
    assert len(decisions) == 1 and decisions[0]["action"] == "allow"
    mems = await _memories(conv_id)
    assert len(mems) == 1
    assert "built the parser" in mems[0].content


@pytest.mark.asyncio
async def test_handoff_blocks_unauthorized_but_audits(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-w"])
    monkeypatch.setattr("polynoia.governance.memory.conv_membership_roles", lambda *a, **k: [])

    with pytest.raises(HTTPException) as exc:
        await routes._record_handoff_report(
            conv_id,
            {"deliverables": "leak", "status": "ok"},
            author="agent-w",
        )
    assert exc.value.status_code == 403

    # Unauthorized verdict never written; the deny decision IS committed.
    assert await _memories(conv_id) == []
    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="agent_handoff")
    assert len(decisions) == 1 and decisions[0]["action"] == "deny"


# ── memory_write (conversations_routes._append_or_supersede_memory) ──────────


@pytest.mark.asyncio
async def test_memory_write_records_allow_decision(gate_db) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    async with db_module.SessionLocal() as session:
        conv = await storage_repo.get_conversation(session, conv_id)
        mid, action, _ = await conversations_routes._append_or_supersede_memory(
            session,
            conv=conv,
            body=conversations_routes.MemoryCreateRequest(content="a decision", kind="decision"),
            author="agent-a",
            origin="agent",
            may_replace_contract=False,
        )
        await session.commit()
    assert action == "created"

    decisions = await RELEASE_GATE.list_decisions(conv_id, channel="memory_write")
    assert len(decisions) == 1 and decisions[0]["action"] == "allow"
    mems = await _memories(conv_id)
    assert len(mems) == 1 and mems[0].id == mid


@pytest.mark.asyncio
async def test_memory_write_blocks_unauthorized(gate_db, monkeypatch) -> None:
    conv_id = await _make_conv(["you", "agent-a"])
    monkeypatch.setattr(RELEASE_GATE, "evaluate", _fake_evaluate("deny"))

    with pytest.raises(HTTPException) as exc:
        async with db_module.SessionLocal() as session:
            conv = await storage_repo.get_conversation(session, conv_id)
            await conversations_routes._append_or_supersede_memory(
                session,
                conv=conv,
                body=conversations_routes.MemoryCreateRequest(content="blocked", kind="decision"),
                author="agent-a",
                origin="agent",
                may_replace_contract=False,
            )
            await session.commit()
    assert exc.value.status_code == 403
    # The write transaction aborted atomically — nothing persisted.
    assert await _memories(conv_id) == []