-- 001_initial_schema.sql
-- Phase 1.5 & 1.6: Initial metadata registry schema and pgvector/tsvector indexes for durag.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- Track applied schema migrations idempotently
CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Canonical archived documents stored in MinIO (durag-raw-documents)
CREATE TABLE IF NOT EXISTS documents (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    bucket            TEXT NOT NULL,
    object_key        TEXT NOT NULL UNIQUE,
    object_version    TEXT,
    content_sha256    TEXT NOT NULL UNIQUE,
    original_filename TEXT NOT NULL,
    detected_mime     TEXT NOT NULL,
    document_type     TEXT NOT NULL CHECK (document_type IN ('pdf', 'docx', 'xlsx', 'other')),
    size_bytes        BIGINT NOT NULL CHECK (size_bytes >= 0),
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'processing', 'indexed', 'needs_review', 'rejected', 'deleted')),
    status_reason     TEXT,
    tags              JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    deleted_at        TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_documents_status ON documents (status);
CREATE INDEX IF NOT EXISTS idx_documents_type ON documents (document_type);
CREATE INDEX IF NOT EXISTS idx_documents_created_at ON documents (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_documents_tags_gin ON documents USING GIN (tags);

-- Provenance references (one-to-many per canonical document to support duplicate uploads / multi-email links)
CREATE TABLE IF NOT EXISTS document_provenance (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id       UUID NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    source_type       TEXT NOT NULL CHECK (source_type IN ('cli_import', 'manual_upload', 'gmail', 'microsoft_graph', 'imap', 'reconciliation')),
    provider          TEXT,
    message_id        TEXT,
    subject           TEXT,
    sender            TEXT,
    received_at       TIMESTAMPTZ,
    uploaded_by       TEXT,
    original_filename TEXT NOT NULL,
    metadata          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_document_provenance_doc_id ON document_provenance (document_id);
CREATE INDEX IF NOT EXISTS idx_document_provenance_source_type ON document_provenance (source_type);
CREATE INDEX IF NOT EXISTS idx_document_provenance_received_at ON document_provenance (received_at DESC);

-- Idempotent MinIO object event deduplication and processing log
CREATE TABLE IF NOT EXISTS ingestion_events (
    event_id       TEXT PRIMARY KEY,
    event_name     TEXT NOT NULL,
    bucket         TEXT NOT NULL,
    object_key     TEXT NOT NULL,
    object_version TEXT,
    status         TEXT NOT NULL DEFAULT 'received'
                   CHECK (status IN ('received', 'processing', 'processed', 'failed', 'dead_letter')),
    attempts       INTEGER NOT NULL DEFAULT 0,
    last_error     TEXT,
    received_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    processed_at   TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_ingestion_events_status ON ingestion_events (status);
CREATE INDEX IF NOT EXISTS idx_ingestion_events_object_key ON ingestion_events (object_key);

-- Parsed document chunks with pgvector dense embeddings and PostgreSQL tsvector sparse index
CREATE TABLE IF NOT EXISTS document_chunks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id     UUID NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    chunk_index     INTEGER NOT NULL CHECK (chunk_index >= 0),
    content         TEXT NOT NULL,
    content_tsv     TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', content)) STORED,
    embedding       vector(384),
    page_number     INTEGER,
    sheet_name      TEXT,
    section_heading TEXT,
    metadata        JSONB NOT NULL DEFAULT '{}'::jsonb,
    parser_version  TEXT,
    embedding_model TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (document_id, chunk_index)
);

CREATE INDEX IF NOT EXISTS idx_document_chunks_doc_id ON document_chunks (document_id);
CREATE INDEX IF NOT EXISTS idx_document_chunks_tsv ON document_chunks USING GIN (content_tsv);
CREATE INDEX IF NOT EXISTS idx_document_chunks_embedding_hnsw
    ON document_chunks USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Email polling worker incremental sync checkpoints (Phase 5)
CREATE TABLE IF NOT EXISTS sync_checkpoints (
    provider       TEXT NOT NULL CHECK (provider IN ('gmail', 'microsoft_graph', 'imap')),
    account_id     TEXT NOT NULL,
    cursor_type    TEXT NOT NULL CHECK (cursor_type IN ('history_id', 'delta_link', 'imap_uid')),
    cursor_value   TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'ok',
    last_error     TEXT,
    last_synced_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (provider, account_id)
);

-- Grant least-privilege runtime access to the durag application role
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'durag') THEN
        GRANT USAGE ON SCHEMA public TO durag;
        GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO durag;
        GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO durag;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO durag;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public
            GRANT USAGE, SELECT ON SEQUENCES TO durag;
    END IF;
END
$$;
