"""Unit tests for query-time evidence annotation (chat backend mocked)."""

from __future__ import annotations

import json

import httpx
import pytest

from polynoia.research.evidence import (
    EvidenceConfig,
    EvidenceError,
    annotate_hits,
    detect_contradictions,
    probe,
)

CFG = EvidenceConfig(api_base_url="https://x.test/v1/", api_model="cheap", api_key="k")


def _hits(n: int = 3) -> list[dict]:
    return [
        {
            "chunk_id": f"c{i}",
            "literature_id": f"lit{i}",
            "title": f"论文{i}",
            "authors": ["作者"],
            "year": 2024,
            "page": i + 1,
            "chunk_index": 0,
            "content": f"片段内容{i}",
            "score": 0.9 - i * 0.1,
        }
        for i in range(n)
    ]


def _mock_chat(monkeypatch, content: str, calls: list | None = None):
    def fake_post(url, json=None, headers=None, timeout=None):
        if calls is not None:
            calls.append({"url": url, "json": json, "headers": headers})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": content}}]},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("polynoia.research.evidence.httpx.post", fake_post)


def test_enabled_requires_url_and_model() -> None:
    assert not EvidenceConfig().enabled
    assert not EvidenceConfig(api_base_url="https://x.test").enabled
    assert not EvidenceConfig(api_model="m").enabled
    assert CFG.enabled


def test_annotate_adds_fields_and_reranks(monkeypatch) -> None:
    # Model says c1 is the strongest evidence, c0 weak → order flips.
    payload = [
        {"id": "c0", "relevance": 3, "summary": "弱相关背景。"},
        {"id": "c1", "relevance": 9, "summary": "直接给出关键指标。"},
        {"id": "c2", "relevance": 6, "summary": "部分相关。"},
    ]
    calls: list = []
    _mock_chat(monkeypatch, "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```", calls)
    out = annotate_hits("问题", _hits(), CFG)

    assert len(calls) == 1  # one batched call, not per-chunk
    assert calls[0]["url"] == "https://x.test/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer k"
    assert [h["chunk_id"] for h in out] == ["c1", "c2", "c0"]
    assert out[0]["relevance_score"] == pytest.approx(0.9)
    assert out[0]["evidence_summary"] == "直接给出关键指标。"
    # Old fields survive (backward compatible).
    assert out[0]["score"] == pytest.approx(0.8)
    assert out[0]["title"] == "论文1" and out[0]["page"] == 2


def test_annotate_only_top_n(monkeypatch) -> None:
    cfg = EvidenceConfig(api_base_url="https://x.test", api_model="m", max_chunks=1)
    _mock_chat(monkeypatch, json.dumps([{"id": "c0", "relevance": 8, "summary": "s"}]))
    out = annotate_hits("q", _hits(3), cfg)
    assert out[0]["chunk_id"] == "c0" and "evidence_summary" in out[0]
    assert "evidence_summary" not in out[1] and "evidence_summary" not in out[2]
    # Unannotated tail keeps cosine order.
    assert [h["chunk_id"] for h in out[1:]] == ["c1", "c2"]


def test_annotate_degrades_on_bad_json(monkeypatch) -> None:
    _mock_chat(monkeypatch, "抱歉, 我无法输出 JSON。")
    hits = _hits()
    assert annotate_hits("q", hits, CFG) == hits


def test_annotate_degrades_on_http_error(monkeypatch) -> None:
    def fake_post(url, json=None, headers=None, timeout=None):
        req = httpx.Request("POST", url)
        raise httpx.HTTPStatusError(
            "401", request=req, response=httpx.Response(401, text="bad", request=req)
        )

    monkeypatch.setattr("polynoia.research.evidence.httpx.post", fake_post)
    hits = _hits()
    assert annotate_hits("q", hits, CFG) == hits


def test_annotate_noop_when_disabled(monkeypatch) -> None:
    def fail_post(*a, **kw):  # pragma: no cover - must never run
        raise AssertionError("no HTTP call expected when disabled")

    monkeypatch.setattr("polynoia.research.evidence.httpx.post", fail_post)
    hits = _hits()
    assert annotate_hits("q", hits, EvidenceConfig()) == hits
    assert annotate_hits("q", [], CFG) == []


def test_annotate_clamps_scores_and_drops_invalid_items(monkeypatch) -> None:
    payload = [
        {"id": "c0", "relevance": 99, "summary": "超界分数"},
        {"id": "c1", "relevance": "not-a-number", "summary": "无效"},
        {"id": "c2", "relevance": 5, "summary": ""},  # empty summary dropped
        "garbage",
    ]
    _mock_chat(monkeypatch, json.dumps(payload, ensure_ascii=False))
    out = annotate_hits("q", _hits(), CFG)
    by_id = {h["chunk_id"]: h for h in out}
    assert by_id["c0"]["relevance_score"] == 1.0
    assert "relevance_score" not in by_id["c1"]
    assert "relevance_score" not in by_id["c2"]


def test_contradictions_pairs(monkeypatch) -> None:
    payload = [
        {"a": "c0", "b": "c1", "issue": "准确率数字冲突"},
        {"a": "c0", "b": "c99", "issue": "不存在的 id"},  # filtered
        {"a": "c1", "b": "c1", "issue": "自相矛盾?"},  # filtered
        {"a": "c2", "b": "c0", "issue": ""},  # filtered (no issue)
    ]
    _mock_chat(monkeypatch, json.dumps(payload, ensure_ascii=False))
    out = detect_contradictions("q", _hits(), CFG)
    assert out == [{"a": "c0", "b": "c1", "issue": "准确率数字冲突"}]


def test_contradictions_degrades(monkeypatch) -> None:
    _mock_chat(monkeypatch, "not json")
    assert detect_contradictions("q", _hits(), CFG) == []
    assert detect_contradictions("q", _hits(1), CFG) == []
    assert detect_contradictions("q", _hits(), EvidenceConfig()) == []


def test_probe_raises_on_failure(monkeypatch) -> None:
    def fake_post(url, json=None, headers=None, timeout=None):
        req = httpx.Request("POST", url)
        raise httpx.ConnectError("down", request=req)

    monkeypatch.setattr("polynoia.research.evidence.httpx.post", fake_post)
    with pytest.raises(EvidenceError):
        probe(CFG)
    with pytest.raises(EvidenceError):
        probe(EvidenceConfig())
