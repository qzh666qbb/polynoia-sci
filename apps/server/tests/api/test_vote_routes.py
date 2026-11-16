"""Vote route boundaries (CogitoAgent P0-2).

Freeze the convene validation (panel cap 2-5, one active vote per conv, enough
teammates) and the ballot trust boundary: a ballot requires the scoped internal
MCP capability AND panel membership; an invalid structured ballot is rejected,
never coerced. The public (unauthenticated) ballot path is always 403.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from polynoia.api import routes
from polynoia.api.execution import RUNTIME
from polynoia.api.routes import (
    record_vote,
    record_vote_ballot,
    reject_unauthenticated_vote_ballot,
)
from polynoia.domain.entities import Conversation, new_ulid
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'vote-routes.db'}",
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield
    # RUNTIME registries are in-memory module state — clear this test's convs.
    routes._pending_votes.clear()
    routes._conv_votes.clear()


def _request(conv_id: str, actor: str, *, capability: str | None = None) -> Request:
    token = capability or RUNTIME.issue_internal_callback_capability(conv_id, actor)
    headers = {
        "x-polynoia-internal-token": token,
        "x-polynoia-conv-id": conv_id,
        "x-polynoia-agent-id": actor,
    }
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        }
    )


async def _create_group(conv_id: str) -> None:
    async with SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id,
                title="vote routes",
                members=["you", "alice", "bob", "carol"],
                group=True,
                orchestrator_member_id="alice",
            ),
        )
        await db.commit()


def _open_panel(conv_id: str) -> None:
    """Simulate the drain having convened a panel (bob + carol vote)."""
    routes._conv_votes[conv_id] = {
        "vote_id": "v1",
        "question": "证据是否充分?",
        "criteria": "",
        "panel": {"bob", "carol"},
        "ballots": {},
        "convener": "alice",
    }


# ── record_vote: convene validation ──────────────────────────────────


@pytest.mark.asyncio
async def test_record_vote_stashes_valid_panel(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    out = await record_vote(
        conv_id,
        {"question": "证据是否充分?", "voters": ["bob", "carol"], "author_agent_id": "alice"},
    )
    assert out["kind"] == "voting"
    assert routes._pending_votes[conv_id][0]["question"] == "证据是否充分?"
    assert routes._pending_votes[conv_id][0]["voters"] == ["bob", "carol"]


@pytest.mark.asyncio
async def test_record_vote_rejects_bad_input(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    for body in (
        {"question": "  ", "voters": ["bob", "carol"]},
        {"question": "q", "voters": ["bob"]},
        {"question": "q", "voters": ["a", "b", "c", "d", "e", "f"]},
        {"question": "q", "voters": "bob"},
        {"question": "q", "voters": ["bob", "carol"], "criteria": "x" * 4_001},
    ):
        with pytest.raises(HTTPException) as exc:
            await record_vote(conv_id, body)
        assert exc.value.status_code == 400
    assert conv_id not in routes._pending_votes


@pytest.mark.asyncio
async def test_record_vote_one_active_panel_per_conv(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    await record_vote(conv_id, {"question": "q", "voters": ["bob", "carol"]})
    # A second convene while one is pending → 409 (never stacks two panels).
    with pytest.raises(HTTPException) as exc:
        await record_vote(conv_id, {"question": "q2", "voters": ["bob", "carol"]})
    assert exc.value.status_code == 409
    # An active (drained) panel also blocks a new convene.
    routes._pending_votes.pop(conv_id, None)
    _open_panel(conv_id)
    with pytest.raises(HTTPException) as exc2:
        await record_vote(conv_id, {"question": "q3", "voters": ["bob", "carol"]})
    assert exc2.value.status_code == 409


@pytest.mark.asyncio
async def test_record_vote_insufficient_teammates(fresh_db) -> None:
    conv_id = new_ulid()
    async with SessionLocal() as db:
        await storage_repo.create_conversation(
            db,
            Conversation(
                id=conv_id, title="dm-ish", members=["you", "alice"], group=True,
                orchestrator_member_id="alice",
            ),
        )
        await db.commit()
    out = await record_vote(
        conv_id, {"question": "q", "voters": ["bob", "carol"], "author_agent_id": "alice"}
    )
    assert out["kind"] == "error"  # only 1 other member, surfaced in-band
    assert conv_id not in routes._pending_votes


# ── record_vote_ballot: trust boundary ───────────────────────────────


@pytest.mark.asyncio
async def test_ballot_public_path_always_403(fresh_db) -> None:
    conv_id = new_ulid()
    with pytest.raises(HTTPException) as exc:
        await reject_unauthenticated_vote_ballot(conv_id, {"verdict": "support", "reason": "x"})
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_ballot_records_for_panel_voter(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    _open_panel(conv_id)
    out = await record_vote_ballot(
        conv_id,
        {"verdict": "support", "reason": "可复现", "confidence": 0.8},
        _request(conv_id, "bob"),
    )
    assert out["kind"] == "ballot_recorded" and out["verdict"] == "support"
    assert routes._conv_votes[conv_id]["ballots"]["bob"]["reason"] == "可复现"


@pytest.mark.asyncio
async def test_ballot_requires_active_panel(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    with pytest.raises(HTTPException) as exc:
        await record_vote_ballot(
            conv_id, {"verdict": "support", "reason": "x"}, _request(conv_id, "bob")
        )
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_ballot_rejects_non_panel_and_spoofed(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    _open_panel(conv_id)
    # Convener alice is NOT a voter; eve is not on the panel at all.
    for actor in ("alice", "eve"):
        with pytest.raises(HTTPException) as exc:
            await record_vote_ballot(
                conv_id, {"verdict": "support", "reason": "x"}, _request(conv_id, actor)
            )
        assert exc.value.status_code == 403
    # A bogus capability for a real panel voter is still rejected.
    with pytest.raises(HTTPException) as spoof:
        await record_vote_ballot(
            conv_id,
            {"verdict": "support", "reason": "x"},
            _request(conv_id, "bob", capability="bogus"),
        )
    assert spoof.value.status_code == 403
    assert routes._conv_votes[conv_id]["ballots"] == {}


@pytest.mark.asyncio
async def test_ballot_invalid_structured_rejected(fresh_db) -> None:
    conv_id = new_ulid()
    await _create_group(conv_id)
    _open_panel(conv_id)
    for body in (
        {"verdict": "maybe", "reason": "x"},
        {"verdict": "support"},
        {"verdict": "support", "reason": "   "},
    ):
        with pytest.raises(HTTPException) as exc:
            await record_vote_ballot(conv_id, body, _request(conv_id, "bob"))
        assert exc.value.status_code == 400
    assert routes._conv_votes[conv_id]["ballots"] == {}