"""Split extracted literature text into retrieval chunks.

The PDF ingest text carries ``<!-- page: N -->`` markers; chunks remember
which page they came from so RAG answers can cite page numbers. Splitting
prefers paragraph boundaries, falls back to sentence/character cuts, and
keeps a small overlap so context isn't lost at chunk edges.
"""

from __future__ import annotations

import re

CHUNK_SIZE = 800
CHUNK_OVERLAP = 120
MIN_CHUNK = 80

_PAGE_RE = re.compile(r"<!--\s*page:\s*(\d+)\s*-->")
_OCR_RE = re.compile(r"<!--\s*ocr:\s*true\s*-->")


def chunk_text(text: str) -> list[dict]:
    """Return [{content, page, kind, chunk_index}] for the given marked-up text.

    ``kind`` is "ocr" for pages carrying an ``<!-- ocr: true -->`` marker
    (scanned pages recovered by OCR), else "text". Figure/table chunks are
    built separately by research/figures.py and appended by the caller.
    """
    # Walk the text page by page so every chunk knows its source page.
    segments: list[tuple[int | None, str]] = []
    pos = 0
    page: int | None = None
    for m in _PAGE_RE.finditer(text):
        if m.start() > pos:
            segments.append((page, text[pos : m.start()]))
        page = int(m.group(1))
        pos = m.end()
    if pos < len(text):
        segments.append((page, text[pos:]))
    if not segments:
        segments = [(None, text)]

    chunks: list[dict] = []
    for seg_page, seg in segments:
        kind = "ocr" if _OCR_RE.search(seg) else "text"
        seg = _OCR_RE.sub("", seg)
        for piece in _split_segment(seg):
            chunks.append(
                {"content": piece, "page": seg_page, "kind": kind, "chunk_index": len(chunks)}
            )
    return chunks


def _split_segment(seg: str) -> list[str]:
    seg = seg.strip()
    if not seg:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", seg) if p.strip()]
    pieces: list[str] = []
    buf = ""
    for para in paragraphs:
        if len(para) > CHUNK_SIZE:
            if buf:
                pieces.append(buf)
                buf = ""
            pieces.extend(_split_long(para))
            continue
        if buf and len(buf) + len(para) + 2 > CHUNK_SIZE:
            pieces.append(buf)
            # Overlap: carry the tail of the previous chunk into the next.
            buf = buf[-CHUNK_OVERLAP:] + "\n\n" + para
        else:
            buf = f"{buf}\n\n{para}" if buf else para
    if buf.strip():
        pieces.append(buf.strip())
    filtered = [p for p in pieces if len(p) >= MIN_CHUNK]
    return filtered if filtered else pieces


def _split_long(para: str) -> list[str]:
    """Hard-split an oversized paragraph on sentence ends, then characters."""
    sentences = re.split(r"(?<=[。！？.!?])\s+", para)  # noqa: RUF001
    pieces: list[str] = []
    buf = ""
    for sent in sentences:
        if len(sent) > CHUNK_SIZE:
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(sent), CHUNK_SIZE - CHUNK_OVERLAP):
                pieces.append(sent[i : i + CHUNK_SIZE])
            continue
        if buf and len(buf) + len(sent) + 1 > CHUNK_SIZE:
            pieces.append(buf)
            buf = buf[-CHUNK_OVERLAP:] + " " + sent
        else:
            buf = f"{buf} {sent}" if buf else sent
    if buf.strip():
        pieces.append(buf.strip())
    return pieces
