"""Email polling worker orchestration, backfill/incremental sync, and schedule loop (WBS 5.5-5.11)."""

from __future__ import annotations

import logging
import signal
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from durag.config import DuragSettings
from durag.ingestion.service import IngestionService
from durag.polling.base import EmailProviderAdapter
from durag.polling.gmail_adapter import GmailEmailAdapter
from durag.polling.graph_adapter import MicrosoftGraphEmailAdapter
from durag.polling.imap_adapter import ImapEmailAdapter
from durag.storage.postgres_repo import MetadataRepository, SyncCheckpoint

logger = logging.getLogger("durag.polling.worker")

POLLER_HEARTBEAT_PATH = Path("/tmp/poller-healthy")


@dataclass
class PollRunSummary:
    """Operational summary of a single provider poll execution."""

    provider: str
    account_id: str
    mode: str  # "backfill" | "incremental"
    messages_seen: int = 0
    attachments_accepted: int = 0
    attachments_duplicate: int = 0
    attachments_rejected: int = 0
    attachments_failed: int = 0
    cursor_value: str | None = None
    status: str = "ok"
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_provider_adapter(
    provider_name: str,
    settings: DuragSettings,
) -> EmailProviderAdapter:
    """Instantiate a configured email provider adapter from DuragSettings."""
    key = provider_name.strip().lower()
    if key == "gmail":
        return GmailEmailAdapter(
            account_id=settings.gmail_account_id,
            label=settings.gmail_label,
            credentials_json=settings.gmail_credentials_json,
            token_json=settings.gmail_token_json,
        )
    if key in {"microsoft_graph", "graph", "outlook", "m365"}:
        return MicrosoftGraphEmailAdapter(
            account_id=settings.graph_account_id,
            tenant_id=settings.graph_tenant_id,
            client_id=settings.graph_client_id,
            client_secret=settings.graph_client_secret,
            access_token=settings.graph_access_token,
            folder=settings.graph_folder,
            category=settings.graph_category,
        )
    if key == "imap":
        return ImapEmailAdapter(
            host=settings.imap_host,
            port=settings.imap_port,
            use_ssl=settings.imap_use_ssl,
            username=settings.imap_username,
            password=settings.imap_password,
            folder=settings.imap_folder,
            search_criteria=settings.imap_search_criteria,
        )
    raise ValueError(
        f"Unsupported email provider '{provider_name}'. "
        "Supported: gmail, microsoft_graph, imap."
    )


class EmailPollingWorker:
    """Drives backfill/incremental polling, attachment ingestion, provenance, and checkpoints."""

    def __init__(
        self,
        repo: MetadataRepository,
        ingestion_service: IngestionService,
    ) -> None:
        self._repo = repo
        self._ingestion = ingestion_service

    def poll_provider(
        self,
        adapter: EmailProviderAdapter,
        *,
        backfill: bool = False,
        max_messages: int = 50,
    ) -> PollRunSummary:
        existing_cp = self._repo.get_sync_checkpoint(adapter.provider_name, adapter.account_id)
        is_backfill = backfill or existing_cp is None or not existing_cp.cursor_value
        summary = PollRunSummary(
            provider=adapter.provider_name,
            account_id=adapter.account_id,
            mode="backfill" if is_backfill else "incremental",
            cursor_value=existing_cp.cursor_value if existing_cp else None,
        )

        try:
            for batch in adapter.poll(
                existing_cp,
                backfill=is_backfill,
                max_messages=max_messages,
            ):
                for msg in batch.messages:
                    summary.messages_seen += 1
                    for att in msg.attachments:
                        try:
                            res = self._ingestion.ingest_bytes(
                                filename=att.filename,
                                data=att.data,
                                source_type=adapter.provider_name,
                                provider=adapter.provider_name,
                                message_id=msg.message_id,
                                subject=msg.subject,
                                sender=msg.sender,
                                received_at=msg.received_at,
                                metadata={
                                    "account_id": msg.account_id,
                                    "attachment_id": att.attachment_id,
                                },
                            )
                            if res.status == "accepted":
                                summary.attachments_accepted += 1
                            elif res.status == "duplicate":
                                summary.attachments_duplicate += 1
                            else:
                                summary.attachments_rejected += 1
                        except Exception as exc:
                            # Non-fatal per-attachment failure (WBS 5.9)
                            summary.attachments_failed += 1
                            err_msg = (
                                f"Attachment '{att.filename}' in message '{msg.message_id}' "
                                f"failed: {exc}"
                            )
                            summary.errors.append(err_msg)
                            logger.warning(err_msg)

                if batch.next_cursor:
                    summary.cursor_value = batch.next_cursor
                    self._repo.upsert_sync_checkpoint(
                        SyncCheckpoint(
                            provider=adapter.provider_name,
                            account_id=adapter.account_id,
                            cursor_type=batch.cursor_type,
                            cursor_value=batch.next_cursor,
                            status="ok",
                            last_error="; ".join(summary.errors[-3:]) if summary.errors else None,
                        )
                    )
        except Exception as exc:
            summary.status = "error"
            summary.errors.append(str(exc))
            logger.exception("Email poll failed for provider=%s: %s", adapter.provider_name, exc)
            # Persist failure status while preserving last valid cursor
            if summary.cursor_value:
                self._repo.upsert_sync_checkpoint(
                    SyncCheckpoint(
                        provider=adapter.provider_name,
                        account_id=adapter.account_id,
                        cursor_type=adapter.cursor_type,
                        cursor_value=summary.cursor_value,
                        status="error",
                        last_error=str(exc),
                    )
                )

        return summary


def _touch_heartbeat(path: Path = POLLER_HEARTBEAT_PATH) -> None:
    try:
        path.write_text("ok\n", encoding="utf-8")
    except OSError:
        pass


def run_poller_loop(
    settings: DuragSettings | None = None,
    *,
    providers: list[str] | None = None,
    interval_seconds: int | None = None,
) -> None:
    """Run the scheduled email polling loop for Deployment mode (WBS 5.10, 5.13)."""
    from durag.ingestion.api import build_default_service

    cfg = settings or DuragSettings.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    active_providers = providers if providers is not None else list(cfg.poll_providers)
    sleep_seconds = interval_seconds if interval_seconds is not None else cfg.poll_interval_seconds
    ingestion_service, repo = build_default_service(cfg)
    worker = EmailPollingWorker(repo=repo, ingestion_service=ingestion_service)

    stop_requested = False

    def _handle_stop(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        logger.info("Received signal %s; stopping polling loop...", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "Starting email polling worker (providers=%s, interval=%ss)",
        active_providers or ["<none>"],
        sleep_seconds,
    )
    _touch_heartbeat()

    while not stop_requested:
        _touch_heartbeat()
        for provider_name in active_providers:
            if stop_requested:
                break
            try:
                adapter = build_provider_adapter(provider_name, cfg)
                summary = worker.poll_provider(
                    adapter,
                    backfill=False,
                    max_messages=cfg.poll_max_messages,
                )
                logger.info(
                    "Poll complete provider=%s mode=%s messages=%d accepted=%d duplicate=%d rejected=%d failed=%d status=%s",
                    summary.provider,
                    summary.mode,
                    summary.messages_seen,
                    summary.attachments_accepted,
                    summary.attachments_duplicate,
                    summary.attachments_rejected,
                    summary.attachments_failed,
                    summary.status,
                )
            except Exception as exc:
                logger.exception("Failed to poll provider '%s': %s", provider_name, exc)

        # Interruptible sleep with periodic heartbeat updates
        waited = 0
        while not stop_requested and waited < sleep_seconds:
            step = min(15, sleep_seconds - waited)
            time.sleep(step)
            waited += step
            _touch_heartbeat()
