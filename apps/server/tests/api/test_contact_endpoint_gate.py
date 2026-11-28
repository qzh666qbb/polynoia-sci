"""OpenCode per-contact endpoint creation gate (parity fix).

A contact backed by OpenCode must be creatable from a custom API key + base URL
alone, even when the host CLI is not logged in — the same path claudeCode /
codex / qwenCode / deepseek already allow. Pins ``contact_endpoint=True`` for
opencoder end-to-end through ``create_contact`` (not just the spec dict).
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from polynoia.api.contacts_routes import create_contact, list_agents, update_contact
from polynoia.api.onboarding import ADAPTER_CANDIDATES, credential_state
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


@pytest.fixture
async def opencode_not_logged_in(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path / "sb")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    async with SessionLocal() as db:
        await storage_repo.add_onboarded_adapter(db, "opencoder")
        await db.commit()
    # Hermetic "no host credential": empty auth paths + no server-side endpoint.
    # contact_endpoint still comes from the REAL spec, so a regression flipping
    # it back to False fails these tests.
    spec = next(item for item in ADAPTER_CANDIDATES if item["id"] == "opencoder")
    monkeypatch.setitem(spec, "auth_paths", [])
    monkeypatch.setattr("polynoia.api.onboarding.settings.opencode_api_key", None)
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    monkeypatch.setattr("shutil.which", lambda *a, **k: "/usr/local/bin/opencode")
    yield


@pytest.mark.asyncio
async def test_opencoder_contact_created_from_pure_endpoint(opencode_not_logged_in) -> None:
    state = credential_state("opencoder")
    assert state["credential_ready"] is False
    assert state["contact_endpoint"] is True
    created = await create_contact(
        {
            "adapter_id": "opencoder",
            "name": "OpenCode-自定义",
            "model": "openai/gpt-5",
            "api_key": "sk-contact",
            "api_base_url": "https://proxy.example/v1",
        }
    )
    setup = created["contact"]["setup"]
    assert setup["api_base_url"] == "https://proxy.example/v1"
    assert setup["has_api_key"] is True
    # the secret itself is never serialized back out
    assert "api_key" not in setup


@pytest.mark.asyncio
async def test_opencoder_contact_without_endpoint_or_login_rejected(
    opencode_not_logged_in,
) -> None:
    with pytest.raises(HTTPException) as ei:
        await create_contact(
            {
                "adapter_id": "opencoder",
                "name": "OpenCode-裸",
                "model": "openai/gpt-5",
            }
        )
    assert ei.value.status_code == 400


# ── apiBridge: a bundled pure-API runtime, mutually exclusive with host CLI ──
#
# The bridge ships with Polynoia (``python -m polynoia.adapters.api_bridge``);
# there is NO third-party CLI to install. These tests pin that a contact is
# creatable and online even when ``shutil.which`` finds nothing on the machine,
# and that the only credential path is a per-contact endpoint (no host login).


@pytest.fixture
async def api_bridge_no_cli(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr("polynoia.settings.settings.sandbox_root", tmp_path / "sb")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    async with SessionLocal() as db:
        await storage_repo.add_onboarded_adapter(db, "apiBridge")
        await db.commit()
    # Hermetic "no server-side endpoint": the contact must bring its own key+url.
    monkeypatch.setattr("polynoia.api.onboarding.settings.openai_api_key", None)
    monkeypatch.setattr("polynoia.api.onboarding.settings.openai_api_base_url", None)
    monkeypatch.setattr("polynoia.adapters.endpoint_config.settings.openai_api_key", None)
    monkeypatch.setattr("polynoia.adapters.endpoint_config.settings.openai_api_base_url", None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    # NOTHING is installed on PATH. A bundled runtime must not depend on this.
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    yield


def test_api_bridge_credential_facts_are_endpoint_only() -> None:
    state = credential_state("apiBridge")
    assert state["bundled"] is True
    assert state["contact_endpoint"] is True
    # No host CLI login path — the bridge is mutually exclusive with local CLI.
    assert state["allows_unverified_host_login"] is False
    spec = next(item for item in ADAPTER_CANDIDATES if item["id"] == "apiBridge")
    assert spec["auth_paths"] == []


@pytest.mark.asyncio
async def test_api_bridge_contact_created_without_any_cli(api_bridge_no_cli) -> None:
    created = await create_contact(
        {
            "adapter_id": "apiBridge",
            "name": "我的API",
            "model": "gpt-5.4-mini",
            "api_key": "sk-contact",
            "api_base_url": "https://proxy.example/v1",
        }
    )
    setup = created["contact"]["setup"]
    # Bundled: no host CLI command, yet detected/available.
    assert setup["cli_command"] is None
    assert setup["detected"] is True
    assert setup["adapter_id"] == "apiBridge"
    assert setup["api_base_url"] == "https://proxy.example/v1"
    assert setup["has_api_key"] is True
    assert "api_key" not in setup  # secret never serialized back out


@pytest.mark.asyncio
async def test_api_bridge_contact_online_without_cli(api_bridge_no_cli) -> None:
    created = await create_contact(
        {
            "adapter_id": "apiBridge",
            "name": "在线API",
            "model": "gpt-5.4-mini",
            "api_key": "sk-contact",
            "api_base_url": "https://proxy.example/v1",
        }
    )
    contact_id = created["contact"]["id"]
    agents = await list_agents()
    row = next(a for a in agents if a["id"] == contact_id)
    # which() returns None for everything, but a bundled bridge is still online.
    assert row["online"] is True


@pytest.mark.asyncio
async def test_api_bridge_contact_without_endpoint_rejected(api_bridge_no_cli) -> None:
    with pytest.raises(HTTPException) as ei:
        await create_contact(
            {
                "adapter_id": "apiBridge",
                "name": "裸API",
                "model": "gpt-5.4-mini",
            }
        )
    assert ei.value.status_code == 400


# ── cheap_model: the contact-level cheap tier for dispatch model routing ──


@pytest.mark.asyncio
async def test_cheap_model_roundtrip_create_patch_clear(api_bridge_no_cli) -> None:
    created = await create_contact(
        {
            "adapter_id": "apiBridge",
            "name": "双档API",
            "model": "gpt-5.4",
            "cheap_model": "gpt-5.4-mini",
            "api_key": "sk-contact",
            "api_base_url": "https://proxy.example/v1",
        }
    )
    contact = created["contact"]
    assert contact["setup"]["cheap_model"] == "gpt-5.4-mini"
    contact_id = contact["id"]

    updated = await update_contact(contact_id, {"cheap_model": "gpt-5.4-nano"})
    assert updated["contact"]["setup"]["cheap_model"] == "gpt-5.4-nano"
    # The primary model is untouched by a cheap-tier edit.
    assert updated["contact"]["setup"]["model"] == "gpt-5.4"

    cleared = await update_contact(contact_id, {"cheap_model": ""})
    assert cleared["contact"]["setup"]["cheap_model"] is None

    # Persisted shape survives a fresh DB read (not just the in-memory echo).
    agents = await list_agents()
    row = next(a for a in agents if a["id"] == contact_id)
    assert row["setup"]["cheap_model"] is None


@pytest.mark.asyncio
async def test_cheap_model_optional_on_create(api_bridge_no_cli) -> None:
    created = await create_contact(
        {
            "adapter_id": "apiBridge",
            "name": "单档API",
            "model": "gpt-5.4-mini",
            "api_key": "sk-contact",
            "api_base_url": "https://proxy.example/v1",
        }
    )
    assert created["contact"]["setup"]["cheap_model"] is None