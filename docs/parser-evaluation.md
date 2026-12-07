# Parser Evaluation Report (WBS 3.1)

Evaluation of document parsing options for **durag** against project objectives: private self-hosted deployment, local Kubernetes (`kind`) CPU resource bounds (`8Gi`/`16Gi` namespace quota), structured extraction for `.pdf`, `.docx`, and `.xlsx`, and a replaceable adapter boundary (WBS 3.2).

---

## Candidates Evaluated

1. **Native Python format-specific adapters** (`pdfplumber` + `pypdf` for PDF, `python-docx` for DOCX, `openpyxl` in read-only/data-only mode for XLSX)
2. **Docling** (IBM / LF AI & Data, MIT license — local ML layout & table extraction)
3. **Unstructured** (`unstructured` / `unstructured-api` — local multi-format pipeline)
4. **LlamaParse** (LlamaCloud managed SaaS API)

---

## Comparison Matrix

Scores are out of 5 based on fit for `durag`'s operational DevOps corpus (incident reports, runbooks, SLAs, multi-sheet metric spreadsheets) running on a local Kubernetes cluster.

| Criterion | Native Python (`pdfplumber` / `python-docx` / `openpyxl`) | Docling (Local ML) | Unstructured (`hi_res`) | LlamaParse (SaaS) |
|---|---|---|---|---|
| **Data privacy (100% local)** | 5 / 5 | 5 / 5 | 5 / 5 | 1 / 5 (external cloud upload) |
| **Digital PDF text & page boundaries** | 4 / 5 | 5 / 5 | 4 / 5 | 5 / 5 |
| **Complex / scanned PDF & visual tables** | 2 / 5 (flags scanned pages as `needs_review`) | 5 / 5 | 4 / 5 | 5 / 5 |
| **DOCX headings, sections & tables** | 5 / 5 (exact OOXML styles) | 4 / 5 | 4 / 5 | 4 / 5 |
| **XLSX multi-sheet tables & cached values** | 5 / 5 (exact sheets, headers, row ranges; no macro execution) | 3 / 5 | 3 / 5 | 4 / 5 |
| **Image size & Kind CPU/RAM footprint** | 5 / 5 (<50 MB deps, ~150 MB RAM, ms/doc) | 2 / 5 (~2 GB image, PyTorch + model cache, ~1–2 GB RAM) | 1 / 5 (~3–5 GB image, Poppler + Tesseract + CV models) | 5 / 5 (client only) |
| **Licensing & operational simplicity** | 5 / 5 (MIT/BSD) | 5 / 5 (MIT) | 4 / 5 (Apache 2.0, heavier deps) | 2 / 5 (paid API, key mgmt) |
| **Weighted Fit for durag MVP** | **4.6 / 5** | **4.2 / 5** | **3.5 / 5** | **2.9 / 5** |

---

## Decision

Adopt a **format-aware, swappable adapter architecture** behind `durag.parsing.base.DocumentParser`:

1. **DOCX (`DocxParser`):** Native `python-docx` (with stdlib OOXML fallback) — preserves exact `Heading 1..N` hierarchy, paragraphs, and Markdown-serialized tables.
2. **XLSX (`XlsxParser`):** Native `openpyxl` (`read_only=True, data_only=True`, with stdlib OOXML fallback) — processes each sheet independently, captures column headers and row ranges, reads cached values only (never executes formulas or macros).
3. **PDF (`PdfParser` default + pluggable `DoclingPdfParser`):**
   - **Default (`DURAG_PDF_PARSER=native`):** `pdfplumber` + `pypdf` extracts page-bounded text, Markdown tables, and detected headings with minimal memory and millisecond latency, while cleanly detecting encrypted or image-only/scanned PDFs and flagging them as `needs_review` via the quality gate (WBS 3.6).
   - **Optional ML upgrade (`DURAG_PDF_PARSER=docling`):** `DoclingPdfParser` (installed via `pip install .[docling]`) plugs into the exact same `DocumentParser` interface and can be enabled via Helm values (`parser.pdfBackend: "docling"`) with a dedicated model cache PVC and elevated worker memory limits (WBS 3.9).
4. **Excluded as default:** `LlamaParse` is excluded from the default self-hosted stack due to external data transmission; `Unstructured` is skipped in favor of `Docling` for ML layout parsing due to heavier system dependencies and lower table fidelity.
