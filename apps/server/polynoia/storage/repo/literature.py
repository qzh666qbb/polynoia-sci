"""Storage repo — literature library entity functions."""

from __future__ import annotations

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import Literature, LiteratureChunk, new_ulid
from polynoia.storage.models import LiteratureChunkRow, LiteratureRow

_UPDATABLE = {
    "title",
    "authors",
    "year",
    "venue",
    "doi",
    "url",
    "abstract",
    "tags",
    "notes",
    "status",
    "pdf_path",
    "text_path",
    "workspace_id",
    "parse_stats",
}


def _lit_from_row(r: LiteratureRow) -> Literature:
    return Literature(
        id=r.id,
        workspace_id=r.workspace_id,
        title=r.title,
        authors=list(r.authors or []),
        year=r.year,
        venue=r.venue,
        doi=r.doi,
        url=r.url,
        abstract=r.abstract,
        tags=list(r.tags or []),
        notes=r.notes,
        status=r.status,
        pdf_path=r.pdf_path,
        text_path=r.text_path,
        parse_stats=dict(r.parse_stats) if r.parse_stats else None,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


async def list_literature(
    session: AsyncSession,
    *,
    workspace_id: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    query: str | None = None,
) -> list[Literature]:
    stmt = select(LiteratureRow).order_by(LiteratureRow.created_at.desc())
    if workspace_id is not None:
        stmt = stmt.where(LiteratureRow.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(LiteratureRow.status == status)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                LiteratureRow.title.ilike(like),
                LiteratureRow.abstract.ilike(like),
                LiteratureRow.venue.ilike(like),
            )
        )
    result = await session.execute(stmt)
    items = [_lit_from_row(r) for r in result.scalars().all()]
    if tag:
        items = [it for it in items if tag in it.tags]
    return items


async def get_literature(session: AsyncSession, lit_id: str) -> Literature | None:
    row = await session.get(LiteratureRow, lit_id)
    return _lit_from_row(row) if row else None


async def create_literature(session: AsyncSession, lit: Literature) -> Literature:
    session.add(
        LiteratureRow(
            id=lit.id,
            workspace_id=lit.workspace_id,
            title=lit.title,
            authors=lit.authors,
            year=lit.year,
            venue=lit.venue,
            doi=lit.doi,
            url=lit.url,
            abstract=lit.abstract,
            tags=lit.tags,
            notes=lit.notes,
            status=lit.status,
            pdf_path=lit.pdf_path,
            text_path=lit.text_path,
            parse_stats=lit.parse_stats,
        )
    )
    await session.flush()
    return lit


async def update_literature(session: AsyncSession, lit_id: str, fields: dict) -> Literature | None:
    row = await session.get(LiteratureRow, lit_id)
    if row is None:
        return None
    for key, value in fields.items():
        if key in _UPDATABLE:
            setattr(row, key, value)
    await session.flush()
    return _lit_from_row(row)


async def delete_literature(session: AsyncSession, lit_id: str) -> bool:
    row = await session.get(LiteratureRow, lit_id)
    if row is None:
        return False
    await session.delete(row)
    # FK enforcement is off in SQLite dev — delete chunks explicitly.
    await session.execute(
        delete(LiteratureChunkRow).where(LiteratureChunkRow.literature_id == lit_id)
    )
    await session.flush()
    return True


# ── Literature chunks (RAG) ──────────────────────────────────────────


def _chunk_from_row(r: LiteratureChunkRow) -> LiteratureChunk:
    return LiteratureChunk(
        id=r.id,
        literature_id=r.literature_id,
        chunk_index=r.chunk_index,
        page=r.page,
        content=r.content,
        kind=r.kind,
        asset_path=r.asset_path,
        embedding=r.embedding,
        created_at=r.created_at,
    )


async def replace_chunks(session: AsyncSession, lit_id: str, chunks: list[dict]) -> int:
    """Replace all chunks of a literature item (re-ingestion)."""
    await session.execute(
        delete(LiteratureChunkRow).where(LiteratureChunkRow.literature_id == lit_id)
    )
    for c in chunks:
        session.add(
            LiteratureChunkRow(
                id=new_ulid(),
                literature_id=lit_id,
                chunk_index=c["chunk_index"],
                page=c.get("page"),
                content=c["content"],
                kind=c.get("kind", "text"),
                asset_path=c.get("asset_path"),
            )
        )
    await session.flush()
    return len(chunks)


async def list_chunks(
    session: AsyncSession,
    *,
    literature_id: str | None = None,
    workspace_id: str | None = None,
    only_missing_embedding: bool = False,
) -> list[LiteratureChunk]:
    stmt = select(LiteratureChunkRow).order_by(
        LiteratureChunkRow.literature_id, LiteratureChunkRow.chunk_index
    )
    if literature_id is not None:
        stmt = stmt.where(LiteratureChunkRow.literature_id == literature_id)
    if workspace_id is not None:
        stmt = stmt.join(LiteratureRow, LiteratureRow.id == LiteratureChunkRow.literature_id).where(
            LiteratureRow.workspace_id == workspace_id
        )
    if only_missing_embedding:
        stmt = stmt.where(LiteratureChunkRow.embedding.is_(None))
    result = await session.execute(stmt)
    return [_chunk_from_row(r) for r in result.scalars().all()]


async def set_chunk_embeddings(session: AsyncSession, pairs: list[tuple[str, bytes]]) -> None:
    for chunk_id, blob in pairs:
        await session.execute(
            update(LiteratureChunkRow)
            .where(LiteratureChunkRow.id == chunk_id)
            .values(embedding=blob)
        )
    await session.flush()


async def count_chunks(session: AsyncSession, workspace_id: str | None = None) -> tuple[int, int]:
    """Return (total_chunks, embedded_chunks), optionally per workspace."""
    stmt = select(
        func.count(LiteratureChunkRow.id),
        func.count(LiteratureChunkRow.embedding),
    )
    if workspace_id is not None:
        stmt = stmt.join(LiteratureRow, LiteratureRow.id == LiteratureChunkRow.literature_id).where(
            LiteratureRow.workspace_id == workspace_id
        )
    total, embedded = (await session.execute(stmt)).one()
    return int(total), int(embedded)
