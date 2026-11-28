"""PDF metadata + full-text extraction for the literature library.

Heuristic, dependency-light ingestion: PyMuPDF metadata first, first-page
regex fallbacks. Agents can refine records later via the literature API.
The extracted text keeps ``<!-- page: N -->`` markers so retrieval can cite
page numbers.
"""

from __future__ import annotations

import re

import pymupdf

MAX_TEXT_CHARS = 2_000_000

# A page with fewer than this many non-whitespace characters is treated as a
# scanned/image page and handed to OCR (spec 09 §9.6; threshold §9.9.5). Text
# pages are never overwritten — OCR only fills pages that have no usable text.
EMPTY_PAGE_CHARS = 20


def is_text_empty(text: str) -> bool:
    """True when a PDF page carries no usable extracted text (scan candidate)."""
    return len(text.strip()) < EMPTY_PAGE_CHARS


_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _split_authors(raw: str) -> list[str]:
    parts = re.split(r",|;|\band\b", raw)
    return [p.strip() for p in parts if p.strip()][:50]


def _guess_title(first_page: str) -> str | None:
    lines = [ln.strip() for ln in first_page.splitlines() if ln.strip()]
    for ln in lines[:8]:
        if len(ln) >= 12 and not ln.lower().startswith(("arxiv", "doi", "http")):
            return ln[:512]
    return None


_AUTHOR_STOP_RE = re.compile(
    r"abstract|doi|arxiv|http|keywords|university|institute|department|@"
    r"|proceedings|conference|journal|transactions|\b(19|20)\d{2}\b",
    re.IGNORECASE,
)
_NAME_PART_RE = re.compile(r"^[A-Za-z\u00c0-\u024f\u4e00-\u9fff .'-]{2,60}$")


def _looks_like_name(part: str) -> bool:
    if not _NAME_PART_RE.match(part):
        return False
    if re.fullmatch(r"[\u4e00-\u9fff·]{2,4}", part):
        return True
    words = part.split()
    return 2 <= len(words) <= 5


def _guess_authors(first_page: str, title: str | None) -> list[str]:
    """Author line heuristic: the comma/and-separated name line right below
    the title, before any abstract/affiliation/venue marker. Conservative —
    returns [] rather than garbage when nothing name-like is found."""
    lines = [ln.strip() for ln in first_page.splitlines() if ln.strip()]
    start = 0
    if title:
        for i, ln in enumerate(lines[:8]):
            if ln == title or ln.startswith(title[:60]):
                start = i + 1
                break
    for ln in lines[start : start + 6]:
        if title and (ln == title or ln.startswith(title[:60])):
            continue
        if _AUTHOR_STOP_RE.search(ln):
            return []
        if len(ln) < 8 or len(ln) > 300 or any(ch.isdigit() for ch in ln):
            continue
        parts = _split_authors(ln)
        if not parts or not all(_looks_like_name(p) for p in parts):
            continue
        # A lone name-like line is only trusted once we're past the title.
        if len(parts) == 1 and start == 0:
            continue
        return parts
    return []


def _guess_abstract(first_page: str) -> str | None:
    m = re.search(
        r"\babstract\b[:\s—-]*(.{80,3000}?)(?=\n\s*(?:1[\s.]|introduction|keywords|index terms))",
        first_page,
        re.IGNORECASE | re.DOTALL,
    )
    if m:
        return re.sub(r"\s+", " ", m.group(1)).strip()[:3000]
    return None


def extract_pdf(data: bytes) -> dict:
    """Return {title, authors, year, venue, doi, abstract, text, page_count}."""
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        meta = doc.metadata or {}
        pages: list[str] = []
        for i, page in enumerate(doc, start=1):
            pages.append(f"<!-- page: {i} -->\n{page.get_text()}")
            if sum(len(p) for p in pages) > MAX_TEXT_CHARS:
                break
        text = "\n\n".join(pages)
        first_page = doc[0].get_text() if doc.page_count else ""
        head = "\n".join(p.get_text() for p in doc[:2]) if doc.page_count else ""

        title = (meta.get("title") or "").strip() or _guess_title(first_page)
        authors = _split_authors(meta.get("author") or "") or _guess_authors(first_page, title)
        doi_m = _DOI_RE.search(head)
        doi = doi_m.group(1).rstrip(".,;)") if doi_m else None
        year = None
        for source in (meta.get("creationDate") or "", first_page[:1500]):
            ym = _YEAR_RE.search(source)
            if ym:
                year = int(ym.group(0))
                break
        return {
            "title": title,
            "authors": authors,
            "year": year,
            "venue": None,
            "doi": doi,
            "abstract": _guess_abstract(first_page),
            "text": text,
            "page_count": doc.page_count,
        }
    finally:
        doc.close()
