"""XLSX parser adapter extracting per-sheet tables with headers & row ranges (WBS 3.5)."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile
from typing import Any

from durag.parsing.base import DocumentParser, ParsedDocument, ParsedElement

DEFAULT_ROWS_PER_BLOCK = 50
_MAIN_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _stringify_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("\n", " ").strip()


def _serialize_sheet_blocks(
    sheet_name: str,
    raw_rows: list[tuple[int, list[str]]],
    *,
    rows_per_block: int = DEFAULT_ROWS_PER_BLOCK,
) -> list[ParsedElement]:
    non_empty = [
        (row_idx, row) for row_idx, row in raw_rows if any(cell.strip() for cell in row)
    ]
    if not non_empty:
        return []

    header_row_idx, header_cells = non_empty[0]
    col_count = max(len(r) for _, r in non_empty)
    headers = [
        header_cells[i] if i < len(header_cells) and header_cells[i] else f"col_{i + 1}"
        for i in range(col_count)
    ]
    data_rows = non_empty[1:]

    if not data_rows:
        md = "\n".join(
            [
                f"Sheet: {sheet_name} (row {header_row_idx})",
                "| " + " | ".join(headers) + " |",
                "| " + " | ".join(["---"] * col_count) + " |",
            ]
        )
        return [
            ParsedElement(
                element_type="table",
                text=md,
                sheet_name=sheet_name,
                section_heading=sheet_name,
                row_start=header_row_idx,
                row_end=header_row_idx,
                metadata={"columns": headers, "row_count": 0},
            )
        ]

    elements: list[ParsedElement] = []
    for offset in range(0, len(data_rows), rows_per_block):
        block = data_rows[offset : offset + rows_per_block]
        row_start = block[0][0]
        row_end = block[-1][0]
        lines = [
            f"Sheet: {sheet_name} (rows {row_start}-{row_end})",
            "| " + " | ".join(headers) + " |",
            "| " + " | ".join(["---"] * col_count) + " |",
        ]
        for _, row in block:
            padded = row + [""] * (col_count - len(row))
            lines.append("| " + " | ".join(padded[:col_count]) + " |")

        elements.append(
            ParsedElement(
                element_type="table",
                text="\n".join(lines),
                sheet_name=sheet_name,
                section_heading=f"{sheet_name} (rows {row_start}-{row_end})",
                row_start=row_start,
                row_end=row_end,
                metadata={"columns": headers, "row_count": len(block)},
            )
        )
    return elements


def _parse_xlsx_with_openpyxl(
    data: bytes, *, rows_per_block: int
) -> tuple[list[ParsedElement], int]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    elements: list[ParsedElement] = []
    try:
        sheet_names = list(wb.sheetnames)
        for sheet_name in sheet_names:
            ws = wb[sheet_name]
            raw_rows: list[tuple[int, list[str]]] = []
            for row_idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
                raw_rows.append((row_idx, [_stringify_cell(v) for v in row]))
            elements.extend(
                _serialize_sheet_blocks(
                    sheet_name, raw_rows, rows_per_block=rows_per_block
                )
            )
        return elements, len(sheet_names)
    finally:
        wb.close()


def _parse_xlsx_stdlib(data: bytes, *, rows_per_block: int) -> tuple[list[ParsedElement], int]:
    """Pure-stdlib OOXML fallback parser for XLSX workbooks."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{_MAIN_NS}si"):
                shared_strings.append(
                    "".join(t.text or "" for t in si.iter(f"{_MAIN_NS}t"))
                )

        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheets_el = wb_root.find(f"{_MAIN_NS}sheets")
        sheet_names = (
            [el.attrib.get("name", f"Sheet{i}") for i, el in enumerate(sheets_el, start=1)]
            if sheets_el is not None
            else []
        )

        worksheet_files = sorted(
            n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
        )
        elements: list[ParsedElement] = []
        for idx, ws_file in enumerate(worksheet_files):
            sheet_name = sheet_names[idx] if idx < len(sheet_names) else f"Sheet{idx + 1}"
            ws_root = ET.fromstring(zf.read(ws_file))
            sheet_data = ws_root.find(f"{_MAIN_NS}sheetData")
            raw_rows: list[tuple[int, list[str]]] = []
            if sheet_data is not None:
                for r_idx, row_el in enumerate(sheet_data.findall(f"{_MAIN_NS}row"), start=1):
                    row_num = int(row_el.attrib.get("r", r_idx))
                    cells: list[str] = []
                    for c_el in row_el.findall(f"{_MAIN_NS}c"):
                        c_type = c_el.attrib.get("t", "")
                        if c_type == "inlineStr":
                            val = "".join(t.text or "" for t in c_el.iter(f"{_MAIN_NS}t"))
                        else:
                            v_el = c_el.find(f"{_MAIN_NS}v")
                            raw_v = v_el.text if v_el is not None and v_el.text is not None else ""
                            if c_type == "s" and raw_v.isdigit():
                                ss_i = int(raw_v)
                                val = shared_strings[ss_i] if ss_i < len(shared_strings) else raw_v
                            else:
                                val = raw_v
                        cells.append(_stringify_cell(val))
                    raw_rows.append((row_num, cells))
            elements.extend(
                _serialize_sheet_blocks(
                    sheet_name, raw_rows, rows_per_block=rows_per_block
                )
            )
        return elements, max(len(sheet_names), len(worksheet_files))


class XlsxParser(DocumentParser):
    """Read-only XLSX parser adapter preserving sheet names, headers, and row ranges."""

    name = "durag-xlsx-native"
    version = "1.0.0"
    supported_types = ("xlsx",)

    def __init__(self, *, rows_per_block: int = DEFAULT_ROWS_PER_BLOCK) -> None:
        self._rows_per_block = rows_per_block

    def parse(self, data: bytes, filename: str = "") -> ParsedDocument:
        warnings: list[str] = []
        try:
            try:
                elements, sheet_count = _parse_xlsx_with_openpyxl(
                    data, rows_per_block=self._rows_per_block
                )
            except ImportError:
                elements, sheet_count = _parse_xlsx_stdlib(
                    data, rows_per_block=self._rows_per_block
                )
        except Exception as exc:
            return ParsedDocument(
                document_type="xlsx",
                parser_name=self.name,
                parser_version=self.version,
                sheet_count=0,
                confidence=0.0,
                warnings=[f"XLSX parsing failed: {exc}"],
                metadata={"filename": filename},
            )

        confidence = 1.0 if elements else 0.0
        if not elements:
            warnings.append("XLSX workbook contained no non-empty sheets or rows.")

        return ParsedDocument(
            document_type="xlsx",
            parser_name=self.name,
            parser_version=self.version,
            elements=elements,
            sheet_count=sheet_count,
            confidence=confidence,
            warnings=warnings,
            metadata={"filename": filename},
        )
