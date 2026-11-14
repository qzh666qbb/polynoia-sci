"""Venue-template matching + semantic indexing (spec 02 §2.6 / 08 §8.6).

Match priority: ISSN exact → normalized venue name / alias → embedding cosine
fallback → honest empty (NEVER silently substitute a near venue). The library
is user-level global (workspace_id=NULL) plus the project's private templates;
only ``confirmed`` profiles are matchable.

Embeddings reuse the literature RAG backend (``research.embeddings``) — zero
new dependency. They are computed best-effort at confirm time over the venue
name+aliases; if no backend is configured, name/ISSN matching still works and
the semantic fallback is simply skipped.

Honest boundary (08 §8.12⑤): short venue names are easy to mis-match, so the
cosine threshold is conservative and NEEDS calibration on a small sample. The
default errs toward "no hit → guide upload" rather than a silent wrong venue.
"""

from __future__ import annotations

import asyncio
import logging
import re
from array import array

import numpy as np
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.domain.entities import VenueTemplate
from polynoia.research.embeddings import get_embedder, load_config
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

logger = logging.getLogger(__name__)

# Conservative cosine floor for short-text venue matching. 待核实/标定 (08 §8.12⑤):
# tune on a small sample of real venue names; prefer a miss over a wrong venue.
SEMANTIC_THRESHOLD = 0.82


def normalize_name(s: str) -> str:
    """Lowercase, drop punctuation, collapse whitespace (08 §8.6)."""
    s = (s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def normalize_issn(s: str) -> str:
    """ISSN exact-match key: keep digits + check digit X, uppercase."""
    return re.sub(r"[^0-9Xx]", "", s or "").upper()


def embedding_text(tpl: VenueTemplate) -> str:
    parts = [tpl.venue_name, *tpl.aliases]
    if tpl.publisher:
        parts.append(tpl.publisher)
    return " ".join(p for p in parts if p)


def _encode(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def _year_warning(tpl: VenueTemplate, target_year: str | None) -> str | None:
    if not target_year:
        return None
    tpl_year = (tpl.year_edition or "").strip()
    if tpl_year and tpl_year != target_year.strip():
        return (
            f"库中模版年份版为 {tpl_year}，与本次目标 {target_year} 不一致；"
            "请人工确认是否复用，不静默套用 (02 §2.6)。"
        )
    if not tpl_year:
        return f"库中模版未标年份版，本次目标为 {target_year}；请人工确认适用性。"
    return None


def _summary(
    tpl: VenueTemplate, score: float, match_type: str, target_year: str | None
) -> dict:
    return {
        "template_id": tpl.id,
        "venue_name": tpl.venue_name,
        "aliases": tpl.aliases,
        "publisher": tpl.publisher,
        "issn": tpl.issn,
        "template_type": tpl.template_type,
        "year_edition": tpl.year_edition,
        "version": tpl.version,
        "status": tpl.status,
        "score": round(float(score), 4),
        "match_type": match_type,
        "warning": _year_warning(tpl, target_year),
    }


async def _semantic_matches(
    session: AsyncSession, templates: list[VenueTemplate], query: str, top_k: int
) -> list[tuple[VenueTemplate, float]]:
    embedded = [t for t in templates if t.embedding]
    if not embedded:
        return []
    try:
        cfg = await load_config(session)
        embedder = await asyncio.to_thread(get_embedder, cfg)
        qvec = (await asyncio.to_thread(embedder.embed, [query]))[0]
    except Exception as exc:  # backend unavailable / network / auth — skip, don't fail
        logger.info("template semantic match skipped: %s", exc)
        return []
    q = np.asarray(qvec, dtype=np.float32)
    mat = np.stack([np.frombuffer(t.embedding, dtype=np.float32) for t in embedded])
    if mat.shape[1] != q.shape[0]:
        logger.info("template embedding dim mismatch — rebuild needed")
        return []
    q = q / max(float(np.linalg.norm(q)), 1e-10)
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    mat = mat / np.maximum(norms, 1e-10)
    scores = mat @ q
    out = [(tpl, float(scores[i])) for i, tpl in enumerate(embedded)]
    out = [(t, s) for t, s in out if s >= SEMANTIC_THRESHOLD]
    out.sort(key=lambda x: -x[1])
    return out[: max(1, top_k)]


async def match_templates(
    session: AsyncSession,
    query: str = "",
    *,
    issn: str | None = None,
    workspace_id: str | None = None,
    year_edition: str | None = None,
    top_k: int = 5,
) -> list[dict]:
    """Return ranked confirmed-template matches. Empty list = honest miss
    (guide the user to upload; never substitute a near venue)."""
    templates = await storage_repo.list_confirmed_templates(session, workspace_id=workspace_id)
    if not templates:
        return []
    matches: dict[str, dict] = {}

    def _add(tpl: VenueTemplate, score: float, match_type: str) -> None:
        prev = matches.get(tpl.id)
        if prev is None or score > prev["score"]:
            matches[tpl.id] = _summary(tpl, score, match_type, year_edition)

    # 1. ISSN exact (strongest key)
    nissn = normalize_issn(issn or "")
    if nissn:
        for tpl in templates:
            if tpl.issn and normalize_issn(tpl.issn) == nissn:
                _add(tpl, 1.0, "issn")

    # 2. normalized venue name / alias
    nq = normalize_name(query)
    if nq:
        for tpl in templates:
            if normalize_name(tpl.venue_name) == nq:
                _add(tpl, 1.0, "name")
            elif any(normalize_name(a) == nq for a in tpl.aliases):
                _add(tpl, 0.95, "alias")

    # 3. semantic fallback — only when no exact/name/alias hit (兜底, not noise)
    if not matches and nq:
        for tpl, score in await _semantic_matches(session, templates, query, top_k):
            _add(tpl, score, "semantic")

    ranked = sorted(matches.values(), key=lambda m: -m["score"])
    return ranked[: max(1, top_k)]


async def index_template_embedding(template_id: str) -> None:
    """Best-effort embedding write at confirm time; never raises (mirrors
    literature index_new_chunks). Skipped when no backend is configured."""
    try:
        async with SessionLocal() as db:
            tpl = await storage_repo.get_template(db, template_id)
            if tpl is None:
                return
            cfg = await load_config(db)
        embedder = await asyncio.to_thread(get_embedder, cfg)
        vec = (await asyncio.to_thread(embedder.embed, [embedding_text(tpl)]))[0]
        async with SessionLocal() as db:
            await storage_repo.set_template_embedding(db, template_id, _encode(vec))
            await db.commit()
    except Exception as exc:
        logger.info("template embedding skipped for %s: %s", template_id, exc)


async def rebuild_template_embeddings() -> dict:
    """Re-embed every confirmed template (config change / index repair)."""
    async with SessionLocal() as db:
        templates = await storage_repo.list_confirmed_templates(db)
        cfg = await load_config(db)
    if not templates:
        return {"done": 0, "total": 0}
    embedder = await asyncio.to_thread(get_embedder, cfg)
    texts = [embedding_text(t) for t in templates]
    vecs = await asyncio.to_thread(embedder.embed, texts)
    async with SessionLocal() as db:
        for tpl, vec in zip(templates, vecs, strict=True):
            await storage_repo.set_template_embedding(db, tpl.id, _encode(vec))
        await db.commit()
    return {"done": len(templates), "total": len(templates)}