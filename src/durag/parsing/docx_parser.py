"""DOCX parser adapter preserving heading hierarchy, paragraphs, and tables (WBS 3.4)."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile

from durag.parsing.base import DocumentParser, ParsedDocument, ParsedElement

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _format_table_rows(rows: list[list[str]]) -> str:
    non_empty = [r for r in rows if any(c.strip() for c in r)]
    if not non_empty:
        return ""
    col_count = max(len(r) for r in non_empty)
    padded = [r + [""] * (col_count - len(r)) for r in non_empty]
    header = "| " + " | ".join(padded[0]) + " |"
    sep = "| " + " | ".join(["---"] * col_count) + " |"
    body = ["| " + " | ".join(r) + " |" for r in padded[1:]]
    return "\n".join([header, sep, *body])


def _parse_docx_with_python_docx(data: bytes) -> list[ParsedElement]:
    import docx
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(data))
    elements: list[ParsedElement] = []
    heading_stack: list[tuple[int, str]] = []

    def current_section() -> str | None:
        return " > ".join(h for _, h in heading_stack) if heading_stack else None

    for child in document.element.body.iterchildren():
        if isinstance(child, CT_P):
            para = Paragraph(child, document)
            text = para.text.strip()
            if not text:
                continue
            style_name = (para.style.name if para.style else "") or ""
            raw_style_val = ""
            ppr = child.find(f"{_W_NS}pPr")
            if ppr is not None:
                pstyle = ppr.find(f"{_W_NS}pStyle")
                if pstyle is not None:
                    raw_style_val = pstyle.attrib.get(f"{_W_NS}val", "")
            effective_style = (
                style_name if style_name.lower().startswith("heading") else raw_style_val
            )
            if effective_style.lower().startswith("heading"):
                digits = "".join(ch for ch in effective_style if ch.isdigit())
                level = int(digits) if digits else 1
                heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
                heading_stack.append((level, text))
                elements.append(
                    ParsedElement(
                        element_type="heading",
                        text=text,
                        section_heading=current_section(),
                        metadata={"heading_level": level},
                    )
                )
            else:
                elements.append(
                    ParsedElement(
                        element_type="paragraph",
                        text=text,
                        section_heading=current_section(),
                    )
                )
        elif isinstance(child, CT_Tbl):
            table = Table(child, document)
            rows = [
                [cell.text.replace("\n", " ").strip() for cell in row.cells]
                for row in table.rows
            ]
            md = _format_table_rows(rows)
            if md:
                elements.append(
                    ParsedElement(
                        element_type="table",
                        text=md,
                        section_heading=current_section(),
                        metadata={"row_count": len(rows)},
                    )
                )

    return elements


def _parse_docx_stdlib(data: bytes) -> list[ParsedElement]:
    """Pure-stdlib OOXML fallback parser for word/document.xml."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml_bytes = zf.read("word/document.xml")

    root = ET.fromstring(xml_bytes)
    body = root.find(f"{_W_NS}body")
    if body is None:
        return []

    elements: list[ParsedElement] = []
    heading_stack: list[tuple[int, str]] = []

    def current_section() -> str | None:
        return " > ".join(h for _, h in heading_stack) if heading_stack else None

    for child in list(body):
        if child.tag == f"{_W_NS}p":
            texts = [t.text for t in child.iter(f"{_W_NS}t") if t.text]
            text = "".join(texts).strip()
            if not text:
                continue
            style_val = ""
            ppr = child.find(f"{_W_NS}pPr")
            if ppr is not None:
                pstyle = ppr.find(f"{_W_NS}pStyle")
                if pstyle is not None:
                    style_val = pstyle.attrib.get(f"{_W_NS}val", "")
            if style_val.lower().startswith("heading"):
                digits = "".join(ch for ch in style_val if ch.isdigit())
                level = int(digits) if digits else 1
                heading_stack = [(lvl, h) for lvl, h in heading_stack if lvl < level]
                heading_stack.append((level, text))
                elements.append(
                    ParsedElement(
                        element_type="heading",
                        text=text,
                        section_heading=current_section(),
                        metadata={"heading_level": level},
                    )
                )
            else:
                elements.append(
                    ParsedElement(
                        element_type="paragraph",
                        text=text,
                        section_heading=current_section(),
                    )
                )
        elif child.tag == f"{_W_NS}tbl":
            rows: list[list[str]] = []
            for tr in child.findall(f"{_W_NS}tr"):
                cells: list[str] = []
                for tc in tr.findall(f"{_W_NS}tc"):
                    cell_text = " ".join(
                        t.text.strip() for t in tc.iter(f"{_W_NS}t") if t.text and t.text.strip()
                    )
                    cells.append(cell_text)
                rows.append(cells)
            md = _format_table_rows(rows)
            if md:
                elements.append(
                    ParsedElement(
                        element_type="table",
                        text=md,
                        section_heading=current_section(),
                        metadata={"row_count": len(rows)},
                    )
                )

    return elements


class DocxParser(DocumentParser):
    """DOCX parser adapter using python-docx (with stdlib OOXML fallback)."""

    name = "durag-docx-native"
    version = "1.0.0"
    supported_types = ("docx",)

    def parse(self, data: bytes, filename: str = "") -> ParsedDocument:
        warnings: list[str] = []
        try:
            try:
                elements = _parse_docx_with_python_docx(data)
            except ImportError:
                elements = _parse_docx_stdlib(data)
        except Exception as exc:
            return ParsedDocument(
                document_type="docx",
                parser_name=self.name,
                parser_version=self.version,
                confidence=0.0,
                warnings=[f"DOCX parsing failed: {exc}"],
                metadata={"filename": filename},
            )

        confidence = 1.0 if elements else 0.0
        if not elements:
            warnings.append("DOCX document contained no extractable text or tables.")

        return ParsedDocument(
            document_type="docx",
            parser_name=self.name,
            parser_version=self.version,
            elements=elements,
            confidence=confidence,
            warnings=warnings,
            metadata={"filename": filename},
        )
