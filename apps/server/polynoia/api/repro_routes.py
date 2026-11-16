"""Reproduction-lock API (ErgalicsStudio P0-2).

Generalizes benchmark provenance to the whole experiment ledger: freeze a recorded
run's inputs + contract into a v2 lock, deliver it (JSON / single-file HTML with a
page validator), check six-category drift against a current snapshot, and
tolerance-compare a fresh rerun's metrics ("one-click reproduce").

Honest boundaries (never faked): the server NEVER re-executes an experiment — the
agent does that on the host and records the fresh run; ``reproduce`` only compares
an already-recorded run against the lock. Reproduction is tolerance-compare, not
bit-replay. ``container_digest`` stays ``unknown``. Version skew is warn-only. LLM
metrics are non-deterministic: locked inputs + contract only, excluded from the
hard verdict. The HTML export embeds the lock, never the raw input dataset.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Response

from polynoia.research.lineage import UNKNOWN, RunRecord
from polynoia.research.repro_lock import (
    REPRO_LABEL,
    build_lock,
    current_snapshot,
    export_html,
    export_json,
    lock_from_dict,
    reproduce_with_lock,
    verify_lock,
)
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()

# The science skills whose prompt content anchors the "code" drift category. A run
# driven by these skills inherits their version hash; the caller may override with
# the specific skills it used. Hashing reuses approval_policy's canonical SHA-256
# binding思路 (content hash, stable across machines).
_SCIENCE_SKILLS = ("experiment-run", "experiment-data", "data-analyst")
_DEP_PACKAGES = ("numpy", "scipy", "matplotlib", "pandas")


def _scope(workspace_id: str | None, conv_id: str | None) -> str | None:
    return workspace_id or conv_id or None


def _dependency_versions() -> dict[str, str]:
    """Best-effort host dependency versions (python + key numeric packages).
    ``unknown`` when a package is not installed — never fabricated."""
    deps = {"python": sys.version.split()[0]}
    for pkg in _DEP_PACKAGES:
        try:
            deps[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            deps[pkg] = UNKNOWN
    return deps


def _skill_hashes() -> dict[str, str]:
    """SHA-256 over each science skill's SKILL.md content (name-labelled)."""
    root = Path(__file__).resolve().parent.parent / "builtin_skills"
    out: dict[str, str] = {}
    for sid in _SCIENCE_SKILLS:
        p = root / sid / "SKILL.md"
        content = p.read_bytes() if p.is_file() else b""
        out[sid] = f"sha256:{hashlib.sha256(content).hexdigest()}"
    return out


def _records_by_id(records: list[RunRecord]) -> dict[str, RunRecord]:
    return {r.run_id: r for r in records}


async def _load_records(scope: str | None) -> dict[str, RunRecord]:
    if scope is None:
        return {}
    async with SessionLocal() as session:
        records = await storage_repo.load_run_records(session, scope_id=scope)
    return _records_by_id(records)


def _env_kwargs(body: dict) -> dict[str, Any]:
    """Environment snapshot overrides from the request, with honest defaults."""
    skill_hashes = body.get("skill_hashes")
    deps = body.get("dependency_versions")
    return {
        "code_commit": body.get("code_commit"),
        "prompt_hash": body.get("prompt_hash") or UNKNOWN,
        "skill_hashes": skill_hashes if isinstance(skill_hashes, dict) else _skill_hashes(),
        "model_provider": body.get("model_provider") or "deterministic",
        "model_version": body.get("model_version") or "offline",
        "policy_version": body.get("policy_version") or "u1",
        "event_schema_version": body.get("event_schema_version") or 1,
        "dependency_versions": deps if isinstance(deps, dict) else _dependency_versions(),
    }


@router.post("/api/repro/lock")
async def create_lock(body: dict):
    """Freeze a recorded run into a v2 lock and persist it (upsert by scope+run)."""
    run_id = body.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise HTTPException(status_code=400, detail="run_id required")
    scope = _scope(body.get("workspace_id"), body.get("conv_id"))
    if scope is None:
        raise HTTPException(status_code=400, detail="workspace_id or conv_id required")
    records = await _load_records(scope)
    record = records.get(run_id.strip())
    if record is None:
        raise HTTPException(status_code=404, detail="run not found in ledger (record it first)")
    llm_metrics = body.get("llm_metrics")
    lock = build_lock(
        record,
        scope_id=scope,
        llm_metrics=llm_metrics if isinstance(llm_metrics, list) else (),
        tolerance_mode=body.get("tolerance_mode") or "cpu",
        created_at=record.created_at,
        **_env_kwargs(body),
    )
    async with SessionLocal() as session:
        out = await storage_repo.save_lock(
            session, scope_id=scope,
            workspace_id=body.get("workspace_id"), conv_id=body.get("conv_id"),
            lock=lock,
        )
        await session.commit()
    return {"kind": "repro_locked", **out, "label": REPRO_LABEL}


@router.get("/api/repro/locks")
async def list_locks(workspace_id: str | None = None, conv_id: str | None = None):
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        return {"locks": [], "label": REPRO_LABEL}
    async with SessionLocal() as session:
        locks = await storage_repo.list_locks(session, scope_id=scope)
    return {"locks": locks, "label": REPRO_LABEL}


@router.delete("/api/repro/lock")
async def delete_lock(run_id: str, workspace_id: str | None = None, conv_id: str | None = None):
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        raise HTTPException(status_code=400, detail="workspace_id or conv_id required")
    async with SessionLocal() as session:
        deleted = await storage_repo.delete_lock(session, scope_id=scope, run_id=run_id)
        await session.commit()
    return {"kind": "repro_lock_deleted", "deleted": deleted}


async def _resolve_lock(body: dict, scope: str | None):
    """A lock comes either inline (``lock`` dict, e.g. imported) or by ``run_id``
    from the saved ledger locks. Inline is validated at the boundary."""
    inline = body.get("lock")
    if isinstance(inline, dict):
        lock = lock_from_dict(inline)
        if lock is None:
            raise HTTPException(status_code=400, detail="invalid lock payload")
        return lock
    run_id = body.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip() or scope is None:
        raise HTTPException(status_code=400, detail="run_id (with scope) or inline lock required")
    async with SessionLocal() as session:
        lock = await storage_repo.get_lock(session, scope_id=scope, run_id=run_id.strip())
    if lock is None:
        raise HTTPException(status_code=404, detail="no saved lock for run (lock it first)")
    return lock


@router.post("/api/repro/import")
async def import_lock(body: dict):
    """Validate + persist an imported lock artifact (never trusts a claimed digest)."""
    lock = lock_from_dict(body.get("lock"))
    if lock is None:
        raise HTTPException(status_code=400, detail="invalid lock payload")
    scope = _scope(body.get("workspace_id"), body.get("conv_id")) or lock.scope_id
    async with SessionLocal() as session:
        out = await storage_repo.save_lock(
            session, scope_id=scope,
            workspace_id=body.get("workspace_id"), conv_id=body.get("conv_id"),
            lock=lock,
        )
        await session.commit()
    return {"kind": "repro_imported", **out, "label": REPRO_LABEL}


@router.get("/api/repro/export")
async def export_lock(
    run_id: str,
    workspace_id: str | None = None,
    conv_id: str | None = None,
    format: str = "json",
):
    if format not in ("json", "html"):
        raise HTTPException(status_code=400, detail="format must be json|html")
    scope = _scope(workspace_id, conv_id)
    if scope is None:
        raise HTTPException(status_code=400, detail="workspace_id or conv_id required")
    async with SessionLocal() as session:
        lock = await storage_repo.get_lock(session, scope_id=scope, run_id=run_id)
    if lock is None:
        raise HTTPException(status_code=404, detail="no saved lock for run")
    if format == "html":
        return Response(
            content=export_html(lock),
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="repro-{run_id}.html"'},
        )
    return Response(
        content=export_json(lock),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="repro-{run_id}.json"'},
    )


@router.post("/api/repro/verify")
async def verify(body: dict):
    """Six-category four-state drift of a lock against a current snapshot.

    The current snapshot is re-derived from ``current_run_id`` (default: the locked
    run itself) plus the current environment. Version skew is warn-only.
    """
    scope = _scope(body.get("workspace_id"), body.get("conv_id"))
    lock = await _resolve_lock(body, scope)
    records = await _load_records(scope)
    current_run_id = body.get("current_run_id") or lock.run_id
    record = records.get(current_run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="current run not found in ledger")
    snapshot = current_snapshot(record, **_env_kwargs(body))
    return verify_lock(lock, snapshot)


@router.post("/api/repro/reproduce")
async def reproduce(body: dict):
    """The honest one-click reproduce verdict: drift + metric tolerance compare of
    an already-recorded fresh run against the lock. Never re-executes anything."""
    scope = _scope(body.get("workspace_id"), body.get("conv_id"))
    lock = await _resolve_lock(body, scope)
    fresh_run_id = body.get("fresh_run_id")
    if not isinstance(fresh_run_id, str) or not fresh_run_id.strip():
        raise HTTPException(status_code=400, detail="fresh_run_id required (the recorded rerun)")
    records = await _load_records(scope)
    record = records.get(fresh_run_id.strip())
    if record is None:
        raise HTTPException(status_code=404, detail="fresh run not found in ledger (record the rerun first)")
    snapshot = current_snapshot(record, **_env_kwargs(body))
    return reproduce_with_lock(
        lock, current=snapshot, fresh_metrics=record.metrics,
        fresh_status=record.status, fresh_run_id=record.run_id,
    )