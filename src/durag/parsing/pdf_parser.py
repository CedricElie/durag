"""Native local PDF parser adapter (WBS 3.3)."""

from __future__ import annotations

import io
import re
from typing import Any

from durag.parsing.base import DocumentParser, ParsedDocument, ParsedElement

_HEADING_RE = re.compile(r"^(?:(?:\d+(?:\.\d+)*\.?\s+)[A-Z].{1,100}|[A-Z][A-Z0-9\s:/_-]{3,80})$")
_PDF_LITERAL_RE = re.compile(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*(?:Tj|')")


def _format_markdown_table(rows: list[list[Any]]) -> str:
    cleaned_rows = [
        [("" if cell is None else str(cell)).replace("\n", " ").strip() for cell in row]
        for row in rows
        if row and any(cell is not None and str(cell).strip() for cell in row)
    ]
    if not cleaned_rows:
        return ""
    col_count = max(len(r) for r in cleaned_rows)
    padded = [r + [""] * (col_count - len(r)) for r in cleaned_rows]
    header = "| " + " | ".join(padded[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, sep, *body])


def _looks_like_heading(line: str) -> bool:
    stripped = line.strip()
    if not stripped or len(stripped) > 100 or stripped.endswith("."):
        return False
    return bool(_HEADING_RE.match(stripped))


def _extract_page_elements(
    text: str,
    page_number: int,
    current_heading: str | None,
    tables: list[list[list[Any]]] | None = None,
) -> tuple[list[ParsedElement], str | None]:
    elements: list[ParsedElement] = []
    heading = current_heading
    paragraph_lines: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            joined = "\n".join(paragraph_lines).strip()
            if joined:
                elements.append(
                    ParsedElement(
                        element_type="paragraph",
                        text=joined,
                        page_number=page_number,
                        section_heading=heading,
                    )
                )
            paragraph_lines.clear()

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            flush_paragraph()
            continue
        if _looks_like_heading(line):
            flush_paragraph()
            heading = line
            elements.append(
                ParsedElement(
                    element_type="heading",
                    text=line,
                    page_number=page_number,
                    section_heading=heading,
                )
            )
        else:
            paragraph_lines.append(line)

    flush_paragraph()

    for idx, table in enumerate(tables or []):
        md = _format_markdown_table(table)
        if md:
            elements.append(
                ParsedElement(
                    element_type="table",
                    text=md,
                    page_number=page_number,
                    section_heading=heading,
                    metadata={"table_index": idx},
                )
            )

    return elements, heading


def _stdlib_pdf_fallback(data: bytes) -> tuple[list[str], bool]:
    """Minimal pure-Python PDF text extraction fallback when pypdf/pdfplumber are absent."""
    if b"/Encrypt" in data:
        return [], True

    page_count = max(1, len(re.findall(rb"/Type\s*/Page\b", data)))
    fragments: list[str] = []
    for match in _PDF_LITERAL_RE.finditer(data):
        raw = match.group(1)
        raw = (
            raw.replace(rb"\(", b"(")
            .replace(rb"\)", b")")
            .replace(rb"\\", b"\\")
            .replace(rb"\n", b"\n")
        )
        decoded = raw.decode("latin-1", errors="ignore").strip()
        if decoded:
            fragments.append(decoded)
    text = "\n".join(fragments)
    pages = [text] + [""] * (page_count - 1) if text else [""] * page_count
    return pages, False


class PdfParser(DocumentParser):
    """Native local PDF parser using pypdf + pdfplumber (with stdlib fallback)."""

    name = "durag-pdf-native"
    version = "1.0.0"
    supported_types = ("pdf",)

    def parse(self, data: bytes, filename: str = "") -> ParsedDocument:
        warnings: list[str] = []
        elements: list[ParsedElement] = []
        current_heading: str | None = None
        page_count = 0
        empty_pages = 0

        # 1. Check encryption first via pypdf if available.
        # Many real-world PDFs (invoices, bank statements, official notices) use an
        # owner password with an empty user password ("") to restrict editing while
        # remaining readable without credentials; unlock those automatically.
        owner_password_unlocked = False
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                decrypted = 0
                try:
                    decrypted = int(reader.decrypt(""))
                except Exception:
                    decrypted = 0
                if not decrypted:
                    return ParsedDocument(
                        document_type="pdf",
                        parser_name=self.name,
                        parser_version=self.version,
                        page_count=0,
                        is_encrypted=True,
                        confidence=0.0,
                        warnings=[
                            "PDF requires a user password to open and cannot be extracted."
                        ],
                    )
                owner_password_unlocked = True
            page_count = len(reader.pages)
        except ImportError:
            reader = None
        except Exception as exc:
            return ParsedDocument(
                document_type="pdf",
                parser_name=self.name,
                parser_version=self.version,
                page_count=0,
                is_encrypted=b"/Encrypt" in data,
                confidence=0.0,
                warnings=[f"PDF structure error: {exc}"],
            )

        # 2. Extract page text (and tables for small/medium PDFs).
        # For large PDFs (> 5 MB or > 40 pages), pdfplumber's full pdfminer layout graph
        # can consume hundreds of MB of RAM; use pypdf's streaming text extractor instead.
        use_fast_pypdf = reader is not None and (
            len(data) > 5 * 1024 * 1024 or page_count > 40
        )
        extraction_engine = "pypdf-fast" if use_fast_pypdf else "pdfplumber"

        if use_fast_pypdf and reader is not None:
            for idx, page in enumerate(reader.pages, start=1):
                text = (page.extract_text() or "").strip()
                if not text:
                    empty_pages += 1
                    continue
                page_els, current_heading = _extract_page_elements(
                    text, idx, current_heading
                )
                elements.extend(page_els)
        else:
            try:
                import pdfplumber

                with pdfplumber.open(io.BytesIO(data), password="") as pdf:
                    page_count = len(pdf.pages)
                    for idx, page in enumerate(pdf.pages, start=1):
                        try:
                            text = (page.extract_text() or "").strip()
                            tables = page.extract_tables() or []
                        finally:
                            page.flush_cache()
                        if not text and not tables:
                            empty_pages += 1
                            continue
                        page_els, current_heading = _extract_page_elements(
                            text, idx, current_heading, tables=tables
                        )
                        elements.extend(page_els)
            except ImportError:
                if reader is not None:
                    extraction_engine = "pypdf"
                    for idx, page in enumerate(reader.pages, start=1):
                        text = (page.extract_text() or "").strip()
                        if not text:
                            empty_pages += 1
                            continue
                        page_els, current_heading = _extract_page_elements(
                            text, idx, current_heading
                        )
                        elements.extend(page_els)
                else:
                    extraction_engine = "stdlib-fallback"
                    pages, is_encrypted = _stdlib_pdf_fallback(data)
                    if is_encrypted:
                        return ParsedDocument(
                            document_type="pdf",
                            parser_name=self.name,
                            parser_version=self.version,
                            page_count=0,
                            is_encrypted=True,
                            confidence=0.0,
                            warnings=["PDF is encrypted and cannot be extracted."],
                        )
                    page_count = len(pages)
                    for idx, text in enumerate(pages, start=1):
                        if not text.strip():
                            empty_pages += 1
                            continue
                        page_els, current_heading = _extract_page_elements(
                            text, idx, current_heading
                        )
                        elements.extend(page_els)
            except Exception as exc:
                warnings.append(f"PDF extraction failed: {exc}")
                return ParsedDocument(
                    document_type="pdf",
                    parser_name=self.name,
                    parser_version=self.version,
                    page_count=page_count,
                    confidence=0.0,
                    warnings=warnings,
                )

        if page_count == 0:
            confidence = 0.0
            warnings.append("PDF contains zero pages.")
        else:
            populated_ratio = (page_count - empty_pages) / page_count
            confidence = round(populated_ratio, 3)
            if empty_pages > 0:
                warnings.append(
                    f"{empty_pages}/{page_count} PDF page(s) yielded no extractable text "
                    "(possible scanned/image-only pages)."
                )

        return ParsedDocument(
            document_type="pdf",
            parser_name=self.name,
            parser_version=self.version,
            elements=elements,
            page_count=page_count,
            is_encrypted=False,
            confidence=confidence,
            warnings=warnings,
            metadata={
                "filename": filename,
                "empty_pages": empty_pages,
                "owner_password_unlocked": owner_password_unlocked,
                "extraction_engine": extraction_engine,
            },
        )
