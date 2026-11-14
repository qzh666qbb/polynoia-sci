"""Query-time evidence annotation for the literature RAG (RCS-style).

An optional cheap chat model (any OpenAI-compatible ``/chat/completions``
endpoint) re-ranks retrieved chunks, writes a grounded evidence summary per
chunk, and can run a contradiction-detection pass — the PaperQA2 RCS /
LitLLM attribution idea from the writing blueprint (§2.2).

Design constraints (blueprint §14.3):

* **Query-time only** — the embedding/index schema is untouched; old
  libraries keep working without a rebuild.
* **Backward compatible** — annotation ADDS fields (``relevance_score``,
  ``evidence_summary``) to search hits; every existing field stays.
* **Graceful degradation** — no model configured, network failure or
  malformed model output → plain cosine hits, never a broken search.

Cost control: one batched call for the top-N chunks (cheap model), content
truncated per chunk, summaries capped. The expensive model is reserved for
the writing/review agents, not for evidence plumbing.
"""

from __future__ import annotations

import json
import logging
import re

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage import repo as storage_repo

logger = logging.getLogger(__name__)

CONFIG_KEY = "evidence_config"
MAX_CHUNK_CHARS = 1200  # per-chunk prompt budget
MAX_SUMMARY_CHARS = 600


class EvidenceError(RuntimeError):
    """Raised when the evidence chat backend fails (network, auth, HTTP)."""


class EvidenceConfig(BaseModel):
    api_base_url: str = ""
    api_model: str = ""
    api_key: str = ""  # write-only toward the UI
    max_chunks: int = 8  # how many top hits get annotated per query

    @property
    def enabled(self) -> bool:
        return bool(self.api_base_url.strip() and self.api_model.strip())


async def load_evidence_config(session: AsyncSession) -> EvidenceConfig:
    raw = await storage_repo.get_research_setting(session, CONFIG_KEY)
    return EvidenceConfig(**(raw or {}))


async def save_evidence_config(session: AsyncSession, cfg: EvidenceConfig) -> None:
    await storage_repo.set_research_setting(session, CONFIG_KEY, cfg.model_dump())


def _chat(cfg: EvidenceConfig, system: str, user: str, *, max_tokens: int) -> str:
    """One OpenAI-compatible chat completion (sync; run via to_thread)."""
    url = cfg.api_base_url.rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    try:
        resp = httpx.post(
            url,
            json={
                "model": cfg.api_model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "temperature": 0,
                "max_tokens": max_tokens,
            },
            headers=headers,
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"] or ""
    except httpx.HTTPStatusError as exc:
        raise EvidenceError(
            f"证据模型返回 {exc.response.status_code}: {exc.response.text[:200]}"
        ) from exc
    except Exception as exc:
        raise EvidenceError(f"证据模型请求失败: {exc}") from exc


def _parse_json_array(text: str) -> list:
    """Tolerate code fences / prose around the JSON array."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("["), text.rfind("]")
    if start == -1 or end <= start:
        raise ValueError("no JSON array in model output")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, list):
        raise ValueError("model output is not a list")
    return data


_SYSTEM = (
    "你是科研证据评审员。只依据给定的文献片段回答，绝不引入外部知识或编造内容。"
    "输出必须是严格 JSON，不要输出任何其他文字。"
)


def _chunks_prompt(query: str, hits: list[dict]) -> str:
    lines = [f"研究问题：{query}", "", "候选文献片段："]
    for h in hits:
        content = (h.get("content") or "")[:MAX_CHUNK_CHARS]
        page = h.get("page")
        page_s = f"第{page}页" if page is not None else "页码未知"
        lines.append(
            f"\n[id={h['chunk_id']}] 《{h.get('title') or '未知文献'}》 {page_s}\n{content}"
        )
    return "\n".join(lines)


def probe(cfg: EvidenceConfig) -> None:
    """Connectivity check: one minimal chat call; raises EvidenceError on failure."""
    if not cfg.enabled:
        raise EvidenceError("请先填写 Base URL 和模型名")
    _chat(cfg, "只输出 OK", "连通性测试", max_tokens=8)


def annotate_hits(query: str, hits: list[dict], cfg: EvidenceConfig) -> list[dict]:
    """RCS pass: per-chunk relevance score + grounded evidence summary.

    Adds ``relevance_score`` (0–1, model-judged) and ``evidence_summary`` to
    the top-N hits and re-ranks them by that score; remaining hits keep their
    cosine order. Any failure returns the hits unchanged (plain RAG).
    """
    if not cfg.enabled or not hits:
        return hits
    n = min(max(cfg.max_chunks, 1), len(hits), 20)
    top, rest = hits[:n], hits[n:]
    user = (
        _chunks_prompt(query, top)
        + "\n\n任务：对每个片段输出与研究问题的相关性评分和证据摘要。"
        + '\n输出 JSON 数组，每项：{"id": "<片段id>", "relevance": <0-10整数>, '
        + '"summary": "<1-2句中文证据摘要：该片段针对研究问题说了什么，忠实原文，'
        + '不夸大；与问题无关就写明无关>"}'
        + "\n评分口径：10=直接回答研究问题的关键证据；7-9=强相关；4-6=部分相关；"
        + "1-3=弱相关；0=无关。必须覆盖全部片段，id 原样返回。"
    )
    try:
        raw = _chat(cfg, _SYSTEM, user, max_tokens=2000)
        items = _parse_json_array(raw)
    except (EvidenceError, ValueError, KeyError) as exc:
        logger.warning("evidence annotation skipped: %s", exc)
        return hits

    by_id: dict[str, dict] = {}
    for it in items:
        if not isinstance(it, dict):
            continue
        cid = str(it.get("id") or "")
        try:
            rel = float(it.get("relevance"))
        except (TypeError, ValueError):
            continue
        summary = str(it.get("summary") or "").strip()[:MAX_SUMMARY_CHARS]
        if cid and summary:
            by_id[cid] = {"relevance_score": min(max(rel, 0.0), 10.0) / 10.0,
                          "evidence_summary": summary}

    annotated: list[dict] = []
    unannotated: list[dict] = []
    for h in top:
        ann = by_id.get(str(h.get("chunk_id")))
        if ann:
            annotated.append({**h, **ann})
        else:
            unannotated.append(h)
    # Model-judged relevance first (desc); everything else keeps cosine order.
    annotated.sort(key=lambda h: h["relevance_score"], reverse=True)
    return annotated + unannotated + rest


def detect_contradictions(query: str, hits: list[dict], cfg: EvidenceConfig) -> list[dict]:
    """Optional pass: pairs of evidence blocks that make conflicting claims.

    Returns ``[{a, b, issue}]`` with chunk ids; empty list when nothing
    conflicts, the model is not configured, or the pass fails.
    """
    if not cfg.enabled or len(hits) < 2:
        return []
    n = min(max(cfg.max_chunks, 1), len(hits), 20)
    user = (
        _chunks_prompt(query, hits[:n])
        + "\n\n任务：找出针对研究问题做出相互矛盾论断的片段对（数字冲突、结论方向相反、"
        + "前提互斥）。仅报告片段文本中真实存在的矛盾，不推测。"
        + '\n输出 JSON 数组，每项：{"a": "<片段id>", "b": "<片段id>", "issue": "<一句话说明矛盾点>"}'
        + "\n没有矛盾则输出 []。"
    )
    try:
        raw = _chat(cfg, _SYSTEM, user, max_tokens=1000)
        items = _parse_json_array(raw)
    except (EvidenceError, ValueError, KeyError) as exc:
        logger.warning("contradiction pass skipped: %s", exc)
        return []
    valid_ids = {str(h.get("chunk_id")) for h in hits[:n]}
    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        a, b = str(it.get("a") or ""), str(it.get("b") or "")
        issue = str(it.get("issue") or "").strip()[:MAX_SUMMARY_CHARS]
        if a in valid_ids and b in valid_ids and a != b and issue:
            out.append({"a": a, "b": b, "issue": issue})
    return out
