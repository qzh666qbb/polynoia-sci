"""Storage repo — venue template library entity functions (spec 02 / 08).

Mirrors the literature library pattern: metadata in the DB, authoritative
profile.md + original template files on disk. workspace_id=None marks the
user-level GLOBAL library (cross-project reuse). Matching helpers live in
``polynoia.research.template_match``; this module is pure persistence.
"""

from __future__ import annotations

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import VenueTemplate
from polynoia.storage.models import VenueTemplateRow

_UPDATABLE = {
    "venue_name",
    "aliases",
    "publisher",
    "issn",
    "template_type",
    "year_edition",
    "profile_json",
    "profile_path",
    "source_files",
    "version",
    "status",
    "workspace_id",
}


def _tpl_from_row(r: VenueTemplateRow) -> VenueTemplate:
    return VenueTemplate(
        id=r.id,
        workspace_id=r.workspace_id,
        venue_name=r.venue_name,
        aliases=list(r.aliases or []),
        publisher=r.publisher,
        issn=r.issn,
        template_type=r.template_type,
        year_edition=r.year_edition,
        profile_json=dict(r.profile_json or {}),
        profile_path=r.profile_path,
        source_files=list(r.source_files or []),
        embedding=r.embedding,
        version=r.version,
        status=r.status,
        created_at=r.created_at,
        updated_at=r.updated_at,
    )


async def list_templates(
    session: AsyncSession,
    *,
    workspace_id: str | None = None,
    status: str | None = None,
    query: str | None = None,
) -> list[VenueTemplate]:
    stmt = select(VenueTemplateRow).order_by(VenueTemplateRow.created_at.desc())
    if workspace_id is not None:
        stmt = stmt.where(VenueTemplateRow.workspace_id == workspace_id)
    if status:
        stmt = stmt.where(VenueTemplateRow.status == status)
    if query:
        like = f"%{query}%"
        stmt = stmt.where(
            or_(
                VenueTemplateRow.venue_name.ilike(like),
                VenueTemplateRow.publisher.ilike(like),
                VenueTemplateRow.issn.ilike(like),
            )
        )
    result = await session.execute(stmt)
    return [_tpl_from_row(r) for r in result.scalars().all()]


async def get_template(session: AsyncSession, template_id: str) -> VenueTemplate | None:
    row = await session.get(VenueTemplateRow, template_id)
    return _tpl_from_row(row) if row else None


async def create_template(session: AsyncSession, tpl: VenueTemplate) -> VenueTemplate:
    session.add(
        VenueTemplateRow(
            id=tpl.id,
            workspace_id=tpl.workspace_id,
            venue_name=tpl.venue_name,
            aliases=tpl.aliases,
            publisher=tpl.publisher,
            issn=tpl.issn,
            template_type=tpl.template_type,
            year_edition=tpl.year_edition,
            profile_json=tpl.profile_json,
            profile_path=tpl.profile_path,
            source_files=tpl.source_files,
            version=tpl.version,
            status=tpl.status,
        )
    )
    await session.flush()
    return tpl


async def update_template(
    session: AsyncSession, template_id: str, fields: dict
) -> VenueTemplate | None:
    row = await session.get(VenueTemplateRow, template_id)
    if row is None:
        return None
    for key, value in fields.items():
        if key in _UPDATABLE:
            setattr(row, key, value)
    await session.flush()
    return _tpl_from_row(row)


async def delete_template(session: AsyncSession, template_id: str) -> bool:
    row = await session.get(VenueTemplateRow, template_id)
    if row is None:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def list_confirmed_templates(
    session: AsyncSession, *, workspace_id: str | None = None
) -> list[VenueTemplate]:
    """Confirmed templates visible to a project: the global library (NULL)
    plus that project's private templates. Drafts/archived never feed writing
    contracts (02 §2.6 — reuse defaults to the latest confirmed)."""
    stmt = select(VenueTemplateRow).where(VenueTemplateRow.status == "confirmed")
    if workspace_id is not None:
        stmt = stmt.where(
            or_(
                VenueTemplateRow.workspace_id.is_(None),
                VenueTemplateRow.workspace_id == workspace_id,
            )
        )
    else:
        stmt = stmt.where(VenueTemplateRow.workspace_id.is_(None))
    stmt = stmt.order_by(VenueTemplateRow.created_at.desc())
    result = await session.execute(stmt)
    return [_tpl_from_row(r) for r in result.scalars().all()]


async def set_template_embedding(
    session: AsyncSession, template_id: str, blob: bytes | None
) -> None:
    await session.execute(
        update(VenueTemplateRow)
        .where(VenueTemplateRow.id == template_id)
        .values(embedding=blob)
    )
    await session.flush()


async def delete_templates_for_workspace(session: AsyncSession, workspace_id: str) -> int:
    """Cascade helper for workspace deletion (FK enforcement is off in dev)."""
    result = await session.execute(
        delete(VenueTemplateRow).where(VenueTemplateRow.workspace_id == workspace_id)
    )
    await session.flush()
    return result.rowcount or 0