"""Vector index over literature chunks: background rebuild + cosine search.

Embeddings are float32 BLOBs in SQLite; search is a numpy brute-force
cosine pass — plenty fast for a personal literature library and keeps the
stack dependency-free (no sqlite-vec / external vector DB).

The index is global (one embedding config per install); workspace scoping
is applied at search time. ``index_meta`` records which backend+model
produced the stored vectors so config changes mark the index stale.
"""

from __future__ import annotations

import asyncio
import logging
from array import array
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.research.chunking import chunk_text
from polynoia.research.embeddings import (
    EmbeddingError,
    get_embedder,
    load_config,
    local_available,
    model_id,
)
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

logger = logging.getLogger(__name__)

META_KEY = "index_meta"
EMBED_BATCH = 64

_JOB: dict = {"state": "idle", "done": 0, "total": 0, "error": None}
_JOB_TASK: asyncio.Task | None = None


def _encode(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def job_snapshot() -> dict:
    return dict(_JOB)


def start_rebuild() -> bool:
    """Launch a full index rebuild. Returns False if one is already running."""
    global _JOB_TASK
    if _JOB["state"] == "running":
        return False
    _JOB.update(state="running", done=0, total=0, error=None)
    _JOB_TASK = asyncio.create_task(_run_rebuild())
    return True


async def _backfill_chunks() -> None:
    """Re-chunk papers ingested before chunking existed (text on disk, no rows)."""
    async with SessionLocal() as db:
        for lit in await storage_repo.list_literature(db):
            if not lit.text_path or not Path(lit.text_path).is_file():
                continue
            if await storage_repo.list_chunks(db, literature_id=lit.id):
                continue
            chunks = chunk_text(Path(lit.text_path).read_text(encoding="utf-8"))
            if chunks:
                await storage_repo.replace_chunks(db, lit.id, chunks)
        await db.commit()


async def _run_rebuild() -> None:
    try:
        await _backfill_chunks()
        async with SessionLocal() as db:
            cfg = await load_config(db)
        embedder = await asyncio.to_thread(get_embedder, cfg)
        async with SessionLocal() as db:
            chunks = await storage_repo.list_chunks(db)
        _JOB["total"] = len(chunks)
        for i in range(0, len(chunks), EMBED_BATCH):
            batch = chunks[i : i + EMBED_BATCH]
            vecs = await asyncio.to_thread(embedder.embed, [c.content for c in batch])
            pairs = [(c.id, _encode(v)) for c, v in zip(batch, vecs, strict=True)]
            async with SessionLocal() as db:
                await storage_repo.set_chunk_embeddings(db, pairs)
                await db.commit()
            _JOB["done"] += len(batch)
        meta = {
            "model_id": model_id(cfg),
            "mode": cfg.mode,
            "dim": embedder.dim,
            "built_at": datetime.now(UTC).isoformat(),
        }
        async with SessionLocal() as db:
            await storage_repo.set_research_setting(db, META_KEY, meta)
            await db.commit()
        _JOB["state"] = "done"
    except Exception as exc:
        logger.warning("index rebuild failed: %s", exc)
        _JOB["state"] = "error"
        _JOB["error"] = str(exc)


async def index_status(session: AsyncSession) -> dict:
    total, embedded = await storage_repo.count_chunks(session)
    meta = await storage_repo.get_research_setting(session, META_KEY)
    cfg = await load_config(session)
    stale = bool(embedded) and (meta is None or meta.get("model_id") != model_id(cfg))
    return {
        "total_chunks": total,
        "embedded_chunks": embedded,
        "meta": meta,
        "stale": stale,
        "job": job_snapshot(),
        "local_available": local_available(),
        "config_model_id": model_id(cfg),
    }


async def search(
    session: AsyncSession,
    query: str,
    *,
    workspace_id: str | None = None,
    top_k: int = 5,
) -> list[dict]:
    """Cosine top-k over embedded chunks, joined with literature metadata."""
    cfg = await load_config(session)
    meta = await storage_repo.get_research_setting(session, META_KEY)
    if meta is not None and meta.get("model_id") != model_id(cfg):
        raise EmbeddingError("嵌入配置已变更, 请先重建索引")
    chunks = await storage_repo.list_chunks(session, workspace_id=workspace_id)
    if not chunks:
        return []
    embedded = [c for c in chunks if c.embedding]
    if not embedded:
        raise EmbeddingError("向量索引为空, 请先上传文献并构建索引")

    embedder = await asyncio.to_thread(get_embedder, cfg)
    qvec = (await asyncio.to_thread(embedder.embed, [query]))[0]
    q = np.asarray(qvec, dtype=np.float32)
    mat = np.stack([np.frombuffer(c.embedding, dtype=np.float32) for c in embedded])
    if mat.shape[1] != q.shape[0]:
        raise EmbeddingError("索引维度与当前嵌入模型不一致, 请重建索引")
    q = q / max(float(np.linalg.norm(q)), 1e-10)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = mat / np.maximum(norms, 1e-10)
    scores = mat @ q
    order = np.argsort(-scores)[: max(1, top_k)]

    lits = {it.id: it for it in await storage_repo.list_literature(session)}
    results: list[dict] = []
    for i in order:
        c = embedded[int(i)]
        lit = lits.get(c.literature_id)
        results.append(
            {
                "score": float(scores[int(i)]),
                "chunk_id": c.id,
                "literature_id": c.literature_id,
                "title": lit.title if lit else "",
                "authors": lit.authors if lit else [],
                "year": lit.year if lit else None,
                "page": c.page,
                "chunk_index": c.chunk_index,
                "content": c.content,
                "kind": c.kind,
                "asset_path": c.asset_path,
            }
        )
    return results


async def index_new_chunks(literature_id: str) -> None:
    """Best-effort auto-index right after upload; never raises.

    Skipped while a full rebuild is running (it will cover these chunks)
    or when the configured backend is unavailable — the user can always
    rebuild manually from the UI.
    """
    if _JOB["state"] == "running":
        return
    try:
        async with SessionLocal() as db:
            cfg = await load_config(db)
        embedder = await asyncio.to_thread(get_embedder, cfg)
        async with SessionLocal() as db:
            chunks = await storage_repo.list_chunks(
                db, literature_id=literature_id, only_missing_embedding=True
            )
            if not chunks:
                return
            vecs = await asyncio.to_thread(embedder.embed, [c.content for c in chunks])
            pairs = [(c.id, _encode(v)) for c, v in zip(chunks, vecs, strict=True)]
            await storage_repo.set_chunk_embeddings(db, pairs)
            await storage_repo.set_research_setting(
                db,
                META_KEY,
                {
                    "model_id": model_id(cfg),
                    "mode": cfg.mode,
                    "dim": embedder.dim,
                    "built_at": datetime.now(UTC).isoformat(),
                },
            )
            await db.commit()
    except Exception as exc:
        logger.info("auto-index skipped for %s: %s", literature_id, exc)
