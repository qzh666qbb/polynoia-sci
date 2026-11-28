"""Unit tests for figure/table extraction + vision captions (spec 09 §9.4/§9.7)."""

from __future__ import annotations

import random

import pymupdf

from polynoia.research import figures


def _noisy_pixmap() -> pymupdf.Pixmap:
    random.seed(7)
    src = pymupdf.open()
    page = src.new_page(width=200, height=200)
    for _ in range(400):
        x = random.randint(0, 180)
        y = random.randint(0, 180)
        col = (random.random(), random.random(), random.random())
        page.draw_rect(pymupdf.Rect(x, y, x + 20, y + 20), color=col, fill=col)
    pix = page.get_pixmap(dpi=150)
    src.close()
    return pix


def _table_pdf() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    data = [["Method", "Score"], ["BERT", "88.5"], ["GPT", "91.2"]]
    x0, y0, cw, ch = 40, 40, 110, 30
    for c in range(3):
        page.draw_line((x0 + c * cw, y0), (x0 + c * cw, y0 + 3 * ch), color=(0, 0, 0), width=1)
    for r in range(4):
        page.draw_line((x0, y0 + r * ch), (x0 + 2 * cw, y0 + r * ch), color=(0, 0, 0), width=1)
    for r, row in enumerate(data):
        for c, cell in enumerate(row):
            page.insert_text((x0 + c * cw + 6, y0 + r * ch + 20), cell, fontsize=12)
    out = doc.tobytes()
    doc.close()
    return out


def _figure_pdf(full_page: bool = False) -> bytes:
    pix = _noisy_pixmap()
    doc = pymupdf.open()
    page = doc.new_page(width=400, height=400)
    page.insert_text((30, 30), "Body text page.", fontsize=12)
    rect = pymupdf.Rect(0, 0, 400, 400) if full_page else pymupdf.Rect(40, 60, 240, 260)
    page.insert_image(rect, pixmap=pix)
    out = doc.tobytes()
    doc.close()
    return out


def test_vision_config_default_disabled() -> None:
    cfg = figures.VisionConfig()
    assert cfg.enabled is False
    assert figures.VisionConfig(api_base_url="http://x", api_model="m").enabled is True


def test_extract_tables_deterministic(tmp_path) -> None:
    doc = pymupdf.open(stream=_table_pdf(), filetype="pdf")
    try:
        chunks = figures.extract_tables(doc, tmp_path / "lit", "lit", "Table Paper")
    finally:
        doc.close()
    assert len(chunks) == 1
    c = chunks[0]
    assert c["kind"] == "table"
    assert c["asset_path"] == "lit/tbl-1.md"
    assert "88.5" in c["content"] and "91.2" in c["content"]
    assert "确定性抽取" in c["content"]
    assert (tmp_path / "lit" / "tbl-1.md").is_file()


def test_extract_figures_without_vision(tmp_path) -> None:
    doc = pymupdf.open(stream=_figure_pdf(), filetype="pdf")
    try:
        chunks = figures.extract_figures(doc, tmp_path / "lit", "lit", "Fig Paper", figures.VisionConfig())
    finally:
        doc.close()
    assert len(chunks) == 1
    c = chunks[0]
    assert c["kind"] == "figure"
    assert c["asset_path"] == "lit/fig-1.png"
    assert "未生成解读" in c["content"]
    assert (tmp_path / "lit" / "fig-1.png").is_file()


def test_full_page_scan_not_a_figure(tmp_path) -> None:
    doc = pymupdf.open(stream=_figure_pdf(full_page=True), filetype="pdf")
    try:
        chunks = figures.extract_figures(doc, tmp_path / "lit", "lit", "Scan", figures.VisionConfig())
    finally:
        doc.close()
    assert chunks == []


def test_caption_success(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(figures, "_caption_chat", lambda *a, **k: "这是一张上升趋势图")
    cfg = figures.VisionConfig(api_base_url="http://x", api_model="m")
    doc = pymupdf.open(stream=_figure_pdf(), filetype="pdf")
    try:
        chunks = figures.extract_figures(doc, tmp_path / "lit", "lit", "Fig Paper", cfg)
    finally:
        doc.close()
    assert "这是一张上升趋势图" in chunks[0]["content"]
    assert "模型生成解读" in chunks[0]["content"]


def test_caption_failure_marked_not_fabricated(tmp_path, monkeypatch) -> None:
    def _boom(*a, **k):
        raise figures.VisionError("network down")

    monkeypatch.setattr(figures, "_caption_chat", _boom)
    cfg = figures.VisionConfig(api_base_url="http://x", api_model="m")
    doc = pymupdf.open(stream=_figure_pdf(), filetype="pdf")
    try:
        chunks = figures.extract_figures(doc, tmp_path / "lit", "lit", "Fig Paper", cfg)
    finally:
        doc.close()
    assert "[caption 失败]" in chunks[0]["content"]
    assert (tmp_path / "lit" / "fig-1.png").is_file()