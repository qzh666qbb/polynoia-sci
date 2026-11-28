"""API tests for the multimodal literature pipeline (spec 09 §9.5/§9.7).

Covers upload parse_stats + chunk kinds, reparse, the path-traversal-guarded
assets endpoint, delete cleanup, and the OCR/vision config endpoints.
"""

from __future__ import annotations

import random

import pymupdf
import pytest
from fastapi import HTTPException

from polynoia.api import literature_routes as lit_api
from polynoia.api import research_routes as rr
from polynoia.settings import settings
from polynoia.storage import repo as storage_repo
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine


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
    # Run the multimodal parse explicitly in tests instead of fire-and-forget.
    monkeypatch.setattr(lit_api, "_spawn", lambda coro: coro.close())
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


class _FakeRequest:
    def __init__(self, data: bytes):
        self._data = data

    async def body(self) -> bytes:
        return self._data


def _multimodal_pdf() -> bytes:
    random.seed(3)
    doc = pymupdf.open()
    p1 = doc.new_page(width=400, height=400)
    p1.insert_text((40, 60), "A study of multimodal retrieval. " * 3, fontsize=11)
    p2 = doc.new_page(width=400, height=400)
    x0, y0, cw, ch = 40, 40, 110, 30
    for c in range(3):
        p2.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * ch), color=(0, 0, 0), width=1)
    for r in range(4):
        p2.draw_line((x0, y0 + r * ch), (x0 + 2 * cw, y0 + r * ch), color=(0, 0, 0), width=1)
    for r, row in enumerate([["Method", "Score"], ["BERT", "88.5"], ["GPT", "91.2"]]):
        for c, cell in enumerate(row):
            p2.insert_text((x0 + c * cw + 6, y0 + r * ch + 20), cell, fontsize=12)
    src = pymupdf.open()
    sp = src.new_page(width=200, height=200)
    for _ in range(400):
        x = random.randint(0, 180)
        y = random.randint(0, 180)
        col = (random.random(), random.random(), random.random())
        sp.draw_rect(pymupdf.Rect(x, y, x + 20, y + 20), color=col, fill=col)
    pix = sp.get_pixmap(dpi=150)
    src.close()
    p3 = doc.new_page(width=400, height=400)
    p3.insert_image(pymupdf.Rect(40, 60, 240, 260), pixmap=pix)
    out = doc.tobytes()
    doc.close()
    return out


@pytest.mark.asyncio
async def test_upload_parse_stats_and_kinds(fresh_db) -> None:
    created = await lit_api.upload_literature(_FakeRequest(_multimodal_pdf()), name="mm.pdf")
    lit_id = created["id"]
    assert created["parse_stats"] is None  # filled by the background parse
    await lit_api._parse_multimodal(lit_id)

    got = await lit_api.get_literature(lit_id)
    assert got["parse_stats"] == {"ocr_pages": 0, "figures": 1, "tables": 1}

    async with SessionLocal() as db:
        chunks = await storage_repo.list_chunks(db, literature_id=lit_id)
    kinds = {c.kind for c in chunks}
    assert {"text", "figure", "table"} <= kinds
    fig = next(c for c in chunks if c.kind == "figure")
    assert fig.asset_path == f"{lit_id}/fig-1.png"
    assert (settings.files_dir / "literature" / lit_id / "fig-1.png").is_file()
    assert (settings.files_dir / "literature" / lit_id / "tbl-1.md").is_file()


@pytest.mark.asyncio
async def test_assets_endpoint_and_traversal_guard(fresh_db) -> None:
    created = await lit_api.upload_literature(_FakeRequest(_multimodal_pdf()), name="mm.pdf")
    lit_id = created["id"]
    await lit_api._parse_multimodal(lit_id)

    resp = await lit_api.serve_literature_asset(lit_id, "fig-1.png")
    assert resp.media_type == "image/png" and resp.body.startswith(b"\x89PNG")
    md = await lit_api.serve_literature_asset(lit_id, "tbl-1.md")
    assert md.media_type.startswith("text/markdown")

    for bad in ("../secret", "..", "a/b", ""):
        with pytest.raises(HTTPException) as ei:
            await lit_api.serve_literature_asset(lit_id, bad)
        assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await lit_api.serve_literature_asset("..", "fig-1.png")
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await lit_api.serve_literature_asset(lit_id, "missing.png")
    assert ei.value.status_code == 404


@pytest.mark.asyncio
async def test_reparse_and_delete_cleanup(fresh_db) -> None:
    created = await lit_api.upload_literature(_FakeRequest(_multimodal_pdf()), name="mm.pdf")
    lit_id = created["id"]
    await lit_api._parse_multimodal(lit_id)
    assets_dir = settings.files_dir / "literature" / lit_id
    assert assets_dir.is_dir()

    assert await lit_api.reparse_literature(lit_id) == {"ok": True, "job": "parsing"}
    await lit_api._parse_multimodal(lit_id)  # reparse is idempotent
    got = await lit_api.get_literature(lit_id)
    assert got["parse_stats"]["figures"] == 1

    with pytest.raises(HTTPException) as ei:
        await lit_api.reparse_literature("nonexistent")
    assert ei.value.status_code == 404

    await lit_api.delete_literature(lit_id)
    assert not assets_dir.exists()


@pytest.mark.asyncio
async def test_ocr_config_endpoints(fresh_db) -> None:
    assert (await rr.get_ocr_config())["mode"] == "off"
    view = await rr.put_ocr_config(rr.OcrConfigUpdate(mode="local"))
    assert view["mode"] == "local"
    assert (await rr.get_ocr_config())["mode"] == "local"
    with pytest.raises(HTTPException) as ei:
        await rr.put_ocr_config(rr.OcrConfigUpdate(mode="bogus"))
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei:
        await rr.put_ocr_config(rr.OcrConfigUpdate(mode="off"))
        await rr.test_ocr_config()
    assert ei.value.status_code == 400


@pytest.mark.asyncio
async def test_vision_config_write_only_key(fresh_db) -> None:
    view = await rr.put_vision_config(
        rr.VisionConfigUpdate(api_base_url="http://x/v1", api_model="vis", api_key="secret")
    )
    assert view["has_api_key"] is True and view["enabled"] is True
    assert "api_key" not in view
    got = await rr.get_vision_config()
    assert got["has_api_key"] is True and "api_key" not in got
    # Omitting the key keeps the stored one.
    again = await rr.put_vision_config(rr.VisionConfigUpdate(api_model="vis2"))
    assert again["has_api_key"] is True and again["api_model"] == "vis2"


def _mixed_scan_pdf() -> bytes:
    """Page 1 has a real text layer; page 2 is a full-page raster scan (no text)."""
    doc = pymupdf.open()
    p1 = doc.new_page(width=400, height=400)
    p1.insert_text(
        (40, 60),
        "Introduction. This paper studies optical character recognition for scans. " * 2,
        fontsize=11,
    )
    src = pymupdf.open()
    sp = src.new_page(width=400, height=400)
    lines = ["Scanned Page Heading", "Optical character recognition", "recovered from a raster scan."]
    for i, ln in enumerate(lines):
        sp.insert_text((40, 80 + i * 40), ln, fontsize=20)
    pix = sp.get_pixmap(dpi=200)
    src.close()
    p2 = doc.new_page(width=400, height=400)
    p2.insert_image(pymupdf.Rect(0, 0, 400, 400), pixmap=pix)
    out = doc.tobytes()
    doc.close()
    return out


def _pure_text_pdf() -> bytes:
    doc = pymupdf.open()
    for _ in range(2):
        p = doc.new_page(width=400, height=400)
        p.insert_text((40, 60), "A plain text page with a real text layer. " * 4, fontsize=11)
    out = doc.tobytes()
    doc.close()
    return out


@pytest.mark.skipif(not lit_api.ocr.local_available(), reason="local-ocr extra not installed")
def test_ocr_page_merge_acceptance(tmp_path, monkeypatch) -> None:
    # spec 09 §9.7①②⑧: scan page OCR'd + marked, text page never overwritten,
    # pure-text PDF triggers zero OCR, and reparse yields an identical chunk set.
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")
    local = lit_api.ocr.OcrConfig(mode="local")
    off_vis = lit_api.figures.VisionConfig()

    res = lit_api._parse_pdf_multimodal(_mixed_scan_pdf(), "scanlit", "Scan Paper", local, off_vis)
    assert res["stats"]["ocr_pages"] == 1
    assert res["stats"]["figures"] == 0  # a full-page scan is not a figure
    text = res["text"]
    assert "<!-- page: 1 -->" in text and "<!-- page: 2 -->" in text
    p1_seg, p2_seg = text.split("<!-- page: 2 -->")
    assert "Introduction." in p1_seg and "ocr: true" not in p1_seg  # text page untouched
    assert "ocr: true" in p2_seg  # scan page marked for provenance
    ocr_chunks = [c for c in res["chunks"] if c["kind"] == "ocr"]
    assert ocr_chunks and all(c["page"] == 2 for c in ocr_chunks)
    assert any("Scanned" in c["content"] for c in ocr_chunks)

    txt = lit_api._parse_pdf_multimodal(_pure_text_pdf(), "textlit", "Text Paper", local, off_vis)
    assert txt["stats"]["ocr_pages"] == 0
    assert "ocr: true" not in txt["text"]
    assert all(c["kind"] == "text" for c in txt["chunks"])

    def _sig(r: dict) -> list:
        return [(c["kind"], c["page"], c["content"]) for c in r["chunks"]]

    again = lit_api._parse_pdf_multimodal(_mixed_scan_pdf(), "scanlit", "Scan Paper", local, off_vis)
    assert _sig(again) == _sig(res)