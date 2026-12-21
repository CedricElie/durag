"""Common provider adapter interface for email attachment polling (WBS 5.1)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Iterator

from durag.storage.postgres_repo import SyncCheckpoint


@dataclass(frozen=True)
class EmailAttachment:
    """Raw attachment payload extracted from an email message (no email body stored)."""

    filename: str
    data: bytes
    content_type: str = "application/octet-stream"
    attachment_id: str | None = None

    @property
    def size_bytes(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class EmailMessage:
    """Minimal email provenance envelope + qualifying attachments (WBS 5.8)."""

    provider: str  # "gmail" | "microsoft_graph" | "imap"
    account_id: str
    message_id: str
    subject: str
    sender: str
    received_at: datetime | None
    attachments: list[EmailAttachment] = field(default_factory=list)


@dataclass(frozen=True)
class PollBatch:
    """Single paginated batch of messages plus checkpoint cursor to persist after handling."""

    messages: list[EmailMessage]
    cursor_type: str  # "history_id" | "delta_link" | "imap_uid"
    next_cursor: str | None
    is_backfill: bool = False


class TransientProviderError(RuntimeError):
    """Retryable provider error (HTTP 429, 5xx, or transient network/socket failure)."""

    def __init__(self, message: str, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds


class EmailProviderAdapter(ABC):
    """Common interface implemented by Gmail, Microsoft Graph, and generic IMAP adapters."""

    provider_name: str  # "gmail" | "microsoft_graph" | "imap"
    cursor_type: str  # "history_id" | "delta_link" | "imap_uid"
    account_id: str

    @abstractmethod
    def poll(
        self,
        checkpoint: SyncCheckpoint | None,
        *,
        backfill: bool = False,
        max_messages: int = 50,
    ) -> Iterator[PollBatch]:
        """Yield paginated batches of matching email messages with attachments."""
