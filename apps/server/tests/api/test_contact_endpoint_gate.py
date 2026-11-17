"""OpenCode per-contact endpoint creation gate (parity fix).

A contact backed by OpenCode must be creatable from a custom API key + base URL
alone, even when the host CLI is not logged in — the same path claudeCode /
codex / qwenCode / deepseek already allow. Pins ``contact_endpoint=True`` for
opencoder end-to-end through ``create_contact`` (not just the spec dict).
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from polynoia.api.contacts_routes import create_contact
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