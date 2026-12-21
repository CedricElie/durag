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
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    embedding_dimension: int = 384
    embedding_url: str = "http://localhost:8002"
    embedding_cache_dir: str = "/tmp/fastembed-cache"
    reranker_backend: str = "http"  # "http" (ONNX cross-encoder) | "lexical"
    reranker_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"

    # Email polling worker (Phase 5)
    poll_providers: tuple[str, ...] = ()
    poll_interval_seconds: int = 900
    poll_max_messages: int = 50
    poll_backfill_on_empty: bool = True

    # Gmail adapter
    gmail_account_id: str = "me"
    gmail_label: str = "rag-ingest"
    gmail_credentials_json: str = ""
    gmail_token_json: str = ""

    # Microsoft Graph adapter
    graph_account_id: str = "me"
    graph_tenant_id: str = ""
    graph_client_id: str = ""
    graph_client_secret: str = ""
    graph_access_token: str = ""
    graph_folder: str = "Inbox"
    graph_category: str = "rag-ingest"

    # Generic IMAP adapter
    imap_host: str = ""
    imap_port: int = 993
    imap_use_ssl: bool = True
    imap_username: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    imap_search_criteria: str = "ALL"

    # RAG Query & Answer Generation (Phase 6)
    llm_backend: str = "ollama"  # "ollama" | "openai" | "extractive"
    llm_model: str = "qwen2.5:0.5b"
    ollama_url: str = "http://localhost:11434"
    llm_timeout_seconds: float = 120.0
    llm_num_ctx: int = 4096
    llm_max_context_chars: int = 6000
    min_retrieval_score: float = 0.002
    min_chunk_accuracy: float = 0.50
    low_certainty_threshold: float = 0.40
    neighbor_chunk_window: int = 1
    allow_external_llm: bool = False
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    query_api_url: str = "http://localhost:8001"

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
                "DURAG_EMBEDDING_MODEL",
                "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
            ),
            embedding_dimension=int(os.environ.get("DURAG_EMBEDDING_DIMENSION", "384")),
            embedding_url=os.environ.get("DURAG_EMBEDDING_URL", "http://localhost:8002"),
            embedding_cache_dir=os.environ.get(
                "FASTEMBED_CACHE_PATH", "/tmp/fastembed-cache"
            ),
            reranker_backend=os.environ.get("DURAG_RERANKER_BACKEND", "http"),
            reranker_model=os.environ.get(
                "DURAG_RERANKER_MODEL", "Xenova/ms-marco-MiniLM-L-6-v2"
            ),
            poll_providers=tuple(
                p.strip().lower()
                for p in os.environ.get("DURAG_POLL_PROVIDERS", "").split(",")
                if p.strip()
            ),
            poll_interval_seconds=int(os.environ.get("DURAG_POLL_INTERVAL_SECONDS", "900")),
            poll_max_messages=int(os.environ.get("DURAG_POLL_MAX_MESSAGES", "50")),
            poll_backfill_on_empty=_parse_bool(
                os.environ.get("DURAG_POLL_BACKFILL_ON_EMPTY"), default=True
            ),
            gmail_account_id=os.environ.get("GMAIL_ACCOUNT_ID", "me"),
            gmail_label=os.environ.get("GMAIL_LABEL", "rag-ingest"),
            gmail_credentials_json=os.environ.get("GMAIL_CREDENTIALS_JSON", ""),
            gmail_token_json=os.environ.get("GMAIL_TOKEN_JSON", ""),
            graph_account_id=os.environ.get("GRAPH_ACCOUNT_ID", "me"),
            graph_tenant_id=os.environ.get("GRAPH_TENANT_ID", ""),
            graph_client_id=os.environ.get("GRAPH_CLIENT_ID", ""),
            graph_client_secret=os.environ.get("GRAPH_CLIENT_SECRET", ""),
            graph_access_token=os.environ.get("GRAPH_ACCESS_TOKEN", ""),
            graph_folder=os.environ.get("GRAPH_FOLDER", "Inbox"),
            graph_category=os.environ.get("GRAPH_CATEGORY", "rag-ingest"),
            imap_host=os.environ.get("IMAP_HOST", ""),
            imap_port=int(os.environ.get("IMAP_PORT", "993")),
            imap_use_ssl=_parse_bool(os.environ.get("IMAP_USE_SSL"), default=True),
            imap_username=os.environ.get("IMAP_USERNAME", ""),
            imap_password=os.environ.get("IMAP_PASSWORD", ""),
            imap_folder=os.environ.get("IMAP_FOLDER", "INBOX"),
            imap_search_criteria=os.environ.get("IMAP_SEARCH_CRITERIA", "ALL"),
            llm_backend=os.environ.get("DURAG_LLM_BACKEND", "ollama"),
            llm_model=os.environ.get("DURAG_LLM_MODEL", "qwen2.5:0.5b"),
            ollama_url=os.environ.get("DURAG_OLLAMA_URL", "http://localhost:11434"),
            llm_timeout_seconds=float(
                os.environ.get("DURAG_LLM_TIMEOUT_SECONDS", "120")
            ),
            llm_num_ctx=int(os.environ.get("DURAG_LLM_NUM_CTX", "4096")),
            llm_max_context_chars=int(
                os.environ.get("DURAG_LLM_MAX_CONTEXT_CHARS", "6000")
            ),
            min_retrieval_score=float(
                os.environ.get("DURAG_MIN_RETRIEVAL_SCORE", "0.002")
            ),
            min_chunk_accuracy=float(
                os.environ.get("DURAG_MIN_CHUNK_ACCURACY", "0.50")
            ),
            low_certainty_threshold=float(
                os.environ.get("DURAG_LOW_CERTAINTY_THRESHOLD", "0.40")
            ),
            neighbor_chunk_window=int(
                os.environ.get("DURAG_NEIGHBOR_CHUNK_WINDOW", "1")
            ),
            allow_external_llm=_parse_bool(
                os.environ.get("DURAG_ALLOW_EXTERNAL_LLM"), default=False
            ),
            openai_api_key=os.environ.get("OPENAI_API_KEY", ""),
            openai_base_url=os.environ.get(
                "OPENAI_BASE_URL", "https://api.openai.com/v1"
            ),
            query_api_url=os.environ.get("DURAG_QUERY_API_URL", "http://localhost:8001"),
        )
