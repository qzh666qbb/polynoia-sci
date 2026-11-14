"""Writing-quality evaluation API (writing blueprint §7 / §13.4 P1-D).

Versioned evaluation sets (disk-authoritative, bundled seed) + a runner that
records each case into the EXISTING benchmark table, plus the panel read-back
``GET /api/quality/writing``. Free zone: touches no merge/burst machinery; the
only writes are eval-set documents on disk and benchmark-run rows.
"""

from __future__ import annotations

import logging
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from polynoia.research import writing_eval as we
from polynoia.storage.db import SessionLocal

log = logging.getLogger(__name__)
router = APIRouter()


# ── evaluation-set CRUD ──────────────────────────────────────────────


@router.get("/api/writing-eval/sets")
async def list_sets():
    return {"sets": we.list_eval_sets()}


@router.post("/api/writing-eval/sets")
async def create_set(body: we.EvalSet):
    try:
        return we.save_eval_set(body)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/api/writing-eval/sets/{set_id}")
async def get_set(set_id: str):
    try:
        es = we.load_eval_set(set_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if es is None:
        raise HTTPException(404, "unknown eval set")
    return es.model_dump()


@router.delete("/api/writing-eval/sets/{set_id}")
async def delete_set(set_id: str):
    try:
        ok = we.delete_eval_set(set_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not ok:
        raise HTTPException(404, "unknown eval set (bundled seed cannot be deleted)")
    return {"ok": True}


# ── build a set from the local literature library ────────────────────


class BuildBody(BaseModel):
    set_id: str = Field(min_length=1, max_length=32)
    version: str = Field(min_length=1, max_length=32)
    workspace_id: str | None = None
    variant: str = "library-built"
    discipline: Literal["stem", "humanities", "mixed"] = "mixed"
    sample: int = 12
    negative_controls: bool = True
    save: bool = True


@router.post("/api/writing-eval/build")
async def build_set(body: BuildBody):
    try:
        async with SessionLocal() as db:
            es = await we.build_eval_set_from_library(
                db,
                set_id=body.set_id,
                version=body.version,
                workspace_id=body.workspace_id,
                variant=body.variant,
                discipline=body.discipline,
                sample=body.sample,
                negative_controls=body.negative_controls,
            )
        if body.save:
            we.save_eval_set(es)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return es.model_dump()


# ── run a set (records benchmark runs) ───────────────────────────────


class RunBody(BaseModel):
    set_id: str
    agent_id: str = "writing-eval"
    adapter_id: str = "eval-harness"
    model: str = "writing-eval"
    workspace_id: str | None = None


@router.post("/api/writing-eval/run")
async def run_set(body: RunBody):
    try:
        es = we.load_eval_set(body.set_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if es is None:
        raise HTTPException(404, "unknown eval set")
    if not es.cases:
        raise HTTPException(400, "eval set has no cases")
    async with SessionLocal() as db:
        return await we.run_eval_set(
            db,
            es,
            agent_id=body.agent_id,
            adapter_id=body.adapter_id,
            model=body.model,
            workspace_id=body.workspace_id,
        )


# ── panel read-back ──────────────────────────────────────────────────


@router.get("/api/quality/writing")
async def writing_quality():
    """Writing-quality metrics aggregated from recorded writing/ benchmark runs,
    grouped by version / variant (the caliber stamp travels with every group)."""
    async with SessionLocal() as db:
        return await we.aggregate_writing_quality(db)
