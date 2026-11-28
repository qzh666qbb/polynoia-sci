"""Local OCR for scanned PDF pages (spec 09 §9.3 A / §9.10).

RapidOCR (ONNX PP-OCR) is an optional extra (``local-ocr``); the import is
deferred so installs without it still upload text PDFs normally. Models ship
inside the wheel — no runtime download, local-first. Two hard constraints from
the §9.10 calibration: NFKC-normalize recognized text, and sort two-column
pages by detection-box coordinates (never the engine's return order, which
scrambles reading order across columns).
"""

from __future__ import annotations

import importlib.util
import unicodedata

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage import repo as storage_repo

CONFIG_KEY = "ocr_config"
OCR_DPI = 200
# A gap between box x-centers wider than this fraction of the page width is
# treated as a column boundary (§9.10 reading-order constraint).
_COLUMN_GAP_FRAC = 0.25


class OcrError(RuntimeError):
    """Raised when the OCR backend fails (missing dep, render, engine)."""


class OcrConfig(BaseModel):
    mode: str = "off"  # off | local | vision


async def load_ocr_config(session: AsyncSession) -> OcrConfig:
    raw = await storage_repo.get_research_setting(session, CONFIG_KEY)
    return OcrConfig(**(raw or {}))


async def save_ocr_config(session: AsyncSession, cfg: OcrConfig) -> None:
    await storage_repo.set_research_setting(session, CONFIG_KEY, cfg.model_dump())


def local_available() -> bool:
    return importlib.util.find_spec("rapidocr") is not None


_ENGINE = None


def _get_engine():
    global _ENGINE
    if _ENGINE is None:
        try:
            from rapidocr import RapidOCR
        except ImportError as exc:
            raise OcrError("本地 OCR 需要 rapidocr: uv sync --extra local-ocr") from exc
        try:
            _ENGINE = RapidOCR()
        except Exception as exc:
            raise OcrError(f"OCR 引擎加载失败: {exc}") from exc
    return _ENGINE


def _reading_order(items: list[tuple[float, float, str]], width: int) -> list[tuple]:
    """Order (cx, top_y, text) boxes: split columns by x-center gap, then sort
    each column top-to-bottom. Single-column pages just sort by y."""
    if not items:
        return []
    by_x = sorted(items, key=lambda it: it[0])
    split: float | None = None
    if len(by_x) >= 2 and width > 0:
        best_gap = 0.0
        for i in range(1, len(by_x)):
            gap = by_x[i][0] - by_x[i - 1][0]
            if gap > best_gap:
                best_gap = gap
                split = (by_x[i - 1][0] + by_x[i][0]) / 2
        if best_gap < _COLUMN_GAP_FRAC * width:
            split = None
    if split is None:
        return sorted(items, key=lambda it: (it[1], it[0]))
    left = sorted((it for it in items if it[0] < split), key=lambda it: (it[1], it[0]))
    right = sorted((it for it in items if it[0] >= split), key=lambda it: (it[1], it[0]))
    return left + right


def ocr_image(img_bytes: bytes, width: int) -> str:
    """OCR raw image bytes; returns NFKC-normalized text in reading order."""
    engine = _get_engine()
    try:
        result = engine(img_bytes)
    except Exception as exc:
        raise OcrError(f"OCR 识别失败: {exc}") from exc
    boxes = getattr(result, "boxes", None)
    txts = getattr(result, "txts", None) or ()
    if boxes is None or len(txts) == 0:
        return ""
    items: list[tuple[float, float, str]] = []
    for box, txt in zip(boxes, txts, strict=False):
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        cx = sum(xs) / len(xs)
        top = min(ys)
        items.append((cx, top, unicodedata.normalize("NFKC", str(txt)).strip()))
    ordered = _reading_order([it for it in items if it[2]], width)
    return "\n".join(t for _, _, t in ordered).strip()


def ocr_page(page) -> str:
    """Render a PDF page at OCR_DPI and OCR it (scanned-page recovery)."""
    pix = page.get_pixmap(dpi=OCR_DPI)
    return ocr_image(pix.tobytes("png"), pix.width)


def probe() -> dict:
    """Load the engine and OCR a tiny synthetic page; raises OcrError on failure."""
    import pymupdf

    doc = pymupdf.open()
    try:
        page = doc.new_page(width=240, height=90)
        page.insert_text((12, 48), "OCR 测试 test", fontsize=20, fontname="china-s")
        pix = page.get_pixmap(dpi=150)
        img = pix.tobytes("png")
        width = pix.width
    finally:
        doc.close()
    text = ocr_image(img, width)
    return {"ok": True, "sample": text[:80]}