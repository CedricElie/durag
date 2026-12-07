-- 002_add_parsed_status.sql
-- Phase 3.8: Allow 'parsed' document status between 'processing' and 'indexed' (Phase 4 embeddings).

DO $$
DECLARE
    constraint_name TEXT;
BEGIN
    SELECT con.conname
    INTO constraint_name
    FROM pg_constraint con
    JOIN pg_class rel ON rel.oid = con.conrelid
    JOIN pg_namespace nsp ON nsp.oid = rel.relnamespace
    WHERE rel.relname = 'documents'
      AND nsp.nspname = 'public'
      AND con.contype = 'c'
      AND pg_get_constraintdef(con.oid) LIKE '%status%'
    LIMIT 1;

    IF constraint_name IS NOT NULL THEN
        EXECUTE format('ALTER TABLE documents DROP CONSTRAINT %I', constraint_name);
    END IF;
END
$$;

ALTER TABLE documents
    ADD CONSTRAINT documents_status_check
    CHECK (status IN ('pending', 'processing', 'parsed', 'indexed', 'needs_review', 'rejected', 'deleted'));
