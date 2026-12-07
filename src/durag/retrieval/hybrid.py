"""Hybrid dense (pgvector) + sparse (tsvector) retrieval with RRF fusion (WBS 4.4-4.6)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from durag.embedding.provider import EmbeddingProvider
from durag.storage.postgres_repo import MetadataRepository, RankedChunkHit, SearchFilters


@dataclass(frozen=True)
class HybridSearchHit:
    """Fused search result combining dense semantic and sparse keyword rankings."""

    chunk_id: str
    document_id: str
    chunk_index: int
    content: str
    original_filename: str
    document_type: str
    fused_score: float
    dense_score: float | None = None
    sparse_score: float | None = None
    page_number: int | None = None
    sheet_name: str | None = None
    section_heading: str | None = None
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    embedding_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def fuse_ranked_results(
    dense_hits: list[RankedChunkHit],
    sparse_hits: list[RankedChunkHit],
    *,
    top_k: int = 10,
    rrf_k: int = 60,
    dense_weight: float = 0.6,
    sparse_weight: float = 0.4,
) -> list[HybridSearchHit]:
    """Combine dense and sparse ranked lists using weighted Reciprocal Rank Fusion (RRF)."""
    by_chunk: dict[str, RankedChunkHit] = {}
    dense_scores: dict[str, float] = {}
    sparse_scores: dict[str, float] = {}
    fused_scores: dict[str, float] = {}

    for rank, hit in enumerate(dense_hits, start=1):
        by_chunk.setdefault(hit.chunk_id, hit)
        dense_scores[hit.chunk_id] = hit.score
        fused_scores[hit.chunk_id] = fused_scores.get(hit.chunk_id, 0.0) + (
            dense_weight / (rrf_k + rank)
        )

    for rank, hit in enumerate(sparse_hits, start=1):
        by_chunk.setdefault(hit.chunk_id, hit)
        sparse_scores[hit.chunk_id] = hit.score
        fused_scores[hit.chunk_id] = fused_scores.get(hit.chunk_id, 0.0) + (
            sparse_weight / (rrf_k + rank)
        )

    ordered_ids = sorted(
        fused_scores.keys(),
        key=lambda cid: (
            fused_scores[cid],
            dense_scores.get(cid, -1.0),
            sparse_scores.get(cid, -1.0),
        ),
        reverse=True,
    )[:top_k]

    return [
        HybridSearchHit(
            chunk_id=cid,
            document_id=by_chunk[cid].document_id,
            chunk_index=by_chunk[cid].chunk_index,
            content=by_chunk[cid].content,
            original_filename=by_chunk[cid].original_filename,
            document_type=by_chunk[cid].document_type,
            fused_score=round(fused_scores[cid], 6),
            dense_score=(
                round(dense_scores[cid], 6) if cid in dense_scores else None
            ),
            sparse_score=(
                round(sparse_scores[cid], 6) if cid in sparse_scores else None
            ),
            page_number=by_chunk[cid].page_number,
            sheet_name=by_chunk[cid].sheet_name,
            section_heading=by_chunk[cid].section_heading,
            tags=list(by_chunk[cid].tags),
            metadata=dict(by_chunk[cid].metadata),
            embedding_model=by_chunk[cid].embedding_model,
        )
        for cid in ordered_ids
    ]


class HybridRetriever:
    """Executes dense + sparse searches with metadata filters and returns RRF-fused hits."""

    def __init__(
        self,
        repo: MetadataRepository,
        embedding_provider: EmbeddingProvider,
        *,
        rrf_k: int = 60,
        dense_weight: float = 0.6,
        sparse_weight: float = 0.4,
    ) -> None:
        self._repo = repo
        self._embedder = embedding_provider
        self._rrf_k = rrf_k
        self._dense_weight = dense_weight
        self._sparse_weight = sparse_weight

    def search(
        self,
        query: str,
        *,
        top_k: int = 10,
        filters: SearchFilters | None = None,
        candidate_k: int | None = None,
    ) -> list[HybridSearchHit]:
        cleaned = (query or "").strip()
        if not cleaned or top_k <= 0:
            return []

        fetch_k = candidate_k or max(top_k * 3, 20)
        query_vector = self._embedder.embed_one(cleaned)
        dense_hits = self._repo.search_dense(query_vector, filters=filters, limit=fetch_k)
        sparse_hits = self._repo.search_sparse(cleaned, filters=filters, limit=fetch_k)

        return fuse_ranked_results(
            dense_hits,
            sparse_hits,
            top_k=top_k,
            rrf_k=self._rrf_k,
            dense_weight=self._dense_weight,
            sparse_weight=self._sparse_weight,
        )
