"""Figure/table extraction + vision captions for the literature RAG (spec 09).

Tables are extracted deterministically (pymupdf ``find_tables`` → markdown, no
model, numbers preserved). Figures are extracted to disk and captioned by an
optional vision chat model (OpenAI-compatible, temperature=0, image blocks —
the same call shape as evidence._chat with user content upgraded to blocks).

Quality discipline (spec 09 §9.2): a caption is a MODEL-GENERATED interpretation,
never the paper's own text. Every figure/table chunk carries ``kind`` and a
structured honest prefix so writers know to re-check the original image.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path

import httpx
import pymupdf
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage import repo as storage_repo

logger = logging.getLogger(__name__)

CONFIG_KEY = "vision_config"
MIN_FIGURE_BYTES = 2048  # skip tiny icons/bullets/rules
MAX_FIGURES = 40
MAX_TABLES = 40
CAPTION_MAX_TOKENS = 400

_CAPTION_SYSTEM = (
    "你是科研图表解读员。只描述图中实际可见的内容：坐标轴含义、数据趋势、关键数值、"
    "图例与结论。绝不编造图中没有的信息，也不引入外部知识。用中文简洁输出，不超过 200 字。"
)
_TRANSCRIBE_SYSTEM = (
    "你是文献转写员。逐字转写页面图片中可见的正文文字，保持原有段落与阅读顺序（双栏先左后右）。"
    "只输出转写文字，不要解读、不要编造看不清的内容。"
)


class VisionError(RuntimeError):
    """Raised when the vision chat backend fails (network, auth, HTTP)."""


class VisionConfig(BaseModel):
    api_base_url: str = ""
    api_model: str = ""
    api_key: str = ""  # write-only toward the UI

    @property
    def enabled(self) -> bool:
        return bool(self.api_base_url.strip() and self.api_model.strip())


async def load_vision_config(session: AsyncSession) -> VisionConfig:
    raw = await storage_repo.get_research_setting(session, CONFIG_KEY)
    return VisionConfig(**(raw or {}))


async def save_vision_config(session: AsyncSession, cfg: VisionConfig) -> None:
    await storage_repo.set_research_setting(session, CONFIG_KEY, cfg.model_dump())


def _caption_chat(
    cfg: VisionConfig,
    img: bytes,
    mime: str,
    prompt: str,
    *,
    system: str = _CAPTION_SYSTEM,
    max_tokens: int = CAPTION_MAX_TOKENS,
) -> str:
    """One OpenAI-compatible vision completion (sync; run via to_thread)."""
    url = cfg.api_base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    data_url = f"data:{mime};base64,{base64.b64encode(img).decode()}"
    try:
        resp = httpx.post(
            url,
            json={
                "model": cfg.api_model,
                "messages": [
                    {"role": "system", "content": system},
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    },
                ],
                "temperature": 0,
                "max_tokens": max_tokens,
            },
            headers=headers,
            timeout=120,
        )
        resp.raise_for_status()
        return (resp.json()["choices"][0]["message"]["content"] or "").strip()
    except httpx.HTTPStatusError as exc:
        raise VisionError(
            f"视觉模型返回 {exc.response.status_code}: {exc.response.text[:200]}"
        ) from exc
    except Exception as exc:
        raise VisionError(f"视觉模型请求失败: {exc}") from exc


def transcribe_page(cfg: VisionConfig, page) -> str:
    """Vision-mode OCR fallback (spec 09 §9.3 C): transcribe a rendered page."""
    img = page.get_pixmap(dpi=200).tobytes("png")
    return _caption_chat(
        cfg,
        img,
        "image/png",
        "逐字转写这一页的正文文字。",
        system=_TRANSCRIBE_SYSTEM,
        max_tokens=2000,
    )


def probe(cfg: VisionConfig) -> None:
    """Connectivity check: caption a tiny synthetic image; raises VisionError."""
    doc = pymupdf.open()
    try:
        page = doc.new_page(width=160, height=120)
        page.draw_rect(pymupdf.Rect(20, 20, 140, 100), color=(0, 0, 1), width=2)
        img = page.get_pixmap(dpi=120).tobytes("png")
    finally:
        doc.close()
    _caption_chat(cfg, img, "image/png", "用一句话描述这张图。")


def _figure_prefix(no: int, page: int | None, title: str, *, captioned: bool) -> str:
    page_s = f"页 {page}" if page is not None else "页 ?"
    tag = "模型生成解读" if captioned else "未生成解读"
    return f"[图 {no} | {page_s} | {tag} | {title or '未知文献'}]"


def _table_prefix(no: int, page: int | None, title: str) -> str:
    page_s = f"页 {page}" if page is not None else "页 ?"
    return f"[表 {no} | {page_s} | 确定性抽取 | {title or '未知文献'}]"


def _to_png(img: bytes) -> tuple[bytes, str]:
    """Normalize extracted image bytes to PNG (consistent assets + vision mime)."""
    try:
        pix = pymupdf.Pixmap(img)
        if pix.n - pix.alpha > 3:  # CMYK → RGB
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        return pix.tobytes("png"), "image/png"
    except Exception:
        return img, "image/png"


def extract_figures(
    doc: pymupdf.Document,
    assets_dir: Path,
    lit_id: str,
    title: str,
    cfg: VisionConfig,
) -> list[dict]:
    """Extract embedded figures to disk + caption them. Returns chunk dicts
    (content/page/kind/asset_path; chunk_index assigned by the caller).

    Images are deduped by xref so a figure referenced on several pages is
    stored once. Caption failures are marked honestly, never fabricated.
    """
    assets_dir.mkdir(parents=True, exist_ok=True)
    seen: set[int] = set()
    chunks: list[dict] = []
    no = 0
    for page_index in range(doc.page_count):
        if no >= MAX_FIGURES:
            break
        page = doc[page_index]
        page_area = abs(page.rect.width * page.rect.height) or 1.0
        for info in page.get_images(full=True):
            xref = info[0]
            if xref in seen:
                continue
            seen.add(xref)
            # Skip full-page images (scanned pages): the page itself, already
            # recovered by OCR — not an embedded figure (spec 09 §9.7①).
            try:
                rects = page.get_image_rects(xref)
            except Exception:
                rects = []
            if any(abs(r.width * r.height) >= 0.8 * page_area for r in rects):
                continue
            try:
                extracted = doc.extract_image(xref)
            except Exception:
                continue
            raw = extracted.get("image") or b""
            if len(raw) < MIN_FIGURE_BYTES:
                continue
            no += 1
            img, mime = _to_png(raw)
            name = f"fig-{no}.png"
            (assets_dir / name).write_bytes(img)
            asset_path = f"{lit_id}/{name}"
            if cfg.enabled:
                try:
                    caption = _caption_chat(
                        cfg, img, mime, "解读这张科研图表的内容、趋势与关键数值。"
                    )
                    body = caption or "[caption 失败]"
                except VisionError as exc:
                    logger.info("figure caption failed (%s): %s", name, exc)
                    body = "[caption 失败]"
                prefix = _figure_prefix(no, page_index + 1, title, captioned=True)
            else:
                body = "[未配置视觉模型，图已落盘，无解读]"
                prefix = _figure_prefix(no, page_index + 1, title, captioned=False)
            chunks.append(
                {
                    "content": f"{prefix} {body}",
                    "page": page_index + 1,
                    "kind": "figure",
                    "asset_path": asset_path,
                }
            )
            if no >= MAX_FIGURES:
                break
    return chunks


def extract_tables(
    doc: pymupdf.Document, assets_dir: Path, lit_id: str, title: str
) -> list[dict]:
    """Deterministic table extraction → markdown chunks (no model)."""
    assets_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[dict] = []
    no = 0
    for page_index in range(doc.page_count):
        if no >= MAX_TABLES:
            break
        page = doc[page_index]
        try:
            finder = page.find_tables()
        except Exception:
            continue
        for table in getattr(finder, "tables", []) or []:
            if no >= MAX_TABLES:
                break
            try:
                markdown = (table.to_markdown() or "").strip()
            except Exception:
                continue
            if not markdown:
                continue
            no += 1
            name = f"tbl-{no}.md"
            (assets_dir / name).write_text(markdown, encoding="utf-8")
            prefix = _table_prefix(no, page_index + 1, title)
            chunks.append(
                {
                    "content": f"{prefix}\n{markdown}",
                    "page": page_index + 1,
                    "kind": "table",
                    "asset_path": f"{lit_id}/{name}",
                }
            )
    return chunks