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
    folder_id: str | None = None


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
    folder_id: str | None = None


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


@dataclass(frozen=True)
class DocumentSummary:
    """Document listing row enriched with chunk & provenance counts for Web UI (WBS 7.7)."""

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
    folder_id: str | None = None
    chunk_count: int = 0
    provenance_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
    folder_id: str | None = None
    folder_name: str | None = None


@dataclass(frozen=True)
class FolderRecord:
    """User-created Knowledge Base folder row from `folders`."""

    id: str
    name: str
    parent_id: str | None = None
    document_count: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "parent_id": self.parent_id,
            "document_count": self.document_count,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


@dataclass(frozen=True)
class SyncCheckpoint:
    """Incremental email sync cursor stored in `sync_checkpoints` (WBS 5.5)."""

    provider: str  # "gmail" | "microsoft_graph" | "imap"
    account_id: str
    cursor_type: str  # "history_id" | "delta_link" | "imap_uid"
    cursor_value: str
    status: str = "ok"
    last_error: str | None = None
    last_synced_at: datetime | None = None


@dataclass(frozen=True)
class ChatSessionRecord:
    """Persistent conversational chat session row from `chat_sessions`."""

    id: str
    title: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    message_count: int = 0
    last_message_preview: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": self.title,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "message_count": self.message_count,
            "last_message_preview": self.last_message_preview,
        }


@dataclass(frozen=True)
class ChatMessageRecord:
    """Single user or assistant turn persisted in `chat_messages`."""

    id: str
    session_id: str
    role: str  # "user" | "assistant"
    content: str
    abstained: bool = False
    citations: list[dict[str, Any]] = field(default_factory=list)
    query_plan: dict[str, Any] = field(default_factory=dict)
    llm_backend: str | None = None
    llm_model: str | None = None
    warnings: list[str] = field(default_factory=list)
    created_at: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "role": self.role,
            "content": self.content,
            "abstained": self.abstained,
            "citations": list(self.citations),
            "query_plan": dict(self.query_plan),
            "llm_backend": self.llm_backend,
            "llm_model": self.llm_model,
            "warnings": list(self.warnings),
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }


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

    def delete_document(self, document_id: str) -> bool: ...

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

    def list_documents(
        self,
        *,
        status: str | None = None,
        document_type: str | None = None,
        tag: str | None = None,
        limit: int = 100,
    ) -> list[DocumentSummary]: ...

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

    def get_sync_checkpoint(
        self, provider: str, account_id: str
    ) -> SyncCheckpoint | None: ...

    def upsert_sync_checkpoint(self, checkpoint: SyncCheckpoint) -> None: ...

    def list_sync_checkpoints(self) -> list[SyncCheckpoint]: ...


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
            folder_id=str(row[12]) if len(row) > 12 and row[12] is not None else None,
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
                       status, status_reason, tags, folder_id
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
                       status, status_reason, tags, folder_id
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
                       status, status_reason, tags, folder_id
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
        folder_id: str | None = None,
    ) -> DocumentRecord:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents (
                    id, bucket, object_key, content_sha256, original_filename,
                    detected_mime, document_type, size_bytes, status, tags, folder_id
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s::jsonb, %s)
                RETURNING id, bucket, object_key, object_version, content_sha256,
                          original_filename, detected_mime, document_type, size_bytes,
                          status, status_reason, tags, folder_id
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
                    folder_id,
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

    def get_neighbor_chunks(
        self, document_id: str, chunk_index: int, *, window: int = 1
    ) -> list[ChunkRecord]:
        """Fetch adjacent chunks around `chunk_index` for ±window parent-child expansion."""
        if window <= 0:
            return []
        lo = max(0, chunk_index - window)
        hi = chunk_index + window
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, document_id, chunk_index, content, page_number,
                       sheet_name, section_heading, metadata, parser_version, embedding_model
                FROM document_chunks
                WHERE document_id = %s AND chunk_index BETWEEN %s AND %s
                ORDER BY chunk_index ASC
                """,
                (document_id, lo, hi),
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

    def list_documents(
        self,
        *,
        status: str | None = None,
        document_type: str | None = None,
        tag: str | None = None,
        folder_id: str | None = None,
        unfiled_only: bool = False,
        limit: int = 100,
    ) -> list[DocumentSummary]:
        clauses = ["d.status <> 'deleted'"]
        params: list[Any] = []
        if status:
            clauses.append("d.status = %s")
            params.append(status)
        if document_type:
            clauses.append("d.document_type = %s")
            params.append(document_type)
        if tag:
            clauses.append("d.tags ? %s")
            params.append(tag)
        if unfiled_only:
            clauses.append("d.folder_id IS NULL")
        elif folder_id:
            clauses.append("d.folder_id = %s")
            params.append(folder_id)
        where_sql = " AND ".join(clauses)
        params.append(limit)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT d.id, d.bucket, d.object_key, d.object_version, d.content_sha256,
                       d.original_filename, d.detected_mime, d.document_type, d.size_bytes,
                       d.status, d.status_reason, d.tags,
                       (SELECT COUNT(*) FROM document_chunks c WHERE c.document_id = d.id) AS chunk_count,
                       (SELECT COUNT(*) FROM document_provenance p WHERE p.document_id = d.id) AS provenance_count,
                       d.created_at, d.updated_at,
                       d.folder_id, f.name AS folder_name
                FROM documents d
                LEFT JOIN folders f ON f.id = d.folder_id
                WHERE {where_sql}
                ORDER BY d.created_at DESC
                LIMIT %s
                """,
                params,
            )
            results: list[DocumentSummary] = []
            for row in cur.fetchall():
                tags = row[11]
                if isinstance(tags, str):
                    tags = json.loads(tags)
                results.append(
                    DocumentSummary(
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
                        chunk_count=int(row[12]),
                        provenance_count=int(row[13]),
                        created_at=row[14],
                        updated_at=row[15],
                        folder_id=str(row[16]) if row[16] is not None else None,
                        folder_name=row[17],
                    )
                )
            return results

    @staticmethod
    def _build_filter_clauses(filters: SearchFilters | None) -> tuple[list[str], list[Any]]:
        clauses = ["d.status NOT IN ('deleted', 'rejected')"]
        params: list[Any] = []
        if filters is None:
            return clauses, params
        if filters.document_types:
            clauses.append("d.document_type = ANY(%s)")
            params.append(filters.document_types)
        if filters.folder_id:
            clauses.append("d.folder_id = %s")
            params.append(filters.folder_id)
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

    def list_document_provenance(
        self, document_ids: list[str]
    ) -> list[dict[str, Any]]:
        """Fetch primary provenance records for one or more document IDs."""
        if not document_ids:
            return []
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT document_id, source_type, provider, message_id, subject,
                       sender, received_at, uploaded_by, original_filename, created_at
                FROM document_provenance
                WHERE document_id = ANY(%s::uuid[])
                ORDER BY created_at ASC
                """,
                (document_ids,),
            )
            return [
                {
                    "document_id": str(row[0]),
                    "source_type": row[1],
                    "provider": row[2],
                    "message_id": row[3],
                    "subject": row[4],
                    "sender": row[5],
                    "received_at": row[6],
                    "uploaded_by": row[7],
                    "original_filename": row[8],
                    "created_at": row[9],
                }
                for row in cur.fetchall()
            ]

    def get_sync_checkpoint(
        self, provider: str, account_id: str
    ) -> SyncCheckpoint | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT provider, account_id, cursor_type, cursor_value,
                       status, last_error, last_synced_at
                FROM sync_checkpoints
                WHERE provider = %s AND account_id = %s
                LIMIT 1
                """,
                (provider, account_id),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return SyncCheckpoint(
                provider=row[0],
                account_id=row[1],
                cursor_type=row[2],
                cursor_value=row[3],
                status=row[4],
                last_error=row[5],
                last_synced_at=row[6],
            )

    def upsert_sync_checkpoint(self, checkpoint: SyncCheckpoint) -> None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sync_checkpoints (
                    provider, account_id, cursor_type, cursor_value,
                    status, last_error, last_synced_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, NOW())
                ON CONFLICT (provider, account_id) DO UPDATE SET
                    cursor_type = EXCLUDED.cursor_type,
                    cursor_value = EXCLUDED.cursor_value,
                    status = EXCLUDED.status,
                    last_error = EXCLUDED.last_error,
                    last_synced_at = NOW()
                """,
                (
                    checkpoint.provider,
                    checkpoint.account_id,
                    checkpoint.cursor_type,
                    checkpoint.cursor_value,
                    checkpoint.status,
                    checkpoint.last_error,
                ),
            )
            conn.commit()

    def list_sync_checkpoints(self) -> list[SyncCheckpoint]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT provider, account_id, cursor_type, cursor_value,
                       status, last_error, last_synced_at
                FROM sync_checkpoints
                ORDER BY provider ASC, account_id ASC
                """
            )
            return [
                SyncCheckpoint(
                    provider=row[0],
                    account_id=row[1],
                    cursor_type=row[2],
                    cursor_value=row[3],
                    status=row[4],
                    last_error=row[5],
                    last_synced_at=row[6],
                )
                for row in cur.fetchall()
            ]

    # ------------------------------------------------------------------
    # Persistent conversational chat sessions & message history
    # ------------------------------------------------------------------

    def create_chat_session(self, title: str = "New chat") -> ChatSessionRecord:
        cleaned = (title or "New chat").strip()[:120] or "New chat"
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_sessions (title)
                VALUES (%s)
                RETURNING id, title, created_at, updated_at
                """,
                (cleaned,),
            )
            row = cur.fetchone()
            conn.commit()
            assert row is not None
            return ChatSessionRecord(
                id=str(row[0]),
                title=row[1],
                created_at=row[2],
                updated_at=row[3],
                message_count=0,
                last_message_preview=None,
            )

    def list_chat_sessions(self, *, limit: int = 50) -> list[ChatSessionRecord]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.title, s.created_at, s.updated_at,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS msg_count,
                       (SELECT LEFT(m.content, 120) FROM chat_messages m
                        WHERE m.session_id = s.id
                        ORDER BY m.created_at DESC LIMIT 1) AS last_preview
                FROM chat_sessions s
                ORDER BY s.updated_at DESC
                LIMIT %s
                """,
                (max(1, min(limit, 200)),),
            )
            return [
                ChatSessionRecord(
                    id=str(row[0]),
                    title=row[1],
                    created_at=row[2],
                    updated_at=row[3],
                    message_count=int(row[4] or 0),
                    last_message_preview=row[5],
                )
                for row in cur.fetchall()
            ]

    def get_chat_session(self, session_id: str) -> ChatSessionRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.title, s.created_at, s.updated_at,
                       (SELECT COUNT(*) FROM chat_messages m WHERE m.session_id = s.id) AS msg_count,
                       (SELECT LEFT(m.content, 120) FROM chat_messages m
                        WHERE m.session_id = s.id
                        ORDER BY m.created_at DESC LIMIT 1) AS last_preview
                FROM chat_sessions s
                WHERE s.id = %s
                LIMIT 1
                """,
                (session_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return ChatSessionRecord(
                id=str(row[0]),
                title=row[1],
                created_at=row[2],
                updated_at=row[3],
                message_count=int(row[4] or 0),
                last_message_preview=row[5],
            )

    def rename_chat_session(
        self, session_id: str, title: str
    ) -> ChatSessionRecord | None:
        cleaned = (title or "").strip()[:120]
        if not cleaned:
            return self.get_chat_session(session_id)
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE chat_sessions
                SET title = %s, updated_at = NOW()
                WHERE id = %s
                RETURNING id
                """,
                (cleaned, session_id),
            )
            updated = cur.fetchone() is not None
            conn.commit()
        if not updated:
            return None
        return self.get_chat_session(session_id)

    def delete_chat_session(self, session_id: str) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM chat_sessions WHERE id = %s RETURNING id", (session_id,))
            deleted = cur.fetchone() is not None
            conn.commit()
            return deleted

    def add_chat_message(
        self,
        *,
        session_id: str,
        role: str,
        content: str,
        abstained: bool = False,
        citations: list[dict[str, Any]] | None = None,
        query_plan: dict[str, Any] | None = None,
        llm_backend: str | None = None,
        llm_model: str | None = None,
        warnings: list[str] | None = None,
    ) -> ChatMessageRecord:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_messages (
                    session_id, role, content, abstained, citations,
                    query_plan, llm_backend, llm_model, warnings
                )
                VALUES (%s, %s, %s, %s, %s::jsonb, %s::jsonb, %s, %s, %s::jsonb)
                RETURNING id, session_id, role, content, abstained, citations,
                          query_plan, llm_backend, llm_model, warnings, created_at
                """,
                (
                    session_id,
                    role,
                    content,
                    abstained,
                    json.dumps(citations or []),
                    json.dumps(query_plan or {}),
                    llm_backend,
                    llm_model,
                    json.dumps(warnings or []),
                ),
            )
            row = cur.fetchone()
            cur.execute(
                "UPDATE chat_sessions SET updated_at = NOW() WHERE id = %s",
                (session_id,),
            )
            conn.commit()
            assert row is not None
            return ChatMessageRecord(
                id=str(row[0]),
                session_id=str(row[1]),
                role=row[2],
                content=row[3],
                abstained=bool(row[4]),
                citations=list(row[5] or []),
                query_plan=dict(row[6] or {}),
                llm_backend=row[7],
                llm_model=row[8],
                warnings=list(row[9] or []),
                created_at=row[10],
            )

    def list_chat_messages(
        self, session_id: str, *, limit: int = 200
    ) -> list[ChatMessageRecord]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, session_id, role, content, abstained, citations,
                       query_plan, llm_backend, llm_model, warnings, created_at
                FROM chat_messages
                WHERE session_id = %s
                ORDER BY created_at ASC
                LIMIT %s
                """,
                (session_id, max(1, min(limit, 500))),
            )
            return [
                ChatMessageRecord(
                    id=str(row[0]),
                    session_id=str(row[1]),
                    role=row[2],
                    content=row[3],
                    abstained=bool(row[4]),
                    citations=list(row[5] or []),
                    query_plan=dict(row[6] or {}),
                    llm_backend=row[7],
                    llm_model=row[8],
                    warnings=list(row[9] or []),
                    created_at=row[10],
                )
                for row in cur.fetchall()
            ]

    # ------------------------------------------------------------------
    # Knowledge Base folders & document organization
    # ------------------------------------------------------------------

    def create_folder(
        self, name: str, *, parent_id: str | None = None
    ) -> FolderRecord:
        cleaned = (name or "").strip()[:100]
        if not cleaned:
            raise ValueError("Folder name must not be empty.")
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO folders (name, parent_id)
                VALUES (%s, %s)
                RETURNING id, name, parent_id, created_at, updated_at
                """,
                (cleaned, parent_id),
            )
            row = cur.fetchone()
            conn.commit()
            assert row is not None
            return FolderRecord(
                id=str(row[0]),
                name=row[1],
                parent_id=str(row[2]) if row[2] is not None else None,
                document_count=0,
                created_at=row[3],
                updated_at=row[4],
            )

    def list_folders(self) -> list[FolderRecord]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.id, f.name, f.parent_id, f.created_at, f.updated_at,
                       (SELECT COUNT(*) FROM documents d
                        WHERE d.folder_id = f.id AND d.status <> 'deleted') AS doc_count
                FROM folders f
                ORDER BY LOWER(f.name) ASC
                """
            )
            return [
                FolderRecord(
                    id=str(row[0]),
                    name=row[1],
                    parent_id=str(row[2]) if row[2] is not None else None,
                    created_at=row[3],
                    updated_at=row[4],
                    document_count=int(row[5] or 0),
                )
                for row in cur.fetchall()
            ]

    def get_folder(self, folder_id: str) -> FolderRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT f.id, f.name, f.parent_id, f.created_at, f.updated_at,
                       (SELECT COUNT(*) FROM documents d
                        WHERE d.folder_id = f.id AND d.status <> 'deleted') AS doc_count
                FROM folders f
                WHERE f.id = %s
                LIMIT 1
                """,
                (folder_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return FolderRecord(
                id=str(row[0]),
                name=row[1],
                parent_id=str(row[2]) if row[2] is not None else None,
                created_at=row[3],
                updated_at=row[4],
                document_count=int(row[5] or 0),
            )

    def rename_folder(self, folder_id: str, name: str) -> FolderRecord | None:
        cleaned = (name or "").strip()[:100]
        if not cleaned:
            raise ValueError("Folder name must not be empty.")
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE folders
                SET name = %s, updated_at = NOW()
                WHERE id = %s
                RETURNING id
                """,
                (cleaned, folder_id),
            )
            updated = cur.fetchone() is not None
            conn.commit()
        if not updated:
            return None
        return self.get_folder(folder_id)

    def delete_folder(self, folder_id: str) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute("DELETE FROM folders WHERE id = %s RETURNING id", (folder_id,))
            deleted = cur.fetchone() is not None
            conn.commit()
            return deleted

    def move_document_to_folder(
        self, document_id: str, folder_id: str | None
    ) -> DocumentRecord | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE documents
                SET folder_id = %s, updated_at = NOW()
                WHERE id = %s AND status <> 'deleted'
                RETURNING id, bucket, object_key, object_version, content_sha256,
                          original_filename, detected_mime, document_type, size_bytes,
                          status, status_reason, tags, folder_id
                """,
                (folder_id, document_id),
            )
            row = cur.fetchone()
            conn.commit()
            return self._row_to_document(row) if row else None

    def delete_document(self, document_id: str) -> bool:
        """Permanently delete a document and cascade-delete its chunks and provenance (WBS 8.1)."""
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM documents WHERE id = %s RETURNING id",
                (document_id,),
            )
            deleted = cur.fetchone() is not None
            conn.commit()
            return deleted
