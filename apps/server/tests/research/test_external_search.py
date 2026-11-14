"""External academic-search bridge tests.

No network and no third-party install: a fake stdio MCP server (built on the
same ``mcp`` SDK) stands in for the pinned external servers. We monkeypatch
``_server_params`` to launch that fake instead of ``uvx``.
"""

from __future__ import annotations

import sys
import textwrap

import pytest

from polynoia.research import external_search as es
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine

# A minimal MCP server exposing one search tool that returns two papers.
_FAKE_SERVER = textwrap.dedent(
    """
    import asyncio, json, os
    from mcp.server import Server
    from mcp.server.stdio import stdio_server
    from mcp.types import TextContent, Tool

    app = Server("fake")

    @app.list_tools()
    async def _list():
        names = ["search_papers", "search_arxiv", "search_semantic_scholar", "zotero_search_items"]
        return [Tool(name=n, description="fake",
                     inputSchema={"type": "object", "properties": {"query": {"type": "string"}}})
                for n in names]

    @app.call_tool()
    async def _call(name, arguments):
        if os.environ.get("FAKE_MODE") == "error":
            from mcp.types import CallToolResult
            return CallToolResult(content=[TextContent(type="text", text="boom")], isError=True)
        if os.environ.get("FAKE_MODE") == "text":
            return [TextContent(type="text", text="not json at all")]
        papers = [
            {"title": "Paper A", "authors": ["Ada Lovelace"], "year": 2024,
             "doi": "10.1/a", "url": "http://x/a", "abstract": "about A"},
            {"title": "Paper B", "authors": "Alan Turing, Grace Hopper",
             "published": "2023-05-01", "summary": "about B"},
        ]
        return [TextContent(type="text", text=json.dumps(papers))]

    async def main():
        async with stdio_server() as (r, w):
            await app.run(r, w, app.create_initialization_options())

    asyncio.run(main())
    """
)


@pytest.fixture
async def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "polynoia.settings.settings.db_url",
        f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
    )
    monkeypatch.setattr(settings, "files_dir", tmp_path / "files")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await bootstrap_db()
    yield


@pytest.fixture
def fake_server(tmp_path, monkeypatch):
    """Point the bridge's launcher at a local fake MCP server.

    ``fake_server.modes[sid]`` selects the fake's behavior per source id
    ("" normal / "error" tool error / "text" non-JSON).
    """
    import os
    from types import SimpleNamespace

    script = tmp_path / "fake_mcp.py"
    script.write_text(_FAKE_SERVER, encoding="utf-8")
    handle = SimpleNamespace(script=script, modes={})

    def _params(sid, entry):
        from mcp import StdioServerParameters

        env = {**os.environ, "FAKE_MODE": handle.modes.get(sid, "")}
        return StdioServerParameters(command=sys.executable, args=[str(script)], env=env)

    monkeypatch.setattr(es, "_server_params", _params)
    return handle


async def _enable(sid: str, env: dict | None = None):
    async with SessionLocal() as db:
        cfg = await es.load_external_config(db)
        cfg = es.apply_update(cfg, {sid: {"enabled": True, "env": env or {}}})
        await es.save_external_config(db, cfg)
        await db.commit()


# ── config / whitelist ──────────────────────────────────────────────


def test_apply_update_whitelist_and_env_keys() -> None:
    cfg = es.default_config()
    with pytest.raises(ValueError):
        es.apply_update(cfg, {"evil": {"enabled": True}})
    with pytest.raises(ValueError):
        es.apply_update(cfg, {"zotero": {"enabled": True, "env": {"SECRET": "x"}}})
    cfg = es.apply_update(cfg, {"zotero": {"enabled": True, "env": {"ZOTERO_API_KEY": "k"}}})
    assert cfg["servers"]["zotero"]["enabled"] is True
    assert cfg["servers"]["zotero"]["env"]["ZOTERO_API_KEY"] == "k"
    # empty value clears the secret
    cfg = es.apply_update(cfg, {"zotero": {"env": {"ZOTERO_API_KEY": ""}}})
    assert "ZOTERO_API_KEY" not in cfg["servers"]["zotero"]["env"]


def test_config_view_never_leaks_secrets() -> None:
    cfg = es.apply_update(
        es.default_config(),
        {"zotero": {"enabled": True, "env": {"ZOTERO_API_KEY": "supersecret"}}},
    )
    view = es.config_view(cfg)
    zot = next(s for s in view["servers"] if s["id"] == "zotero")
    assert zot["has_env"]["ZOTERO_API_KEY"] is True
    assert zot["missing_env"] == ["ZOTERO_LIBRARY_ID"]
    assert "supersecret" not in str(view)
    # all catalog servers present, disabled by default
    assert {s["id"] for s in view["servers"]} == set(es.SERVER_CATALOG)
    assert all(s["enabled"] is False for s in view["servers"] if s["id"] != "zotero")


def test_normalize_record_variants() -> None:
    a = es._normalize_record(
        {"title": "T", "authors": "A, B", "published": "2022-01-01", "summary": "s"}, "arxiv"
    )
    assert a["authors"] == ["A", "B"] and a["year"] == 2022 and a["source"] == "arxiv"
    b = es._normalize_record(
        {"title": "T2", "authors": [{"name": "C"}], "issued": {"date-parts": [[2021, 3]]}}, "zotero"
    )
    assert b["authors"] == ["C"] and b["year"] == 2021
    assert es._normalize_record({"authors": ["x"]}, "arxiv") is None  # no title


def test_extract_records_wrappers() -> None:
    assert es._extract_records([{"title": "a"}]) == [{"title": "a"}]
    assert es._extract_records({"papers": [{"title": "a"}]}) == [{"title": "a"}]
    assert es._extract_records({"results": [{"title": "a"}]}) == [{"title": "a"}]
    assert es._extract_records({"nope": 1}) == []


# ── end-to-end against the fake server ──────────────────────────────


@pytest.mark.asyncio
async def test_no_enabled_sources_returns_note(fresh_db) -> None:
    async with SessionLocal() as db:
        out = await es.search_external(db, "transformers")
    assert out["results"] == []
    assert "note" in out
    assert all(s["status"] == "disabled" for s in out["sources"].values())


@pytest.mark.asyncio
async def test_search_enabled_source_normalizes_and_dedups(fresh_db, fake_server) -> None:
    await _enable("arxiv")
    await _enable("paper-search")  # same fake → identical papers, must dedup
    async with SessionLocal() as db:
        out = await es.search_external(db, "transformers", timeout_s=30)
    titles = [r["title"] for r in out["results"]]
    assert titles == ["Paper A", "Paper B"]  # deduped across the two sources
    assert out["sources"]["arxiv"]["status"] == "ok"
    assert out["sources"]["paper-search"]["count"] == 2
    a = out["results"][0]
    assert a["doi"] == "10.1/a" and a["year"] == 2024 and a["source"] in {"arxiv", "paper-search"}
    b = out["results"][1]
    assert b["authors"] == ["Alan Turing", "Grace Hopper"] and b["year"] == 2023


@pytest.mark.asyncio
async def test_sources_filter_and_misconfigured(fresh_db, fake_server) -> None:
    await _enable("arxiv")
    await _enable("zotero")  # enabled but missing required env → misconfigured
    async with SessionLocal() as db:
        out = await es.search_external(db, "q", sources=["arxiv", "zotero"], timeout_s=30)
    assert out["sources"]["zotero"]["status"] == "misconfigured"
    assert out["sources"]["zotero"]["missing_env"] == ["ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID"]
    assert out["sources"]["arxiv"]["status"] == "ok"
    assert len(out["results"]) == 2


@pytest.mark.asyncio
async def test_server_error_is_isolated(fresh_db, fake_server) -> None:
    # arxiv fake raises a tool error; paper-search normal. Both enabled.
    fake_server.modes["arxiv"] = "error"
    await _enable("arxiv")
    await _enable("paper-search")
    async with SessionLocal() as db:
        out = await es.search_external(db, "q", timeout_s=30)
    assert out["sources"]["arxiv"]["status"] == "error"
    assert out["sources"]["paper-search"]["status"] == "ok"
    assert len(out["results"]) == 2  # from the healthy source


@pytest.mark.asyncio
async def test_non_json_response_degrades(fresh_db, fake_server) -> None:
    fake_server.modes["arxiv"] = "text"
    await _enable("arxiv")
    async with SessionLocal() as db:
        out = await es.search_external(db, "q", timeout_s=30)
    assert out["sources"]["arxiv"]["status"] == "ok"
    assert out["sources"]["arxiv"]["count"] == 0
    assert "raw_excerpt" in out["sources"]["arxiv"]
    assert out["results"] == []


@pytest.mark.asyncio
async def test_empty_query_raises(fresh_db) -> None:
    async with SessionLocal() as db:
        with pytest.raises(es.ExternalSearchError):
            await es.search_external(db, "   ")