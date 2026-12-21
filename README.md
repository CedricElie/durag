# durag

**durag** is a private, long-lived, knowledge base for operational documents. It collects supported PDF, Word, and Excel documents from email attachments and manual uploads, preserves their provenance, and makes them searchable for cited answers and summaries.

> **Status:** In active development — **Phase 0** (Kind bootstrap, Helm scaffolding, CI/validation, SOPS), **Phase 1** (MinIO/Silo, PostgreSQL/`pgvector`, NATS JetStream, schema migrations, backups), **Phase 2** (core ingestion service, `durag import` CLI, idempotent NATS event consumer), **Phase 3** (PDF/DOCX/XLSX parsers with owner-locked & large-PDF support, pluggable Docling adapter, quality gate, structure-aware chunking), **Phase 4** (multilingual `paraphrase-multilingual-MiniLM-L12-v2` ONNX embedding & `ms-marco-MiniLM-L-6-v2` cross-encoder reranking service, `pgvector` + `tsvector` RRF hybrid search, metadata filters, and `durag reindex`), **Phase 5** (Gmail/Graph/IMAP email polling worker — optional, disabled by default), **Phase 6** (in-cluster Ollama LLM, Query Service with `±1` neighbor chunk expansion, ONNX cross-encoder reranking, best-effort highest-score answering with `< 40%` low-certainty labeling, used-only citations, prompt-injection defenses, hierarchical summarization, and `durag ask`), and **Phase 7** (white conversational Web UI with rich Markdown/GFM table rendering, persistent chat history, Knowledge Base folders, drag-and-drop uploads, chunk inspector, and hybrid search) are complete. Next up: **Phase 8** (production hardening & observability). Do not commit plaintext credentials or private documents to this repository.

## What it should do

- Import attachments from Gmail, Microsoft 365, and generic IMAP via a **polling worker** (scheduled background service); accept documents via drag-and-drop Web UI and CLI import.
- Preserve unmodified originals in MinIO with enough metadata to trace each answer to its source.
- Parse mixed-format documents (including tables) and flag unsupported or low-quality extraction.
- Accumulate content over months and years without relying on a single long-context prompt.
- Search by meaning and exact technical tokens (service names, error codes, versions, IPs, hashes).
- Produce grounded answers and summaries with citations and clear uncertainty.
- Keep sync repeatable, documents deduplicated, and the search index rebuildable from originals.

## Proposed stack

| Component | Choice |
|---|---|
| Language | Python (3.9+ / 3.11 runtime) |
| Object store | MinIO (S3-compatible, Helm subchart, single & multi-node) |
| Metadata DB | PostgreSQL 18 (Helm subchart with automated schema migrations) |
| Search index | `pgvector` (HNSW cosine) + PostgreSQL `tsvector` GIN with RRF hybrid retrieval & metadata filters |
| Embeddings & Reranker | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384-dim multilingual ONNX embeddings) + `Xenova/ms-marco-MiniLM-L-6-v2` (ONNX cross-encoder `/v1/rerank`) via `fastembed` in `durag-embedding` |
| Event queue | NATS JetStream (file-backed PVC, Helm subchart) |
| Ingestion, Query & CLI | FastAPI + Uvicorn + Click (`durag import`, `durag delete`, `durag search`, `durag ask`, `durag reindex`, `durag poll`, `durag serve-ingestion`, `durag serve-embedding`, `durag serve-query`, `durag run-consumer`) |
| Web UI | Vite + React + TypeScript (`react-markdown` + `remark-gfm`) served via unprivileged NGINX (`durag-ui`, conversational chat with Markdown/tables, `< 40%` low-certainty labels, persistent sessions, Knowledge Base folders, document deletion & duplicate replacement, drag-and-drop uploads, clickable citations) |
| Email ingestion | `google-api-python-client` (Gmail), `msal` + `httpx` (Microsoft Graph), `imaplib` (generic IMAP) — optional, disabled by default |
| Parsing | Native local (`pdfplumber`/`pypdf` with empty-password unlock & streaming large-PDF support, `python-docx`, `openpyxl`) + pluggable `Docling` PDF adapter ([evaluation](docs/parser-evaluation.md)) |
| LLM | Ollama in-cluster (`qwen2.5:1.5b` local / `qwen2.5:3b` prod, PVC model cache) with `±1` neighbor context expansion, ≥ 50% primary chunk accuracy rating, best-effort fallback with `< 40%` very-low certainty flagging & used-only citation filtering / OpenAI API (opt-in only via `DURAG_ALLOW_EXTERNAL_LLM=true`) |
| Deployment & Releases | Kubernetes via Helm (`oci://ghcr.io/cedricelie/charts/durag`, SemVer GitHub Releases) |

## Architecture overview

Two main paths: a **write path** for collecting and indexing documents, and a **read path** for retrieval and answer generation.

```
[Polling Worker]  -->  [Ingestion & ETL]  -->  [Chunking & Parsing]  -->  [Storage & Indexing]  -->  [Retrieval & LLM]
(Gmail / Graph / IMAP)  (PDF, DOCX, XLSX)      (Docling / Unstructured)    (pgvector/Qdrant + BM25)   (Rerank -> Synthesis)
```

→ Full architecture, diagrams, and design details: [docs/architecture.md](docs/architecture.md)

## Open decisions

1. Which email provider first: Gmail or Microsoft 365?
2. Web UI drag-and-drop or CLI import delivered first? (Both use the same ingestion pipeline.)
3. Is sending selected excerpts to the OpenAI API acceptable, or must all processing remain local?
4. What MinIO deployment, bucket versioning/retention, backup, and encryption controls?
5. Are scanned PDFs/OCR and numeric Excel analysis required initially?
6. Which representative documents for parser comparison (Docling vs. Unstructured vs. managed)?

## Delivery plan

1. **Design and data policy** — provider, upload path, MinIO, metadata DB, model policy, retention
2. **Storage and ingestion** — MinIO bucket, event notifications, ingestion service, CLI/email, deduplication
3. **Parsing and retrieval** — parser quality testing, embeddings, hybrid search, evaluation corpus
4. **Grounded Q&A** — citations, uncertainty, hierarchical summaries, Ollama/OpenAI answer generation
5. **Production operations** — second provider, deletion/retention, backup, monitoring, OCR

→ Details: [docs/architecture.md](docs/architecture.md#suggested-delivery-plan) and implementation plan in [docs/wbs.md](docs/wbs.md)

## Getting started

### Quickstart on Linux / macOS

```bash
# 1. Bootstrap the local 3-node Kind cluster and local registry (localhost:5001)
./day-0/bootstrap.sh

# 2. Fetch Helm subchart dependencies (MinIO, PostgreSQL/pgvector, NATS JetStream)
helm repo add minio https://charts.min.io/ --force-update
helm repo add bitnami https://charts.bitnami.com/bitnami --force-update
helm repo add nats https://nats-io.github.io/k8s/helm/charts/ --force-update
helm dependency build ./charts/durag

# 3. Run fast Tier-1 local validation (Python unit tests + Helm lint/template across all profiles)
./scripts/validate.sh

# 4. Build and push the backend and Web UI container images to the local Kind registry
docker build -t localhost:5001/durag:0.6.3 .
docker push localhost:5001/durag:0.6.3
docker build -t localhost:5001/durag-ui:0.6.3 ./ui
docker push localhost:5001/durag-ui:0.6.3

# 5. Deploy durag (MinIO/Silo, PostgreSQL/pgvector, NATS, Embedding Service, Ollama LLM, Query Service, Ingestion API, Event Consumer, Web UI, Backups)
helm upgrade --install durag ./charts/durag \
  --namespace durag \
  --create-namespace \
  -f ./charts/durag/values-local.yaml \
  --wait \
  --timeout 10m

# 6. Run live in-cluster Helm verification tests (5 suites: pgvector, ingestion/parsing, hybrid search & reindex, email polling, and live Ollama RAG Q&A)
helm test durag -n durag --logs

# 7. Open the conversational Web UI locally at http://localhost:3000
kubectl port-forward -n durag svc/durag-ui 3000:3000
```

### Quickstart on Windows (PowerShell)

Run the end-to-end Kind deployment script from the repository root (compatible with Windows PowerShell 5.1 and PowerShell 7):

```powershell
# Bootstraps Kind + local registry, builds/pushes durag image, builds Helm dependencies, deploys durag, and verifies services
.\scripts\deploy-kind.ps1 -BuildImage

# Optional flags: enable ingress, skip bootstrap on existing cluster, pass SOPS secrets, or dry-run
.\scripts\deploy-kind.ps1 -WithIngress -BuildImage
.\scripts\deploy-kind.ps1 -SkipBootstrap -SecretsFile .\charts\durag\secrets.yaml
.\scripts\deploy-kind.ps1 -SkipBootstrap -DryRun
```

### Importing, searching, asking, and reindexing via CLI

```bash
# Forward the Ingestion/Search API (8000) and Query API (8001) locally
kubectl port-forward -n durag svc/durag-ingestion 8000:8000
kubectl port-forward -n durag svc/durag-query 8001:8001

# Import one or more PDF, DOCX, or XLSX files with optional tags
durag import report.pdf metrics.xlsx --tags ops,incident

# Run hybrid semantic + keyword search with optional metadata filters
durag search "why did checkout pods enter OOMKilled?" --top-k 5 --tag incident
durag search "ERR_PG_POOL_EXHAUSTED" --type docx --json

# Ask natural-language questions with grounded inline citations via local Ollama
durag ask "What was the root cause in the October incident report?" --tag incident

# Delete a document across MinIO, PostgreSQL metadata, and the vector/text index
durag delete <document_id>

# Rebuild all chunks and vector embeddings from archived MinIO originals
durag reindex --json
```

### Installing from the published OCI Helm chart

Each SemVer tag (`vX.Y.Z`) automatically publishes a packaged chart to GitHub Releases and GHCR:

```bash
helm upgrade --install durag oci://ghcr.io/cedricelie/charts/durag \
  --version 0.6.3 \
  --namespace durag \
  --create-namespace \
  -f ./charts/durag/values-local.yaml \
  --wait
```

### Documentation

1. Review the [architecture document](docs/architecture.md)
2. Review the [work breakdown structure (WBS)](docs/wbs.md)
3. Review the [parser evaluation report](docs/parser-evaluation.md)
4. Review the [Day-0 cluster setup guide](day-0/README.md)
5. Follow the [Operator How-To Guide](docs/how-to.md) for detailed manual installation, SOPS secrets, verification, and Day-2 operations
6. Weigh in on the [open decisions](#open-decisions) above

## Contributors

- [Cedric KOUEKAM](https://github.com/CedricElie)
- [Guylaine NGOUDJO](https://github.com/ngoug)

## License

See [LICENSE](LICENSE).
