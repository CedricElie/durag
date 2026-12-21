"""Swappable embedding model providers (WBS 4.1, 4.2)."""

from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod

from durag.config import DuragSettings

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
DEFAULT_EMBEDDING_DIM = 384

_TOKEN_RE = re.compile(r"[a-z0-9_.-]+")


def l2_normalize(vec: list[float]) -> list[float]:
    """L2-normalize a vector for cosine similarity stability."""
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return vec
    return [v / norm for v in vec]


def format_pgvector_literal(vec: list[float]) -> str:
    """Format a float vector as a pgvector text literal (`[0.123456,...]`)."""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


class EmbeddingProvider(ABC):
    """Abstract embedding provider interface returning dense float vectors."""

    model_name: str
    dimension: int

    @abstractmethod
    def embed(self, texts: list[str]) -> list[list[float]]:
        """Generate dense embedding vectors for a batch of texts."""

    def embed_one(self, text: str) -> list[float]:
        return self.embed([text])[0]


class FastEmbedProvider(EmbeddingProvider):
    """Local ONNX Runtime embedding provider backed by fastembed (zero PyTorch overhead)."""

    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        dimension: int = DEFAULT_EMBEDDING_DIM,
        cache_dir: str | None = None,
    ) -> None:
        from fastembed import TextEmbedding

        self.model_name = model_name
        self.dimension = dimension
        kwargs = {"model_name": model_name}
        if cache_dir:
            kwargs["cache_dir"] = cache_dir
        self._model = TextEmbedding(**kwargs)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for raw_vec in self._model.embed(texts):
            vec = [float(x) for x in raw_vec]
            if len(vec) != self.dimension:
                raise ValueError(
                    f"Embedding dimension mismatch: expected {self.dimension}, got {len(vec)}."
                )
            vectors.append(l2_normalize(vec))
        return vectors


class HttpEmbeddingProvider(EmbeddingProvider):
    """Client calling the Helm-deployed durag-embedding OpenAI-compatible HTTP service."""

    def __init__(
        self,
        base_url: str,
        *,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        dimension: int = DEFAULT_EMBEDDING_DIM,
        timeout: float = 120.0,
        batch_size: int = 64,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.dimension = dimension
        self._timeout = timeout
        self._batch_size = max(1, batch_size)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        import httpx

        vectors: list[list[float]] = []
        with httpx.Client(timeout=self._timeout) as client:
            for start in range(0, len(texts), self._batch_size):
                batch = texts[start : start + self._batch_size]
                resp = client.post(
                    f"{self._base_url}/v1/embeddings",
                    json={"input": batch, "model": self.model_name},
                )
                resp.raise_for_status()
                payload = resp.json()

                items = sorted(payload["data"], key=lambda item: item["index"])
                batch_vectors = [
                    l2_normalize([float(x) for x in item["embedding"]]) for item in items
                ]
                if len(batch_vectors) != len(batch):
                    raise RuntimeError(
                        f"Embedding service returned {len(batch_vectors)} vectors for {len(batch)} inputs."
                    )
                vectors.extend(batch_vectors)
        return vectors


class OllamaEmbeddingProvider(EmbeddingProvider):
    """Client calling a local Ollama server's `/api/embed` endpoint."""

    def __init__(
        self,
        base_url: str,
        *,
        model_name: str = "all-minilm",
        dimension: int = DEFAULT_EMBEDDING_DIM,
        timeout: float = 60.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.model_name = model_name
        self.dimension = dimension
        self._timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        import httpx

        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(
                f"{self._base_url}/api/embed",
                json={"model": self.model_name, "input": texts},
            )
            resp.raise_for_status()
            payload = resp.json()

        return [l2_normalize([float(x) for x in vec]) for vec in payload["embeddings"]]


class HashEmbeddingProvider(EmbeddingProvider):
    """Deterministic pure-Python feature-hashing embedder for fast offline tests."""

    def __init__(
        self,
        model_name: str = "durag-hash-384",
        *,
        dimension: int = DEFAULT_EMBEDDING_DIM,
    ) -> None:
        self.model_name = model_name
        self.dimension = dimension

    def embed(self, texts: list[str]) -> list[list[float]]:
        results: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dimension
            tokens = _TOKEN_RE.findall((text or "").lower())
            features: list[str] = []
            for tok in tokens:
                features.append(f"w:{tok}")
                if len(tok) >= 3:
                    for i in range(len(tok) - 2):
                        features.append(f"g:{tok[i:i + 3]}")
            for feat in features:
                digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
                val = int.from_bytes(digest[:4], "little")
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                weight = 2.0 if feat.startswith("w:") else 0.5
                vec[val % self.dimension] += sign * weight
            results.append(l2_normalize(vec))
        return results


def build_embedding_provider(settings: DuragSettings | None = None) -> EmbeddingProvider:
    """Build the configured EmbeddingProvider from environment settings."""
    cfg = settings or DuragSettings.from_env()
    backend = cfg.embedding_backend.strip().lower()
    if backend == "fastembed":
        return FastEmbedProvider(
            model_name=cfg.embedding_model,
            dimension=cfg.embedding_dimension,
            cache_dir=cfg.embedding_cache_dir,
        )
    if backend == "http":
        return HttpEmbeddingProvider(
            base_url=cfg.embedding_url,
            model_name=cfg.embedding_model,
            dimension=cfg.embedding_dimension,
        )
    if backend == "ollama":
        return OllamaEmbeddingProvider(
            base_url=cfg.embedding_url,
            model_name=cfg.embedding_model,
            dimension=cfg.embedding_dimension,
        )
    if backend == "hash":
        return HashEmbeddingProvider(
            model_name=cfg.embedding_model,
            dimension=cfg.embedding_dimension,
        )
    raise ValueError(f"Unsupported embedding backend '{cfg.embedding_backend}'.")
