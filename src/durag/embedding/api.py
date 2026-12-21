"""FastAPI Embedding & Cross-Encoder Reranking Service (/v1/embeddings, /v1/rerank)."""

import logging
import math
from typing import Any, List, Optional, Union

from durag.config import DuragSettings
from durag.embedding.provider import EmbeddingProvider, FastEmbedProvider, HashEmbeddingProvider
from durag.version import __version__

logger = logging.getLogger(__name__)


def _sigmoid_calibrated(logit: float) -> float:
    """Map raw MS-MARCO cross-encoder logits smoothly into a 0.0–1.0 relevance probability."""
    scaled = max(-20.0, min(20.0, float(logit) / 2.2))
    return round(1.0 / (1.0 + math.exp(-scaled)), 4)


def create_embedding_app(
    *,
    provider: Optional[EmbeddingProvider] = None,
    settings: Optional[DuragSettings] = None,
) -> Any:
    """Create the FastAPI application serving dense embeddings and ONNX cross-encoder reranking."""
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel

    cfg = settings or DuragSettings.from_env()
    if provider is None:
        backend = cfg.embedding_backend.strip().lower()
        if backend == "hash":
            provider = HashEmbeddingProvider(
                model_name=cfg.embedding_model,
                dimension=cfg.embedding_dimension,
            )
        else:
            provider = FastEmbedProvider(
                model_name=cfg.embedding_model,
                dimension=cfg.embedding_dimension,
                cache_dir=cfg.embedding_cache_dir,
            )

    reranker_holder: dict[str, Any] = {"model": None, "error": None}

    def _get_cross_encoder() -> Any:
        if reranker_holder["model"] is not None:
            return reranker_holder["model"]
        if cfg.embedding_backend.strip().lower() == "hash":
            return None
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            kwargs: dict[str, Any] = {"model_name": cfg.reranker_model}
            if cfg.embedding_cache_dir:
                kwargs["cache_dir"] = cfg.embedding_cache_dir
            reranker_holder["model"] = TextCrossEncoder(**kwargs)
            logger.info("Loaded ONNX cross-encoder reranker: %s", cfg.reranker_model)
            return reranker_holder["model"]
        except Exception as exc:
            reranker_holder["error"] = str(exc)
            logger.warning("Cross-encoder reranker unavailable (%s): %s", cfg.reranker_model, exc)
            return None

    class EmbeddingRequest(BaseModel):
        input: Union[str, List[str]]
        model: Optional[str] = None

    class RerankRequest(BaseModel):
        query: str
        documents: List[str]
        model: Optional[str] = None

    app = FastAPI(
        title="durag Embedding & Reranking Service",
        version=__version__,
        description="Local ONNX embedding and cross-encoder reranking service for durag.",
    )

    @app.get("/healthz")
    def healthz() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "model": provider.model_name,
            "dimension": provider.dimension,
            "reranker_model": cfg.reranker_model,
        }

    @app.get("/readyz")
    def readyz() -> dict:
        return {
            "status": "ready",
            "model": provider.model_name,
            "dimension": provider.dimension,
            "reranker_model": cfg.reranker_model,
        }

    @app.post("/v1/embeddings")
    def create_embeddings(req: EmbeddingRequest) -> dict:
        texts = [req.input] if isinstance(req.input, str) else list(req.input)
        if not texts:
            raise HTTPException(status_code=400, detail="'input' must contain at least one text.")

        vectors = provider.embed(texts)
        return {
            "object": "list",
            "model": provider.model_name,
            "dimension": provider.dimension,
            "data": [
                {"object": "embedding", "index": idx, "embedding": vec}
                for idx, vec in enumerate(vectors)
            ],
        }

    @app.post("/v1/rerank")
    def rerank_documents(req: RerankRequest) -> dict:
        if not req.query.strip():
            raise HTTPException(status_code=400, detail="'query' must not be empty.")
        if not req.documents:
            return {"model": cfg.reranker_model, "results": []}

        encoder = _get_cross_encoder()
        if encoder is None:
            raise HTTPException(
                status_code=503,
                detail=f"Cross-encoder reranker unavailable: {reranker_holder.get('error') or 'disabled'}",
            )

        raw_scores = list(encoder.rerank(req.query, req.documents))
        results = [
            {
                "index": idx,
                "raw_score": round(float(score), 4),
                "relevance_score": _sigmoid_calibrated(float(score)),
            }
            for idx, score in enumerate(raw_scores)
        ]
        return {
            "model": cfg.reranker_model,
            "results": results,
        }

    return app
