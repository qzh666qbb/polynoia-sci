"""Storage repo — scientific_runs / run_artifacts (ErgalicsStudio P0-1).

The structured experiment ledger that replaces the experiment-run skill's
``runs/ledger.csv`` convention. Pure persistence: the file→run→file DAG, impact
analysis and export are derived in ``polynoia.research.lineage`` (zero SQLAlchemy)
from the ``RunRecord`` objects this repo reconstructs. Caller owns the commit.

Recording is a bypass-style write (never gates the experiment): the run already
happened; this logs its outcome. A failed run is persisted with status + error.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import new_ulid
from polynoia.research.lineage import UNKNOWN, FileRef, RunRecord
from polynoia.storage.models import RunArtifactRow, ScientificRunRow


def _artifacts_by_run(
    artifacts: list[RunArtifactRow],
) -> dict[str, list[RunArtifactRow]]:
    grouped: dict[str, list[RunArtifactRow]] = {}
    for a in artifacts:
        grouped.setdefault(a.run_row_id, []).append(a)
    for rows in grouped.values():
        rows.sort(key=lambda a: a.ordinal)
    return grouped


def _refs(artifacts: list[RunArtifactRow], role: str) -> tuple[FileRef, ...]:
    return tuple(
        FileRef(a.file_id, a.path, a.sha256 or UNKNOWN)
        for a in artifacts
        if a.role == role
    )


def _run_dict(row: ScientificRunRow, artifacts: list[RunArtifactRow]) -> dict[str, Any]:
    return {
        "run_id": row.run_id,
        "scope_id": row.scope_id,
        "workspace_id": row.workspace_id,
        "conv_id": row.conv_id,
        "source": row.source,
        "label": row.label,
        "status": row.status,
        "params": dict(row.params or {}),
        "metrics": dict(row.metrics or {}),
        "seed": row.seed,
        "error": row.error,
        "parent_run": row.parent_run,
        "code_commit": row.code_commit,
        "note": row.note,
        "inputs": [
            {"file_id": a.file_id, "path": a.path, "sha256": a.sha256}
            for a in artifacts
            if a.role == "input"
        ],
        "outputs": [
            {"file_id": a.file_id, "path": a.path, "sha256": a.sha256}
            for a in artifacts
            if a.role == "output"
        ],
        "input_hash": row.input_hash,
        "output_hash": row.output_hash,
        "created_at": row.created_at.isoformat() + "Z" if row.created_at else "",
    }


def _to_record(row: ScientificRunRow, artifacts: list[RunArtifactRow]) -> RunRecord:
    return RunRecord(
        run_id=row.run_id,
        source=row.source,
        label=row.label,
        status=row.status,
        inputs=_refs(artifacts, "input"),
        outputs=_refs(artifacts, "output"),
        params=dict(row.params or {}),
        metrics=dict(row.metrics or {}),
        seed=row.seed,
        error=row.error,
        created_at=row.created_at.isoformat() + "Z" if row.created_at else "",
        parent_run=row.parent_run,
        code_commit=row.code_commit,
        note=row.note,
    )


async def record_run(
    session: AsyncSession,
    *,
    scope_id: str,
    workspace_id: str | None,
    conv_id: str | None,
    record: RunRecord,
) -> dict[str, Any]:
    """Upsert one run by (scope_id, run_id) and replace its file refs wholesale.

    Re-recording the same run_id (cross-session reentry, or a status flip
    ok→failed) updates the row in place — the ledger keeps ONE row per run, not a
    duplicate. Artifacts are deleted + reinserted so a corrected input/output set
    never leaves stale edges.
    """
    row = (
        await session.execute(
            select(ScientificRunRow).where(
                ScientificRunRow.scope_id == scope_id,
                ScientificRunRow.run_id == record.run_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = ScientificRunRow(
            id=new_ulid(),
            scope_id=scope_id,
            workspace_id=workspace_id,
            conv_id=conv_id,
            run_id=record.run_id,
            source=record.source,
            label=record.label,
            status=record.status,
            input_hash=record.input_hash,
            output_hash=record.output_hash,
        )
        session.add(row)
    else:
        row.source = record.source
        row.label = record.label
        row.status = record.status
        row.input_hash = record.input_hash
        row.output_hash = record.output_hash
        if workspace_id is not None:
            row.workspace_id = workspace_id
        if conv_id is not None:
            row.conv_id = conv_id
    row.params = dict(record.params)
    row.metrics = dict(record.metrics)
    row.seed = record.seed
    row.error = record.error
    row.parent_run = record.parent_run
    row.code_commit = record.code_commit
    row.note = record.note
    await session.flush()

    await session.execute(
        delete(RunArtifactRow).where(RunArtifactRow.run_row_id == row.id)
    )
    artifacts: list[RunArtifactRow] = []
    for role, refs in (("input", record.inputs), ("output", record.outputs)):
        for ordinal, f in enumerate(refs):
            a = RunArtifactRow(
                id=new_ulid(),
                run_row_id=row.id,
                role=role,
                file_id=f.file_id,
                path=f.path,
                sha256=f.sha256 or UNKNOWN,
                ordinal=ordinal,
            )
            session.add(a)
            artifacts.append(a)
    await session.flush()
    return _run_dict(row, artifacts)


async def _scope_rows(
    session: AsyncSession, scope_id: str
) -> tuple[list[ScientificRunRow], dict[str, list[RunArtifactRow]]]:
    rows = list(
        (
            await session.execute(
                select(ScientificRunRow)
                .where(ScientificRunRow.scope_id == scope_id)
                .order_by(ScientificRunRow.created_at, ScientificRunRow.run_id)
            )
        ).scalars()
    )
    if not rows:
        return [], {}
    artifacts = list(
        (
            await session.execute(
                select(RunArtifactRow).where(
                    RunArtifactRow.run_row_id.in_([r.id for r in rows])
                )
            )
        ).scalars()
    )
    return rows, _artifacts_by_run(artifacts)


async def list_runs(session: AsyncSession, *, scope_id: str) -> list[dict[str, Any]]:
    rows, grouped = await _scope_rows(session, scope_id)
    return [_run_dict(r, grouped.get(r.id, [])) for r in rows]


async def load_run_records(session: AsyncSession, *, scope_id: str) -> list[RunRecord]:
    """Reconstruct RunRecord objects (with file refs) for build_lineage."""
    rows, grouped = await _scope_rows(session, scope_id)
    return [_to_record(r, grouped.get(r.id, [])) for r in rows]