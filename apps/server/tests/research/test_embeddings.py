"""Unit tests for the dual-mode embedding service (API backend mocked)."""

from __future__ import annotations

import httpx
import pytest

from polynoia.research.embeddings import (
    ApiEmbedder,
    EmbeddingConfig,
    EmbeddingError,
    get_embedder,
    model_id,
)


def test_model_id_distinguishes_backends() -> None:
    local = EmbeddingConfig(mode="local", local_model="BAAI/bge-small-zh-v1.5")
    api = EmbeddingConfig(
        mode="api", api_base_url="https://x.test/v1/", api_model="text-embedding-3-small"
    )
    assert model_id(local) == "local:BAAI/bge-small-zh-v1.5"
    assert model_id(api) == "api:https://x.test/v1:text-embedding-3-small"


def test_get_embedder_api_requires_fields() -> None:
    with pytest.raises(EmbeddingError):
        get_embedder(EmbeddingConfig(mode="api"))


class _FakeResp:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict:
        return self._payload


def test_api_embedder_batches_sorts_and_auth(monkeypatch) -> None:
    calls: list[dict] = []

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append({"url": url, "json": json, "headers": headers})
        n = len(json["input"])
        # Return shuffled indices to prove the client re-sorts them.
        data = [{"index": i, "embedding": [float(i), 1.0, 2.0]} for i in reversed(range(n))]
        return _FakeResp({"data": data})

    monkeypatch.setattr("polynoia.research.embeddings.httpx.post", fake_post)
    emb = ApiEmbedder("https://x.test/v1/", "sk-secret", "m")
    texts = [f"t{i}" for i in range(40)]
    vecs = emb.embed(texts)

    assert len(calls) == 2  # 32 + 8
    assert calls[0]["url"] == "https://x.test/v1/embeddings"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-secret"
    assert len(vecs) == 40
    # Indices are per-request: batch 1 covers 0..31, batch 2 covers 0..7.
    assert vecs[0][0] == 0.0 and vecs[31][0] == 31.0
    assert vecs[32][0] == 0.0 and vecs[39][0] == 7.0
    assert emb.dim == 3


def test_api_embedder_http_error(monkeypatch) -> None:
    def fake_post(url, json=None, headers=None, timeout=None):
        req = httpx.Request("POST", url)
        resp = httpx.Response(401, text="bad key", request=req)
        raise httpx.HTTPStatusError("401", request=req, response=resp)

    monkeypatch.setattr("polynoia.research.embeddings.httpx.post", fake_post)
    emb = ApiEmbedder("https://x.test/v1", "k", "m")
    with pytest.raises(EmbeddingError, match="401"):
        emb.embed(["hello"])
