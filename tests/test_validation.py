"""Unit tests for file validation, content signatures, hashing, and object keys (WBS 2.1-2.3)."""

from __future__ import annotations

import io
import unittest
import zipfile
from datetime import datetime, timezone

from durag.ingestion.hashing import compute_sha256_bytes, compute_sha256_stream
from durag.ingestion.validation import (
    build_object_key,
    sanitize_filename,
    validate_document,
)


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content)
    return buf.getvalue()


SAMPLE_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
SAMPLE_DOCX = _make_zip_bytes({"word/document.xml": b"<w:document/>"})
SAMPLE_XLSX = _make_zip_bytes({"xl/workbook.xml": b"<workbook/>"})


class TestDocumentValidation(unittest.TestCase):
    def test_valid_pdf_accepted(self) -> None:
        res = validate_document("incident-report.pdf", SAMPLE_PDF)
        self.assertTrue(res.accepted)
        self.assertEqual(res.document_type, "pdf")
        self.assertEqual(res.detected_mime, "application/pdf")
        self.assertEqual(res.size_bytes, len(SAMPLE_PDF))

    def test_valid_docx_accepted(self) -> None:
        res = validate_document("runbook.docx", SAMPLE_DOCX)
        self.assertTrue(res.accepted)
        self.assertEqual(res.document_type, "docx")

    def test_valid_xlsx_accepted(self) -> None:
        res = validate_document("metrics.xlsx", SAMPLE_XLSX)
        self.assertTrue(res.accepted)
        self.assertEqual(res.document_type, "xlsx")

    def test_empty_file_rejected(self) -> None:
        res = validate_document("empty.pdf", b"")
        self.assertFalse(res.accepted)
        self.assertIn("empty", (res.reason or "").lower())

    def test_oversized_file_rejected(self) -> None:
        res = validate_document("big.pdf", SAMPLE_PDF, max_file_size_bytes=10)
        self.assertFalse(res.accepted)
        self.assertIn("exceeds", (res.reason or "").lower())

    def test_unsupported_extension_rejected(self) -> None:
        res = validate_document("notes.txt", b"plain text")
        self.assertFalse(res.accepted)
        self.assertIn("unsupported", (res.reason or "").lower())

    def test_spoofed_pdf_content_rejected(self) -> None:
        res = validate_document("fake.pdf", b"not actually a pdf")
        self.assertFalse(res.accepted)
        self.assertIn("signature", (res.reason or "").lower())

    def test_mismatched_ooxml_extension_rejected(self) -> None:
        res = validate_document("wrong.xlsx", SAMPLE_DOCX)
        self.assertFalse(res.accepted)
        self.assertIn("does not match", (res.reason or "").lower())

    def test_plain_zip_as_docx_rejected(self) -> None:
        plain_zip = _make_zip_bytes({"hello.txt": b"world"})
        res = validate_document("archive.docx", plain_zip)
        self.assertFalse(res.accepted)

    def test_sanitize_filename_and_build_object_key(self) -> None:
        self.assertEqual(sanitize_filename("../My Report (Final)!.pdf"), "My_Report_Final_.pdf")
        ts = datetime(2026, 12, 7, 20, 30, 0, tzinfo=timezone.utc)
        key = build_object_key(
            "pdf",
            "October Incident Report.pdf",
            now=ts,
            doc_uuid="11111111-2222-3333-4444-555555555555",
        )
        self.assertEqual(
            key,
            "originals/pdf/2026/12/07/11111111-2222-3333-4444-555555555555_October_Incident_Report.pdf",
        )

    def test_sha256_bytes_and_stream_match(self) -> None:
        h1 = compute_sha256_bytes(SAMPLE_PDF)
        h2 = compute_sha256_stream(io.BytesIO(SAMPLE_PDF), chunk_size=8)
        self.assertEqual(len(h1), 64)
        self.assertEqual(h1, h2)


if __name__ == "__main__":
    unittest.main()
