"""API tests for the literature library routes (CRUD + PDF ingestion + BibTeX)."""

from __future__ import annotations

import pymupdf
import pytest
from fastapi import HTTPException

from polynoia.api import literature_routes as lit_api
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, engine


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")

    async def _noop_index(lit_id: str) -> None:
        return None

    monkeypatch.setattr(lit_api, "index_new_chunks", _noop_index)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


class _FakeRequest:
    def __init__(self, data: bytes):
        self._data = data

    async def body(self) -> bytes:
        return self._data


def _make_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "A Study of Retrieval Augmented Generation")
    page.insert_text((72, 100), "Abstract: We study RAG for scientific问答 tasks.")
    page.insert_text((72, 128), "DOI: 10.1234/example.2026.001")
    page.insert_text((72, 156), "1 Introduction")
    doc.set_metadata(
        {"title": "A Study of Retrieval Augmented Generation", "author": "Alice Smith, Bob Jones"}
    )
    data = doc.tobytes()
    doc.close()
    return data


@pytest.mark.asyncio
async def test_manual_crud_and_bibtex(fresh_db) -> None:
    created = await lit_api.create_literature(
        lit_api.LiteratureCreate(
            workspace_id="ws1",
            title="深度学习综述",
            authors=["张三"],
            year=2025,
            venue="计算机学报",
            tags=["survey"],
        )
    )
    lit_id = created["id"]
    assert created["status"] == "unread"

    items = await lit_api.list_literature(workspace_id="ws1")
    assert len(items) == 1
    got = await lit_api.get_literature(lit_id)
    assert got["title"] == "深度学习综述"

    updated = await lit_api.update_literature(lit_id, {"status": "included", "notes": "n"})
    assert updated["status"] == "included"

    bib = await lit_api.export_bibtex(workspace_id="ws1")
    text = bib.body.decode()
    assert "@article{" in text and "深度学习综述" in text and "2025" in text

    assert (await lit_api.delete_literature(lit_id)) == {"ok": True}
    with pytest.raises(HTTPException) as ei:
        await lit_api.get_literature(lit_id)
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_pdf_upload_ingestion(fresh_db) -> None:
    data = _make_pdf()
    created = await lit_api.upload_literature(
        _FakeRequest(data), name="rag.pdf", workspace_id="ws1"
    )
    assert created["title"] == "A Study of Retrieval Augmented Generation"
    assert created["authors"] == ["Alice Smith", "Bob Jones"]
    assert created["doi"] == "10.1234/example.2026.001"
    assert created["pdf_path"] and created["text_path"]

    pdf_resp = await lit_api.serve_literature_pdf(created["id"])
    assert pdf_resp.media_type == "application/pdf"
    assert pdf_resp.body.startswith(b"%PDF")

    text_resp = await lit_api.serve_literature_text(created["id"])
    body = text_resp.body.decode()
    assert "<!-- page: 1 -->" in body and "RAG" in body

    # Upload also splits the text into retrieval chunks; delete cascades.
    from polynoia.storage import repo as storage_repo
    from polynoia.storage.db import SessionLocal

    async with SessionLocal() as db:
        chunks = await storage_repo.list_chunks(db, literature_id=created["id"])
    assert chunks and chunks[0].page == 1

    # delete removes the on-disk artifacts too
    from pathlib import Path

    pdf_path, text_path = Path(created["pdf_path"]), Path(created["text_path"])
    await lit_api.delete_literature(created["id"])
    assert not pdf_path.exists() and not text_path.exists()
    async with SessionLocal() as db:
        assert await storage_repo.list_chunks(db, literature_id=created["id"]) == []


@pytest.mark.asyncio
async def test_upload_rejects_non_pdf(fresh_db) -> None:
    with pytest.raises(HTTPException) as ei:
        await lit_api.upload_literature(_FakeRequest(b"not a pdf"), name="x.pdf")
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await lit_api.upload_literature(_FakeRequest(b""), name="x.pdf")
    assert ei.value.status_code == 400
