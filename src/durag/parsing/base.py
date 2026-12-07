"""Abstract parser interface and registry (WBS 3.2)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ParsedElement:
    """A single structured content element extracted from a document."""

    element_type: str  # "heading" | "paragraph" | "table" | "list_item"
    text: str
    page_number: int | None = None
    sheet_name: str | None = None
    section_heading: str | None = None
    row_start: int | None = None
    row_end: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedDocument:
    """Structured extraction output returned by any DocumentParser adapter."""

    document_type: str
    parser_name: str
    parser_version: str
    elements: list[ParsedElement] = field(default_factory=list)
    page_count: int | None = None
    sheet_count: int | None = None
    is_encrypted: bool = False
    confidence: float = 1.0
    warnings: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def total_text_length(self) -> int:
        return sum(len(el.text.strip()) for el in self.elements)


class DocumentParser(ABC):
    """Swappable abstract adapter interface for document parsers."""

    name: str
    version: str
    supported_types: tuple[str, ...]

    @abstractmethod
    def parse(self, data: bytes, filename: str = "") -> ParsedDocument:
        """Extract structured elements and provenance metadata from raw document bytes."""


class ParserRegistry:
    """Routes document types (`pdf`, `docx`, `xlsx`) to configured parser adapters."""

    def __init__(self) -> None:
        self._parsers: dict[str, DocumentParser] = {}

    def register(self, parser: DocumentParser) -> None:
        for doc_type in parser.supported_types:
            self._parsers[doc_type] = parser

    def get(self, document_type: str) -> DocumentParser:
        parser = self._parsers.get(document_type)
        if parser is None:
            raise ValueError(f"No parser registered for document type '{document_type}'.")
        return parser

    def parse(self, document_type: str, data: bytes, filename: str = "") -> ParsedDocument:
        return self.get(document_type).parse(data, filename=filename)


def build_default_registry(*, pdf_backend: str = "native") -> ParserRegistry:
    """Build the default parser registry for PDF, DOCX, and XLSX."""
    from durag.parsing.docx_parser import DocxParser
    from durag.parsing.pdf_parser import PdfParser
    from durag.parsing.xlsx_parser import XlsxParser

    registry = ParserRegistry()
    if pdf_backend.strip().lower() == "docling":
        from durag.parsing.docling_parser import DoclingPdfParser

        registry.register(DoclingPdfParser())
    else:
        registry.register(PdfParser())

    registry.register(DocxParser())
    registry.register(XlsxParser())
    return registry
