"""Literature library API — CRUD, PDF ingestion, BibTeX export.

PDF bytes and extracted text live under ``files_dir/literature/<id>.{pdf,md}``;
the DB keeps metadata only. Upload follows the raw-body convention of
``/api/upload`` (filename in ?name=, bytes in body).
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path

import pymupdf
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from polynoia.domain.entities import Literature, new_ulid
from polynoia.research import figures, ocr
from polynoia.research.chunking import chunk_text
from polynoia.research.indexer import index_new_chunks
from polynoia.research.pdf_ingest import extract_pdf, is_text_empty
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 50 * 1024 * 1024

_bg_tasks: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)
    task.add_done_callback(_bg_tasks.discard)


def _lit_dir() -> Path:
    d = settings.files_dir / "literature"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _parse_pdf_multimodal(
    data: bytes, lit_id: str, title: str, ocr_cfg: ocr.OcrConfig, vis_cfg: figures.VisionConfig
) -> dict:
    """Sync worker: OCR empty pages + extract figures/tables → augmented chunks.

    Text pages are never overwritten; OCR only fills pages with no usable text
    and marks them ``<!-- ocr: true -->``. Returns {text, chunks, stats}.
    """
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        assets_dir = _lit_dir() / lit_id
        page_texts: list[str] = []
        ocr_pages = 0
        for i in range(doc.page_count):
            page = doc[i]
            txt = page.get_text()
            marker = f"<!-- page: {i + 1} -->"
            if is_text_empty(txt):
                recovered = ""
                if ocr_cfg.mode == "local":
                    try:
                        recovered = ocr.ocr_page(page)
                    except ocr.OcrError as exc:
                        logger.info("OCR page %s failed for %s: %s", i + 1, lit_id, exc)
                elif ocr_cfg.mode == "vision" and vis_cfg.enabled:
                    try:
                        recovered = figures.transcribe_page(vis_cfg, page)
                    except figures.VisionError as exc:
                        logger.info("vision OCR page %s failed: %s", i + 1, exc)
                if recovered.strip():
                    ocr_pages += 1
                    page_texts.append(f"{marker}\n<!-- ocr: true -->\n{recovered}")
                    continue
            page_texts.append(f"{marker}\n{txt}")
        text = "\n\n".join(page_texts)
        chunks = chunk_text(text)
        fig_chunks = figures.extract_figures(doc, assets_dir, lit_id, title, vis_cfg)
        tbl_chunks = figures.extract_tables(doc, assets_dir, lit_id, title)
        all_chunks = chunks + fig_chunks + tbl_chunks
        for idx, c in enumerate(all_chunks):
            c["chunk_index"] = idx
        stats = {
            "ocr_pages": ocr_pages,
            "figures": len(fig_chunks),
            "tables": len(tbl_chunks),
        }
        return {"text": text, "chunks": all_chunks, "stats": stats}
    finally:
        doc.close()


async def _parse_multimodal(lit_id: str) -> None:
    """Best-effort background multimodal parse + re-index; never raises."""
    try:
        async with SessionLocal() as db:
            lit = await storage_repo.get_literature(db, lit_id)
            ocr_cfg = await ocr.load_ocr_config(db)
            vis_cfg = await figures.load_vision_config(db)
        if lit is None or not lit.pdf_path or not Path(lit.pdf_path).is_file():
            return
        data = Path(lit.pdf_path).read_bytes()
        result = await asyncio.to_thread(
            _parse_pdf_multimodal, data, lit_id, lit.title, ocr_cfg, vis_cfg
        )
        stats = result["stats"]
        async with SessionLocal() as db:
            # Only rewrite text/chunks when the parse actually added something;
            # a plain text PDF with no assets keeps its initial upload chunks.
            if stats["ocr_pages"] or stats["figures"] or stats["tables"]:
                if lit.text_path:
                    Path(lit.text_path).write_text(result["text"], encoding="utf-8")
                await storage_repo.replace_chunks(db, lit_id, result["chunks"])
            await storage_repo.update_literature(db, lit_id, {"parse_stats": stats})
            await db.commit()
        await index_new_chunks(lit_id)
    except Exception as exc:
        logger.info("multimodal parse skipped for %s: %s", lit_id, exc)


class LiteratureCreate(BaseModel):
    workspace_id: str | None = None
    title: str
    authors: list[str] = []
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    url: str | None = None
    abstract: str | None = None
    tags: list[str] = []
    notes: str = ""
    status: str = "unread"


@router.get("/api/literature")
async def list_literature(
    workspace_id: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    q: str | None = None,
):
    async with SessionLocal() as db:
        items = await storage_repo.list_literature(
            db, workspace_id=workspace_id, status=status, tag=tag, query=q
        )
    return [it.model_dump(mode="json") for it in items]


@router.post("/api/literature")
async def create_literature(body: LiteratureCreate):
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="title is required")
    lit = Literature(**body.model_dump())
    async with SessionLocal() as db:
        await storage_repo.create_literature(db, lit)
        await db.commit()
    return lit.model_dump(mode="json")


@router.post("/api/literature/upload")
async def upload_literature(
    request: Request, name: str = "paper.pdf", workspace_id: str | None = None
):
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty upload")
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(status_code=413, detail="PDF 过大(上限 50MB)")
    if not data.startswith(b"%PDF"):
        raise HTTPException(status_code=400, detail="仅支持 PDF 文件")

    try:
        parsed = extract_pdf(data)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"PDF 解析失败: {exc}") from exc

    lit_id = new_ulid()
    pdf_path = _lit_dir() / f"{lit_id}.pdf"
    text_path = _lit_dir() / f"{lit_id}.md"
    pdf_path.write_bytes(data)
    text_path.write_text(parsed["text"], encoding="utf-8")

    fallback_title = re.sub(r"\.pdf$", "", name, flags=re.IGNORECASE).strip()
    lit = Literature(
        id=lit_id,
        workspace_id=workspace_id,
        title=(parsed["title"] or fallback_title or "未命名文献")[:512],
        authors=parsed["authors"],
        year=parsed["year"],
        venue=parsed["venue"],
        doi=parsed["doi"],
        abstract=parsed["abstract"],
        pdf_path=str(pdf_path),
        text_path=str(text_path),
    )
    chunks = chunk_text(parsed["text"])
    async with SessionLocal() as db:
        await storage_repo.create_literature(db, lit)
        if chunks:
            await storage_repo.replace_chunks(db, lit_id, chunks)
        await db.commit()
    # OCR + figure/table parse + indexing run in the background so upload never
    # blocks on them (spec 09 §9.5/§9.6). parse_stats is filled when it finishes.
    _spawn(_parse_multimodal(lit_id))
    return lit.model_dump(mode="json")


def _bibtex_key(lit: Literature) -> str:
    surname = ""
    if lit.authors:
        surname = re.sub(r"[^a-zA-Z]", "", lit.authors[0].split()[-1]).lower()
    word = ""
    for w in re.findall(r"[a-zA-Z]+", lit.title):
        if w.lower() not in {"a", "an", "the", "on", "of", "for", "and", "in", "to"}:
            word = w.lower()
            break
    return f"{surname or 'anon'}{lit.year or ''}{word}"


def _bibtex_escape(value: str) -> str:
    return re.sub(r"([&%$#_{}])", r"\\\1", value)


def _to_bibtex(lit: Literature) -> str:
    fields = [
        ("title", _bibtex_escape(lit.title)),
        ("author", " and ".join(_bibtex_escape(a) for a in lit.authors)),
    ]
    if lit.year:
        fields.append(("year", str(lit.year)))
    if lit.venue:
        fields.append(("journal", _bibtex_escape(lit.venue)))
    if lit.doi:
        fields.append(("doi", lit.doi))
    if lit.url:
        fields.append(("url", lit.url))
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields if v)
    return f"@article{{{_bibtex_key(lit)},\n{body}\n}}"


@router.get("/api/literature/export/bibtex")
async def export_bibtex(workspace_id: str | None = None):
    async with SessionLocal() as db:
        items = await storage_repo.list_literature(db, workspace_id=workspace_id)
    text = "\n\n".join(_to_bibtex(it) for it in items) + "\n"
    return Response(content=text, media_type="application/x-bibtex; charset=utf-8")


@router.get("/api/literature/{lit_id}")
async def get_literature(lit_id: str):
    async with SessionLocal() as db:
        lit = await storage_repo.get_literature(db, lit_id)
    if lit is None:
        raise HTTPException(status_code=404, detail="literature not found")
    return lit.model_dump(mode="json")


@router.patch("/api/literature/{lit_id}")
async def update_literature(lit_id: str, body: dict):
    async with SessionLocal() as db:
        lit = await storage_repo.update_literature(db, lit_id, body)
        await db.commit()
    if lit is None:
        raise HTTPException(status_code=404, detail="literature not found")
    return lit.model_dump(mode="json")


@router.delete("/api/literature/{lit_id}")
async def delete_literature(lit_id: str):
    async with SessionLocal() as db:
        lit = await storage_repo.get_literature(db, lit_id)
        deleted = await storage_repo.delete_literature(db, lit_id)
        await db.commit()
    if not deleted:
        raise HTTPException(status_code=404, detail="literature not found")
    if lit is not None:
        for p in (lit.pdf_path, lit.text_path):
            if p:
                Path(p).unlink(missing_ok=True)
        shutil.rmtree(_lit_dir() / lit_id, ignore_errors=True)
    return {"ok": True}


@router.get("/api/literature/{lit_id}/pdf")
async def serve_literature_pdf(lit_id: str):
    async with SessionLocal() as db:
        lit = await storage_repo.get_literature(db, lit_id)
    if lit is None or not lit.pdf_path or not Path(lit.pdf_path).is_file():
        raise HTTPException(status_code=404, detail="PDF not found")
    return Response(content=Path(lit.pdf_path).read_bytes(), media_type="application/pdf")


@router.get("/api/literature/{lit_id}/text")
async def serve_literature_text(lit_id: str):
    async with SessionLocal() as db:
        lit = await storage_repo.get_literature(db, lit_id)
    if lit is None or not lit.text_path or not Path(lit.text_path).is_file():
        raise HTTPException(status_code=404, detail="extracted text not found")
    return Response(
        content=Path(lit.text_path).read_text(encoding="utf-8"),
        media_type="text/markdown; charset=utf-8",
    )


@router.post("/api/literature/{lit_id}/reparse")
async def reparse_literature(lit_id: str):
    """Re-run OCR + figure/table parse on the stored PDF (background)."""
    async with SessionLocal() as db:
        lit = await storage_repo.get_literature(db, lit_id)
    if lit is None or not lit.pdf_path or not Path(lit.pdf_path).is_file():
        raise HTTPException(status_code=404, detail="PDF not found")
    _spawn(_parse_multimodal(lit_id))
    return {"ok": True, "job": "parsing"}


_ASSET_MEDIA = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".md": "text/markdown; charset=utf-8",
}


@router.get("/api/literature/{lit_id}/assets/{name}")
async def serve_literature_asset(lit_id: str, name: str):
    """Serve a figure/table asset, confined to this paper's directory (spec 09
    §9.5, path-traversal guarded like the spec 08 file endpoint)."""
    if not lit_id.isalnum():
        raise HTTPException(status_code=400, detail="invalid literature id")
    if "/" in name or "\\" in name or name in {"", ".", ".."}:
        raise HTTPException(status_code=400, detail="invalid asset name")
    base = (_lit_dir() / lit_id).resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(status_code=404, detail="asset not found")
    media = _ASSET_MEDIA.get(target.suffix.lower(), "application/octet-stream")
    return Response(content=target.read_bytes(), media_type=media)
