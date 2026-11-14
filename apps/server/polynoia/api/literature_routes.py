"""Literature library API — CRUD, PDF ingestion, BibTeX export.

PDF bytes and extracted text live under ``files_dir/literature/<id>.{pdf,md}``;
the DB keeps metadata only. Upload follows the raw-body convention of
``/api/upload`` (filename in ?name=, bytes in body).
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel

from polynoia.domain.entities import Literature, new_ulid
from polynoia.research.chunking import chunk_text
from polynoia.research.indexer import index_new_chunks
from polynoia.research.pdf_ingest import extract_pdf
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.db import SessionLocal

router = APIRouter()

MAX_PDF_BYTES = 50 * 1024 * 1024

_bg_tasks: set[asyncio.Task] = set()


def _lit_dir() -> Path:
    d = settings.files_dir / "literature"
    d.mkdir(parents=True, exist_ok=True)
    return d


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
    if chunks:
        task = asyncio.create_task(index_new_chunks(lit_id))
        _bg_tasks.add(task)
        task.add_done_callback(_bg_tasks.discard)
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
