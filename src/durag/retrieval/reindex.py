"""Full index rebuild from archived MinIO originals (WBS 4.8)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from durag.embedding.provider import EmbeddingProvider
from durag.parsing.base import ParserRegistry, build_default_registry
from durag.parsing.chunker import (
    DEFAULT_MAX_CHUNK_CHARS,
    DEFAULT_OVERLAP_CHARS,
    DocumentChunk,
    chunk_parsed_document,
)
from durag.parsing.quality import (
    DEFAULT_MIN_CONFIDENCE,
    DEFAULT_MIN_TEXT_LENGTH,
    evaluate_extraction_quality,
)
from durag.storage.minio_client import ObjectStore
from durag.storage.postgres_repo import DocumentRecord, MetadataRepository


def attach_embeddings(
    chunks: list[DocumentChunk],
    embedding_provider: EmbeddingProvider,
) -> list[DocumentChunk]:
    """Generate and attach dense vectors + pinned model name to each DocumentChunk."""
    if not chunks:
        return []
    vectors = embedding_provider.embed([c.content for c in chunks])
    return [
        DocumentChunk(
            document_id=chunk.document_id,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            page_number=chunk.page_number,
            sheet_name=chunk.sheet_name,
            section_heading=chunk.section_heading,
            parser_version=chunk.parser_version,
            metadata=chunk.metadata,
            embedding=vec,
            embedding_model=embedding_provider.model_name,
        )
        for chunk, vec in zip(chunks, vectors)
    ]


@dataclass(frozen=True)
class ReindexItemResult:
    document_id: str
    object_key: str
    status: str  # "indexed" | "needs_review" | "failed"
    chunk_count: int = 0
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ReindexSummary:
    total_documents: int
    indexed: int
    needs_review: int
    failed: int
    total_chunks: int
    embedding_model: str
    items: list[ReindexItemResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_documents": self.total_documents,
            "indexed": self.indexed,
            "needs_review": self.needs_review,
            "failed": self.failed,
            "total_chunks": self.total_chunks,
            "embedding_model": self.embedding_model,
            "items": [i.to_dict() for i in self.items],
        }


class ReindexService:
    """Rebuilds chunks and vector embeddings from unmodified originals stored in MinIO."""

    def __init__(
        self,
        repo: MetadataRepository,
        object_store: ObjectStore,
        embedding_provider: EmbeddingProvider,
        *,
        parser_registry: ParserRegistry | None = None,
        max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
        overlap_chars: int = DEFAULT_OVERLAP_CHARS,
        min_text_length: int = DEFAULT_MIN_TEXT_LENGTH,
        min_confidence: float = DEFAULT_MIN_CONFIDENCE,
    ) -> None:
        self._repo = repo
        self._object_store = object_store
        self._embedder = embedding_provider
        self._parser_registry = parser_registry or build_default_registry()
        self._max_chunk_chars = max_chunk_chars
        self._overlap_chars = overlap_chars
        self._min_text_length = min_text_length
        self._min_confidence = min_confidence

    def reindex_document(self, doc: DocumentRecord) -> ReindexItemResult:
        try:
            raw_bytes = self._object_store.get_object(
                bucket=doc.bucket,
                object_key=doc.object_key,
                version_id=doc.object_version,
            )
            parsed = self._parser_registry.parse(
                doc.document_type,
                raw_bytes,
                filename=doc.original_filename,
            )
            quality = evaluate_extraction_quality(
                parsed,
                min_text_length=self._min_text_length,
                min_confidence=self._min_confidence,
            )
            if not quality.passed:
                self._repo.update_document_status_by_key(
                    doc.object_key,
                    "needs_review",
                    object_version=doc.object_version,
                    status_reason=quality.summary,
                )
                return ReindexItemResult(
                    document_id=doc.id,
                    object_key=doc.object_key,
                    status="needs_review",
                    chunk_count=0,
                    reason=quality.summary,
                )

            chunks = chunk_parsed_document(
                document_id=doc.id,
                parsed=parsed,
                base_metadata={
                    "original_filename": doc.original_filename,
                    "document_type": doc.document_type,
                    "bucket": doc.bucket,
                    "object_key": doc.object_key,
                    "tags": doc.tags,
                },
                max_chunk_chars=self._max_chunk_chars,
                overlap_chars=self._overlap_chars,
            )
            embedded_chunks = attach_embeddings(chunks, self._embedder)
            stored = self._repo.replace_document_chunks(doc.id, embedded_chunks)
            self._repo.update_document_status_by_key(
                doc.object_key,
                "indexed",
                object_version=doc.object_version,
                status_reason=None,
            )
            return ReindexItemResult(
                document_id=doc.id,
                object_key=doc.object_key,
                status="indexed",
                chunk_count=stored,
            )
        except Exception as exc:
            return ReindexItemResult(
                document_id=doc.id,
                object_key=doc.object_key,
                status="failed",
                chunk_count=0,
                reason=str(exc),
            )

    def reindex_all(
        self,
        *,
        document_ids: list[str] | None = None,
        document_types: list[str] | None = None,
    ) -> ReindexSummary:
        docs = self._repo.list_documents_for_reindex(
            document_ids=document_ids,
            document_types=document_types,
        )
        items = [self.reindex_document(doc) for doc in docs]
        return ReindexSummary(
            total_documents=len(items),
            indexed=sum(1 for i in items if i.status == "indexed"),
            needs_review=sum(1 for i in items if i.status == "needs_review"),
            failed=sum(1 for i in items if i.status == "failed"),
            total_chunks=sum(i.chunk_count for i in items),
            embedding_model=self._embedder.model_name,
            items=items,
        )
