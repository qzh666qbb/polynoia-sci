"""Tool approval lifecycle helpers, independent of legacy merge/edit gates."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage.models import ToolApprovalRow


async def expire_tool_approvals(session: AsyncSession, conv_id: str) -> None:
    await session.execute(
        update(ToolApprovalRow)
        .where(
            ToolApprovalRow.conv_id == conv_id,
            ToolApprovalRow.status.in_(("pending", "approved")),
            ToolApprovalRow.expires_at <= datetime.utcnow(),
        )
        .values(status="expired", decided_at=datetime.utcnow())
    )


async def cancel_tool_approvals(
    session: AsyncSession, conv_id: str, agent_id: str | None = None,
) -> None:
    stmt = update(ToolApprovalRow).where(
        ToolApprovalRow.conv_id == conv_id,
        ToolApprovalRow.status.in_(("pending", "approved")),
    )
    if agent_id is not None:
        stmt = stmt.where(ToolApprovalRow.agent_id == agent_id)
    await session.execute(stmt.values(status="cancelled", decided_at=datetime.utcnow()))


async def reap_tool_approvals(session: AsyncSession) -> None:
    """Startup only: old MCP processes/callback capabilities cannot resume."""
    await session.execute(update(ToolApprovalRow).where(
        ToolApprovalRow.status.in_(("pending", "approved")),
    ).values(status="cancelled", decided_at=datetime.utcnow()))


async def has_waiting_tool_approvals(session: AsyncSession, conv_id: str) -> bool:
    stmt = select(ToolApprovalRow.id).where(
        ToolApprovalRow.conv_id == conv_id,
        ToolApprovalRow.status == "pending",
        ToolApprovalRow.expires_at > datetime.utcnow(),
    ).limit(1)
    return (await session.execute(stmt)).first() is not None
