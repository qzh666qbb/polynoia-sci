"""Resume spine — compact state anchor injected at session (re)bootstrap.

When a harness session is rebuilt for a conversation that already has history
(recovery/resume, restart, memory-invalidated rebuild), the agent risks drifting
from the actual task state. The spine re-surfaces the few durable facts that
anchor continuation: the latest user instruction, non-terminal runtime runs
(with their checkpoint commit), and live background processes. Deliberately
compact — details stay in the ledger/files the agent reads on demand.
"""

from __future__ import annotations

from html import escape

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.context._types import ContextLayer
from polynoia.context.ledger import _format_message_body
from polynoia.runtime.coordinator import RUN_TERMINAL
from polynoia.storage.models import MessageRow, RuntimeCheckpointRow, RuntimeRunRow
from polynoia.storage.repo import list_running_process_runs

_MAX_INSTRUCTION_CHARS = 500
_MAX_RUNS = 3
_MAX_PROCESSES = 5
_MAX_COMMAND_CHARS = 80


async def _latest_user_instruction(
    db: AsyncSession, conv_id: str, exclude_message_id: str | None
) -> str | None:
    conditions = [MessageRow.conv_id == conv_id, MessageRow.sender_id == "you"]
    if exclude_message_id:
        anchor = await db.get(MessageRow, exclude_message_id)
        if anchor is not None and anchor.conv_id == conv_id:
            # Same snapshot boundary as the history layer: strictly before the
            # triggering message, so a queued future message never leaks in.
            conditions.append(
                or_(
                    MessageRow.created_at < anchor.created_at,
                    and_(
                        MessageRow.created_at == anchor.created_at,
                        MessageRow.id < anchor.id,
                    ),
                )
            )
        else:
            conditions.append(MessageRow.id != exclude_message_id)
    row = (
        await db.scalars(
            select(MessageRow)
            .where(*conditions)
            .order_by(MessageRow.created_at.desc(), MessageRow.id.desc())
            .limit(1)
        )
    ).first()
    if row is None:
        return None
    text = " ".join(_format_message_body(row.payload or {}).split())
    if not text:
        return None
    if len(text) > _MAX_INSTRUCTION_CHARS:
        text = text[:_MAX_INSTRUCTION_CHARS].rstrip() + "…"
    return escape(text, quote=False)


async def _active_run_lines(db: AsyncSession, conv_id: str) -> list[str]:
    runs = list(
        (
            await db.scalars(
                select(RuntimeRunRow)
                .where(
                    RuntimeRunRow.conv_id == conv_id,
                    RuntimeRunRow.status.not_in(RUN_TERMINAL),
                )
                .order_by(RuntimeRunRow.created_at.desc(), RuntimeRunRow.id.desc())
                .limit(_MAX_RUNS)
            )
        ).all()
    )
    lines: list[str] = []
    for run in runs:
        parts = [f"- run {run.id} status={run.status}"]
        if run.resume_requested_at is not None:
            parts.append("待续跑")
        if run.last_checkpoint_id:
            ckpt = await db.get(RuntimeCheckpointRow, run.last_checkpoint_id)
            if ckpt is not None and ckpt.git_head_sha:
                parts.append(f"code@{ckpt.git_head_sha[:8]}")
        lines.append(escape(" ".join(parts), quote=False))
    return lines


async def build_resume_spine_layer(
    db: AsyncSession, conv_id: str, *, exclude_message_id: str | None = None
) -> ContextLayer | None:
    """None when the conversation has nothing to anchor (fresh conv)."""
    instruction = await _latest_user_instruction(db, conv_id, exclude_message_id)
    run_lines = await _active_run_lines(db, conv_id)
    processes = await list_running_process_runs(db, conv_id)
    if not instruction and not run_lines and not processes:
        return None
    lines = ["# 续跑脊柱(会话重建时的状态锚点 — 先对齐这些事实再继续,细节按需读台账/文件)"]
    if instruction:
        lines.append("## 最新用户指令")
        lines.append(instruction)
    if run_lines:
        lines.append("## 进行中的运行时 run")
        lines.extend(run_lines)
    if processes:
        lines.append("## 存活后台进程(用 wait 续等,不要重复启动)")
        for proc in processes[:_MAX_PROCESSES]:
            label = str(proc.get("label") or proc.get("command") or "")
            label = " ".join(label.split())[:_MAX_COMMAND_CHARS]
            lines.append(
                escape(f"- {proc['id']} {label} status={proc['status']}", quote=False)
            )
    body = "<resume_spine>\n" + "\n".join(lines) + "\n</resume_spine>"
    return ContextLayer.make(kind="resume_spine", content=body, meta={"conv_id": conv_id})