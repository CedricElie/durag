"""Gmail API polling adapter using google-api-python-client (WBS 5.2)."""

from __future__ import annotations

import base64
import json
import logging
import os
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Iterator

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

logger = logging.getLogger("durag.polling.gmail")

GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


def _is_allowed_filename(filename: str) -> bool:
    ext = os.path.splitext(filename or "")[1].lower()
    return ext in ALLOWED_EXTENSIONS


def _parse_gmail_date(headers: dict[str, str], internal_date_ms: str | None) -> datetime | None:
    raw_date = headers.get("date")
    if raw_date:
        try:
            dt = parsedate_to_datetime(raw_date)
            return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            pass
    if internal_date_ms and str(internal_date_ms).isdigit():
        return datetime.fromtimestamp(int(internal_date_ms) / 1000.0, tz=timezone.utc)
    return None


def _execute_gmail_request(request: Any) -> Any:
    def _call() -> Any:
        try:
            return request.execute()
        except Exception as exc:
            status = getattr(getattr(exc, "resp", None), "status", None)
            if status in {429, 500, 502, 503, 504}:
                retry_after = None
                headers = getattr(exc, "resp", {}) or {}
                raw_ra = headers.get("retry-after") if hasattr(headers, "get") else None
                if raw_ra and str(raw_ra).isdigit():
                    retry_after = float(raw_ra)
                raise TransientProviderError(
                    f"Gmail API HTTP {status}: {exc}", retry_after_seconds=retry_after
                ) from exc
            raise

    return retry_with_backoff(_call)


class GmailEmailAdapter(EmailProviderAdapter):
    """Polls labeled Gmail messages using gmail.readonly scope with historyId incremental sync."""

    provider_name = "gmail"
    cursor_type = "history_id"

    def __init__(
        self,
        *,
        account_id: str = "me",
        label: str = "rag-ingest",
        credentials_json: str = "",
        token_json: str = "",
        service: Any = None,
    ) -> None:
        self.account_id = account_id
        self._label = label
        self._credentials_json = credentials_json
        self._token_json = token_json
        self._service = service

    def _get_service(self) -> Any:
        if self._service is not None:
            return self._service

        from google.oauth2 import service_account
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds: Any = None
        if self._token_json:
            info = json.loads(self._token_json)
            creds = Credentials.from_authorized_user_info(info, scopes=[GMAIL_READONLY_SCOPE])
        elif self._credentials_json:
            info = json.loads(self._credentials_json)
            creds = service_account.Credentials.from_service_account_info(
                info, scopes=[GMAIL_READONLY_SCOPE]
            )
            if self.account_id and self.account_id != "me":
                creds = creds.with_subject(self.account_id)
        else:
            raise RuntimeError(
                "Gmail adapter requires GMAIL_TOKEN_JSON (OAuth user token) or "
                "GMAIL_CREDENTIALS_JSON (service account credentials)."
            )

        self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        return self._service

    def _resolve_label_id(self, service: Any) -> str | None:
        if not self._label:
            return None
        resp = _execute_gmail_request(service.users().labels().list(userId=self.account_id))
        for lbl in resp.get("labels", []):
            if lbl.get("name", "").lower() == self._label.lower() or lbl.get("id") == self._label:
                return str(lbl["id"])
        return None

    def _fetch_message(self, service: Any, msg_id: str) -> tuple[EmailMessage | None, str | None]:
        raw = _execute_gmail_request(
            service.users().messages().get(userId=self.account_id, id=msg_id, format="full")
        )
        history_id = raw.get("historyId")
        payload = raw.get("payload") or {}
        headers = {
            h["name"].lower(): h.get("value", "")
            for h in (payload.get("headers") or [])
            if "name" in h
        }

        attachments: list[EmailAttachment] = []
        self._collect_attachments(service, msg_id, payload, attachments)
        if not attachments:
            return None, history_id

        rfc_msg_id = headers.get("message-id") or msg_id
        msg = EmailMessage(
            provider=self.provider_name,
            account_id=self.account_id,
            message_id=rfc_msg_id,
            subject=headers.get("subject", "(no subject)"),
            sender=headers.get("from", "unknown"),
            received_at=_parse_gmail_date(headers, raw.get("internalDate")),
            attachments=attachments,
        )
        return msg, history_id

    def _collect_attachments(
        self,
        service: Any,
        msg_id: str,
        part: dict[str, Any],
        out: list[EmailAttachment],
    ) -> None:
        filename = (part.get("filename") or "").strip()
        body = part.get("body") or {}
        if filename and _is_allowed_filename(filename):
            raw_b64 = body.get("data")
            att_id = body.get("attachmentId")
            if not raw_b64 and att_id:
                att_resp = _execute_gmail_request(
                    service.users()
                    .messages()
                    .attachments()
                    .get(userId=self.account_id, messageId=msg_id, id=att_id)
                )
                raw_b64 = att_resp.get("data")
            if raw_b64:
                padding = "=" * (-len(raw_b64) % 4)
                decoded = base64.urlsafe_b64decode(raw_b64 + padding)
                out.append(
                    EmailAttachment(
                        filename=filename,
                        data=decoded,
                        content_type=part.get("mimeType", "application/octet-stream"),
                        attachment_id=att_id,
                    )
                )

        for sub in part.get("parts") or []:
            self._collect_attachments(service, msg_id, sub, out)

    def _poll_backfill(self, service: Any, max_messages: int) -> Iterator[PollBatch]:
        profile = _execute_gmail_request(service.users().getProfile(userId=self.account_id))
        latest_history_id = str(profile.get("historyId", "")) or None

        query_parts = ["has:attachment", "filename:(pdf OR docx OR xlsx)"]
        if self._label:
            query_parts.insert(0, f"label:{self._label}")
        query = " ".join(query_parts)

        page_token: str | None = None
        seen_any_batch = False
        while True:
            kwargs: dict[str, Any] = {
                "userId": self.account_id,
                "q": query,
                "maxResults": max_messages,
            }
            if page_token:
                kwargs["pageToken"] = page_token
            resp = _execute_gmail_request(service.users().messages().list(**kwargs))
            refs = resp.get("messages") or []

            batch_messages: list[EmailMessage] = []
            for ref in refs:
                msg, msg_hist = self._fetch_message(service, ref["id"])
                if msg_hist and (
                    latest_history_id is None or int(msg_hist) > int(latest_history_id)
                ):
                    latest_history_id = str(msg_hist)
                if msg is not None:
                    batch_messages.append(msg)

            page_token = resp.get("nextPageToken")
            seen_any_batch = True
            yield PollBatch(
                messages=batch_messages,
                cursor_type=self.cursor_type,
                next_cursor=latest_history_id if not page_token else None,
                is_backfill=True,
            )
            if not page_token:
                break

        if not seen_any_batch and latest_history_id:
            yield PollBatch(
                messages=[],
                cursor_type=self.cursor_type,
                next_cursor=latest_history_id,
                is_backfill=True,
            )

    def poll(
        self,
        checkpoint: SyncCheckpoint | None,
        *,
        backfill: bool = False,
        max_messages: int = 50,
    ) -> Iterator[PollBatch]:
        service = self._get_service()
        if backfill or checkpoint is None or not checkpoint.cursor_value:
            yield from self._poll_backfill(service, max_messages)
            return

        label_id = self._resolve_label_id(service)
        page_token: str | None = None
        latest_history_id = checkpoint.cursor_value
        seen_msg_ids: set[str] = set()

        while True:
            kwargs: dict[str, Any] = {
                "userId": self.account_id,
                "startHistoryId": checkpoint.cursor_value,
                "historyTypes": ["messageAdded"],
                "maxResults": max_messages,
            }
            if label_id:
                kwargs["labelId"] = label_id
            if page_token:
                kwargs["pageToken"] = page_token

            try:
                resp = _execute_gmail_request(service.users().history().list(**kwargs))
            except Exception as exc:
                status = getattr(getattr(exc, "resp", None), "status", None)
                if status == 404:
                    logger.warning(
                        "Gmail historyId %s expired (HTTP 404); falling back to backfill rescan.",
                        checkpoint.cursor_value,
                    )
                    yield from self._poll_backfill(service, max_messages)
                    return
                raise

            if resp.get("historyId"):
                latest_history_id = str(resp["historyId"])

            batch_messages: list[EmailMessage] = []
            for item in resp.get("history") or []:
                for added in item.get("messagesAdded") or []:
                    m = added.get("message") or {}
                    mid = m.get("id")
                    if not mid or mid in seen_msg_ids:
                        continue
                    seen_msg_ids.add(mid)
                    msg, _ = self._fetch_message(service, mid)
                    if msg is not None:
                        batch_messages.append(msg)

            page_token = resp.get("nextPageToken")
            yield PollBatch(
                messages=batch_messages,
                cursor_type=self.cursor_type,
                next_cursor=latest_history_id if not page_token else None,
                is_backfill=False,
            )
            if not page_token:
                break
