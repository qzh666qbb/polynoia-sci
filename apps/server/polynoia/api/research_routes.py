"""Research RAG API — embedding config (local/API), index build, search.

The embedding API key is write-only: GET responses expose ``has_api_key``
instead of the key itself, and PUT keeps the stored key when the field is
omitted or empty.
"""

from __future__ import annotations

import asyncio
import re
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from polynoia.research import citations, external_search, figures, indexer, ocr
from polynoia.research.embeddings import (
    LOCAL_MODELS,
    EmbeddingConfig,
    EmbeddingError,
    get_embedder,
    load_config,
    local_available,
    model_id,
    save_config,
)
from polynoia.research.evidence import (
    EvidenceConfig,
    EvidenceError,
    annotate_hits,
    detect_contradictions,
    load_evidence_config,
    probe,
    save_evidence_config,
)
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()


def _checked_base_url(raw: str) -> str:
    url = raw.strip()
    if url:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise HTTPException(
                status_code=400, detail="Base URL 必须是合法的 http(s) 地址"
            )
    return url


def _config_view(cfg: EmbeddingConfig) -> dict:
    return {
        "mode": cfg.mode,
        "local_model": cfg.local_model,
        "api_base_url": cfg.api_base_url,
        "api_model": cfg.api_model,
        "has_api_key": bool(cfg.api_key),
        "local_available": local_available(),
        "models": LOCAL_MODELS,
    }


class EmbeddingConfigUpdate(BaseModel):
    mode: str = "local"
    local_model: str | None = None
    api_base_url: str | None = None
    api_model: str | None = None
    api_key: str | None = None  # empty/omitted → keep stored key


@router.get("/api/research/embedding-config")
async def get_embedding_config():
    async with SessionLocal() as db:
        cfg = await load_config(db)
    return _config_view(cfg)


@router.put("/api/research/embedding-config")
async def put_embedding_config(body: EmbeddingConfigUpdate):
    if body.mode not in {"local", "api"}:
        raise HTTPException(status_code=400, detail="mode 必须是 local 或 api")
    async with SessionLocal() as db:
        cfg = await load_config(db)
        cfg.mode = body.mode
        if body.local_model:
            cfg.local_model = body.local_model
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
        if cfg.mode == "api" and (not cfg.api_base_url or not cfg.api_model):
            raise HTTPException(status_code=400, detail="API 模式需要填写 Base URL 和模型名")
        await save_config(db, cfg)
        await db.commit()
    return _config_view(cfg)


@router.post("/api/research/embedding-config/test")
async def test_embedding_config(body: EmbeddingConfigUpdate | None = None):
    """Embed a probe sentence with the saved config (or unsaved overrides)."""
    async with SessionLocal() as db:
        cfg = await load_config(db)
    if body is not None:
        cfg.mode = body.mode or cfg.mode
        if body.local_model:
            cfg.local_model = body.local_model
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
    try:
        embedder = await asyncio.to_thread(get_embedder, cfg)
        vecs = await asyncio.to_thread(embedder.embed, ["Polynoia 嵌入连通性测试"])
    except EmbeddingError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"嵌入测试失败: {exc}") from exc
    return {"ok": True, "dim": len(vecs[0]), "mode": cfg.mode, "model_id": model_id(cfg)}


@router.get("/api/research/index/status")
async def get_index_status():
    async with SessionLocal() as db:
        return await indexer.index_status(db)


@router.post("/api/research/index/rebuild")
async def rebuild_index():
    if not indexer.start_rebuild():
        raise HTTPException(status_code=409, detail="索引正在构建中")
    return {"ok": True, "job": indexer.job_snapshot()}


class SearchBody(BaseModel):
    query: str
    workspace_id: str | None = None
    top_k: int = 5
    # None → annotate automatically when an evidence model is configured.
    with_evidence: bool | None = None
    detect_contradictions: bool = False


@router.post("/api/research/search")
async def search_literature(body: SearchBody):
    if not body.query.strip():
        raise HTTPException(status_code=400, detail="query is required")
    try:
        async with SessionLocal() as db:
            results = await indexer.search(
                db,
                body.query.strip(),
                workspace_id=body.workspace_id,
                top_k=min(max(body.top_k, 1), 20),
            )
            ecfg = await load_evidence_config(db)
    except EmbeddingError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    out: dict = {"results": results, "evidence_enabled": ecfg.enabled}
    if results and ecfg.enabled and body.with_evidence is not False:
        results = await asyncio.to_thread(
            annotate_hits, body.query.strip(), results, ecfg
        )
        out["results"] = results
    if body.detect_contradictions:
        if not ecfg.enabled:
            out["contradictions"] = []
            out["contradictions_note"] = "未配置证据模型, 矛盾检测不可用"
        else:
            out["contradictions"] = await asyncio.to_thread(
                detect_contradictions, body.query.strip(), results, ecfg
            )
    return out


def _evidence_config_view(cfg: EvidenceConfig) -> dict:
    return {
        "api_base_url": cfg.api_base_url,
        "api_model": cfg.api_model,
        "has_api_key": bool(cfg.api_key),
        "max_chunks": cfg.max_chunks,
        "enabled": cfg.enabled,
    }


class EvidenceConfigUpdate(BaseModel):
    api_base_url: str | None = None
    api_model: str | None = None
    api_key: str | None = None  # empty/omitted → keep stored key
    max_chunks: int | None = None


@router.get("/api/research/evidence-config")
async def get_evidence_config():
    async with SessionLocal() as db:
        cfg = await load_evidence_config(db)
    return _evidence_config_view(cfg)


@router.put("/api/research/evidence-config")
async def put_evidence_config(body: EvidenceConfigUpdate):
    async with SessionLocal() as db:
        cfg = await load_evidence_config(db)
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
        if body.max_chunks is not None:
            cfg.max_chunks = min(max(body.max_chunks, 1), 20)
        await save_evidence_config(db, cfg)
        await db.commit()
    return _evidence_config_view(cfg)


@router.post("/api/research/evidence-config/test")
async def test_evidence_config(body: EvidenceConfigUpdate | None = None):
    """Probe the evidence chat model with a one-chunk annotation call."""
    async with SessionLocal() as db:
        cfg = await load_evidence_config(db)
    if body is not None:
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
    if not cfg.enabled:
        raise HTTPException(status_code=400, detail="请先填写 Base URL 和模型名")
    try:
        await asyncio.to_thread(probe, cfg)
    except EvidenceError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "model": cfg.api_model}


# ── OCR config (spec 09 §9.5) ────────────────────────────────────────


def _ocr_config_view(cfg: ocr.OcrConfig) -> dict:
    return {"mode": cfg.mode, "local_available": ocr.local_available()}


class OcrConfigUpdate(BaseModel):
    mode: str = "off"


@router.get("/api/research/ocr-config")
async def get_ocr_config():
    async with SessionLocal() as db:
        cfg = await ocr.load_ocr_config(db)
    return _ocr_config_view(cfg)


@router.put("/api/research/ocr-config")
async def put_ocr_config(body: OcrConfigUpdate):
    if body.mode not in {"off", "local", "vision"}:
        raise HTTPException(status_code=400, detail="mode 必须是 off/local/vision")
    async with SessionLocal() as db:
        cfg = await ocr.load_ocr_config(db)
        cfg.mode = body.mode
        await ocr.save_ocr_config(db, cfg)
        await db.commit()
    return _ocr_config_view(cfg)


@router.post("/api/research/ocr-config/test")
async def test_ocr_config():
    async with SessionLocal() as db:
        cfg = await ocr.load_ocr_config(db)
    if cfg.mode == "off":
        raise HTTPException(status_code=400, detail="OCR 未启用")
    if cfg.mode == "local":
        try:
            return await asyncio.to_thread(ocr.probe)
        except ocr.OcrError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    async with SessionLocal() as db:
        vcfg = await figures.load_vision_config(db)
    if not vcfg.enabled:
        raise HTTPException(status_code=400, detail="vision 模式需要先配置视觉模型")
    try:
        await asyncio.to_thread(figures.probe, vcfg)
    except figures.VisionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "mode": "vision"}


# ── Vision config (spec 09 §9.5; independent from evidence-config) ───


def _vision_config_view(cfg: figures.VisionConfig) -> dict:
    return {
        "api_base_url": cfg.api_base_url,
        "api_model": cfg.api_model,
        "has_api_key": bool(cfg.api_key),
        "enabled": cfg.enabled,
    }


class VisionConfigUpdate(BaseModel):
    api_base_url: str | None = None
    api_model: str | None = None
    api_key: str | None = None  # empty/omitted → keep stored key


@router.get("/api/research/vision-config")
async def get_vision_config():
    async with SessionLocal() as db:
        cfg = await figures.load_vision_config(db)
    return _vision_config_view(cfg)


@router.put("/api/research/vision-config")
async def put_vision_config(body: VisionConfigUpdate):
    async with SessionLocal() as db:
        cfg = await figures.load_vision_config(db)
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
        await figures.save_vision_config(db, cfg)
        await db.commit()
    return _vision_config_view(cfg)


@router.post("/api/research/vision-config/test")
async def test_vision_config(body: VisionConfigUpdate | None = None):
    async with SessionLocal() as db:
        cfg = await figures.load_vision_config(db)
    if body is not None:
        if body.api_base_url is not None:
            cfg.api_base_url = _checked_base_url(body.api_base_url)
        if body.api_model is not None:
            cfg.api_model = body.api_model.strip()
        if body.api_key:
            cfg.api_key = body.api_key.strip()
    if not cfg.enabled:
        raise HTTPException(status_code=400, detail="请先填写 Base URL 和模型名")
    try:
        await asyncio.to_thread(figures.probe, cfg)
    except figures.VisionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "model": cfg.api_model}


class VerifyCitationsBody(BaseModel):
    citations: list[dict]
    inline_keys: list[str] | None = None


@router.post("/api/research/verify-citations")
async def verify_citations(body: VerifyCitationsBody):
    if not body.citations:
        raise HTTPException(status_code=400, detail="citations is required")
    if len(body.citations) > citations.MAX_CITATIONS:
        raise HTTPException(
            status_code=400, detail=f"一次最多核验 {citations.MAX_CITATIONS} 条引用"
        )
    async with SessionLocal() as db:
        return await citations.verify_batch(db, body.citations, body.inline_keys)


class CitationConfigUpdate(BaseModel):
    s2_api_key: str | None = None  # empty/omitted → keep stored key
    crossref_mailto: str | None = None


@router.get("/api/research/citation-config")
async def get_citation_config():
    async with SessionLocal() as db:
        cfg = await citations.load_citation_config(db)
    return {"has_s2_api_key": bool(cfg.s2_api_key), "crossref_mailto": cfg.crossref_mailto}


@router.put("/api/research/citation-config")
async def put_citation_config(body: CitationConfigUpdate):
    async with SessionLocal() as db:
        raw = await storage_repo.get_research_setting(db, citations.CONFIG_KEY) or {}
        if body.s2_api_key:
            raw["s2_api_key"] = body.s2_api_key.strip()
        if body.crossref_mailto is not None:
            mailto = body.crossref_mailto.strip()
            if mailto and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", mailto):
                raise HTTPException(
                    status_code=400, detail="Crossref mailto 必须是合法邮箱地址"
                )
            raw["crossref_mailto"] = mailto
        await storage_repo.set_research_setting(db, citations.CONFIG_KEY, raw)
        await db.commit()
        cfg = citations.CitationConfig(raw)
    return {"has_s2_api_key": bool(cfg.s2_api_key), "crossref_mailto": cfg.crossref_mailto}


class ExternalSearchConfigUpdate(BaseModel):
    # {server_id: {enabled?: bool, env?: {declared_key: value}}} — whitelist only.
    servers: dict[str, dict]


class ExternalSearchBody(BaseModel):
    query: str
    limit: int = 10
    sources: list[str] | None = None


@router.get("/api/research/external-search-config")
async def get_external_search_config():
    async with SessionLocal() as db:
        cfg = await external_search.load_external_config(db)
    return external_search.config_view(cfg)


@router.put("/api/research/external-search-config")
async def put_external_search_config(body: ExternalSearchConfigUpdate):
    async with SessionLocal() as db:
        cfg = await external_search.load_external_config(db)
        try:
            cfg = external_search.apply_update(cfg, body.servers)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await external_search.save_external_config(db, cfg)
        await db.commit()
    return external_search.config_view(cfg)


@router.post("/api/research/search-external")
async def search_external(body: ExternalSearchBody):
    if not body.query.strip():
        raise HTTPException(status_code=400, detail="query is required")
    async with SessionLocal() as db:
        try:
            return await external_search.search_external(
                db, body.query, limit=body.limit, sources=body.sources
            )
        except external_search.ExternalSearchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
