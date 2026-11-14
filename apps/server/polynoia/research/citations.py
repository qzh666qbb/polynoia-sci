"""Citation verification against Crossref / Semantic Scholar.

The writing blueprint's second defense line (§2.5): after generation, check
that every reference actually exists and that in-text citations match the
reference list. Two paths (§15.4):

* **DOI path** (STEM default) — resolve the DOI, compare title/year/authors.
* **Bibliographic fallback** (humanities) — no DOI: title+author+year search;
  primary sources (史料/访谈/档案) are never force-fitted into DOI lookup —
  they get a ``manual_review`` verdict with their provenance recorded.

Engineering constraints: polite rate limits (Crossref ≤10 rps, S2 ≤1 rps),
persistent cache in the research-settings KV store (no schema change), and
per-citation error isolation — one bad network call never sinks the batch.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import re
import threading
import time
from datetime import UTC, datetime

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage import repo as storage_repo

logger = logging.getLogger(__name__)

CONFIG_KEY = "citations_config"
CACHE_PREFIX = "citcache:"
CACHE_TTL_DAYS = 30
MAX_CITATIONS = 50
CROSSREF = "https://api.crossref.org"
S2 = "https://api.semanticscholar.org/graph/v1"

# host → (lock, last_request_monotonic, min_interval_seconds)
_LIMITERS: dict[str, tuple[threading.Lock, float, float]] = {
    "crossref": (threading.Lock(), 0.0, 0.12),  # polite pool ≤10 rps
    "s2": (threading.Lock(), 0.0, 1.05),  # ≤1 rps
}


class CitationConfig:
    def __init__(self, raw: dict | None = None):
        raw = raw or {}
        self.s2_api_key = str(raw.get("s2_api_key") or "")
        self.crossref_mailto = str(raw.get("crossref_mailto") or "")


async def load_citation_config(session: AsyncSession) -> CitationConfig:
    return CitationConfig(await storage_repo.get_research_setting(session, CONFIG_KEY))


def normalize_doi(doi: str) -> str:
    doi = (doi or "").strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    return doi.removeprefix("doi:").strip()


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", (title or "").lower()).strip()


def _title_sim(a: str, b: str) -> float:
    na, nb = _norm_title(a), _norm_title(b)
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def _surnames(authors) -> list[str]:
    if isinstance(authors, str):
        authors = [a.strip() for a in re.split(r"[;,，]| and ", authors) if a.strip()]
    out = []
    for a in authors or []:
        if isinstance(a, dict):
            a = a.get("family") or a.get("name") or ""
        parts = str(a).replace(",", " ").split()
        if parts:
            out.append(parts[-1].lower())
    return out


def _metadata_match(citation: dict, found: dict) -> tuple[bool, str]:
    """Compare a lookup result against the claimed citation."""
    sim = _title_sim(citation.get("title", ""), found.get("title", ""))
    if found.get("title") and sim < 0.85:
        return False, f"标题不符 (相似度 {sim:.2f})"
    cy, fy = citation.get("year"), found.get("year")
    if cy and fy and abs(int(cy) - int(fy)) > 1:
        return False, f"年份不符 ({cy} vs {fy})"
    ca, fa = _surnames(citation.get("authors")), _surnames(found.get("authors"))
    if ca and fa and not set(ca) & set(fa):
        return False, "作者不符"
    return True, ""


def _throttle(host: str) -> None:
    lock, _, interval = _LIMITERS[host]
    with lock:
        last = _LIMITERS[host][1]
        wait = interval - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
        _LIMITERS[host] = (lock, time.monotonic(), interval)


def _get_json(host: str, url: str, cfg: CitationConfig, params: dict | None = None):
    _throttle(host)
    headers = {"User-Agent": "Polynoia/0.2 (citation verifier)"}
    if host == "crossref" and cfg.crossref_mailto:
        params = {**(params or {}), "mailto": cfg.crossref_mailto}
    if host == "s2" and cfg.s2_api_key:
        headers["x-api-key"] = cfg.s2_api_key
    resp = httpx.get(url, params=params, headers=headers, timeout=20)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


def _found_view(data: dict, source: str) -> dict:
    return {
        "doi": normalize_doi((data.get("externalIds") or {}).get("DOI", ""))
        or normalize_doi(data.get("DOI", "")),
        "title": data.get("title") or "",
        "year": data.get("year") or (data.get("issued", {}).get("date-parts", [[None]])[0][0]),
        "authors": data.get("authors") or [],
        "source": source,
    }


def _crossref_item_view(item: dict) -> dict:
    return {
        "DOI": item.get("DOI", ""),
        "title": (item.get("title") or [""])[0],
        "year": (item.get("issued", {}).get("date-parts") or [[None]])[0][0],
        "authors": [
            {"family": a.get("family", ""), "name": a.get("given", "")}
            for a in item.get("author") or []
        ],
    }


def verify_one_sync(citation: dict, cfg: CitationConfig) -> dict:
    """Verify a single citation. Never raises; network issues → status=error."""
    source_type = (citation.get("source_type") or "secondary").strip().lower()
    if source_type == "primary":
        prov = str(citation.get("provenance") or "").strip()
        return {
            "status": "manual_review",
            "note": (
                "一手材料不走 DOI 核验, 待人工核验出处"
                + (f": {prov}" if prov else "（缺出处记录：版本/馆藏/访谈编号）")
            ),
        }

    doi = normalize_doi(citation.get("doi") or "")
    title = str(citation.get("title") or "").strip()
    if not doi and not title:
        return {"status": "manual_review", "note": "缺少 DOI 与标题, 无法自动核验, 待人工核验"}

    try:
        if doi:
            data = _get_json("crossref", f"{CROSSREF}/works/{doi}", cfg)
            if data is not None:
                found = _found_view(_crossref_item_view(data["message"]), "crossref")
                ok, why = _metadata_match(citation, found)
                if ok:
                    return {"status": "verified", "matched": found}
                return {"status": "mismatch", "matched": found, "note": f"DOI 存在但{why}"}
            # Crossref 404 → try Semantic Scholar before declaring not_found.
            data = _get_json(
                "s2", f"{S2}/paper/DOI:{doi}", cfg, {"fields": "title,year,authors,externalIds"}
            )
            if data is not None:
                found = _found_view(data, "s2")
                ok, why = _metadata_match(citation, found)
                if ok:
                    return {"status": "verified", "matched": found}
                return {"status": "mismatch", "matched": found, "note": f"DOI 存在但{why}"}
            return {"status": "not_found", "note": f"DOI {doi} 在 Crossref/S2 均不存在"}

        # Bibliographic fallback (humanities / no DOI).
        authors = citation.get("authors")
        author_s = authors if isinstance(authors, str) else " ".join(
            (a.get("family") or a.get("name") or "") if isinstance(a, dict) else str(a)
            for a in authors or []
        )
        query = " ".join(x for x in (title, author_s, str(citation.get("year") or "")) if x)
        data = _get_json(
            "crossref", f"{CROSSREF}/works", cfg, {"query.bibliographic": query, "rows": 3}
        )
        for item in (data or {}).get("message", {}).get("items", []):
            found = _found_view(_crossref_item_view(item), "crossref")
            ok, _ = _metadata_match(citation, found)
            if ok and _title_sim(title, found["title"]) >= 0.85:
                return {"status": "matched", "matched": found}
        data = _get_json(
            "s2", f"{S2}/paper/search", cfg,
            {"query": title, "fields": "title,year,authors,externalIds", "limit": 3},
        )
        for item in (data or {}).get("data", []):
            found = _found_view(item, "s2")
            ok, _ = _metadata_match(citation, found)
            if ok and _title_sim(title, found["title"]) >= 0.85:
                return {"status": "matched", "matched": found}
        return {
            "status": "not_found",
            "note": "书目检索无匹配（可能未收录/信息有误）, 待人工核验",
        }
    except Exception as exc:
        logger.info("citation verification error: %s", exc)
        return {"status": "error", "note": f"核验请求失败: {exc}"}


def _cache_key(citation: dict) -> str:
    basis = {
        "doi": normalize_doi(citation.get("doi") or ""),
        "title": _norm_title(citation.get("title") or ""),
        "authors": _surnames(citation.get("authors")),
        "year": citation.get("year"),
        "source_type": citation.get("source_type") or "secondary",
    }
    digest = hashlib.sha1(json.dumps(basis, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return CACHE_PREFIX + digest[:24]


async def verify_batch(
    session: AsyncSession, citations: list[dict], inline_keys: list[str] | None = None
) -> dict:
    cfg = await load_citation_config(session)
    results: list[dict] = []
    for c in citations[:MAX_CITATIONS]:
        key = _cache_key(c)
        cached = await storage_repo.get_research_setting(session, key)
        verdict = None
        if cached and cached.get("checked_at"):
            try:
                age = datetime.now(UTC) - datetime.fromisoformat(cached["checked_at"])
                if age.days < CACHE_TTL_DAYS:
                    verdict = cached.get("verdict")
            except ValueError:
                verdict = None
        if verdict is None:
            verdict = await asyncio.to_thread(verify_one_sync, c, cfg)
            if verdict.get("status") != "error":
                await storage_repo.set_research_setting(
                    session, key,
                    {"checked_at": datetime.now(UTC).isoformat(), "verdict": verdict},
                )
                await session.commit()
        results.append({**c, **verdict})

    consistency = None
    if inline_keys is not None:
        ref_keys = {str(c.get("key")) for c in citations if c.get("key")}
        used = {str(k) for k in inline_keys}
        consistency = {
            "missing_in_references": sorted(used - ref_keys),
            "uncited_references": sorted(ref_keys - used),
        }

    counts = {s: 0 for s in ("verified", "matched", "mismatch", "not_found", "manual_review", "error")}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    checkable = len(results) - counts["manual_review"] - counts["error"]
    truth_rate = (
        round((counts["verified"] + counts["matched"]) / checkable, 4) if checkable else None
    )
    return {
        "results": results,
        "consistency": consistency,
        "summary": {**counts, "total": len(results), "truth_rate": truth_rate},
    }
