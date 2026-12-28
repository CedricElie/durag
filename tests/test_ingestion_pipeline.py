"""Unit tests for IngestionService, idempotent event consumer, and CLI reporting (WBS 2.1-2.8)."""

from __future__ import annotations

import json
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from durag.cli import format_result_line, format_summary, parse_tags, run_import_files
from durag.ingestion.service import IngestionService
from durag.storage.minio_client import StoredObjectInfo
from durag.storage.postgres_repo import (
    ChunkRecord,
    DocumentRecord,
    DocumentSummary,
    FolderRecord,
    SyncCheckpoint,
)
from durag.worker.consumer import MinIOEventProcessor, parse_minio_event_payload
from test_parsing_quality import _build_minimal_pdf

SAMPLE_PDF = _build_minimal_pdf(
    [
        "INCIDENT REPORT",
        "Kubernetes pod OOMKilled root cause analysis and remediation steps.",
    ]
)


class InMemoryObjectStore:
    def __init__(self, call_log: list[str] | None = None, fail_put: bool = False) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, StoredObjectInfo]] = {}
        self.call_log = call_log if call_log is not None else []
        self.fail_put = fail_put

    def put_object(
        self, bucket: str, object_key: str, data: bytes, content_type: str
    ) -> StoredObjectInfo:
        self.call_log.append("minio.put_object")
        if self.fail_put:
            raise RuntimeError("simulated MinIO outage")
        info = StoredObjectInfo(
            bucket=bucket,
            object_key=object_key,
            version_id="ver-" + uuid.uuid4().hex[:8],
            etag="etag-" + uuid.uuid4().hex[:8],
            size_bytes=len(data),
            content_type=content_type,
        )
        self.objects[(bucket, object_key)] = (data, info)
        return info

    def stat_object(
        self, bucket: str, object_key: str, version_id: str | None = None
    ) -> StoredObjectInfo | None:
        entry = self.objects.get((bucket, object_key))
        if entry is None:
            return None
        info = entry[1]
        if version_id and info.version_id != version_id:
            return None
        return info

    def get_object(
        self, bucket: str, object_key: str, version_id: str | None = None
    ) -> bytes:
        entry = self.objects[(bucket, object_key)]
        return entry[0]

    def delete_object(
        self, bucket: str, object_key: str, version_id: str | None = None
    ) -> bool:
        self.call_log.append("minio.delete_object")
        return self.objects.pop((bucket, object_key), None) is not None


class InMemoryMetadataRepository:
    def __init__(self, call_log: list[str] | None = None) -> None:
        self.docs_by_id: dict[str, DocumentRecord] = {}
        self.provenance: list[dict[str, Any]] = []
        self.events: dict[str, dict[str, Any]] = {}
        self.chunks_by_doc: dict[str, list[ChunkRecord]] = {}
        self.checkpoints: dict[tuple[str, str], SyncCheckpoint] = {}
        self.folders: dict[str, FolderRecord] = {}
        self.call_log = call_log if call_log is not None else []

    def ping(self) -> bool:
        return True

    def replace_document_chunks(self, document_id: str, chunks: list[Any]) -> int:
        stored = [
            ChunkRecord(
                id=str(uuid.uuid4()),
                document_id=document_id,
                chunk_index=c.chunk_index,
                content=c.content,
                page_number=c.page_number,
                sheet_name=c.sheet_name,
                section_heading=c.section_heading,
                metadata=dict(c.metadata or {}),
                parser_version=c.parser_version,
            )
            for c in chunks
        ]
        self.chunks_by_doc[document_id] = stored
        return len(stored)

    def list_document_chunks(self, document_id: str) -> list[ChunkRecord]:
        return list(self.chunks_by_doc.get(document_id, []))

    def get_sync_checkpoint(
        self, provider: str, account_id: str
    ) -> SyncCheckpoint | None:
        return self.checkpoints.get((provider, account_id))

    def upsert_sync_checkpoint(self, checkpoint: SyncCheckpoint) -> None:
        self.checkpoints[(checkpoint.provider, checkpoint.account_id)] = checkpoint

    def list_sync_checkpoints(self) -> list[SyncCheckpoint]:
        return list(self.checkpoints.values())

    def create_folder(
        self, name: str, *, parent_id: str | None = None
    ) -> FolderRecord:
        fid = str(uuid.uuid4())
        rec = FolderRecord(id=fid, name=name.strip(), parent_id=parent_id)
        self.folders[fid] = rec
        return rec

    def list_folders(self) -> list[FolderRecord]:
        return [
            FolderRecord(
                id=f.id,
                name=f.name,
                parent_id=f.parent_id,
                document_count=sum(
                    1
                    for d in self.docs_by_id.values()
                    if d.folder_id == f.id and d.status != "deleted"
                ),
            )
            for f in sorted(self.folders.values(), key=lambda x: x.name.lower())
        ]

    def get_folder(self, folder_id: str) -> FolderRecord | None:
        return self.folders.get(folder_id)

    def rename_folder(self, folder_id: str, name: str) -> FolderRecord | None:
        f = self.folders.get(folder_id)
        if f is None:
            return None
        updated = FolderRecord(id=f.id, name=name.strip(), parent_id=f.parent_id)
        self.folders[folder_id] = updated
        return updated

    def delete_folder(self, folder_id: str) -> bool:
        if folder_id not in self.folders:
            return False
        del self.folders[folder_id]
        for did, doc in list(self.docs_by_id.items()):
            if doc.folder_id == folder_id:
                self.docs_by_id[did] = DocumentRecord(**{**doc.__dict__, "folder_id": None})
        return True

    def delete_document(self, document_id: str) -> bool:
        self.call_log.append("pg.delete_document")
        if document_id not in self.docs_by_id:
            return False
        del self.docs_by_id[document_id]
        self.chunks_by_doc.pop(document_id, None)
        self.provenance = [p for p in self.provenance if p.get("document_id") != document_id]
        return True

    def move_document_to_folder(
        self, document_id: str, folder_id: str | None
    ) -> DocumentRecord | None:
        doc = self.docs_by_id.get(document_id)
        if doc is None or doc.status == "deleted":
            return None
        updated = DocumentRecord(**{**doc.__dict__, "folder_id": folder_id})
        self.docs_by_id[document_id] = updated
        return updated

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
        results: list[DocumentSummary] = []
        for doc in self.docs_by_id.values():
            if doc.status == "deleted":
                continue
            if status and doc.status != status:
                continue
            if document_type and doc.document_type != document_type:
                continue
            if tag and tag not in doc.tags:
                continue
            if unfiled_only and doc.folder_id is not None:
                continue
            if folder_id and doc.folder_id != folder_id:
                continue
            folder = self.folders.get(doc.folder_id) if doc.folder_id else None
            results.append(
                DocumentSummary(
                    id=doc.id,
                    bucket=doc.bucket,
                    object_key=doc.object_key,
                    object_version=doc.object_version,
                    content_sha256=doc.content_sha256,
                    original_filename=doc.original_filename,
                    detected_mime=doc.detected_mime,
                    document_type=doc.document_type,
                    size_bytes=doc.size_bytes,
                    status=doc.status,
                    status_reason=doc.status_reason,
                    tags=list(doc.tags),
                    chunk_count=len(self.chunks_by_doc.get(doc.id, [])),
                    provenance_count=sum(1 for p in self.provenance if p["document_id"] == doc.id),
                    folder_id=doc.folder_id,
                    folder_name=folder.name if folder else None,
                )
            )
        return results[:limit]

    def find_document_by_sha256(self, content_sha256: str) -> DocumentRecord | None:
        for doc in self.docs_by_id.values():
            if doc.content_sha256 == content_sha256 and doc.status != "deleted":
                return doc
        return None

    def find_document_by_id(self, document_id: str) -> DocumentRecord | None:
        return self.docs_by_id.get(document_id)

    def find_document_by_object_key(self, object_key: str) -> DocumentRecord | None:
        for doc in self.docs_by_id.values():
            if doc.object_key == object_key:
                return doc
        return None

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
        self.call_log.append("pg.create_pending_document")
        rec = DocumentRecord(
            id=document_id,
            bucket=bucket,
            object_key=object_key,
            object_version=None,
            content_sha256=content_sha256,
            original_filename=original_filename,
            detected_mime=detected_mime,
            document_type=document_type,
            size_bytes=size_bytes,
            status="pending",
            tags=list(tags),
            folder_id=folder_id,
        )
        self.docs_by_id[document_id] = rec
        return rec

    def update_document_object_version(
        self, document_id: str, object_version: str | None
    ) -> None:
        self.call_log.append("pg.update_document_object_version")
        doc = self.docs_by_id[document_id]
        self.docs_by_id[document_id] = DocumentRecord(
            **{**doc.__dict__, "object_version": object_version}
        )

    def mark_document_rejected(self, document_id: str, reason: str) -> None:
        self.call_log.append("pg.mark_document_rejected")
        doc = self.docs_by_id[document_id]
        self.docs_by_id[document_id] = DocumentRecord(
            **{**doc.__dict__, "status": "rejected", "status_reason": reason}
        )

    def record_provenance(self, **kwargs: Any) -> str:
        self.call_log.append("pg.record_provenance")
        pid = str(uuid.uuid4())
        self.provenance.append({"id": pid, **kwargs})
        return pid

    def record_ingestion_event_if_new(
        self,
        *,
        event_id: str,
        event_name: str,
        bucket: str,
        object_key: str,
        object_version: str | None,
    ) -> bool:
        if event_id in self.events:
            return False
        self.events[event_id] = {
            "event_name": event_name,
            "bucket": bucket,
            "object_key": object_key,
            "object_version": object_version,
            "status": "processing",
            "last_error": None,
        }
        return True

    def update_ingestion_event_status(
        self, event_id: str, status: str, *, last_error: str | None = None
    ) -> None:
        self.events[event_id]["status"] = status
        self.events[event_id]["last_error"] = last_error

    def update_document_status_by_key(
        self,
        object_key: str,
        status: str,
        *,
        object_version: str | None = None,
        status_reason: str | None = None,
        mark_deleted: bool = False,
    ) -> bool:
        doc = self.find_document_by_object_key(object_key)
        if doc is None:
            return False
        self.docs_by_id[doc.id] = DocumentRecord(
            **{
                **doc.__dict__,
                "status": status,
                "object_version": object_version or doc.object_version,
                "status_reason": status_reason or doc.status_reason,
            }
        )
        return True


class TestIngestionServiceAndConsumer(unittest.TestCase):
    def test_pending_metadata_created_before_minio_upload_and_deduplicated(self) -> None:
        calls: list[str] = []
        repo = InMemoryMetadataRepository(calls)
        store = InMemoryObjectStore(calls)
        svc = IngestionService(repo, store, bucket="durag-raw-documents")

        res1 = svc.ingest_bytes(
            "report.pdf",
            SAMPLE_PDF,
            source_type="cli_import",
            tags=["incident", "prod"],
            uploaded_by="tester",
            now=datetime(2026, 12, 7, tzinfo=timezone.utc),
        )
        self.assertEqual(res1.status, "accepted")
        self.assertIsNotNone(res1.document_id)
        self.assertTrue((res1.object_key or "").startswith("originals/pdf/2026/12/07/"))
        self.assertEqual(
            calls,
            [
                "pg.create_pending_document",
                "pg.record_provenance",
                "minio.put_object",
                "pg.update_document_object_version",
            ],
        )

        # Second import of identical binary should deduplicate and link provenance
        res2 = svc.ingest_bytes("report-copy.pdf", SAMPLE_PDF, tags=["duplicate-tag"])
        self.assertEqual(res2.status, "duplicate")
        self.assertEqual(res2.document_id, res1.document_id)
        self.assertEqual(len(store.objects), 1)
        self.assertEqual(len(repo.provenance), 2)

    def test_minio_upload_failure_marks_metadata_rejected(self) -> None:
        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore(fail_put=True)
        svc = IngestionService(repo, store)

        with self.assertRaises(RuntimeError):
            svc.ingest_bytes("report.pdf", SAMPLE_PDF)

        self.assertEqual(len(repo.docs_by_id), 1)
        doc = next(iter(repo.docs_by_id.values()))
        self.assertEqual(doc.status, "rejected")
        self.assertIn("MinIO upload failed", doc.status_reason or "")

    def test_event_consumer_processes_and_deduplicates_replay(self) -> None:
        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        svc = IngestionService(repo, store)
        res = svc.ingest_bytes("incident.pdf", SAMPLE_PDF)
        assert res.object_key is not None
        assert res.document_id is not None

        minio_event = json.dumps(
            {
                "EventName": "s3:ObjectCreated:Put",
                "Records": [
                    {
                        "eventName": "s3:ObjectCreated:Put",
                        "eventTime": "2026-12-07T20:11:09.701Z",
                        "responseElements": {"x-amz-request-id": "REQ123"},
                        "s3": {
                            "bucket": {"name": "durag-raw-documents"},
                            "object": {
                                "key": res.object_key.replace("/", "%2F"),
                                "size": len(SAMPLE_PDF),
                                "versionId": res.object_version,
                                "sequencer": "SEQ001",
                            },
                        },
                    }
                ],
            }
        ).encode("utf-8")

        parsed = parse_minio_event_payload(minio_event)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].object_key, res.object_key)

        processor = MinIOEventProcessor(repo, store)
        first = processor.process_payload(minio_event)
        self.assertEqual(first[0].outcome, "processed")
        self.assertEqual(repo.find_document_by_id(res.document_id).status, "parsed")  # type: ignore[union-attr]
        self.assertGreaterEqual(len(repo.list_document_chunks(res.document_id)), 1)

        # Exact replay must be deduplicated cleanly
        replay = processor.process_payload(minio_event)
        self.assertEqual(replay[0].outcome, "duplicate_event")

        # ObjectRemoved event marks document deleted
        delete_event = json.dumps(
            {
                "EventName": "s3:ObjectRemoved:DeleteMarkerCreated",
                "Records": [
                    {
                        "eventName": "s3:ObjectRemoved:DeleteMarkerCreated",
                        "eventTime": "2026-12-07T20:12:00.000Z",
                        "s3": {
                            "bucket": {"name": "durag-raw-documents"},
                            "object": {
                                "key": res.object_key.replace("/", "%2F"),
                                "versionId": "del-marker-1",
                                "sequencer": "SEQ002",
                            },
                        },
                    }
                ],
            }
        ).encode("utf-8")
        deleted = processor.process_payload(delete_event)
        self.assertEqual(deleted[0].outcome, "deleted")
        self.assertEqual(repo.find_document_by_id(res.document_id).status, "deleted")  # type: ignore[union-attr]

    def test_cli_import_batch_and_status_formatting(self) -> None:
        self.assertEqual(parse_tags(["ops,prod", "ops", " k8s "]), ["k8s", "ops", "prod"])

        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        svc = IngestionService(repo, store)

        with tempfile.TemporaryDirectory() as tmp:
            p_valid = Path(tmp) / "ok.pdf"
            p_dup = Path(tmp) / "ok-dup.pdf"
            p_bad = Path(tmp) / "bad.txt"
            p_missing = Path(tmp) / "missing.pdf"
            p_valid.write_bytes(SAMPLE_PDF)
            p_dup.write_bytes(SAMPLE_PDF)
            p_bad.write_bytes(b"hello")

            results = run_import_files(
                [p_valid, p_dup, p_bad, p_missing],
                tags=["phase2"],
                submit_fn=lambda p, t: svc.ingest_bytes(p.name, p.read_bytes(), tags=t),
            )
            self.assertEqual([r.status for r in results], ["accepted", "duplicate", "rejected", "rejected"])
            self.assertIn("[ACCEPTED ] ok.pdf", format_result_line(results[0]))
            self.assertIn("[DUPLICATE] ok-dup.pdf", format_result_line(results[1]))
            self.assertIn("[REJECTED ] bad.txt", format_result_line(results[2]))
            self.assertEqual(
                format_summary(results),
                "Summary: 4 file(s) processed (1 accepted, 1 duplicate, 2 rejected)",
            )

    def test_list_documents_filters_and_counts(self) -> None:
        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        svc = IngestionService(repo, store)

        r1 = svc.ingest_bytes("alpha.pdf", SAMPLE_PDF, tags=["ops", "runbook"])
        assert r1.document_id is not None
        # Duplicate upload increments provenance count without adding another document row
        svc.ingest_bytes("alpha-dup.pdf", SAMPLE_PDF, tags=["extra"])

        all_docs = repo.list_documents()
        self.assertEqual(len(all_docs), 1)
        self.assertEqual(all_docs[0].id, r1.document_id)
        self.assertEqual(all_docs[0].provenance_count, 2)
        self.assertEqual(len(repo.list_documents(status="pending")), 1)
        self.assertEqual(len(repo.list_documents(status="indexed")), 0)
        self.assertEqual(len(repo.list_documents(document_type="pdf", tag="ops")), 1)
        self.assertEqual(len(repo.list_documents(tag="nonexistent")), 0)

    def test_folder_crud_and_document_organization(self) -> None:
        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        svc = IngestionService(repo, store)

        finance = repo.create_folder("Finance")
        ops = repo.create_folder("Operations")
        r1 = svc.ingest_bytes("invoice.pdf", SAMPLE_PDF, folder_id=finance.id)
        assert r1.document_id is not None
        self.assertEqual(r1.folder_id, finance.id)
        self.assertEqual(len(repo.list_documents(folder_id=finance.id)), 1)
        self.assertEqual(len(repo.list_documents(unfiled_only=True)), 0)

        moved = repo.move_document_to_folder(r1.document_id, ops.id)
        assert moved is not None
        self.assertEqual(moved.folder_id, ops.id)
        self.assertEqual(len(repo.list_documents(folder_id=ops.id)), 1)
        self.assertEqual(len(repo.list_documents(folder_id=finance.id)), 0)

        # Deleting a folder preserves documents by moving them back to unfiled
        self.assertTrue(repo.delete_folder(ops.id))
        self.assertEqual(len(repo.list_documents(unfiled_only=True)), 1)
        self.assertEqual(repo.find_document_by_id(r1.document_id).folder_id, None)  # type: ignore[union-attr]

    def test_delete_document_removes_minio_pg_chunks_and_allows_clean_reupload(self) -> None:
        call_log: list[str] = []
        repo = InMemoryMetadataRepository(call_log=call_log)
        store = InMemoryObjectStore(call_log=call_log)
        svc = IngestionService(repo, store)

        first = svc.ingest_bytes("report.pdf", SAMPLE_PDF, tags=["ops"])
        self.assertEqual(first.status, "accepted")
        assert first.document_id is not None and first.object_key is not None

        # Simulate indexed chunks stored for the document
        repo.chunks_by_doc[first.document_id] = [
            ChunkRecord(
                id=str(uuid.uuid4()),
                document_id=first.document_id,
                chunk_index=0,
                content="Kubernetes pod OOMKilled root cause analysis.",
            )
        ]

        # Re-uploading identical bytes before deletion is flagged as duplicate
        dup = svc.ingest_bytes("report.pdf", SAMPLE_PDF, tags=["ops"])
        self.assertEqual(dup.status, "duplicate")
        self.assertEqual(dup.document_id, first.document_id)

        # Delete propagates across MinIO, PG metadata, chunks, and provenance
        deleted = svc.delete_document(first.document_id)
        assert deleted is not None
        self.assertTrue(deleted.deleted_from_minio)
        self.assertTrue(deleted.deleted_from_db)
        self.assertEqual(deleted.deleted_chunks, 1)
        self.assertIsNone(store.stat_object(first.bucket or "durag-raw-documents", first.object_key))
        self.assertIsNone(repo.find_document_by_id(first.document_id))
        self.assertEqual(repo.list_document_chunks(first.document_id), [])
        self.assertEqual(repo.provenance, [])

        # Second delete is safely idempotent (returns None -> API 404)
        self.assertIsNone(svc.delete_document(first.document_id))

        # Re-uploading the exact same PDF now succeeds cleanly as a fresh document
        reupload = svc.ingest_bytes("report.pdf", SAMPLE_PDF, tags=["ops"])
        self.assertEqual(reupload.status, "accepted")
        self.assertIsNotNone(reupload.document_id)
        self.assertNotEqual(reupload.document_id, first.document_id)

    def test_ensure_jetstream_stream_creates_missing_stream_and_is_idempotent(self) -> None:
        import asyncio

        from durag.worker.consumer import ensure_jetstream_stream

        class _FakeNotFoundError(Exception):
            code = 404
            err_code = 10059

        class _FakeJetStream:
            def __init__(self) -> None:
                self.streams: dict[str, list[str]] = {}
                self.add_calls = 0

            async def stream_info(self, name: str) -> dict[str, Any]:
                if name not in self.streams:
                    raise _FakeNotFoundError("stream not found")
                return {"name": name, "subjects": self.streams[name]}

            async def add_stream(self, config: Any = None, **kwargs: Any) -> dict[str, Any]:
                self.add_calls += 1
                name = getattr(config, "name", None) or kwargs["name"]
                subjects = list(getattr(config, "subjects", None) or kwargs["subjects"])
                self.streams[name] = subjects
                return {"name": name, "subjects": subjects}

        js = _FakeJetStream()
        created = asyncio.run(
            ensure_jetstream_stream(
                js, stream_name="DURAG_DOCUMENTS", subject="durag.documents.events"
            )
        )
        self.assertTrue(created)
        self.assertEqual(js.add_calls, 1)
        self.assertEqual(js.streams["DURAG_DOCUMENTS"], ["durag.documents.events"])

        # Second call sees the existing stream and does not recreate it
        created_again = asyncio.run(
            ensure_jetstream_stream(
                js, stream_name="DURAG_DOCUMENTS", subject="durag.documents.events"
            )
        )
        self.assertFalse(created_again)
        self.assertEqual(js.add_calls, 1)


if __name__ == "__main__":
    unittest.main()
