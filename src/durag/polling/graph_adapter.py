"""Microsoft Graph API polling adapter using msal + httpx (WBS 5.3)."""

from __future__ import annotations

import base64
import logging
import os
from datetime import datetime, timezone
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

logger = logging.getLogger("durag.polling.graph")

GRAPH_BASE_URL = "https://graph.microsoft.com/v1.0"
GRAPH_SCOPE = "https://graph.microsoft.com/.default"


def _is_allowed_filename(filename: str) -> bool:
    return os.path.splitext(filename or "")[1].lower() in ALLOWED_EXTENSIONS


def _parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        normalized = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class MicrosoftGraphEmailAdapter(EmailProviderAdapter):
    """Polls Microsoft 365 / Outlook mailboxes using Mail.Read scope and @odata.deltaLink."""

    provider_name = "microsoft_graph"
    cursor_type = "delta_link"

    def __init__(
        self,
        *,
        account_id: str = "me",
        tenant_id: str = "",
        client_id: str = "",
        client_secret: str = "",
        access_token: str = "",
        folder: str = "Inbox",
        category: str = "rag-ingest",
        http_client: Any = None,
    ) -> None:
        self.account_id = account_id
        self._tenant_id = tenant_id
        self._client_id = client_id
        self._client_secret = client_secret
        self._access_token = access_token
        self._folder = folder
        self._category = category
        self._http_client = http_client

    def _acquire_token(self) -> str:
        if self._access_token:
            return self._access_token

        if not (self._tenant_id and self._client_id and self._client_secret):
            raise RuntimeError(
                "Microsoft Graph adapter requires GRAPH_ACCESS_TOKEN or "
                "(GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET)."
            )

        import msal

        authority = f"https://login.microsoftonline.com/{self._tenant_id}"
        app = msal.ConfidentialClientApplication(
            client_id=self._client_id,
            client_credential=self._client_secret,
            authority=authority,
        )
        token_result = app.acquire_token_for_client(scopes=[GRAPH_SCOPE])
        if "access_token" not in token_result:
            raise RuntimeError(
                f"MSAL token acquisition failed: {token_result.get('error_description', token_result)}"
            )
        return str(token_result["access_token"])

    def _get_json(self, client: Any, url: str, headers: dict[str, str]) -> dict[str, Any]:
        def _call() -> dict[str, Any]:
            resp = client.get(url, headers=headers)
            if resp.status_code in {429, 500, 502, 503, 504}:
                retry_after = None
                raw_ra = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                if raw_ra and str(raw_ra).isdigit():
                    retry_after = float(raw_ra)
                raise TransientProviderError(
                    f"Microsoft Graph HTTP {resp.status_code}: {resp.text[:200]}",
                    retry_after_seconds=retry_after,
                )
            resp.raise_for_status()
            return dict(resp.json())

        return retry_with_backoff(_call)

    def _user_prefix(self) -> str:
        if self.account_id == "me":
            return f"{GRAPH_BASE_URL}/me"
        return f"{GRAPH_BASE_URL}/users/{self.account_id}"

    def _fetch_attachments(
        self, client: Any, headers: dict[str, str], graph_msg_id: str
    ) -> list[EmailAttachment]:
        url = f"{self._user_prefix()}/messages/{graph_msg_id}/attachments"
        payload = self._get_json(client, url, headers)
        attachments: list[EmailAttachment] = []
        for item in payload.get("value") or []:
            if item.get("@odata.type") != "#microsoft.graph.fileAttachment":
                continue
            filename = (item.get("name") or "").strip()
            content_b64 = item.get("contentBytes")
            if not filename or not content_b64 or not _is_allowed_filename(filename):
                continue
            attachments.append(
                EmailAttachment(
                    filename=filename,
                    data=base64.b64decode(content_b64),
                    content_type=item.get("contentType", "application/octet-stream"),
                    attachment_id=item.get("id"),
                )
            )
        return attachments

    def poll(
        self,
        checkpoint: SyncCheckpoint | None,
        *,
        backfill: bool = False,
        max_messages: int = 50,
    ) -> Iterator[PollBatch]:
        token = self._acquire_token()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Prefer": f"odata.maxpagesize={max_messages}",
        }

        is_backfill = backfill or checkpoint is None or not checkpoint.cursor_value
        if is_backfill:
            select_fields = (
                "id,internetMessageId,subject,from,receivedDateTime,hasAttachments,categories"
            )
            url: str | None = (
                f"{self._user_prefix()}/mailFolders/{self._folder}/messages/delta"
                f"?$select={select_fields}"
            )
        else:
            url = checkpoint.cursor_value

        owns_client = self._http_client is None
        if owns_client:
            import httpx

            client: Any = httpx.Client(timeout=60.0)
        else:
            client = self._http_client
        try:
            while url:
                payload = self._get_json(client, url, headers)
                batch_messages: list[EmailMessage] = []

                for item in payload.get("value") or []:
                    if not item.get("hasAttachments"):
                        continue
                    categories = [c.lower() for c in (item.get("categories") or [])]
                    if self._category and self._category.lower() not in categories:
                        continue

                    attachments = self._fetch_attachments(client, headers, item["id"])
                    if not attachments:
                        continue

                    sender_info = (item.get("from") or {}).get("emailAddress") or {}
                    sender = sender_info.get("address") or sender_info.get("name") or "unknown"
                    batch_messages.append(
                        EmailMessage(
                            provider=self.provider_name,
                            account_id=self.account_id,
                            message_id=item.get("internetMessageId") or item["id"],
                            subject=item.get("subject") or "(no subject)",
                            sender=sender,
                            received_at=_parse_iso_datetime(item.get("receivedDateTime")),
                            attachments=attachments,
                        )
                    )

                next_link = payload.get("@odata.nextLink")
                delta_link = payload.get("@odata.deltaLink")
                yield PollBatch(
                    messages=batch_messages,
                    cursor_type=self.cursor_type,
                    next_cursor=delta_link,
                    is_backfill=is_backfill,
                )
                url = next_link
        finally:
            if owns_client:
                client.close()
