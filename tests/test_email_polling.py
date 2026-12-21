"""Unit and mock-mailbox integration tests for Phase 5 email polling worker (WBS 5.1-5.14)."""

from __future__ import annotations

import base64
import socketserver
import threading
import unittest
from datetime import datetime, timezone
from email.message import EmailMessage as MimeEmail
from types import SimpleNamespace
from typing import Any

from durag.ingestion.service import IngestionService
from durag.polling.base import (
    EmailAttachment,
    EmailMessage,
    EmailProviderAdapter,
    PollBatch,
    TransientProviderError,
)
from durag.polling.gmail_adapter import GmailEmailAdapter
from durag.polling.graph_adapter import MicrosoftGraphEmailAdapter
from durag.polling.imap_adapter import ImapEmailAdapter
from durag.polling.retry import retry_with_backoff
from durag.polling.worker import EmailPollingWorker
from test_ingestion_pipeline import InMemoryMetadataRepository, InMemoryObjectStore
from test_parsing_quality import _build_corpus_docx, _build_minimal_pdf

SAMPLE_PDF = _build_minimal_pdf(
    [
        "EMAIL ATTACHMENT REPORT",
        "Disk latency degraded on storage worker node durag-local-worker2.",
    ]
)
SAMPLE_DOCX = _build_corpus_docx()


def _make_mime_bytes(
    *,
    subject: str,
    sender: str,
    message_id: str,
    body: str,
    attachments: list[tuple[str, bytes, str, str]],
) -> bytes:
    msg = MimeEmail()
    msg["From"] = sender
    msg["To"] = "durag@ops.example.com"
    msg["Subject"] = subject
    msg["Date"] = "Mon, 21 Dec 2026 17:30:00 +0000"
    msg["Message-ID"] = message_id
    msg.set_content(body)
    for filename, payload, maintype, subtype in attachments:
        msg.add_attachment(payload, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes()


class _FakeGmailRequest:
    def __init__(self, result_or_exc: Any) -> None:
        self._result_or_exc = result_or_exc

    def execute(self) -> Any:
        if isinstance(self._result_or_exc, Exception):
            raise self._result_or_exc
        return self._result_or_exc


class _FakeGmailService:
    """In-memory Gmail v1 discovery service fake supporting backfill, historyId, and 404 fallback."""

    def __init__(self, *, expire_history: bool = False) -> None:
        self.expire_history = expire_history
        self.profile_history_id = "200"
        self.messages: dict[str, dict[str, Any]] = {
            "g-1": {
                "id": "g-1",
                "historyId": "200",
                "internalDate": "1766338200000",
                "payload": {
                    "headers": [
                        {"name": "Message-ID", "value": "<gmail-1@example.com>"},
                        {"name": "Subject", "value": "Incident Summary Q4"},
                        {"name": "From", "value": "alerts@example.com"},
                    ],
                    "parts": [
                        {
                            "filename": "incident.pdf",
                            "mimeType": "application/pdf",
                            "body": {"attachmentId": "att-1"},
                        },
                        {
                            "filename": "logo.png",
                            "mimeType": "image/png",
                            "body": {"attachmentId": "att-ignored"},
                        },
                    ],
                },
            }
        }
        self.attachments: dict[tuple[str, str], bytes] = {("g-1", "att-1"): SAMPLE_PDF}
        self.history_items: list[dict[str, Any]] = []

    def users(self) -> Any:
        svc = self

        class _Labels:
            def list(self, **_kw: Any) -> _FakeGmailRequest:
                return _FakeGmailRequest(
                    {"labels": [{"id": "Label_42", "name": "rag-ingest"}]}
                )

        class _Attachments:
            def get(self, *, messageId: str, id: str, **_kw: Any) -> _FakeGmailRequest:
                raw = svc.attachments[(messageId, id)]
                encoded = base64.urlsafe_b64encode(raw).decode("ascii")
                return _FakeGmailRequest({"data": encoded})

        class _Messages:
            def list(self, **_kw: Any) -> _FakeGmailRequest:
                return _FakeGmailRequest(
                    {"messages": [{"id": mid} for mid in sorted(svc.messages.keys())]}
                )

            def get(self, *, id: str, **_kw: Any) -> _FakeGmailRequest:
                return _FakeGmailRequest(svc.messages[id])

            def attachments(self) -> _Attachments:
                return _Attachments()

        class _History:
            def list(self, **_kw: Any) -> _FakeGmailRequest:
                if svc.expire_history:
                    err = RuntimeError("historyId expired")
                    err.resp = SimpleNamespace(status=404)  # type: ignore[attr-defined]
                    return _FakeGmailRequest(err)
                return _FakeGmailRequest(
                    {"historyId": svc.profile_history_id, "history": svc.history_items}
                )

        class _Users:
            def getProfile(self, **_kw: Any) -> _FakeGmailRequest:
                return _FakeGmailRequest({"historyId": svc.profile_history_id})

            def labels(self) -> _Labels:
                return _Labels()

            def messages(self) -> _Messages:
                return _Messages()

            def history(self) -> _History:
                return _History()

        return _Users()


class _FakeHttpResponse:
    def __init__(self, status_code: int, payload: dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = str(payload)

    def json(self) -> dict[str, Any]:
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeGraphHttpClient:
    def __init__(self, responses: dict[str, list[_FakeHttpResponse]]) -> None:
        self._responses = responses
        self.calls: list[str] = []

    def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeHttpResponse:
        self.calls.append(url)
        queue = self._responses[url]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def close(self) -> None:
        pass


class TestEmailPollingWorker(unittest.TestCase):
    def test_retry_with_backoff_honors_retry_after(self) -> None:
        sleeps: list[float] = []
        attempts = {"n": 0}

        def flaky() -> str:
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TransientProviderError("throttled", retry_after_seconds=2.5)
            if attempts["n"] == 2:
                raise TransientProviderError("503")
            return "ok"

        out = retry_with_backoff(flaky, max_attempts=4, base_delay=0.5, sleep_fn=sleeps.append)
        self.assertEqual(out, "ok")
        self.assertEqual(sleeps, [2.5, 1.0])

    def test_imap_mock_mailbox_backfill_incremental_dedup_and_provenance(self) -> None:
        secret_body = "TOP_SECRET_EMAIL_BODY_NEVER_PERSIST"
        mailbox: dict[int, bytes] = {
            10: _make_mime_bytes(
                subject="Storage Alert #1",
                sender="sre@example.com",
                message_id="<imap-10@example.com>",
                body=secret_body,
                attachments=[
                    ("alert.pdf", SAMPLE_PDF, "application", "pdf"),
                    ("sig.png", b"not-allowed", "image", "png"),
                ],
            )
        }

        class _ImapHandler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.wfile.write(b"* OK [CAPABILITY IMAP4rev1] ready\r\n")
                self.wfile.flush()
                while True:
                    line = self.rfile.readline()
                    if not line:
                        break
                    parts = line.decode("utf-8", errors="replace").strip().split(" ", 2)
                    if len(parts) < 2:
                        continue
                    tag, cmd = parts[0], parts[1].upper()
                    rest = parts[2] if len(parts) > 2 else ""
                    if cmd == "CAPABILITY":
                        self.wfile.write(
                            b"* CAPABILITY IMAP4rev1\r\n" + f"{tag} OK CAPABILITY\r\n".encode()
                        )
                    elif cmd == "LOGIN":
                        self.wfile.write(f"{tag} OK LOGIN\r\n".encode())
                    elif cmd in {"SELECT", "EXAMINE"}:
                        self.wfile.write(
                            f"* {len(mailbox)} EXISTS\r\n{tag} OK [READ-ONLY] SELECT\r\n".encode()
                        )
                    elif cmd == "UID":
                        sub = rest.split(" ", 1)
                        sub_cmd = sub[0].upper()
                        sub_arg = sub[1] if len(sub) > 1 else ""
                        if sub_cmd == "SEARCH":
                            uids = " ".join(str(u) for u in sorted(mailbox.keys()))
                            self.wfile.write(
                                f"* SEARCH {uids}\r\n{tag} OK UID SEARCH\r\n".encode()
                            )
                        elif sub_cmd == "FETCH":
                            uid = int(sub_arg.split(" ", 1)[0])
                            payload = mailbox[uid]
                            hdr = (
                                b"* 1 FETCH (UID "
                                + str(uid).encode()
                                + b" RFC822 {"
                                + str(len(payload)).encode()
                                + b"}\r\n"
                            )
                            self.wfile.write(
                                hdr + payload + b")\r\n" + f"{tag} OK UID FETCH\r\n".encode()
                            )
                    elif cmd == "LOGOUT":
                        self.wfile.write(
                            b"* BYE\r\n" + f"{tag} OK LOGOUT\r\n".encode()
                        )
                        self.wfile.flush()
                        break
                    else:
                        self.wfile.write(f"{tag} OK {cmd}\r\n".encode())
                    self.wfile.flush()

        class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
            allow_reuse_address = True

        server = _Server(("127.0.0.1", 0), _ImapHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        try:
            repo = InMemoryMetadataRepository()
            store = InMemoryObjectStore()
            worker = EmailPollingWorker(repo=repo, ingestion_service=IngestionService(repo, store))
            adapter = ImapEmailAdapter(
                host="127.0.0.1",
                port=port,
                use_ssl=False,
                username="durag-bot",
                password="secret",
                folder="INBOX",
            )

            # 1. Backfill poll
            s1 = worker.poll_provider(adapter)
            self.assertEqual(s1.status, "ok")
            self.assertEqual(s1.mode, "backfill")
            self.assertEqual(s1.messages_seen, 1)
            self.assertEqual(s1.attachments_accepted, 1)
            self.assertEqual(s1.cursor_value, "10")
            self.assertEqual(len(repo.provenance), 1)
            self.assertEqual(repo.provenance[0]["provider"], "imap")
            self.assertEqual(repo.provenance[0]["message_id"], "<imap-10@example.com>")
            self.assertEqual(repo.provenance[0]["subject"], "Storage Alert #1")
            self.assertEqual(repo.provenance[0]["sender"], "sre@example.com")
            self.assertNotIn(secret_body, str(repo.provenance))

            # 2. Add new message with duplicate PDF + new DOCX -> incremental poll
            mailbox[11] = _make_mime_bytes(
                subject="Follow-up Runbook",
                sender="ops@example.com",
                message_id="<imap-11@example.com>",
                body="second body ignored",
                attachments=[
                    ("alert-forwarded.pdf", SAMPLE_PDF, "application", "pdf"),
                    ("failover.docx", SAMPLE_DOCX, "application", "vnd.openxmlformats-officedocument.wordprocessingml.document"),
                ],
            )
            s2 = worker.poll_provider(adapter)
            self.assertEqual(s2.status, "ok")
            self.assertEqual(s2.mode, "incremental")
            self.assertEqual(s2.messages_seen, 1)
            self.assertEqual(s2.attachments_duplicate, 1)
            self.assertEqual(s2.attachments_accepted, 1)
            self.assertEqual(s2.cursor_value, "11")
            self.assertEqual(len(store.objects), 2)
            self.assertEqual(len(repo.provenance), 3)

            # 3. Third poll with no new UIDs -> 0 messages seen
            s3 = worker.poll_provider(adapter)
            self.assertEqual(s3.mode, "incremental")
            self.assertEqual(s3.messages_seen, 0)
        finally:
            server.shutdown()
            server.server_close()

    def test_gmail_adapter_backfill_incremental_and_expired_history_fallback(self) -> None:
        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        worker = EmailPollingWorker(repo=repo, ingestion_service=IngestionService(repo, store))

        fake_gmail = _FakeGmailService()
        adapter = GmailEmailAdapter(account_id="me", label="rag-ingest", service=fake_gmail)

        s1 = worker.poll_provider(adapter)
        self.assertEqual(s1.mode, "backfill")
        self.assertEqual(s1.attachments_accepted, 1)
        self.assertEqual(s1.cursor_value, "200")
        self.assertEqual(repo.provenance[0]["provider"], "gmail")

        # Add incremental message via historyId
        fake_gmail.profile_history_id = "205"
        fake_gmail.messages["g-2"] = {
            "id": "g-2",
            "historyId": "205",
            "internalDate": "1766341800000",
            "payload": {
                "headers": [
                    {"name": "Message-ID", "value": "<gmail-2@example.com>"},
                    {"name": "Subject", "value": "Failover Doc"},
                    {"name": "From", "value": "dba@example.com"},
                ],
                "parts": [
                    {
                        "filename": "runbook.docx",
                        "mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        "body": {"attachmentId": "att-2"},
                    }
                ],
            },
        }
        fake_gmail.attachments[("g-2", "att-2")] = SAMPLE_DOCX
        fake_gmail.history_items = [{"messagesAdded": [{"message": {"id": "g-2"}}]}]

        s2 = worker.poll_provider(adapter)
        self.assertEqual(s2.mode, "incremental")
        self.assertEqual(s2.attachments_accepted, 1)
        self.assertEqual(s2.cursor_value, "205")

        # Simulate expired historyId (404) -> falls back to backfill safely (all duplicates)
        fake_gmail.expire_history = True
        s3 = worker.poll_provider(adapter)
        self.assertEqual(s3.status, "ok")
        self.assertEqual(s3.attachments_duplicate, 2)

    def test_graph_adapter_pagination_delta_and_429_retry(self) -> None:
        base_url = (
            "https://graph.microsoft.com/v1.0/me/mailFolders/Inbox/messages/delta"
            "?$select=id,internetMessageId,subject,from,receivedDateTime,hasAttachments,categories"
        )
        page2_url = "https://graph.microsoft.com/v1.0/me/mailFolders/Inbox/messages/delta?$skiptoken=p2"
        delta_url = "https://graph.microsoft.com/v1.0/me/mailFolders/Inbox/messages/delta?$deltatoken=d99"
        att_url = "https://graph.microsoft.com/v1.0/me/messages/m-1/attachments"

        fake_http = _FakeGraphHttpClient(
            {
                base_url: [
                    _FakeHttpResponse(429, {"error": "throttled"}, headers={"Retry-After": "0"}),
                    _FakeHttpResponse(
                        200,
                        {
                            "value": [
                                {
                                    "id": "m-1",
                                    "internetMessageId": "<graph-1@contoso.com>",
                                    "subject": "Quarterly SLA",
                                    "from": {"emailAddress": {"address": "lead@contoso.com"}},
                                    "receivedDateTime": "2026-12-21T16:00:00Z",
                                    "hasAttachments": True,
                                    "categories": ["rag-ingest"],
                                },
                                {
                                    "id": "m-skip",
                                    "subject": "Unrelated Newsletter",
                                    "hasAttachments": True,
                                    "categories": ["marketing"],
                                },
                            ],
                            "@odata.nextLink": page2_url,
                        },
                    ),
                ],
                att_url: [
                    _FakeHttpResponse(
                        200,
                        {
                            "value": [
                                {
                                    "@odata.type": "#microsoft.graph.fileAttachment",
                                    "id": "ga-1",
                                    "name": "sla.pdf",
                                    "contentType": "application/pdf",
                                    "contentBytes": base64.b64encode(SAMPLE_PDF).decode("ascii"),
                                }
                            ]
                        },
                    )
                ],
                page2_url: [_FakeHttpResponse(200, {"value": [], "@odata.deltaLink": delta_url})],
                delta_url: [_FakeHttpResponse(200, {"value": [], "@odata.deltaLink": delta_url})],
            }
        )

        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        worker = EmailPollingWorker(repo=repo, ingestion_service=IngestionService(repo, store))
        adapter = MicrosoftGraphEmailAdapter(
            account_id="me",
            access_token="fake-token",
            category="rag-ingest",
            http_client=fake_http,
        )

        s1 = worker.poll_provider(adapter)
        self.assertEqual(s1.status, "ok")
        self.assertEqual(s1.mode, "backfill")
        self.assertEqual(s1.messages_seen, 1)
        self.assertEqual(s1.attachments_accepted, 1)
        self.assertEqual(s1.cursor_value, delta_url)
        self.assertEqual(repo.provenance[0]["provider"], "microsoft_graph")

        # Incremental poll starts directly from deltaLink
        s2 = worker.poll_provider(adapter)
        self.assertEqual(s2.mode, "incremental")
        self.assertEqual(s2.messages_seen, 0)

    def test_non_fatal_per_attachment_error_isolation(self) -> None:
        class _TwoAttachmentAdapter(EmailProviderAdapter):
            provider_name = "imap"
            cursor_type = "imap_uid"
            account_id = "test@local/INBOX"

            def poll(self, checkpoint: Any, *, backfill: bool = False, max_messages: int = 50):
                yield PollBatch(
                    messages=[
                        EmailMessage(
                            provider="imap",
                            account_id=self.account_id,
                            message_id="<err-test@local>",
                            subject="Mixed Attachments",
                            sender="bot@local",
                            received_at=datetime.now(timezone.utc),
                            attachments=[
                                EmailAttachment("bad.pdf", b"not-a-pdf"),
                                EmailAttachment("good.pdf", SAMPLE_PDF),
                            ],
                        )
                    ],
                    cursor_type="imap_uid",
                    next_cursor="55",
                    is_backfill=True,
                )

        repo = InMemoryMetadataRepository()
        store = InMemoryObjectStore()
        worker = EmailPollingWorker(repo=repo, ingestion_service=IngestionService(repo, store))
        summary = worker.poll_provider(_TwoAttachmentAdapter())
        self.assertEqual(summary.status, "ok")
        self.assertEqual(summary.attachments_rejected, 1)
        self.assertEqual(summary.attachments_accepted, 1)
        self.assertEqual(summary.cursor_value, "55")


if __name__ == "__main__":
    unittest.main()
