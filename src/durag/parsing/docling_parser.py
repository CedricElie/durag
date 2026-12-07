"""Optional Docling ML PDF parser adapter (WBS 3.3, 3.9)."""

from __future__ import annotations

import tempfile
from pathlib import Path

from durag.parsing.base import DocumentParser, ParsedDocument, ParsedElement


class DoclingPdfParser(DocumentParser):
    """Pluggable Docling layout-aware PDF parser (requires optional extra `pip install .[docling]`)."""

    name = "docling"
    version = "2.x"
    supported_types = ("pdf",)

    def parse(self, data: bytes, filename: str = "") -> ParsedDocument:
        try:
            from docling.document_converter import DocumentConverter
        except ImportError as exc:
            raise RuntimeError(
                "Docling backend is not installed. Install with `pip install .[docling]` "
                "or set DURAG_PDF_PARSER=native."
            ) from exc

        suffix = Path(filename).suffix or ".pdf"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=True) as tmp:
            tmp.write(data)
            tmp.flush()
            converter = DocumentConverter()
            result = converter.convert(tmp.name)

        doc = result.document
        elements: list[ParsedElement] = []
        current_heading: str | None = None

        markdown = doc.export_to_markdown() or ""
        for block in markdown.split("\n\n"):
            text = block.strip()
            if not text:
                continue
            if text.startswith("#"):
                current_heading = text.lstrip("#").strip()
                elements.append(
                    ParsedElement(
                        element_type="heading",
                        text=current_heading,
                        section_heading=current_heading,
                    )
                )
            elif text.startswith("|") and "---" in text:
                elements.append(
                    ParsedElement(
                        element_type="table",
                        text=text,
                        section_heading=current_heading,
                    )
                )
            else:
                elements.append(
                    ParsedElement(
                        element_type="paragraph",
                        text=text,
                        section_heading=current_heading,
                    )
                )

        page_count = len(getattr(doc, "pages", {}) or {}) or None
        confidence = 1.0 if elements else 0.0
        warnings = [] if elements else ["Docling extracted no textual content from PDF."]
        return ParsedDocument(
            document_type="pdf",
            parser_name=self.name,
            parser_version=self.version,
            elements=elements,
            page_count=page_count,
            confidence=confidence,
            warnings=warnings,
            metadata={"filename": filename, "backend": "docling"},
        )
