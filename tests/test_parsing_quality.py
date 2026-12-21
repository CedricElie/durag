"""Parser quality and evaluation corpus tests across PDF, DOCX, and XLSX (WBS 3.1-3.10)."""

from __future__ import annotations

import io
import unittest
import zipfile

from durag.parsing.base import ParsedDocument, ParsedElement, build_default_registry
from durag.parsing.chunker import chunk_parsed_document
from durag.parsing.docx_parser import DocxParser
from durag.parsing.pdf_parser import PdfParser
from durag.parsing.quality import evaluate_extraction_quality
from durag.parsing.xlsx_parser import XlsxParser


def _build_minimal_pdf(lines: list[str], *, encrypted: bool = False) -> bytes:
    """Create a synthetic PDF document with extractable text streams (or /Encrypt marker)."""
    if encrypted:
        return b"%PDF-1.7\n1 0 obj << /Encrypt 2 0 R >> endobj\n%%EOF\n"
    ops = "\n".join(f"({line}) Tj" for line in lines)
    stream = f"BT\n/F1 12 Tf\n72 720 Td\n{ops}\nET\n".encode("latin-1")
    parts: list[bytes] = [b"%PDF-1.4\n"]
    offsets: list[int] = [0]

    def add_obj(body: bytes) -> None:
        offsets.append(sum(len(p) for p in parts))
        parts.append(body)

    add_obj(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    add_obj(b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n")
    add_obj(
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>\nendobj\n"
    )
    add_obj(
        f"4 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("latin-1")
        + stream
        + b"endstream\nendobj\n"
    )
    add_obj(
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n"
    )
    xref_pos = sum(len(p) for p in parts)
    xref_lines = [f"xref\n0 {len(offsets)}\n".encode("latin-1"), b"0000000000 65535 f \n"]
    for off in offsets[1:]:
        xref_lines.append(f"{off:010d} 00000 n \n".encode("latin-1"))
    parts.extend(xref_lines)
    parts.append(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "latin-1"
        )
    )
    return b"".join(parts)


def _build_corpus_docx() -> bytes:
    """Create a valid OOXML DOCX document with Heading 1, Heading 2, paragraphs, and a table."""
    document_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
  <w:body>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading1"/></w:pPr>
      <w:r><w:t>Database Failover Runbook</w:t></w:r>
    </w:p>
    <w:p>
      <w:r><w:t>This operational runbook describes PostgreSQL primary failover steps for the durag cluster.</w:t></w:r>
    </w:p>
    <w:p>
      <w:pPr><w:pStyle w:val="Heading2"/></w:pPr>
      <w:r><w:t>Verification Checklist</w:t></w:r>
    </w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>Step</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>Expected Output</w:t></w:r></w:p></w:tc>
      </w:tr>
      <w:tr>
        <w:tc><w:p><w:r><w:t>pg_isready</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>accepting connections</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
  </w:body>
</w:document>"""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def _build_corpus_xlsx() -> bytes:
    """Create a valid OOXML XLSX workbook with two sheets and structured rows."""
    workbook_xml = """<?xml version="1.0" encoding="UTF-8"?>
<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"
          xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <sheets>
    <sheet name="Incidents" sheetId="1" r:id="rId1"/>
    <sheet name="SLA_Targets" sheetId="2" r:id="rId2"/>
  </sheets>
</workbook>"""
    wb_rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>
</Relationships>"""
    sheet1 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="inlineStr"><is><t>IncidentID</t></is></c>
      <c r="B1" t="inlineStr"><is><t>RootCause</t></is></c>
      <c r="C1" t="inlineStr"><is><t>MTTR_Min</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>INC-401</t></is></c>
      <c r="B2" t="inlineStr"><is><t>OOMKilled worker pod</t></is></c>
      <c r="C2"><v>18</v></c>
    </row>
  </sheetData>
</worksheet>"""
    sheet2 = """<?xml version="1.0" encoding="UTF-8"?>
<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
  <sheetData>
    <row r="1">
      <c r="A1" t="inlineStr"><is><t>Service</t></is></c>
      <c r="B1" t="inlineStr"><is><t>TargetUptime</t></is></c>
    </row>
    <row r="2">
      <c r="A2" t="inlineStr"><is><t>durag-ingestion</t></is></c>
      <c r="B2" t="inlineStr"><is><t>99.9%</t></is></c>
    </row>
  </sheetData>
</worksheet>"""
    content_types = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
  <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
  <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>"""
    rels = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet1)
        zf.writestr("xl/worksheets/sheet2.xml", sheet2)
    return buf.getvalue()


class TestParserQualityCorpus(unittest.TestCase):
    def test_pdf_parser_extracts_headings_and_pages(self) -> None:
        pdf_bytes = _build_minimal_pdf(
            [
                "OCTOBER INCIDENT SUMMARY",
                "Root cause was exhausted connection pools on durag-postgresql-0 during backup.",
            ]
        )
        parsed = PdfParser().parse(pdf_bytes, filename="incident.pdf")
        quality = evaluate_extraction_quality(parsed)
        self.assertTrue(quality.passed, quality.reasons)
        self.assertEqual(parsed.page_count, 1)
        combined = " ".join(e.text for e in parsed.elements)
        self.assertIn("OCTOBER INCIDENT SUMMARY", combined)
        self.assertIn("durag-postgresql-0", combined)

    def test_encrypted_and_empty_pdf_flagged_needs_review(self) -> None:
        enc_parsed = PdfParser().parse(_build_minimal_pdf([], encrypted=True), filename="locked.pdf")
        enc_quality = evaluate_extraction_quality(enc_parsed)
        self.assertFalse(enc_quality.passed)
        self.assertEqual(enc_quality.recommended_status, "needs_review")
        self.assertTrue(enc_parsed.is_encrypted)

        empty_parsed = PdfParser().parse(b"%PDF-1.7\n%%EOF\n", filename="scanned.pdf")
        empty_quality = evaluate_extraction_quality(empty_parsed)
        self.assertFalse(empty_quality.passed)
        self.assertEqual(empty_quality.recommended_status, "needs_review")

    def test_owner_password_pdf_unlocked_with_empty_user_password(self) -> None:
        try:
            from pypdf import PdfReader, PdfWriter
        except ImportError:
            self.skipTest("pypdf not installed in bare host environment")

        base_pdf = _build_minimal_pdf(
            [
                "MONTHLY STATEMENT",
                "Owner-restricted invoice PDF with empty user password must still extract cleanly.",
            ]
        )
        writer = PdfWriter()
        writer.append(PdfReader(io.BytesIO(base_pdf)))
        writer.encrypt(user_password="", owner_password="bank-owner-secret")
        buf = io.BytesIO()
        writer.write(buf)

        parsed = PdfParser().parse(buf.getvalue(), filename="statement.pdf")
        quality = evaluate_extraction_quality(parsed)
        self.assertTrue(quality.passed, quality.reasons)
        self.assertFalse(parsed.is_encrypted)
        self.assertTrue(parsed.metadata.get("owner_password_unlocked"))
        combined = " ".join(e.text for e in parsed.elements)
        self.assertIn("MONTHLY STATEMENT", combined)

        # Genuinely user-password-locked PDF must still be flagged needs_review
        locked_writer = PdfWriter()
        locked_writer.append(PdfReader(io.BytesIO(base_pdf)))
        locked_writer.encrypt(user_password="secret-user-pass", owner_password="owner-secret")
        locked_buf = io.BytesIO()
        locked_writer.write(locked_buf)
        locked_parsed = PdfParser().parse(locked_buf.getvalue(), filename="user-locked.pdf")
        self.assertTrue(locked_parsed.is_encrypted)
        self.assertFalse(evaluate_extraction_quality(locked_parsed).passed)

    def test_docx_parser_preserves_heading_hierarchy_and_tables(self) -> None:
        parsed = DocxParser().parse(_build_corpus_docx(), filename="runbook.docx")
        quality = evaluate_extraction_quality(parsed)
        self.assertTrue(quality.passed, quality.reasons)

        tables = [e for e in parsed.elements if e.element_type == "table"]
        self.assertEqual(len(tables), 1)
        self.assertEqual(
            tables[0].section_heading,
            "Database Failover Runbook > Verification Checklist",
        )
        self.assertIn("pg_isready", tables[0].text)

        chunks = chunk_parsed_document(
            document_id="doc-docx-1",
            parsed=parsed,
            base_metadata={"original_filename": "runbook.docx"},
        )
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(c.metadata["original_filename"] == "runbook.docx" for c in chunks))

    def test_xlsx_parser_extracts_independent_sheets_with_headers_and_rows(self) -> None:
        parsed = XlsxParser().parse(_build_corpus_xlsx(), filename="ops-metrics.xlsx")
        quality = evaluate_extraction_quality(parsed)
        self.assertTrue(quality.passed, quality.reasons)
        self.assertEqual(parsed.sheet_count, 2)

        sheets = {e.sheet_name for e in parsed.elements}
        self.assertEqual(sheets, {"Incidents", "SLA_Targets"})

        chunks = chunk_parsed_document(
            document_id="doc-xlsx-1",
            parsed=parsed,
            base_metadata={"original_filename": "ops-metrics.xlsx"},
        )
        self.assertEqual(len(chunks), 2)
        incidents_chunk = next(c for c in chunks if c.sheet_name == "Incidents")
        self.assertIn("INC-401", incidents_chunk.content)
        self.assertIn("OOMKilled worker pod", incidents_chunk.content)
        self.assertEqual(incidents_chunk.metadata["row_start"], 2)
        self.assertEqual(incidents_chunk.metadata["row_end"], 2)

    def test_chunker_applies_overlap_and_respects_section_boundaries(self) -> None:
        parsed = ParsedDocument(
            document_type="pdf",
            parser_name="test-parser",
            parser_version="1.0",
            elements=[
                ParsedElement("paragraph", "Alpha " * 120, page_number=1, section_heading="Sec A"),
                ParsedElement("paragraph", "Beta " * 40, page_number=2, section_heading="Sec B"),
            ],
        )
        chunks = chunk_parsed_document(
            document_id="doc-overlap",
            parsed=parsed,
            max_chunk_chars=300,
            overlap_chars=50,
        )
        self.assertGreaterEqual(len(chunks), 3)
        sec_a_chunks = [c for c in chunks if c.section_heading == "Sec A"]
        sec_b_chunks = [c for c in chunks if c.section_heading == "Sec B"]
        self.assertGreaterEqual(len(sec_a_chunks), 2)
        self.assertEqual(len(sec_b_chunks), 1)
        self.assertNotIn("Alpha", sec_b_chunks[0].content)

    def test_registry_routes_all_supported_types(self) -> None:
        registry = build_default_registry(pdf_backend="native")
        self.assertEqual(registry.get("pdf").name, "durag-pdf-native")
        self.assertEqual(registry.get("docx").name, "durag-docx-native")
        self.assertEqual(registry.get("xlsx").name, "durag-xlsx-native")


if __name__ == "__main__":
    unittest.main()
