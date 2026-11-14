"""External academic search via whitelisted, version-pinned MCP servers.

Blueprint P0-D (《多智能体写作平台借鉴蓝图》§2.2/§13.4): complement the local
literature RAG with external sources (arXiv / multi-source paper search /
Zotero). The CLI adapters are fail-closed ``polynoia-mcp-only`` — third-party
MCP servers are NEVER mounted into the agent's harness directly. Instead the
Polynoia backend acts as an MCP *client* to a fixed catalog of permissively
licensed servers and exposes ONE audited, role-gated tool (``search_papers``).

Security model (blueprint §9: 白名单 + pin 版本 + 安装前审读):

* **Whitelist** — only the catalog ids below are accepted; commands are built
  from pinned ``package==version`` pairs, never from user-supplied strings.
* **Explicit opt-in** — every server is DISABLED by default. Enabling one is a
  deliberate user action (PUT /api/research/external-search-config); the pinned
  package is fetched by ``uvx`` on first use, so nothing third-party is
  installed until the user asks for it.
* **Credential hygiene** — the child process gets a scrubbed env (PATH/HOME/
  proxy/mirror vars + only the server's declared credential keys). Model
  endpoint credentials never reach external servers.
* **Graceful degradation** — a server that fails/times out reports its status;
  other sources still return results. No enabled servers → an instructive
  empty result, never a broken search.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.storage import repo as storage_repo

logger = logging.getLogger(__name__)

CONFIG_KEY = "external_search_config"
DEFAULT_TIMEOUT_S = 120  # first uvx run may download the pinned package
MAX_RESULTS = 25
MAX_ABSTRACT_CHARS = 800

# The audited whitelist. Versions pinned 2026-11-13 from PyPI; licenses verified
# permissive (blueprint §9). ``tool_candidates`` are tried in order against the
# server's live tool list, so minor upstream renames degrade to a clear error
# instead of a silent miss.
SERVER_CATALOG: dict[str, dict[str, Any]] = {
    "arxiv": {
        "label": "arXiv 预印本",
        "package": "arxiv-mcp-server",
        "version": "0.8.2",
        "entry": "arxiv-mcp-server",
        "license": "Apache-2.0",
        "homepage": "https://github.com/blazickjp/arxiv-mcp-server",
        "tool_candidates": ["search_papers"],
        "env_keys": [],
        "note": "arXiv 检索，无需凭证",
    },
    "paper-search": {
        "label": "多源论文检索",
        "package": "paper-search-mcp",
        "version": "0.1.4",
        "entry": "paper-search-mcp",
        "license": "MIT",
        "homepage": "https://github.com/openags/paper-search-mcp",
        "tool_candidates": ["search_arxiv", "search_semantic_scholar"],
        "env_keys": [],
        "note": "arXiv/Semantic Scholar 等开放源（不含 Google Scholar/Sci-Hub）",
    },
    "zotero": {
        "label": "Zotero 个人文献库",
        "package": "zotero-mcp",
        "version": "0.3.1",
        "entry": "zotero-mcp",
        "license": "MIT",
        "homepage": "https://github.com/kujenga/zotero-mcp",
        "tool_candidates": ["zotero_search_items"],
        "env_keys": ["ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID"],
        "note": "检索用户自己的 Zotero 库；需要 API key + library id",
    },
}

# Ambient vars safe to forward to the external server child process. Model
# credentials (ANTHROPIC_*/OPENAI_*/…) are deliberately NOT here.
_ENV_ALLOWLIST = (
    "PATH", "HOME", "TMPDIR", "LANG", "LC_ALL",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "UV_INDEX_URL", "UV_DEFAULT_INDEX", "UV_PYTHON_INSTALL_MIRROR",
)


class ExternalSearchError(RuntimeError):
    """Raised for configuration-level failures (unknown server, missing uvx)."""


def default_config() -> dict:
    return {"servers": {}}


async def load_external_config(session: AsyncSession) -> dict:
    raw = await storage_repo.get_research_setting(session, CONFIG_KEY)
    return raw if isinstance(raw, dict) and isinstance(raw.get("servers"), dict) else default_config()


async def save_external_config(session: AsyncSession, cfg: dict) -> None:
    await storage_repo.set_research_setting(session, CONFIG_KEY, cfg)


def apply_update(cfg: dict, updates: dict) -> dict:
    """Merge a ``{server_id: {enabled?, env?}}`` update into the config.

    Whitelist enforcement: unknown server ids and undeclared env keys raise
    ValueError (the route turns that into a 400). Env values are stored as-is
    but NEVER returned by ``config_view``.
    """
    servers = dict(cfg.get("servers") or {})
    for sid, patch in (updates or {}).items():
        spec = SERVER_CATALOG.get(sid)
        if spec is None:
            raise ValueError(f"未知检索源: {sid!r}（白名单: {', '.join(SERVER_CATALOG)}）")
        if not isinstance(patch, dict):
            raise ValueError(f"{sid}: 配置必须是对象")
        entry = dict(servers.get(sid) or {})
        if "enabled" in patch:
            entry["enabled"] = bool(patch["enabled"])
        if "env" in patch:
            env_patch = patch["env"] or {}
            if not isinstance(env_patch, dict):
                raise ValueError(f"{sid}: env 必须是对象")
            bad = set(env_patch) - set(spec["env_keys"])
            if bad:
                raise ValueError(f"{sid}: 不支持的环境变量 {sorted(bad)}")
            env = dict(entry.get("env") or {})
            for k, v in env_patch.items():
                v = str(v).strip()
                if v:
                    env[k] = v
                else:
                    env.pop(k, None)  # empty value clears the stored secret
            entry["env"] = env
        servers[sid] = entry
    return {"servers": servers}


def config_view(cfg: dict) -> dict:
    """Catalog + per-server state for the UI/API. Secrets are write-only."""
    servers = cfg.get("servers") or {}
    out = []
    for sid, spec in SERVER_CATALOG.items():
        entry = servers.get(sid) or {}
        env = entry.get("env") or {}
        out.append({
            "id": sid,
            "label": spec["label"],
            "package": f"{spec['package']}=={spec['version']}",
            "license": spec["license"],
            "homepage": spec["homepage"],
            "note": spec["note"],
            "enabled": bool(entry.get("enabled")),
            "env_keys": list(spec["env_keys"]),
            "has_env": {k: bool(env.get(k)) for k in spec["env_keys"]},
            "missing_env": [k for k in spec["env_keys"] if not env.get(k)],
        })
    return {"servers": out}


def _missing_env(sid: str, entry: dict) -> list[str]:
    spec = SERVER_CATALOG[sid]
    env = entry.get("env") or {}
    return [k for k in spec["env_keys"] if not env.get(k)]


def _server_params(sid: str, entry: dict):
    """Build the pinned stdio launch descriptor (monkeypatched in tests)."""
    from mcp import StdioServerParameters

    spec = SERVER_CATALOG[sid]
    uvx = shutil.which("uvx")
    if not uvx:
        raise ExternalSearchError("未找到 uvx（uv 工具运行器）；请先安装 uv")
    env = {k: os.environ[k] for k in _ENV_ALLOWLIST if os.environ.get(k)}
    for k in spec["env_keys"]:
        v = (entry.get("env") or {}).get(k)
        if v:
            env[k] = v
    return StdioServerParameters(
        command=uvx,
        args=["--from", f"{spec['package']}=={spec['version']}", spec["entry"]],
        env=env,
    )


def _extract_records(payload: Any) -> list[dict]:
    """Locate the record list in a server response (list or common wrappers)."""
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        for key in ("papers", "results", "items", "data", "entries"):
            v = payload.get(key)
            if isinstance(v, list):
                return [r for r in v if isinstance(r, dict)]
    return []


def _normalize_record(raw: dict, source: str) -> dict | None:
    title = str(raw.get("title") or raw.get("name") or "").strip()
    if not title:
        return None
    authors = raw.get("authors")
    if isinstance(authors, str):
        authors = [a.strip() for a in authors.split(",") if a.strip()]
    elif isinstance(authors, list):
        authors = [
            (a.get("name") if isinstance(a, dict) else str(a)).strip()
            for a in authors
            if (a.get("name") if isinstance(a, dict) else a)
        ]
    else:
        authors = []
    year = raw.get("year")
    if year is None:
        for k in ("published", "date", "publication_date", "issued"):
            v = raw.get(k)
            if isinstance(v, str) and len(v) >= 4 and v[:4].isdigit():
                year = int(v[:4])
                break
            if isinstance(v, dict):  # Crossref-style {"date-parts": [[2024, …]]}
                parts = v.get("date-parts")
                if isinstance(parts, list) and parts and isinstance(parts[0], list) and parts[0]:
                    year = parts[0][0]
                    break
    try:
        year = int(year) if year is not None else None
    except (TypeError, ValueError):
        year = None
    abstract = str(raw.get("abstract") or raw.get("summary") or raw.get("snippet") or "").strip()
    return {
        "title": title,
        "authors": authors,
        "year": year,
        "doi": str(raw.get("doi") or "").strip() or None,
        "url": str(raw.get("url") or raw.get("pdf_url") or raw.get("link") or "").strip() or None,
        "abstract": abstract[:MAX_ABSTRACT_CHARS] or None,
        "source": source,
    }


def _result_text(result: Any) -> str:
    parts = []
    for block in getattr(result, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


async def _query_server(sid: str, entry: dict, query: str, limit: int) -> dict:
    """One external server: spawn → initialize → pick tool → call → normalize."""
    from mcp import ClientSession
    from mcp.client.stdio import stdio_client

    spec = SERVER_CATALOG[sid]
    params = _server_params(sid, entry)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listing = await session.list_tools()
            available = {t.name for t in listing.tools}
            tool = next((c for c in spec["tool_candidates"] if c in available), None)
            if tool is None:
                return {
                    "status": "no_tool",
                    "error": f"服务器未提供检索工具（期望 {spec['tool_candidates']}，实际 {sorted(available)}）",
                }
            args: dict[str, Any] = {"query": query}
            if tool == "search_papers":
                args["max_results"] = limit
            elif tool == "zotero_search_items":
                args["limit"] = limit
            else:
                args["max_results"] = limit
            result = await session.call_tool(tool, args)
            if getattr(result, "isError", False):
                return {"status": "error", "error": _result_text(result)[:400] or "tool error"}
            text = _result_text(result)
            try:
                payload = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                return {
                    "status": "ok",
                    "records": [],
                    "note": "服务器返回非 JSON 文本，无法结构化",
                    "raw_excerpt": text[:400],
                }
            records = []
            for raw in _extract_records(payload)[:limit]:
                rec = _normalize_record(raw, sid)
                if rec:
                    records.append(rec)
            return {"status": "ok", "records": records, "tool": tool}


async def search_external(
    session: AsyncSession,
    query: str,
    *,
    limit: int = 10,
    sources: list[str] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> dict:
    """Query all enabled (or requested-and-enabled) external servers.

    Returns ``{query, results, sources}``; ``sources`` maps each targeted id to
    its status (ok / disabled / misconfigured / error / no_tool / timeout).
    Results are deduped by DOI (else title) and carry their ``source`` id.
    """
    query = (query or "").strip()
    if not query:
        raise ExternalSearchError("query required")
    limit = min(max(int(limit), 1), MAX_RESULTS)
    cfg = await load_external_config(session)
    servers = cfg.get("servers") or {}

    targets = list(SERVER_CATALOG) if not sources else [s for s in sources if s in SERVER_CATALOG]
    statuses: dict[str, dict] = {}
    active: list[str] = []
    for sid in targets:
        entry = servers.get(sid) or {}
        if not entry.get("enabled"):
            statuses[sid] = {"status": "disabled"}
            continue
        missing = _missing_env(sid, entry)
        if missing:
            statuses[sid] = {"status": "misconfigured", "missing_env": missing}
            continue
        active.append(sid)

    async def _run(sid: str) -> tuple[str, dict]:
        try:
            out = await asyncio.wait_for(
                _query_server(sid, servers[sid], query, limit), timeout_s
            )
        except asyncio.TimeoutError:
            out = {"status": "timeout", "error": f"超过 {timeout_s:.0f}s"}
        except ExternalSearchError as exc:
            out = {"status": "error", "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 — isolate per-server failures
            logger.warning("external search %s failed: %s", sid, exc)
            out = {"status": "error", "error": str(exc)[:400]}
        return sid, out

    gathered = await asyncio.gather(*(_run(sid) for sid in active)) if active else []
    seen: set[str] = set()
    results: list[dict] = []
    for sid, out in gathered:
        records = out.pop("records", [])
        statuses[sid] = {**out, "count": len(records)}
        for rec in records:
            key = (rec.get("doi") or rec["title"]).lower().strip()
            if key in seen:
                continue
            seen.add(key)
            results.append(rec)

    response: dict[str, Any] = {"query": query, "results": results[:limit], "sources": statuses}
    if not active:
        response["note"] = (
            "没有已启用的外部检索源。请在设置中启用（PUT /api/research/external-search-config），"
            "或改用 search_literature 检索本地文献库。"
        )
    return response