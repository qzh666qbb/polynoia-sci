"""Unit tests for citation verification (Crossref/S2 mocked, no network)."""

from __future__ import annotations

import threading

import httpx
import pytest

from polynoia.research import citations
from polynoia.research.citations import (
    CitationConfig,
    normalize_doi,
    verify_batch,
    verify_one_sync,
)
from polynoia.settings import settings
from polynoia.storage.bootstrap import bootstrap_db
from polynoia.storage.db import Base, SessionLocal, engine

CFG = CitationConfig()

CITE = {
    "key": "zhang2024",
    "doi": "10.1234/abc",
    "title": "Attention Is All You Need",
    "authors": ["San Zhang"],
    "year": 2024,
}


@pytest.fixture(autouse=True)
def fast_limiters(monkeypatch):
    """Zero the rate-limit intervals so tests don't sleep."""
    monkeypatch.setitem(
        citations._LIMITERS, "crossref", (threading.Lock(), 0.0, 0.0)
    )
    monkeypatch.setitem(citations._LIMITERS, "s2", (threading.Lock(), 0.0, 0.0))


def _resp(url, payload, status=200):
    return httpx.Response(status, json=payload, request=httpx.Request("GET", url))


def _crossref_work(doi="10.1234/abc", title="Attention Is All You Need", year=2024):
    return {
        "message": {
            "DOI": doi,
            "title": [title],
            "issued": {"date-parts": [[year]]},
            "author": [{"family": "Zhang", "given": "San"}],
        }
    }


def _mock_get(monkeypatch, router, calls=None):
    def fake_get(url, params=None, headers=None, timeout=None):
        if calls is not None:
            calls.append({"url": url, "params": params, "headers": headers})
        return router(url, params or {})

    monkeypatch.setattr("polynoia.research.citations.httpx.get", fake_get)


def test_normalize_doi() -> None:
    assert normalize_doi("https://doi.org/10.1234/ABC") == "10.1234/abc"
    assert normalize_doi("http://dx.doi.org/10.1/x") == "10.1/x"
    assert normalize_doi("doi:10.1/x ") == "10.1/x"
    assert normalize_doi("") == ""


def test_doi_verified(monkeypatch) -> None:
    calls: list = []
    _mock_get(monkeypatch, lambda url, p: _resp(url, _crossref_work()), calls)
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "verified"
    assert out["matched"]["doi"] == "10.1234/abc"
    assert out["matched"]["source"] == "crossref"
    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.crossref.org/works/10.1234/abc"


def test_doi_mismatch(monkeypatch) -> None:
    _mock_get(
        monkeypatch,
        lambda url, p: _resp(url, _crossref_work(title="A Totally Different Paper")),
    )
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "mismatch"
    assert "标题不符" in out["note"]


def test_doi_year_and_author_mismatch(monkeypatch) -> None:
    _mock_get(monkeypatch, lambda url, p: _resp(url, _crossref_work(year=2019)))
    assert verify_one_sync(CITE, CFG)["status"] == "mismatch"
    work = _crossref_work()
    work["message"]["author"] = [{"family": "Li", "given": "Si"}]
    _mock_get(monkeypatch, lambda url, p: _resp(url, work))
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "mismatch" and "作者不符" in out["note"]


def test_doi_404_falls_back_to_s2(monkeypatch) -> None:
    def router(url, p):
        if "crossref" in url:
            return _resp(url, {}, status=404)
        return _resp(
            url,
            {
                "title": "Attention Is All You Need",
                "year": 2024,
                "authors": [{"name": "San Zhang"}],
                "externalIds": {"DOI": "10.1234/abc"},
            },
        )

    calls: list = []
    _mock_get(monkeypatch, router, calls)
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "verified"
    assert out["matched"]["source"] == "s2"
    assert len(calls) == 2


def test_doi_not_found_anywhere(monkeypatch) -> None:
    _mock_get(monkeypatch, lambda url, p: _resp(url, {}, status=404))
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "not_found"


def test_no_doi_bibliographic_match(monkeypatch) -> None:
    cite = {k: v for k, v in CITE.items() if k != "doi"}

    def router(url, p):
        if url.endswith("/works"):
            assert "query.bibliographic" in p
            return _resp(url, {"message": {"items": [_crossref_work()["message"]]}})
        raise AssertionError(f"unexpected url {url}")

    _mock_get(monkeypatch, router)
    out = verify_one_sync(cite, CFG)
    assert out["status"] == "matched"
    assert out["matched"]["doi"] == "10.1234/abc"


def test_no_doi_no_match(monkeypatch) -> None:
    cite = {k: v for k, v in CITE.items() if k != "doi"}

    def router(url, p):
        if "crossref" in url:
            return _resp(url, {"message": {"items": []}})
        return _resp(url, {"data": []})

    _mock_get(monkeypatch, router)
    out = verify_one_sync(cite, CFG)
    assert out["status"] == "not_found"
    assert "待人工核验" in out["note"]


def test_primary_source_manual_review(monkeypatch) -> None:
    def fail_get(*a, **kw):  # pragma: no cover
        raise AssertionError("primary sources must not hit the network")

    monkeypatch.setattr("polynoia.research.citations.httpx.get", fail_get)
    out = verify_one_sync(
        {"title": "某县档案", "source_type": "primary", "provenance": "馆藏 A-1932, 卷 3"},
        CFG,
    )
    assert out["status"] == "manual_review"
    assert "馆藏 A-1932" in out["note"]
    out = verify_one_sync({"title": "访谈", "source_type": "primary"}, CFG)
    assert "缺出处记录" in out["note"]


def test_missing_metadata_manual_review() -> None:
    assert verify_one_sync({"authors": ["X"]}, CFG)["status"] == "manual_review"


def test_network_error_isolated(monkeypatch) -> None:
    def fake_get(url, **kw):
        raise httpx.ConnectError("down", request=httpx.Request("GET", url))

    monkeypatch.setattr("polynoia.research.citations.httpx.get", fake_get)
    out = verify_one_sync(CITE, CFG)
    assert out["status"] == "error"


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


@pytest.mark.asyncio
async def test_batch_cache_consistency_and_summary(fresh_db, monkeypatch) -> None:
    calls: list = []
    _mock_get(monkeypatch, lambda url, p: _resp(url, _crossref_work()), calls)

    cites = [
        CITE,
        {"key": "archive1", "title": "某县档案", "source_type": "primary", "provenance": "卷3"},
    ]
    async with SessionLocal() as db:
        out = await verify_batch(db, cites, inline_keys=["zhang2024", "ghost99"])
    assert out["summary"]["total"] == 2
    assert out["summary"]["verified"] == 1
    assert out["summary"]["manual_review"] == 1
    assert out["summary"]["truth_rate"] == 1.0  # primary excluded from denominator
    assert out["consistency"]["missing_in_references"] == ["ghost99"]
    assert out["consistency"]["uncited_references"] == ["archive1"]
    n_calls = len(calls)

    # Second run: DOI verdict served from cache, no new HTTP.
    async with SessionLocal() as db:
        out2 = await verify_batch(db, cites)
    assert len(calls) == n_calls
    assert out2["results"][0]["status"] == "verified"
    assert out2["consistency"] is None
