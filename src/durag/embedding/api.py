"""FastAPI Embedding Model Service (OpenAI-compatible /v1/embeddings) (WBS 4.2, 4.9)."""

from typing import Any, List, Optional, Union

from durag.config import DuragSettings
from durag.embedding.provider import EmbeddingProvider, FastEmbedProvider, HashEmbeddingProvider
from durag.version import __version__


def create_embedding_app(
    *,
    provider: Optional[EmbeddingProvider] = None,
    settings: Optional[DuragSettings] = None,
) -> Any:
    """Create the FastAPI application serving dense embeddings over HTTP."""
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

    class EmbeddingRequest(BaseModel):
        input: Union[str, List[str]]
        model: Optional[str] = None

    app = FastAPI(
        title="durag Embedding Service",
        version=__version__,
        description="Local ONNX embedding inference service for durag hybrid search.",
    )

    @app.get("/healthz")
    def healthz() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "model": provider.model_name,
            "dimension": provider.dimension,
        }

    @app.get("/readyz")
    def readyz() -> dict:
        return {
            "status": "ready",
            "model": provider.model_name,
            "dimension": provider.dimension,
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

    return app
