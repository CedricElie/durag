"""Structure-aware document chunker with overlap and provenance metadata (WBS 3.7)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from durag.parsing.base import ParsedDocument, ParsedElement

DEFAULT_MAX_CHUNK_CHARS = 1200
DEFAULT_OVERLAP_CHARS = 150


@dataclass(frozen=True)
class DocumentChunk:
    """A single searchable chunk ready to store in `document_chunks`."""

    document_id: str
    chunk_index: int
    content: str
    page_number: int | None = None
    sheet_name: str | None = None
    section_heading: str | None = None
    parser_version: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    embedding: list[float] | None = None
    embedding_model: str | None = None


def _split_long_text(text: str, max_chars: int, overlap_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]

    chunks: list[str] = []
    start = 0
    step_guard = max(1, max_chars - overlap_chars)

    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            # Prefer splitting on paragraph, sentence, or whitespace boundary
            cut = text.rfind("\n", start + step_guard // 2, end)
            if cut == -1:
                cut = text.rfind(". ", start + step_guard // 2, end)
                if cut != -1:
                    cut += 1
            if cut == -1:
                cut = text.rfind(" ", start + step_guard // 2, end)
            if cut > start:
                end = cut

        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)

        if end >= len(text):
            break
        next_start = max(end - overlap_chars, start + 1)
        start = next_start

    return chunks


def _split_large_table(table_text: str, max_chars: int) -> list[str]:
    """Split oversized Markdown tables on row boundaries while preserving header lines."""
    if len(table_text) <= max_chars:
        return [table_text]

    lines = table_text.splitlines()
    # Identify header block (optional Sheet title + header row + separator row)
    sep_idx = next((i for i, ln in enumerate(lines) if ln.startswith("| ---") or "| --- |" in ln), -1)
    if sep_idx == -1 or sep_idx >= len(lines) - 1:
        return _split_long_text(table_text, max_chars, overlap_chars=0)

    header_lines = lines[: sep_idx + 1]
    header_prefix = "\n".join(header_lines)
    data_lines = lines[sep_idx + 1 :]

    chunks: list[str] = []
    current_rows: list[str] = []
    current_len = len(header_prefix)

    for row in data_lines:
        row_len = len(row) + 1
        if current_rows and current_len + row_len > max_chars:
            chunks.append(header_prefix + "\n" + "\n".join(current_rows))
            current_rows = [row]
            current_len = len(header_prefix) + row_len
        else:
            current_rows.append(row)
            current_len += row_len

    if current_rows:
        chunks.append(header_prefix + "\n" + "\n".join(current_rows))
    return chunks


def chunk_parsed_document(
    *,
    document_id: str,
    parsed: ParsedDocument,
    base_metadata: dict[str, Any] | None = None,
    max_chunk_chars: int = DEFAULT_MAX_CHUNK_CHARS,
    overlap_chars: int = DEFAULT_OVERLAP_CHARS,
) -> list[DocumentChunk]:
    """Partition a ParsedDocument into structure-aware overlapping chunks with rich metadata."""
    parser_ver = f"{parsed.parser_name}:{parsed.parser_version}"
    common_meta = dict(base_metadata or {})
    common_meta.setdefault("document_type", parsed.document_type)

    chunks: list[DocumentChunk] = []
    buffer_texts: list[str] = []
    buffer_elements: list[ParsedElement] = []
    buffer_section: tuple[str | None, str | None] | None = None
    buffer_page: int | None = None

    def emit_chunk(
        text: str,
        *,
        page_number: int | None,
        sheet_name: str | None,
        section_heading: str | None,
        extra_meta: dict[str, Any],
    ) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        meta = {**common_meta, **extra_meta}
        chunks.append(
            DocumentChunk(
                document_id=document_id,
                chunk_index=len(chunks),
                content=cleaned,
                page_number=page_number,
                sheet_name=sheet_name,
                section_heading=section_heading,
                parser_version=parser_ver,
                metadata=meta,
            )
        )

    def flush_buffer() -> None:
        nonlocal buffer_section, buffer_page
        if not buffer_texts:
            return
        combined = "\n\n".join(buffer_texts).strip()
        sheet_name, section_heading = buffer_section or (None, None)
        element_types = sorted({el.element_type for el in buffer_elements})
        pages = sorted({el.page_number for el in buffer_elements if el.page_number is not None})
        extra = {"element_types": element_types}
        if pages:
            extra["pages"] = pages

        for part in _split_long_text(combined, max_chunk_chars, overlap_chars):
            emit_chunk(
                part,
                page_number=buffer_page,
                sheet_name=sheet_name,
                section_heading=section_heading,
                extra_meta=extra,
            )

        buffer_texts.clear()
        buffer_elements.clear()
        buffer_section = None
        buffer_page = None

    for el in parsed.elements:
        el_key = (el.sheet_name, el.section_heading)

        # Tables stay isolated so spreadsheet / structured tables are never muddied with prose
        if el.element_type == "table":
            flush_buffer()
            extra: dict[str, Any] = {"element_types": ["table"], **el.metadata}
            if el.row_start is not None:
                extra["row_start"] = el.row_start
            if el.row_end is not None:
                extra["row_end"] = el.row_end
            for table_part in _split_large_table(el.text, max_chunk_chars):
                emit_chunk(
                    table_part,
                    page_number=el.page_number,
                    sheet_name=el.sheet_name,
                    section_heading=el.section_heading,
                    extra_meta=extra,
                )
            continue

        # Flush when switching sheet or section heading
        if buffer_section is not None and el_key != buffer_section:
            flush_buffer()

        # Flush before exceeding target chunk size (carry overlap from previous text if same section)
        projected_len = sum(len(t) for t in buffer_texts) + len(el.text) + 2 * len(buffer_texts)
        if buffer_texts and projected_len > max_chunk_chars:
            prev_tail = buffer_texts[-1][-overlap_chars:].strip() if overlap_chars > 0 else ""
            flush_buffer()
            if prev_tail and el.element_type != "heading":
                buffer_texts.append(prev_tail)

        if buffer_section is None:
            buffer_section = el_key
            buffer_page = el.page_number
        buffer_texts.append(el.text)
        buffer_elements.append(el)

    flush_buffer()
    return chunks
