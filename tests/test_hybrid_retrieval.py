"""Retrieval quality, hybrid RRF fusion, metadata filtering, and reindex tests (WBS 4.1-4.10)."""

from __future__ import annotations

import math
import re
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from durag.embedding.provider import HashEmbeddingProvider, format_pgvector_literal
from durag.ingestion.service import IngestionService
from durag.retrieval.hybrid import HybridRetriever, fuse_ranked_results
from durag.retrieval.reindex import ReindexService
from durag.storage.postgres_repo import ChunkRecord, DocumentRecord, RankedChunkHit, SearchFilters
from durag.worker.consumer import MinIOEventProcessor, ParsedMinIOEvent
from test_ingestion_pipeline import InMemoryMetadataRepository, InMemoryObjectStore
from test_parsing_quality import _build_corpus_docx, _build_corpus_xlsx, _build_minimal_pdf

_WORD_RE = re.compile(r"[a-z0-9_.-]+")


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na > 0 and nb > 0 else 0.0


class SearchableInMemoryRepository(InMemoryMetadataRepository):
    """In-memory repository supporting vector cosine search, BM25-like sparse search, and filters."""

    def __init__(self) -> None:
        super().__init__()
        self.created_at_by_doc: dict[str, datetime] = {}
        self.vectors_by_chunk: dict[str, list[float]] = {}

    def create_pending_document(self, **kwargs: Any) -> DocumentRecord:
        rec = super().create_pending_document(**kwargs)
        self.created_at_by_doc[rec.id] = datetime.now(timezone.utc)
        return rec

    def replace_document_chunks(self, document_id: str, chunks: list[Any]) -> int:
        stored: list[ChunkRecord] = []
        for c in chunks:
            cid = str(uuid.uuid4())
            stored.append(
                ChunkRecord(
                    id=cid,
                    document_id=document_id,
                    chunk_index=c.chunk_index,
                    content=c.content,
                    page_number=c.page_number,
                    sheet_name=c.sheet_name,
                    section_heading=c.section_heading,
                    metadata=dict(c.metadata or {}),
                    parser_version=c.parser_version,
                    embedding_model=getattr(c, "embedding_model", None),
                )
            )
            emb = getattr(c, "embedding", None)
            if emb is not None:
                self.vectors_by_chunk[cid] = list(emb)
        self.chunks_by_doc[document_id] = stored
        return len(stored)

    def list_documents_for_reindex(
        self,
        *,
        document_ids: list[str] | None = None,
        document_types: list[str] | None = None,
    ) -> list[DocumentRecord]:
        docs = [d for d in self.docs_by_id.values() if d.status not in {"deleted", "rejected"}]
        if document_ids:
            id_set = set(document_ids)
            docs = [d for d in docs if d.id in id_set]
        if document_types:
            type_set = set(document_types)
            docs = [d for d in docs if d.document_type in type_set]
        return docs

    def _matches_filters(self, doc: DocumentRecord, filters: SearchFilters | None) -> bool:
        if doc.status in {"deleted", "rejected"}:
            return False
        if filters is None:
            return True
        if filters.document_types and doc.document_type not in filters.document_types:
            return False
        if filters.tags and not (set(doc.tags) & set(filters.tags)):
            return False
        if filters.source_types:
            sources = {
                p["source_type"] for p in self.provenance if p["document_id"] == doc.id
            }
            if not (sources & set(filters.source_types)):
                return False
        created_at = self.created_at_by_doc.get(doc.id)
        if filters.date_from is not None and created_at and created_at < filters.date_from:
            return False
        if filters.date_to is not None and created_at and created_at > filters.date_to:
            return False
        return True

    def search_dense(
        self,
        query_embedding: list[float],
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]:
        hits: list[RankedChunkHit] = []
        for doc_id, chunks in self.chunks_by_doc.items():
            doc = self.docs_by_id[doc_id]
            if not self._matches_filters(doc, filters):
                continue
            for chunk in chunks:
                vec = self.vectors_by_chunk.get(chunk.id)
                if vec is None:
                    continue
                score = _cosine_similarity(query_embedding, vec)
                hits.append(
                    RankedChunkHit(
                        chunk_id=chunk.id,
                        document_id=doc.id,
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        original_filename=doc.original_filename,
                        document_type=doc.document_type,
                        score=score,
                        page_number=chunk.page_number,
                        sheet_name=chunk.sheet_name,
                        section_heading=chunk.section_heading,
                        tags=list(doc.tags),
                        metadata=chunk.metadata,
                        embedding_model=chunk.embedding_model,
                    )
                )
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]

    def search_sparse(
        self,
        query_text: str,
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]:
        q_terms = set(_WORD_RE.findall(query_text.lower()))
        if not q_terms:
            return []
        hits: list[RankedChunkHit] = []
        for doc_id, chunks in self.chunks_by_doc.items():
            doc = self.docs_by_id[doc_id]
            if not self._matches_filters(doc, filters):
                continue
            for chunk in chunks:
                c_terms = _WORD_RE.findall(chunk.content.lower())
                overlap = sum(1 for t in c_terms if t in q_terms)
                if overlap == 0:
                    continue
                score = overlap / max(1, len(q_terms))
                hits.append(
                    RankedChunkHit(
                        chunk_id=chunk.id,
                        document_id=doc.id,
                        chunk_index=chunk.chunk_index,
                        content=chunk.content,
                        original_filename=doc.original_filename,
                        document_type=doc.document_type,
                        score=score,
                        page_number=chunk.page_number,
                        sheet_name=chunk.sheet_name,
                        section_heading=chunk.section_heading,
                        tags=list(doc.tags),
                        metadata=chunk.metadata,
                        embedding_model=chunk.embedding_model,
                    )
                )
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:limit]


class TestHybridRetrievalAndReindex(unittest.TestCase):
    def _ingest_and_index(
        self,
        repo: SearchableInMemoryRepository,
        store: InMemoryObjectStore,
        embedder: HashEmbeddingProvider,
        filename: str,
        data: bytes,
        *,
        source_type: str = "cli_import",
        tags: list[str] | None = None,
    ) -> str:
        svc = IngestionService(repo, store)
        res = svc.ingest_bytes(filename, data, source_type=source_type, tags=tags or [])
        assert res.status == "accepted" and res.document_id and res.object_key
        processor = MinIOEventProcessor(repo, store, embedding_provider=embedder)
        ev = ParsedMinIOEvent(
            event_id=f"ev-{uuid.uuid4().hex}",
            event_name="s3:ObjectCreated:Put",
            bucket="durag-raw-documents",
            object_key=res.object_key,
            object_version=res.object_version,
            size_bytes=len(data),
            etag="etag",
        )
        out = processor.process_event(ev)
        self.assertEqual(out.outcome, "processed")
        self.assertEqual(repo.find_document_by_id(res.document_id).status, "indexed")  # type: ignore[union-attr]
        return res.document_id

    def test_hash_embedding_and_pgvector_literal(self) -> None:
        embedder = HashEmbeddingProvider()
        vec = embedder.embed_one("Kubernetes pod OOMKilled")
        self.assertEqual(len(vec), 384)
        self.assertAlmostEqual(math.sqrt(sum(v * v for v in vec)), 1.0, places=5)
        lit = format_pgvector_literal(vec[:3])
        self.assertTrue(lit.startswith("[") and lit.endswith("]"))

    def test_rrf_fusion_boosts_consensus_hits(self) -> None:
        h_both = RankedChunkHit("c1", "d1", 0, "consensus", "a.pdf", "pdf", 0.7)
        h_dense_only = RankedChunkHit("c2", "d2", 0, "dense only", "b.pdf", "pdf", 0.9)
        h_sparse_only = RankedChunkHit("c3", "d3", 0, "sparse only", "c.pdf", "pdf", 0.8)
        fused = fuse_ranked_results([h_dense_only, h_both], [h_both, h_sparse_only], top_k=3)
        self.assertEqual(fused[0].chunk_id, "c1")
        self.assertIsNotNone(fused[0].dense_score)
        self.assertIsNotNone(fused[0].sparse_score)

    def test_retrieval_quality_baseline_and_metadata_filters(self) -> None:
        repo = SearchableInMemoryRepository()
        store = InMemoryObjectStore()
        embedder = HashEmbeddingProvider()

        pdf_tls = _build_minimal_pdf(
            [
                "TLS CERTIFICATE ROTATION",
                "Rotate ingress-nginx wildcard certificates every 90 days using cert-manager.",
            ]
        )
        tls_id = self._ingest_and_index(
            repo, store, embedder, "tls-rotation.pdf", pdf_tls, source_type="cli_import", tags=["security", "k8s"]
        )
        docx_id = self._ingest_and_index(
            repo, store, embedder, "failover-runbook.docx", _build_corpus_docx(), source_type="manual_upload", tags=["database"]
        )
        xlsx_id = self._ingest_and_index(
            repo, store, embedder, "ops-metrics.xlsx", _build_corpus_xlsx(), source_type="gmail", tags=["sla", "incidents"]
        )

        # Backdate tls-rotation.pdf by 30 days to verify date range filtering
        repo.created_at_by_doc[tls_id] = datetime.now(timezone.utc) - timedelta(days=30)

        retriever = HybridRetriever(repo=repo, embedding_provider=embedder)

        # Known queries -> expected document in top-1 (Recall@1 = 100%)
        eval_cases = [
            ("rotate wildcard TLS certificates cert-manager", tls_id),
            ("PostgreSQL primary failover pg_isready", docx_id),
            ("INC-401 OOMKilled worker pod MTTR", xlsx_id),
        ]
        hits_at_1 = 0
        for query, expected_doc_id in eval_cases:
            results = retriever.search(query, top_k=3)
            self.assertTrue(results, f"No results for {query!r}")
            if results[0].document_id == expected_doc_id:
                hits_at_1 += 1
        recall_at_1 = hits_at_1 / len(eval_cases)
        self.assertEqual(recall_at_1, 1.0)

        # Filter by document type
        xlsx_only = retriever.search("OOMKilled failover", top_k=5, filters=SearchFilters(document_types=["xlsx"]))
        self.assertTrue(xlsx_only)
        self.assertTrue(all(h.document_type == "xlsx" for h in xlsx_only))

        # Filter by source type
        gmail_only = retriever.search("uptime SLA", top_k=5, filters=SearchFilters(source_types=["gmail"]))
        self.assertTrue(gmail_only)
        self.assertTrue(all(h.document_id == xlsx_id for h in gmail_only))

        # Filter by tags
        sec_only = retriever.search("certificates", top_k=5, filters=SearchFilters(tags=["security"]))
        self.assertEqual([h.document_id for h in sec_only], [tls_id])

        # Filter by date range (last 7 days excludes backdated tls_id)
        recent = retriever.search(
            "certificates failover",
            top_k=5,
            filters=SearchFilters(date_from=datetime.now(timezone.utc) - timedelta(days=7)),
        )
        self.assertNotIn(tls_id, {h.document_id for h in recent})

    def test_reindex_rebuilds_wiped_index_without_data_loss(self) -> None:
        repo = SearchableInMemoryRepository()
        store = InMemoryObjectStore()
        embedder = HashEmbeddingProvider()

        docx_id = self._ingest_and_index(
            repo, store, embedder, "failover-runbook.docx", _build_corpus_docx(), tags=["ops"]
        )
        # Wipe all chunks & vectors to simulate index loss or embedding model upgrade
        repo.chunks_by_doc.clear()
        repo.vectors_by_chunk.clear()

        retriever = HybridRetriever(repo=repo, embedding_provider=embedder)
        self.assertEqual(retriever.search("PostgreSQL failover", top_k=3), [])

        new_embedder = HashEmbeddingProvider(model_name="sentence-transformers/all-MiniLM-L6-v2")
        reindexer = ReindexService(repo=repo, object_store=store, embedding_provider=new_embedder)
        summary = reindexer.reindex_all()

        self.assertEqual(summary.total_documents, 1)
        self.assertEqual(summary.indexed, 1)
        self.assertEqual(summary.failed, 0)
        self.assertGreaterEqual(summary.total_chunks, 2)
        self.assertEqual(summary.embedding_model, "sentence-transformers/all-MiniLM-L6-v2")

        restored = retriever.search("PostgreSQL failover pg_isready", top_k=3)
        self.assertTrue(restored)
        self.assertEqual(restored[0].document_id, docx_id)
        self.assertEqual(restored[0].embedding_model, "sentence-transformers/all-MiniLM-L6-v2")


if __name__ == "__main__":
    unittest.main()
