"""Tiered model routing (Robin-style) through the adapter pool.

Pins: cheap tier resolves to the contact's cheap_model; an unconfigured cheap
tier honestly falls back to the default model; a tier switch respawns an idle
session but never interrupts a busy one; same-tier hits stay pooled.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import polynoia.storage.db as db_module
from polynoia.adapters.pool import AdapterPool, resolve_model_tier
from polynoia.domain.entities import Agent, AgentSetup, Conversation, new_ulid
from polynoia.storage import repo


# ── pure resolution ───────────────────────────────────────────────────


def test_resolve_cheap_uses_configured_cheap_model() -> None:
    setup = AgentSetup(model="strong-m", cheap_model="cheap-m")
    assert resolve_model_tier(setup, "cheap") == ("cheap-m", "cheap", False)


def test_resolve_cheap_without_config_falls_back_honestly() -> None:
    setup = AgentSetup(model="strong-m")
    assert resolve_model_tier(setup, "cheap") == ("strong-m", "strong", True)
    assert resolve_model_tier(AgentSetup(model="strong-m", cheap_model="  "), "cheap") == (
        "strong-m",
        "strong",
        True,
    )


def test_resolve_strong_and_unknown_tiers_use_default_model() -> None:
    setup = AgentSetup(model="strong-m", cheap_model="cheap-m")
    assert resolve_model_tier(setup, "strong") == ("strong-m", "strong", False)
    assert resolve_model_tier(setup, "") == ("strong-m", "strong", False)
    assert resolve_model_tier(setup, "bogus") == ("strong-m", "strong", False)


def test_resolve_normalizes_case_and_whitespace() -> None:
    setup = AgentSetup(model="strong-m", cheap_model=" cheap-m ")
    assert resolve_model_tier(setup, " CHEAP ") == ("cheap-m", "cheap", False)


# ── pool integration ──────────────────────────────────────────────────


@pytest.fixture
async def tier_db(monkeypatch, tmp_path: Path):
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{tmp_path}/tier.db",
        connect_args={"check_same_thread": False},
    )
    session_local = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", session_local)
    async with engine.begin() as connection:
        await connection.run_sync(db_module.Base.metadata.create_all)
    try:
        yield
    finally:
        await engine.dispose()


class _FakeSession:
    def __init__(self) -> None:
        self.busy = False
        self.closed = False

    @property
    def is_busy(self) -> bool:
        return self.busy

    async def close(self) -> None:
        self.closed = True


class _RecordingAdapter:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def start_session(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeSession()


async def _seed(monkeypatch, *, cheap_model: str | None) -> tuple[AdapterPool, _RecordingAdapter, Agent, str]:
    adapter = _RecordingAdapter()
    monkeypatch.setattr(
        "polynoia.adapters.pool._ensure_base_adapters",
        lambda: {"qwenCode": adapter},
    )
    contact = Agent(
        id=new_ulid(),
        name="Tier Worker",
        role="test",
        provider="test",
        handle="@tier-worker",
        initials="Tw",
        color="#000",
        bg="#fff",
        setup=AgentSetup(adapter_id="qwenCode", model="strong-m", cheap_model=cheap_model),
    )
    conv_id = new_ulid()
    async with db_module.SessionLocal() as session:
        await repo.upsert_agent(session, contact)
        await repo.add_onboarded_adapter(session, "qwenCode")
        await repo.create_conversation(
            session,
            Conversation(id=conv_id, title="tier", members=["you", contact.id]),
        )
        await session.commit()
    return AdapterPool(), adapter, contact, conv_id


@pytest.mark.asyncio
async def test_cheap_dispatch_spawns_with_cheap_model(tier_db, monkeypatch) -> None:
    del tier_db
    pool, adapter, contact, conv_id = await _seed(monkeypatch, cheap_model="cheap-m")
    sess = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert sess is not None
    assert adapter.calls[-1]["model"] == "cheap-m"
    assert sess.polynoia_model_tier == "cheap"


@pytest.mark.asyncio
async def test_cheap_dispatch_without_config_falls_back_and_stamps_request(
    tier_db, monkeypatch
) -> None:
    del tier_db
    pool, adapter, contact, conv_id = await _seed(monkeypatch, cheap_model=None)
    sess = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert sess is not None
    assert adapter.calls[-1]["model"] == "strong-m"
    # The REQUESTED tier is stamped so repeated cheap dispatches don't
    # respawn-loop while no cheap model is configured.
    assert sess.polynoia_model_tier == "cheap"
    again = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert again is sess
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_tier_switch_respawns_idle_session(tier_db, monkeypatch) -> None:
    del tier_db
    pool, adapter, contact, conv_id = await _seed(monkeypatch, cheap_model="cheap-m")
    strong = await pool.get_session(contact.id, conv_id)
    assert strong is not None and adapter.calls[-1]["model"] == "strong-m"
    cheap = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert cheap is not None and cheap is not strong
    assert strong.closed
    assert adapter.calls[-1]["model"] == "cheap-m"
    back = await pool.get_session(contact.id, conv_id, model_tier="strong")
    assert back is not None and back is not cheap
    assert cheap.closed
    assert adapter.calls[-1]["model"] == "strong-m"


@pytest.mark.asyncio
async def test_tier_switch_never_interrupts_busy_session(tier_db, monkeypatch) -> None:
    del tier_db
    pool, adapter, contact, conv_id = await _seed(monkeypatch, cheap_model="cheap-m")
    sess = await pool.get_session(contact.id, conv_id)
    assert sess is not None
    sess.busy = True
    same = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert same is sess
    assert not sess.closed
    assert len(adapter.calls) == 1


@pytest.mark.asyncio
async def test_same_tier_hits_stay_pooled(tier_db, monkeypatch) -> None:
    del tier_db
    pool, adapter, contact, conv_id = await _seed(monkeypatch, cheap_model="cheap-m")
    first = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    second = await pool.get_session(contact.id, conv_id, model_tier="cheap")
    assert first is second
    assert len(adapter.calls) == 1