"""Dual-mode embedding service for the literature RAG index.

Two interchangeable backends, user-selectable in the UI:

* **local** — fastembed (ONNX) runs a small BGE model on this machine.
  Zero API dependency; literature text never leaves the host. The model
  weights download once into ``files_dir/models`` on first use.
* **api** — any OpenAI-compatible ``POST {base_url}/embeddings`` endpoint
  (OpenAI, SiliconFlow, DashScope compatible-mode, local vLLM/Ollama…).

``model_id`` identifies the active backend+model so the index can detect
staleness when the user switches modes or models.
"""

from __future__ import annotations

import importlib.util
import os
from typing import Protocol

import httpx
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from polynoia.settings import settings
from polynoia.storage import repo as storage_repo

LOCAL_MODELS: list[dict] = [
    {
        "id": "BAAI/bge-small-zh-v1.5",
        "label": "BGE-small 中英 (推荐, ~90MB)",
        "dim": 512,
    },
    {"id": "BAAI/bge-small-en-v1.5", "label": "BGE-small 英文 (~60MB)", "dim": 384},
    {"id": "BAAI/bge-base-zh-v1.5", "label": "BGE-base 中英 (更准, ~400MB)", "dim": 768},
]
DEFAULT_LOCAL_MODEL = LOCAL_MODELS[0]["id"]

CONFIG_KEY = "embedding_config"


class EmbeddingError(RuntimeError):
    """Raised when an embedding backend fails (missing dep, network, auth)."""


class EmbeddingConfig(BaseModel):
    mode: str = "local"  # "local" | "api"
    local_model: str = DEFAULT_LOCAL_MODEL
    api_base_url: str = ""
    api_model: str = ""
    api_key: str = ""  # write-only toward the UI


def model_id(cfg: EmbeddingConfig) -> str:
    if cfg.mode == "api":
        return f"api:{cfg.api_base_url.rstrip('/')}:{cfg.api_model}"
    return f"local:{cfg.local_model}"


def local_available() -> bool:
    return importlib.util.find_spec("fastembed") is not None


async def load_config(session: AsyncSession) -> EmbeddingConfig:
    raw = await storage_repo.get_research_setting(session, CONFIG_KEY)
    return EmbeddingConfig(**(raw or {}))


async def save_config(session: AsyncSession, cfg: EmbeddingConfig) -> None:
    await storage_repo.set_research_setting(session, CONFIG_KEY, cfg.model_dump())


class Embedder(Protocol):
    dim: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def _sanitize_no_proxy() -> None:
    # huggingface_hub feeds NO_PROXY entries to httpx as URL patterns;
    # bracketed IPv6 hosts like "[::1]" crash its parser with InvalidURL.
    for key in ("NO_PROXY", "no_proxy"):
        val = os.environ.get(key)
        if val and "[" in val:
            os.environ[key] = ",".join(p for p in val.split(",") if "[" not in p)


class LocalEmbedder:
    """fastembed/ONNX backend. Import is deferred so API-only installs don't
    need the (heavy) fastembed extra."""

    def __init__(self, model_name: str = DEFAULT_LOCAL_MODEL):
        _sanitize_no_proxy()
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise EmbeddingError("本地嵌入需要 fastembed: uv sync --extra local-embed") from exc
        cache = settings.files_dir / "models"
        cache.mkdir(parents=True, exist_ok=True)
        try:
            self._model = TextEmbedding(model_name=model_name, cache_dir=str(cache))
        except Exception as exc:
            raise EmbeddingError(f"本地模型加载失败: {exc}") from exc
        self.dim = int(self._model.embedding_size)

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [vec.tolist() for vec in self._model.embed(texts)]


class ApiEmbedder:
    """OpenAI-compatible /embeddings backend."""

    def __init__(self, base_url: str, api_key: str, model: str):
        if not base_url or not model:
            raise EmbeddingError("API 模式需要填写 Base URL 和模型名")
        self._url = base_url.rstrip("/") + "/embeddings"
        self._key = api_key
        self._model = model
        self.dim = 0

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = f"Bearer {self._key}"
        for i in range(0, len(texts), 32):
            batch = texts[i : i + 32]
            try:
                resp = httpx.post(
                    self._url,
                    json={"model": self._model, "input": batch},
                    headers=headers,
                    timeout=120,
                )
                resp.raise_for_status()
                data = resp.json()["data"]
            except httpx.HTTPStatusError as exc:
                raise EmbeddingError(
                    f"嵌入 API 返回 {exc.response.status_code}: {exc.response.text[:200]}"
                ) from exc
            except Exception as exc:
                raise EmbeddingError(f"嵌入 API 请求失败: {exc}") from exc
            data.sort(key=lambda d: d.get("index", 0))
            out.extend(d["embedding"] for d in data)
        if out:
            self.dim = len(out[0])
        return out


def get_embedder(cfg: EmbeddingConfig) -> Embedder:
    if cfg.mode == "api":
        return ApiEmbedder(cfg.api_base_url, cfg.api_key, cfg.api_model)
    return LocalEmbedder(cfg.local_model)
