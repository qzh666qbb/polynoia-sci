"""Storage repo — research module KV settings."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage.models import ResearchSettingRow


async def get_research_setting(session: AsyncSession, key: str) -> dict | None:
    row = await session.get(ResearchSettingRow, key)
    return dict(row.value) if row else None


async def set_research_setting(session: AsyncSession, key: str, value: dict) -> None:
    row = await session.get(ResearchSettingRow, key)
    if row is None:
        session.add(ResearchSettingRow(key=key, value=value))
    else:
        row.value = value
    await session.flush()
