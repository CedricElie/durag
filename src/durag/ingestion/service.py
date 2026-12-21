"""Shared document ingestion pipeline (WBS 2.1, 2.2, 2.3, 2.4, 2.8)."""

from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from durag.ingestion.hashing import compute_sha256_bytes
from durag.ingestion.validation import (
    DEFAULT_MAX_FILE_SIZE_BYTES,
    build_object_key,
    validate_document,
)
from durag.storage.minio_client import ObjectStore
from durag.storage.postgres_repo import MetadataRepository


@dataclass(frozen=True)
class IngestionResult:
    """Structured per-file ingestion outcome (WBS 2.8)."""

    filename: str
    status: str  # "accepted" | "duplicate" | "rejected"
    reason: str | None = None
    document_id: str | None = None
    provenance_id: str | None = None
    bucket: str | None = None
    object_key: str | None = None
    object_version: str | None = None
    content_sha256: str | None = None
    document_type: str | None = None
    detected_mime: str | None = None
    size_bytes: int = 0
    tags: list[str] = field(default_factory=list)
    folder_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DeleteDocumentResult:
    """Structured outcome of deleting a document across MinIO, PostgreSQL, and search index (WBS 8.1)."""

    document_id: str
    original_filename: str
    bucket: str
    object_key: str
    deleted_chunks: int
    deleted_from_minio: bool
    deleted_from_db: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class IngestionService:
    """Validates, deduplicates, records metadata/provenance, and uploads originals to MinIO."""

    def __init__(
        self,
        repo: MetadataRepository,
        object_store: ObjectStore,
        *,
        bucket: str = "durag-raw-documents",
        max_file_size_bytes: int = DEFAULT_MAX_FILE_SIZE_BYTES,
    ) -> None:
        self._repo = repo
        self._object_store = object_store
        self._bucket = bucket
        self._max_file_size_bytes = max_file_size_bytes

    def ingest_bytes(
        self,
        filename: str,
        data: bytes,
        *,
        source_type: str = "cli_import",
        tags: list[str] | None = None,
        folder_id: str | None = None,
        uploaded_by: str | None = None,
        provider: str | None = None,
        message_id: str | None = None,
        subject: str | None = None,
        sender: str | None = None,
        received_at: datetime | None = None,
        metadata: dict[str, Any] | None = None,
        now: datetime | None = None,
    ) -> IngestionResult:
        """Run the full shared ingestion pipeline for a single document payload."""
        normalized_tags = sorted({t.strip() for t in (tags or []) if t and t.strip()})

        # 2.1 Validate file size, extension allowlist, and binary content signature
        validation = validate_document(
            filename,
            data,
            max_file_size_bytes=self._max_file_size_bytes,
        )
        if not validation.accepted:
            return IngestionResult(
                filename=filename,
                status="rejected",
                reason=validation.reason,
                document_type=validation.document_type,
                detected_mime=validation.detected_mime,
                size_bytes=validation.size_bytes,
                tags=normalized_tags,
            )

        assert validation.document_type is not None
        assert validation.detected_mime is not None

        # 2.2 Compute SHA-256 hash and check for existing canonical document
        content_sha256 = compute_sha256_bytes(data)
        existing = self._repo.find_document_by_sha256(content_sha256)
        if existing is not None:
            provenance_id = self._repo.record_provenance(
                document_id=existing.id,
                source_type=source_type,
                original_filename=filename,
                uploaded_by=uploaded_by,
                provider=provider,
                message_id=message_id,
                subject=subject,
                sender=sender,
                received_at=received_at,
                metadata={**(metadata or {}), "duplicate_of": existing.id, "tags": normalized_tags},
            )
            return IngestionResult(
                filename=filename,
                status="duplicate",
                reason="Identical content already archived; new provenance record linked.",
                document_id=existing.id,
                provenance_id=provenance_id,
                bucket=existing.bucket,
                object_key=existing.object_key,
                object_version=existing.object_version,
                content_sha256=content_sha256,
                document_type=existing.document_type,
                detected_mime=existing.detected_mime,
                size_bytes=validation.size_bytes,
                tags=normalized_tags,
                folder_id=existing.folder_id,
            )

        # 2.3 Generate canonical object key: originals/<type>/YYYY/MM/DD/<uuid>_<safe-name>
        document_id = str(uuid.uuid4())
        object_key = build_object_key(
            validation.document_type,
            filename,
            now=now or datetime.now(timezone.utc),
            doc_uuid=document_id,
        )

        # 2.4 Record pending metadata + provenance in PostgreSQL BEFORE MinIO write completes
        create_kwargs: dict[str, Any] = {
            "document_id": document_id,
            "bucket": self._bucket,
            "object_key": object_key,
            "content_sha256": content_sha256,
            "original_filename": filename,
            "detected_mime": validation.detected_mime,
            "document_type": validation.document_type,
            "size_bytes": validation.size_bytes,
            "tags": normalized_tags,
        }
        if folder_id:
            create_kwargs["folder_id"] = folder_id
        self._repo.create_pending_document(**create_kwargs)
        provenance_id = self._repo.record_provenance(
            document_id=document_id,
            source_type=source_type,
            original_filename=filename,
            uploaded_by=uploaded_by,
            provider=provider,
            message_id=message_id,
            subject=subject,
            sender=sender,
            received_at=received_at,
            metadata=metadata,
        )

        # 2.3 Upload unmodified original to MinIO
        try:
            stored = self._object_store.put_object(
                bucket=self._bucket,
                object_key=object_key,
                data=data,
                content_type=validation.detected_mime,
            )
        except Exception as exc:
            self._repo.mark_document_rejected(document_id, f"MinIO upload failed: {exc}")
            raise

        self._repo.update_document_object_version(document_id, stored.version_id)

        return IngestionResult(
            filename=filename,
            status="accepted",
            reason=None,
            document_id=document_id,
            provenance_id=provenance_id,
            bucket=self._bucket,
            object_key=object_key,
            object_version=stored.version_id,
            content_sha256=content_sha256,
            document_type=validation.document_type,
            detected_mime=validation.detected_mime,
            size_bytes=validation.size_bytes,
            tags=normalized_tags,
            folder_id=folder_id,
        )

    def delete_document(self, document_id: str) -> DeleteDocumentResult | None:
        """Delete a document's archived original from MinIO and cascade-remove chunks & metadata from PG (WBS 8.1)."""
        doc = self._repo.find_document_by_id(document_id)
        if doc is None:
            return None

        chunk_count = 0
        if hasattr(self._repo, "list_document_chunks"):
            try:
                chunk_count = len(self._repo.list_document_chunks(document_id))  # type: ignore[attr-defined]
            except Exception:
                chunk_count = 0

        # Remove archived original from MinIO without version_id so least-privilege s3:DeleteObject suffices
        deleted_from_minio = False
        if hasattr(self._object_store, "delete_object"):
            deleted_from_minio = self._object_store.delete_object(
                bucket=doc.bucket,
                object_key=doc.object_key,
            )

        deleted_from_db = self._repo.delete_document(document_id)
        return DeleteDocumentResult(
            document_id=doc.id,
            original_filename=doc.original_filename,
            bucket=doc.bucket,
            object_key=doc.object_key,
            deleted_chunks=chunk_count,
            deleted_from_minio=deleted_from_minio,
            deleted_from_db=deleted_from_db,
        )
