"""Shared fixtures for U5 governance ReleaseGate tests."""

from __future__ import annotations

import pytest

from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield
