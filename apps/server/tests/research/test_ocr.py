"""Unit tests for local OCR (spec 09 §9.10 constraints).

Pure reading-order / normalization tests run everywhere; tests that touch the
RapidOCR engine are skipped when the optional ``local-ocr`` extra is absent.
"""

from __future__ import annotations

import pymupdf
import pytest

from polynoia.research import ocr


def test_config_default_off() -> None:
    assert ocr.OcrConfig().mode == "off"


def test_reading_order_single_column_sorts_by_y() -> None:
    # (cx, top_y, text) deliberately out of order; single column → sort by y.
    items = [(100.0, 300.0, "third"), (100.0, 100.0, "first"), (100.0, 200.0, "second")]
    ordered = ocr._reading_order(items, width=400)
    assert [t for _, _, t in ordered] == ["first", "second", "third"]


def test_reading_order_two_columns_left_then_right() -> None:
    # Left column x≈50, right column x≈350; engine return order interleaved.
    items = [
        (350.0, 100.0, "R1"),
        (50.0, 200.0, "L2"),
        (350.0, 200.0, "R2"),
        (50.0, 100.0, "L1"),
    ]
    ordered = ocr._reading_order(items, width=400)
    assert [t for _, _, t in ordered] == ["L1", "L2", "R1", "R2"]


def test_reading_order_empty() -> None:
    assert ocr._reading_order([], width=400) == []


@pytest.mark.skipif(not ocr.local_available(), reason="local-ocr extra not installed")
def test_probe_recognizes_synthetic_text() -> None:
    result = ocr.probe()
    assert result["ok"] is True
    assert "OCR" in result["sample"]


@pytest.mark.skipif(not ocr.local_available(), reason="local-ocr extra not installed")
def test_ocr_page_recovers_scan_and_orders_columns() -> None:
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=400, height=300)
        for i, t in enumerate(["Left one", "Left two", "Left three"]):
            page.insert_text((20, 50 + i * 30), t, fontsize=14)
        for i, t in enumerate(["Right one", "Right two", "Right three"]):
            page.insert_text((220, 50 + i * 30), t, fontsize=14)
        text = ocr.ocr_page(page)
    finally:
        doc.close()
    lines = [ln for ln in text.splitlines() if ln.strip()]
    assert lines[:3] == ["Left one", "Left two", "Left three"]
    assert lines[3:] == ["Right one", "Right two", "Right three"]


@pytest.mark.skipif(not ocr.local_available(), reason="local-ocr extra not installed")
def test_ocr_image_nfkc_normalizes_fullwidth() -> None:
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=300, height=100)
        page.insert_text((20, 50), "ＡＢＣ１２３", fontsize=22, fontname="china-s")  # noqa: RUF001
        pix = page.get_pixmap(dpi=200)
        text = ocr.ocr_image(pix.tobytes("png"), pix.width)
    finally:
        doc.close()
    assert "ABC123" in text.replace(" ", "")