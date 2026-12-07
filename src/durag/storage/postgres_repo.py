"""PostgreSQL metadata registry repository (WBS 2.2, 2.4, 2.7)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from durag.embedding.provider import format_pgvector_literal


@dataclass(frozen=True)
class DocumentRecord:
    """Canonical document row from the `documents` metadata registry table."""

    id: str
    bucket: str
    object_key: str
    object_version: str | None
    content_sha256: str
    original_filename: str
    detected_mime: str
    document_type: str
    size_bytes: int
    status: str
    status_reason: str | None = None
    tags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ChunkRecord:
    """Stored chunk row from the `document_chunks` table (Phase 3-4)."""

    id: str
    document_id: str
    chunk_index: int
    content: str
    page_number: int | None = None
    sheet_name: str | None = None
    section_heading: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    parser_version: str | None = None
    embedding_model: str | None = None


@dataclass(frozen=True)
class SearchFilters:
    """Metadata filters applied to dense and sparse retrieval queries (WBS 4.6)."""

    document_types: list[str] | None = None
    source_types: list[str] | None = None
    tags: list[str] | None = None
    date_from: datetime | None = None
    date_to: datetime | None = None


@dataclass(frozen=True)
class RankedChunkHit:
    """Single ranked candidate passage returned by dense or sparse search."""

    chunk_id: str
    document_id: str
    chunk_index: int
    content: str
    original_filename: str
    document_type: str
    score: float
    page_number: int | None = None
    sheet_name: str | None = None
    section_heading: str | None = None
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    embedding_model: str | None = None


class MetadataRepository(Protocol):
    """Persistence contract for document metadata, provenance, and event deduplication."""

    def ping(self) -> bool: ...

    def find_document_by_sha256(self, content_sha256: str) -> DocumentRecord | None: ...

    def find_document_by_id(self, document_id: str) -> DocumentRecord | None: ...

    def find_document_by_object_key(self, object_key: str) -> DocumentRecord | None: ...

    def create_pending_document(
        self,
        *,
        document_id: str,
        bucket: str,
        object_key: str,
        content_sha256: str,
        original_filename: str,
        detected_mime: str,
        document_type: str,
        size_bytes: int,
        tags: list[str],
    ) -> DocumentRecord: ...

    def update_document_object_version(
        self, document_id: str, object_version: str | None
    ) -> None: ...

    def mark_document_rejected(self, document_id: str, reason: str) -> None: ...

    def record_provenance(
        self,
        *,
        document_id: str,
        source_type: str,
        original_filename: str,
        uploaded_by: str | None = None,
        provider: str | None = None,
        message_id: str | None = None,
        subject: str | None = None,
        sender: str | None = None,
        received_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str: ...

    def record_ingestion_event_if_new(
        self,
        *,
        event_id: str,
        event_name: str,
        bucket: str,
        object_key: str,
        object_version: str | None,
    ) -> bool: ...

    def update_ingestion_event_status(
        self,
        event_id: str,
        status: str,
        *,
        last_error: str | None = None,
    ) -> None: ...

    def update_document_status_by_key(
        self,
        object_key: str,
        status: str,
        *,
        object_version: str | None = None,
        status_reason: str | None = None,
        mark_deleted: bool = False,
    ) -> bool: ...

    def replace_document_chunks(
        self,
        document_id: str,
        chunks: list[Any],
    ) -> int: ...

    def list_document_chunks(self, document_id: str) -> list[ChunkRecord]: ...

    def list_documents_for_reindex(
        self,
        *,
        document_ids: list[str] | None = None,
        document_types: list[str] | None = None,
    ) -> list[DocumentRecord]: ...

    def search_dense(
        self,
        query_embedding: list[float],
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]: ...

    def search_sparse(
        self,
        query_text: str,
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]: ...


class PostgresMetadataRepository:
    """PostgreSQL implementation of MetadataRepository using psycopg v3."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        import psycopg

        return psycopg.connect(self._dsn)

    @staticmethod
    def _row_to_document(row: tuple[Any, ...]) -> DocumentRecord:
        tags = row[11]
        if isinstance(tags, str):
            tags = json.loads(tags)
        return DocumentRecord(
            id=str(row[0]),
            bucket=row[1],
            object_key=row[2],
            object_version=row[3],
            content_sha256=row[4],
            original_filename=row[5],
            detected_mime=row[6],
            document_type=row[7],
            size_bytes=int(row[8]),
            status=row[9],
            status_reason=row[10],
            tags=list(tags or []),
        )

    def ping(self) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            return cur.fetchone() is not None

    def find_document_by_sha256(self, content_sha256: str) -> DocumentRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, bucket, object_key, object_version, content_sha256,
                       original_filename, detected_mime, document_type, size_bytes,
                       status, status_reason, tags
                FROM documents
                WHERE content_sha256 = %s AND status <> 'deleted'
                LIMIT 1
                """,
                (content_sha256,),
            )
            row = cur.fetchone()
            return self._row_to_document(row) if row else None

    def find_document_by_id(self, document_id: str) -> DocumentRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, bucket, object_key, object_version, content_sha256,
                       original_filename, detected_mime, document_type, size_bytes,
                       status, status_reason, tags
                FROM documents
                WHERE id = %s
                LIMIT 1
                """,
                (document_id,),
            )
            row = cur.fetchone()
            return self._row_to_document(row) if row else None

    def find_document_by_object_key(self, object_key: str) -> DocumentRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, bucket, object_key, object_version, content_sha256,
                       original_filename, detected_mime, document_type, size_bytes,
                       status, status_reason, tags
                FROM documents
                WHERE object_key = %s
                LIMIT 1
                """,
                (object_key,),
            )
            row = cur.fetchone()
            return self._row_to_document(row) if row else None

    def create_pending_document(
        self,
        *,
        document_id: str,
        bucket: str,
        object_key: str,
        content_sha256: str,
        original_filename: str,
        detected_mime: str,
        document_type: str,
        size_bytes: int,
        tags: list[str],
    ) -> DocumentRecord:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents (
                    id, bucket, object_key, content_sha256, original_filename,
                    detected_mime, document_type, size_bytes, status, tags
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s::jsonb)
                RETURNING id, bucket, object_key, object_version, content_sha256,
                          original_filename, detected_mime, document_type, size_bytes,
                          status, status_reason, tags
                """,
                (
                    document_id,
                    bucket,
                    object_key,
                    content_sha256,
                    original_filename,
                    detected_mime,
                    document_type,
                    size_bytes,
                    json.dumps(tags),
                ),
            )
            row = cur.fetchone()
            conn.commit()
            assert row is not None
            return self._row_to_document(row)

    def update_document_object_version(
        self, document_id: str, object_version: str | None
    ) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE documents
                SET object_version = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (object_version, document_id),
            )
            conn.commit()

    def mark_document_rejected(self, document_id: str, reason: str) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE documents
                SET status = 'rejected', status_reason = %s, updated_at = NOW()
                WHERE id = %s
                """,
                (reason, document_id),
            )
            conn.commit()

    def record_provenance(
        self,
        *,
        document_id: str,
        source_type: str,
        original_filename: str,
        uploaded_by: str | None = None,
        provider: str | None = None,
        message_id: str | None = None,
        subject: str | None = None,
        sender: str | None = None,
        received_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> str:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO document_provenance (
                    document_id, source_type, provider, message_id, subject,
                    sender, received_at, uploaded_by, original_filename, metadata
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (
                    document_id,
                    source_type,
                    provider,
                    message_id,
                    subject,
                    sender,
                    received_at,
                    uploaded_by,
                    original_filename,
                    json.dumps(metadata or {}),
                ),
            )
            row = cur.fetchone()
            conn.commit()
            assert row is not None
            return str(row[0])

    def record_ingestion_event_if_new(
        self,
        *,
        event_id: str,
        event_name: str,
        bucket: str,
        object_key: str,
        object_version: str | None,
    ) -> bool:
        """Atomically record a MinIO event; returns True if new, False if already seen."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ingestion_events (
                    event_id, event_name, bucket, object_key, object_version, status, attempts
                )
                VALUES (%s, %s, %s, %s, %s, 'processing', 1)
                ON CONFLICT (event_id) DO NOTHING
                RETURNING event_id
                """,
                (event_id, event_name, bucket, object_key, object_version),
            )
            inserted = cur.fetchone() is not None
            conn.commit()
            return inserted

    def update_ingestion_event_status(
        self,
        event_id: str,
        status: str,
        *,
        last_error: str | None = None,
    ) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ingestion_events
                SET status = %s,
                    last_error = %s,
                    processed_at = CASE WHEN %s = 'processed' THEN NOW() ELSE processed_at END
                WHERE event_id = %s
                """,
                (status, last_error, status, event_id),
            )
            conn.commit()

    def update_document_status_by_key(
        self,
        object_key: str,
        status: str,
        *,
        object_version: str | None = None,
        status_reason: str | None = None,
        mark_deleted: bool = False,
    ) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE documents
                SET status = %s,
                    object_version = COALESCE(%s, object_version),
                    status_reason = COALESCE(%s, status_reason),
                    deleted_at = CASE WHEN %s THEN NOW() ELSE deleted_at END,
                    updated_at = NOW()
                WHERE object_key = %s
                RETURNING id
                """,
                (status, object_version, status_reason, mark_deleted, object_key),
            )
            updated = cur.fetchone() is not None
            conn.commit()
            return updated

    def replace_document_chunks(
        self,
        document_id: str,
        chunks: list[Any],
    ) -> int:
        """Atomically replace all parsed/embedded chunks for a document (idempotent)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM document_chunks WHERE document_id = %s", (document_id,))
            for chunk in chunks:
                embedding = getattr(chunk, "embedding", None)
                embedding_literal = (
                    format_pgvector_literal(embedding) if embedding is not None else None
                )
                embedding_model = getattr(chunk, "embedding_model", None)
                cur.execute(
                    """
                    INSERT INTO document_chunks (
                        document_id, chunk_index, content, embedding, page_number,
                        sheet_name, section_heading, metadata, parser_version, embedding_model
                    )
                    VALUES (%s, %s, %s, %s::vector, %s, %s, %s, %s::jsonb, %s, %s)
                    """,
                    (
                        document_id,
                        chunk.chunk_index,
                        chunk.content,
                        embedding_literal,
                        chunk.page_number,
                        chunk.sheet_name,
                        chunk.section_heading,
                        json.dumps(chunk.metadata or {}),
                        chunk.parser_version,
                        embedding_model,
                    ),
                )
            conn.commit()
            return len(chunks)

    def list_document_chunks(self, document_id: str) -> list[ChunkRecord]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, document_id, chunk_index, content, page_number,
                       sheet_name, section_heading, metadata, parser_version, embedding_model
                FROM document_chunks
                WHERE document_id = %s
                ORDER BY chunk_index ASC
                """,
                (document_id,),
            )
            results: list[ChunkRecord] = []
            for row in cur.fetchall():
                meta = row[7]
                if isinstance(meta, str):
                    meta = json.loads(meta)
                results.append(
                    ChunkRecord(
                        id=str(row[0]),
                        document_id=str(row[1]),
                        chunk_index=int(row[2]),
                        content=row[3],
                        page_number=row[4],
                        sheet_name=row[5],
                        section_heading=row[6],
                        metadata=dict(meta or {}),
                        parser_version=row[8],
                        embedding_model=row[9],
                    )
                )
            return results

    def list_documents_for_reindex(
        self,
        *,
        document_ids: list[str] | None = None,
        document_types: list[str] | None = None,
    ) -> list[DocumentRecord]:
        clauses = ["status NOT IN ('deleted', 'rejected')"]
        params: list[Any] = []
        if document_ids:
            clauses.append("id = ANY(%s::uuid[])")
            params.append(document_ids)
        if document_types:
            clauses.append("document_type = ANY(%s)")
            params.append(document_types)
        where_sql = " AND ".join(clauses)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, bucket, object_key, object_version, content_sha256,
                       original_filename, detected_mime, document_type, size_bytes,
                       status, status_reason, tags
                FROM documents
                WHERE {where_sql}
                ORDER BY created_at ASC
                """,
                params,
            )
            return [self._row_to_document(row) for row in cur.fetchall()]

    @staticmethod
    def _build_filter_clauses(filters: SearchFilters | None) -> tuple[list[str], list[Any]]:
        clauses = ["d.status NOT IN ('deleted', 'rejected')"]
        params: list[Any] = []
        if filters is None:
            return clauses, params
        if filters.document_types:
            clauses.append("d.document_type = ANY(%s)")
            params.append(filters.document_types)
        if filters.source_types:
            clauses.append(
                "EXISTS (SELECT 1 FROM document_provenance p "
                "WHERE p.document_id = d.id AND p.source_type = ANY(%s))"
            )
            params.append(filters.source_types)
        if filters.tags:
            clauses.append("d.tags ?| %s::text[]")
            params.append(filters.tags)
        if filters.date_from is not None:
            clauses.append("d.created_at >= %s")
            params.append(filters.date_from)
        if filters.date_to is not None:
            clauses.append("d.created_at <= %s")
            params.append(filters.date_to)
        return clauses, params

    @staticmethod
    def _row_to_ranked_hit(row: tuple[Any, ...]) -> RankedChunkHit:
        tags = row[9]
        if isinstance(tags, str):
            tags = json.loads(tags)
        meta = row[10]
        if isinstance(meta, str):
            meta = json.loads(meta)
        return RankedChunkHit(
            chunk_id=str(row[0]),
            document_id=str(row[1]),
            chunk_index=int(row[2]),
            content=row[3],
            original_filename=row[4],
            document_type=row[5],
            page_number=row[6],
            sheet_name=row[7],
            section_heading=row[8],
            tags=list(tags or []),
            metadata=dict(meta or {}),
            embedding_model=row[11],
            score=float(row[12]),
        )

    def search_dense(
        self,
        query_embedding: list[float],
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]:
        vec_literal = format_pgvector_literal(query_embedding)
        clauses, filter_params = self._build_filter_clauses(filters)
        clauses.append("c.embedding IS NOT NULL")
        where_sql = " AND ".join(clauses)
        params: list[Any] = [vec_literal, *filter_params, vec_literal, limit]
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT c.id, c.document_id, c.chunk_index, c.content,
                       d.original_filename, d.document_type,
                       c.page_number, c.sheet_name, c.section_heading,
                       d.tags, c.metadata, c.embedding_model,
                       1 - (c.embedding <=> %s::vector) AS score
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE {where_sql}
                ORDER BY c.embedding <=> %s::vector ASC
                LIMIT %s
                """,
                params,
            )
            return [self._row_to_ranked_hit(row) for row in cur.fetchall()]

    def search_sparse(
        self,
        query_text: str,
        *,
        filters: SearchFilters | None = None,
        limit: int = 20,
    ) -> list[RankedChunkHit]:
        cleaned = (query_text or "").strip()
        if not cleaned:
            return []
        clauses, filter_params = self._build_filter_clauses(filters)
        clauses.append("c.content_tsv @@ websearch_to_tsquery('english', %s)")
        where_sql = " AND ".join(clauses)
        params: list[Any] = [cleaned, *filter_params, cleaned, limit]
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT c.id, c.document_id, c.chunk_index, c.content,
                       d.original_filename, d.document_type,
                       c.page_number, c.sheet_name, c.section_heading,
                       d.tags, c.metadata, c.embedding_model,
                       ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', %s)) AS score
                FROM document_chunks c
                JOIN documents d ON d.id = c.document_id
                WHERE {where_sql}
                ORDER BY score DESC
                LIMIT %s
                """,
                params,
            )
            return [self._row_to_ranked_hit(row) for row in cur.fetchall()]
