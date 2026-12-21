"""Generic IMAP email polling adapter using stdlib imaplib + email (WBS 5.4)."""

from __future__ import annotations

import email
import imaplib
import logging
import os
import socket
from datetime import datetime, timezone
from email.header import decode_header
from email.utils import parsedate_to_datetime
from typing import Iterator

from durag.ingestion.validation import ALLOWED_EXTENSIONS
from durag.polling.base import (
    EmailAttachment,
    EmailMessage,
    EmailProviderAdapter,
    PollBatch,
    TransientProviderError,
)
from durag.polling.retry import retry_with_backoff
from durag.storage.postgres_repo import SyncCheckpoint

logger = logging.getLogger("durag.polling.imap")


def _decode_mime_header(raw_value: str | None) -> str:
    if not raw_value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(raw_value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _parse_email_date(raw_date: str | None) -> datetime | None:
    if not raw_date:
        return None
    try:
        dt = parsedate_to_datetime(raw_date)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _is_allowed_filename(filename: str) -> bool:
    return os.path.splitext(filename or "")[1].lower() in ALLOWED_EXTENSIONS


def parse_rfc822_attachments(
    raw_bytes: bytes,
    *,
    provider: str,
    account_id: str,
    fallback_uid: str,
) -> EmailMessage | None:
    """Parse an RFC 822 email, extracting ONLY provenance headers and allowed attachments."""
    msg = email.message_from_bytes(raw_bytes)
    attachments: list[EmailAttachment] = []

    for idx, part in enumerate(msg.walk()):
        if part.is_multipart():
            continue
        raw_filename = part.get_filename()
        if not raw_filename:
            continue
        filename = _decode_mime_header(raw_filename)
        if not _is_allowed_filename(filename):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        attachments.append(
            EmailAttachment(
                filename=filename,
                data=payload,
                content_type=part.get_content_type() or "application/octet-stream",
                attachment_id=f"part-{idx}",
            )
        )

    if not attachments:
        return None

    return EmailMessage(
        provider=provider,
        account_id=account_id,
        message_id=(msg.get("Message-ID") or f"imap-uid-{fallback_uid}").strip(),
        subject=_decode_mime_header(msg.get("Subject")) or "(no subject)",
        sender=_decode_mime_header(msg.get("From")) or "unknown",
        received_at=_parse_email_date(msg.get("Date")),
        attachments=attachments,
    )


class ImapEmailAdapter(EmailProviderAdapter):
    """Polls any RFC-3501 IMAP mailbox using folder + SEARCH criteria and UID checkpoints."""

    provider_name = "imap"
    cursor_type = "imap_uid"

    def __init__(
        self,
        *,
        host: str,
        port: int = 993,
        use_ssl: bool = True,
        username: str = "",
        password: str = "",
        folder: str = "INBOX",
        search_criteria: str = "ALL",
        timeout: float = 30.0,
    ) -> None:
        if not host:
            raise RuntimeError("IMAP adapter requires IMAP_HOST to be configured.")
        self._host = host
        self._port = port
        self._use_ssl = use_ssl
        self._username = username
        self._password = password
        self._folder = folder
        self._search_criteria = (search_criteria or "ALL").strip()
        self._timeout = timeout
        self.account_id = f"{username or 'anonymous'}@{host}/{folder}"

    def _connect(self) -> imaplib.IMAP4:
        def _open() -> imaplib.IMAP4:
            try:
                if self._use_ssl:
                    conn: imaplib.IMAP4 = imaplib.IMAP4_SSL(
                        self._host, self._port, timeout=self._timeout
                    )
                else:
                    conn = imaplib.IMAP4(self._host, self._port, timeout=self._timeout)
                if self._username:
                    conn.login(self._username, self._password)
                status, _ = conn.select(self._folder, readonly=True)
                if status != "OK":
                    raise RuntimeError(f"Failed to select IMAP folder '{self._folder}'.")
                return conn
            except (OSError, socket.timeout, imaplib.IMAP4.abort) as exc:
                raise TransientProviderError(f"IMAP connection error: {exc}") from exc

        return retry_with_backoff(_open)

    def _search_uids(self, conn: imaplib.IMAP4, last_uid: int | None) -> list[int]:
        if last_uid is not None:
            criteria = f"UID {last_uid + 1}:* {self._search_criteria}"
        else:
            criteria = self._search_criteria

        status, data = conn.uid("SEARCH", None, criteria)
        if status != "OK" or not data or not data[0]:
            return []
        raw_uids = data[0].decode("ascii", errors="ignore").split()
        uids = sorted(int(u) for u in raw_uids if u.isdigit())
        # RFC 3501 UID N:* may still return max UID even when max UID <= last_uid
        if last_uid is not None:
            uids = [u for u in uids if u > last_uid]
        return uids

    def _fetch_raw_message(self, conn: imaplib.IMAP4, uid: int) -> bytes | None:
        def _fetch() -> bytes | None:
            try:
                status, data = conn.uid("FETCH", str(uid), "(RFC822)")
            except (OSError, socket.timeout, imaplib.IMAP4.abort) as exc:
                raise TransientProviderError(f"IMAP fetch failed for UID {uid}: {exc}") from exc
            if status != "OK" or not data:
                return None
            for item in data:
                if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                    return item[1]
            return None

        return retry_with_backoff(_fetch)

    def poll(
        self,
        checkpoint: SyncCheckpoint | None,
        *,
        backfill: bool = False,
        max_messages: int = 50,
    ) -> Iterator[PollBatch]:
        is_backfill = backfill or checkpoint is None or not checkpoint.cursor_value
        last_uid = (
            None
            if is_backfill
            else (int(checkpoint.cursor_value) if checkpoint and checkpoint.cursor_value.isdigit() else None)
        )

        conn = self._connect()
        try:
            uids = self._search_uids(conn, last_uid)
            if not uids:
                return

            for offset in range(0, len(uids), max_messages):
                uid_slice = uids[offset : offset + max_messages]
                batch_messages: list[EmailMessage] = []
                highest_uid = uid_slice[-1]
                for uid in uid_slice:
                    raw_msg = self._fetch_raw_message(conn, uid)
                    if not raw_msg:
                        continue
                    parsed = parse_rfc822_attachments(
                        raw_msg,
                        provider=self.provider_name,
                        account_id=self.account_id,
                        fallback_uid=str(uid),
                    )
                    if parsed is not None:
                        batch_messages.append(parsed)

                yield PollBatch(
                    messages=batch_messages,
                    cursor_type=self.cursor_type,
                    next_cursor=str(highest_uid),
                    is_backfill=is_backfill,
                )
        finally:
            try:
                conn.logout()
            except Exception:
                pass
