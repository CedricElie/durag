"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class DuragSettings:
    """Configuration for durag ingestion service, worker, and CLI."""

    # MinIO / S3
    minio_endpoint: str
    minio_access_key: str
    minio_secret_key: str
    minio_bucket: str
    minio_secure: bool

    # PostgreSQL metadata registry
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str

    # NATS JetStream
    nats_url: str
    nats_stream: str
    nats_subject: str
    nats_consumer_name: str

    # Ingestion limits & API
    max_file_size_bytes: int
    api_url: str
    log_level: str

    # Document parsing & chunking (Phase 3)
    pdf_parser_backend: str = "native"
    chunk_max_chars: int = 1200
    chunk_overlap_chars: int = 150
    min_extracted_chars: int = 20
    min_extraction_confidence: float = 0.5

    # Embeddings & hybrid retrieval (Phase 4)
    embedding_backend: str = "http"  # "http" | "fastembed" | "ollama" | "hash"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    embedding_dimension: int = 384
    embedding_url: str = "http://localhost:8002"
    embedding_cache_dir: str = "/tmp/fastembed-cache"

    @property
    def postgres_dsn(self) -> str:
        """Build a libpq-compatible connection string."""
        return (
            f"host={self.postgres_host} "
            f"port={self.postgres_port} "
            f"dbname={self.postgres_db} "
            f"user={self.postgres_user} "
            f"password={self.postgres_password}"
        )

    @classmethod
    def from_env(cls) -> "DuragSettings":
        """Construct settings from standard durag ConfigMap/Secret environment variables."""
        access_key = (
            os.environ.get("MINIO_ACCESS_KEY")
            or os.environ.get("MINIO_APP_ACCESS_KEY")
            or os.environ.get("MINIO_ROOT_USER")
            or ""
        )
        secret_key = (
            os.environ.get("MINIO_SECRET_KEY")
            or os.environ.get("MINIO_APP_SECRET_KEY")
            or os.environ.get("MINIO_ROOT_PASSWORD")
            or ""
        )
        return cls(
            minio_endpoint=os.environ.get("MINIO_ENDPOINT", "localhost:9000"),
            minio_access_key=access_key,
            minio_secret_key=secret_key,
            minio_bucket=os.environ.get("MINIO_BUCKET_NAME", "durag-raw-documents"),
            minio_secure=_parse_bool(os.environ.get("MINIO_SECURE"), default=False),
            postgres_host=os.environ.get("POSTGRES_HOST", "localhost"),
            postgres_port=int(os.environ.get("POSTGRES_PORT", "5432")),
            postgres_db=os.environ.get("POSTGRES_DB", "durag"),
            postgres_user=os.environ.get("POSTGRES_USER", "durag"),
            postgres_password=os.environ.get("POSTGRES_PASSWORD", ""),
            nats_url=os.environ.get("NATS_URL", "nats://localhost:4222"),
            nats_stream=os.environ.get("NATS_STREAM", "DURAG_DOCUMENTS"),
            nats_subject=os.environ.get("NATS_SUBJECT", "durag.documents.events"),
            nats_consumer_name=os.environ.get("NATS_CONSUMER_NAME", "durag-event-consumer"),
            max_file_size_bytes=int(
                os.environ.get("DURAG_MAX_FILE_SIZE_BYTES", str(50 * 1024 * 1024))
            ),
            api_url=os.environ.get("DURAG_API_URL", "http://localhost:8000"),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
            pdf_parser_backend=os.environ.get("DURAG_PDF_PARSER", "native"),
            chunk_max_chars=int(os.environ.get("DURAG_CHUNK_MAX_CHARS", "1200")),
            chunk_overlap_chars=int(os.environ.get("DURAG_CHUNK_OVERLAP_CHARS", "150")),
            min_extracted_chars=int(os.environ.get("DURAG_MIN_EXTRACTED_CHARS", "20")),
            min_extraction_confidence=float(
                os.environ.get("DURAG_MIN_EXTRACTION_CONFIDENCE", "0.5")
            ),
            embedding_backend=os.environ.get("DURAG_EMBEDDING_BACKEND", "http"),
            embedding_model=os.environ.get(
                "DURAG_EMBEDDING_MODEL", "sentence-transformers/all-MiniLM-L6-v2"
            ),
            embedding_dimension=int(os.environ.get("DURAG_EMBEDDING_DIMENSION", "384")),
            embedding_url=os.environ.get("DURAG_EMBEDDING_URL", "http://localhost:8002"),
            embedding_cache_dir=os.environ.get(
                "FASTEMBED_CACHE_PATH", "/tmp/fastembed-cache"
            ),
        )
