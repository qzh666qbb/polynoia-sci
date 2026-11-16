"""Scientific-data lineage API (ErgalicsStudio P0-1).

The structured experiment ledger's read surface + the authenticated recording
endpoint the ``record_run`` MCP tool calls back into. Everything derives from ONE
ledger (``scientific_runs`` / ``run_artifacts``): the file→run→file DAG, BFS
impact analysis, layered layout and GraphML/JSON export are computed by the pure
``polynoia.research.lineage`` module from reconstructed RunRecords.

Recording is a bypass-style write — it logs an experiment outcome that already
happened and never gates the run. Reads are workspace-scoped (like literature);
a workspace-less solo conv scopes by conv_id. Honest coverage: lineage covers ONLY
recorded runs, historical skill CSV ledgers are not backfilled (LINEAGE_LABEL).
"""

from __future__ import annotations

import json

from fastapi import APIRouter, HTTPException, Request, Response

from polynoia.research.lineage import (
    LINEAGE_LABEL,
    build_lineage,
    export_graphml,
    impact,
    layers,
    run_record_from_dict,
)
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()


def _scope(workspace_id: str | None, conv_id: str | None) -> str | None:
    return workspace_id or conv_id or None


@router.post("/api/internal/conversations/{conv_id}/lineage/runs")
async def record_lineage_run(conv_id: str, body: dict, request: Request):
    """Record one scientific run (the ``record_run`` MCP tool's callback).

    Authenticated via the scoped internal MCP capability (same口径 as the handoff
    report). The run is validated structurally (``run_record_from_dict`` — the
    anti-garbage boundary); an invalid payload is a 400, never a coerced run. A
    failed run (status=failed + error) is accepted and persisted.
    """
    from polynoia.api.conversations_routes import _require_internal_memory_actor

    actor = _require_internal_memory_actor(request, conv_id)
    record = run_record_from_dict(body)
    if record is None:
        raise HTTPException(
            status_code=400,
            detail="invalid run record: run_id/source/label required, "
            "source in {experiment,analysis,figure,etl,import,manual}, "
            "status in {ok,failed,killed,superseded}",
        )
    async with SessionLocal() as session:
        conv = await storage_repo.get_conversation(session, conv_id)
        if conv is None:
            raise HTTPException(status_code=404, detail="conversation not found")
        if actor not in set(conv.members or []):
            raise HTTPException(status_code=403, detail="agent is not a conversation member")
        workspace_id = conv.workspace_id
        out = await storage_repo.record_run(
            session,
            scope_id=workspace_id or conv_id,
            workspace_id=workspace_id,
            conv_id=conv_id,
            record=record,
        )
        await session.commit()
    # P0-3: archive the normalized science-output strip via the bypass recorder
    # (swallows any failure, never gates the recording). The web read endpoint
    # recomputes fresh; this only persists the presentation fact for audit.
    from polynoia.research.science_output import from_run
    from polynoia.runtime import recorder

    await recorder.observe_science_output(conv_id=conv_id, output=from_run(record))
    return {"kind": "lineage_recorded", **out}


@router.get("/api/lineage/runs")
async def list_lineage_runs(workspace_id: str | None = None, conv_id: str | None = None):
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        return {"runs": [], "label": LINEAGE_LABEL}
    async with SessionLocal() as session:
        runs = await storage_repo.list_runs(session, scope_id=scope)
    return {"runs": runs, "label": LINEAGE_LABEL}


@router.get("/api/lineage")
async def get_lineage(workspace_id: str | None = None, conv_id: str | None = None):
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        return {"nodes": [], "edges": [], "layers": {}, "run_count": 0, "label": LINEAGE_LABEL}
    async with SessionLocal() as session:
        records = await storage_repo.load_run_records(session, scope_id=scope)
    graph = build_lineage(records)
    return {**graph.as_dict(), "layers": layers(graph), "run_count": len(records)}


@router.get("/api/lineage/impact")
async def get_lineage_impact(
    node: str,
    workspace_id: str | None = None,
    conv_id: str | None = None,
    direction: str = "downstream",
    max_depth: int | None = None,
):
    if direction not in ("downstream", "upstream"):
        raise HTTPException(status_code=400, detail="direction must be downstream|upstream")
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        return {
            "root": node, "direction": direction, "found": False,
            "reachable": [], "edges": [], "depths": {}, "truncated": False,
            "label": LINEAGE_LABEL,
        }
    async with SessionLocal() as session:
        records = await storage_repo.load_run_records(session, scope_id=scope)
    graph = build_lineage(records)
    return impact(graph, node, direction=direction, max_depth=max_depth)


@router.get("/api/lineage/export")
async def export_lineage(
    workspace_id: str | None = None,
    conv_id: str | None = None,
    format: str = "json",
):
    if format not in ("json", "graphml"):
        raise HTTPException(status_code=400, detail="format must be json|graphml")
    scope = _scope(workspace_id, conv_id)
    records = []
    if scope is not None:
        async with SessionLocal() as session:
            records = await storage_repo.load_run_records(session, scope_id=scope)
    graph = build_lineage(records)
    if format == "graphml":
        return Response(
            content=export_graphml(graph),
            media_type="application/xml; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="lineage.graphml"'},
        )
    return Response(
        content=json.dumps(
            {**graph.as_dict(), "layers": layers(graph)}, ensure_ascii=False, indent=2
        ),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="lineage.json"'},
    )