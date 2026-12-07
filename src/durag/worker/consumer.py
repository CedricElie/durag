"""Idempotent MinIO event consumer over NATS JetStream (WBS 2.6, 2.7)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote_plus

from durag.config import DuragSettings
from durag.storage.minio_client import MinIOObjectStore, ObjectStore
from durag.storage.postgres_repo import MetadataRepository, PostgresMetadataRepository

logger = logging.getLogger("durag.worker.consumer")

HEALTH_HEARTBEAT_PATH = Path("/tmp/consumer-healthy")


@dataclass(frozen=True)
class ParsedMinIOEvent:
    """Normalized representation of a single MinIO S3 bucket notification record."""

    event_id: str
    event_name: str
    bucket: str
    object_key: str
    object_version: str | None
    size_bytes: int | None
    etag: str | None


@dataclass(frozen=True)
class EventProcessingResult:
    """Outcome of handling a single MinIO event."""

    event_id: str
    event_name: str
    object_key: str
    outcome: str  # "processed" | "deleted" | "duplicate_event" | "missing_object" | "unregistered_object" | "ignored"
    detail: str | None = None


def _derive_event_id(
    *,
    event_name: str,
    bucket: str,
    object_key: str,
    object_version: str | None,
    sequencer: str | None,
    request_id: str | None,
    event_time: str | None,
) -> str:
    """Build a deterministic, bounded event identifier for idempotent deduplication."""
    raw = "|".join(
        [
            event_name,
            bucket,
            object_key,
            object_version or "",
            sequencer or request_id or event_time or "",
        ]
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]
    return f"minio-{digest}"


def parse_minio_event_payload(raw_payload: bytes | str) -> list[ParsedMinIOEvent]:
    """Parse a MinIO S3 event JSON payload into normalized event records."""
    if isinstance(raw_payload, bytes):
        text = raw_payload.decode("utf-8")
    else:
        text = raw_payload

    payload: dict[str, Any] = json.loads(text)
    records = payload.get("Records") or []
    events: list[ParsedMinIOEvent] = []

    for record in records:
        event_name = record.get("eventName") or payload.get("EventName") or ""
        s3_info = record.get("s3") or {}
        bucket_name = (s3_info.get("bucket") or {}).get("name") or ""
        obj_info = s3_info.get("object") or {}
        raw_key = obj_info.get("key") or ""
        object_key = unquote_plus(raw_key)
        object_version = obj_info.get("versionId") or None
        sequencer = obj_info.get("sequencer") or None
        request_id = (record.get("responseElements") or {}).get("x-amz-request-id") or None
        event_time = record.get("eventTime") or None
        size_raw = obj_info.get("size")
        size_bytes = int(size_raw) if size_raw is not None else None
        etag = obj_info.get("eTag") or None

        if not event_name or not bucket_name or not object_key:
            continue

        event_id = _derive_event_id(
            event_name=event_name,
            bucket=bucket_name,
            object_key=object_key,
            object_version=object_version,
            sequencer=sequencer,
            request_id=request_id,
            event_time=event_time,
        )
        events.append(
            ParsedMinIOEvent(
                event_id=event_id,
                event_name=event_name,
                bucket=bucket_name,
                object_key=object_key,
                object_version=object_version,
                size_bytes=size_bytes,
                etag=etag,
            )
        )

    return events


class MinIOEventProcessor:
    """Idempotent processor for MinIO ObjectCreated / ObjectRemoved events (WBS 2.7)."""

    def __init__(
        self,
        repo: MetadataRepository,
        object_store: ObjectStore,
    ) -> None:
        self._repo = repo
        self._object_store = object_store

    def process_payload(self, raw_payload: bytes | str) -> list[EventProcessingResult]:
        events = parse_minio_event_payload(raw_payload)
        return [self.process_event(event) for event in events]

    def process_event(self, event: ParsedMinIOEvent) -> EventProcessingResult:
        # 1. Atomic event deduplication against ingestion_events table
        is_new = self._repo.record_ingestion_event_if_new(
            event_id=event.event_id,
            event_name=event.event_name,
            bucket=event.bucket,
            object_key=event.object_key,
            object_version=event.object_version,
        )
        if not is_new:
            return EventProcessingResult(
                event_id=event.event_id,
                event_name=event.event_name,
                object_key=event.object_key,
                outcome="duplicate_event",
                detail="Event already processed; safely skipped.",
            )

        try:
            if event.event_name.startswith("s3:ObjectCreated:"):
                return self._handle_object_created(event)

            if event.event_name.startswith("s3:ObjectRemoved:"):
                return self._handle_object_removed(event)

            self._repo.update_ingestion_event_status(event.event_id, "processed")
            return EventProcessingResult(
                event_id=event.event_id,
                event_name=event.event_name,
                object_key=event.object_key,
                outcome="ignored",
                detail=f"Unhandled event type '{event.event_name}'.",
            )
        except Exception as exc:
            self._repo.update_ingestion_event_status(
                event.event_id,
                "failed",
                last_error=str(exc),
            )
            raise

    def _handle_object_created(self, event: ParsedMinIOEvent) -> EventProcessingResult:
        # Verify object existence and version in MinIO before acting (WBS 2.7)
        live_obj = self._object_store.stat_object(
            bucket=event.bucket,
            object_key=event.object_key,
            version_id=event.object_version,
        )
        if live_obj is None:
            detail = "Object no longer exists in MinIO; skipped."
            self._repo.update_ingestion_event_status(
                event.event_id, "processed", last_error=detail
            )
            return EventProcessingResult(
                event_id=event.event_id,
                event_name=event.event_name,
                object_key=event.object_key,
                outcome="missing_object",
                detail=detail,
            )

        existing_doc = self._repo.find_document_by_object_key(event.object_key)
        if existing_doc is None:
            detail = "No pending metadata row for object key; left for reconciliation."
            self._repo.update_ingestion_event_status(
                event.event_id, "processed", last_error=detail
            )
            return EventProcessingResult(
                event_id=event.event_id,
                event_name=event.event_name,
                object_key=event.object_key,
                outcome="unregistered_object",
                detail=detail,
            )

        # Preserve already-indexed documents on replay; transition pending -> processing
        next_status = existing_doc.status if existing_doc.status == "indexed" else "processing"
        self._repo.update_document_status_by_key(
            event.object_key,
            next_status,
            object_version=live_obj.version_id or event.object_version,
        )
        self._repo.update_ingestion_event_status(event.event_id, "processed")
        return EventProcessingResult(
            event_id=event.event_id,
            event_name=event.event_name,
            object_key=event.object_key,
            outcome="processed",
            detail=f"Document '{existing_doc.id}' transitioned to '{next_status}'.",
        )

    def _handle_object_removed(self, event: ParsedMinIOEvent) -> EventProcessingResult:
        self._repo.update_document_status_by_key(
            event.object_key,
            "deleted",
            object_version=event.object_version,
            status_reason=f"Removed in MinIO ({event.event_name})",
            mark_deleted=True,
        )
        self._repo.update_ingestion_event_status(event.event_id, "processed")
        return EventProcessingResult(
            event_id=event.event_id,
            event_name=event.event_name,
            object_key=event.object_key,
            outcome="deleted",
            detail="Document marked deleted.",
        )


def _touch_heartbeat(path: Path = HEALTH_HEARTBEAT_PATH) -> None:
    try:
        path.write_text("ok\n", encoding="utf-8")
    except OSError:
        pass


async def run_worker_forever(settings: DuragSettings | None = None) -> None:
    """Connect to NATS JetStream and continuously consume MinIO object events."""
    import nats
    from nats.errors import TimeoutError as NatsTimeoutError
    from nats.js.api import AckPolicy, ConsumerConfig, DeliverPolicy

    cfg = settings or DuragSettings.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    repo = PostgresMetadataRepository(cfg.postgres_dsn)
    store = MinIOObjectStore(
        endpoint=cfg.minio_endpoint,
        access_key=cfg.minio_access_key,
        secret_key=cfg.minio_secret_key,
        secure=cfg.minio_secure,
    )
    processor = MinIOEventProcessor(repo=repo, object_store=store)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    logger.info("Connecting to NATS at %s ...", cfg.nats_url)
    nc = await nats.connect(
        servers=[cfg.nats_url],
        name=cfg.nats_consumer_name,
        max_reconnect_attempts=-1,
        reconnect_time_wait=2,
    )
    js = nc.jetstream()

    sub = await js.pull_subscribe(
        subject=cfg.nats_subject,
        durable=cfg.nats_consumer_name,
        stream=cfg.nats_stream,
        config=ConsumerConfig(
            durable_name=cfg.nats_consumer_name,
            ack_policy=AckPolicy.EXPLICIT,
            deliver_policy=DeliverPolicy.ALL,
            max_deliver=5,
        ),
    )
    logger.info(
        "Subscribed to JetStream stream=%s subject=%s durable=%s",
        cfg.nats_stream,
        cfg.nats_subject,
        cfg.nats_consumer_name,
    )
    _touch_heartbeat()

    try:
        while not stop_event.is_set():
            _touch_heartbeat()
            try:
                messages = await sub.fetch(batch=10, timeout=2)
            except NatsTimeoutError:
                continue

            for msg in messages:
                try:
                    results = processor.process_payload(msg.data)
                    for res in results:
                        logger.info(
                            "Handled event_id=%s event=%s key=%s outcome=%s detail=%s",
                            res.event_id,
                            res.event_name,
                            res.object_key,
                            res.outcome,
                            res.detail,
                        )
                    await msg.ack()
                except Exception as exc:
                    logger.exception("Failed to process JetStream message: %s", exc)
                    await msg.nak(delay=5)
    finally:
        logger.info("Shutting down event consumer worker...")
        await nc.drain()
