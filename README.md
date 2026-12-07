# durag

**durag** is a private, long-lived, knowledge base for operational documents. It collects supported PDF, Word, and Excel documents from email attachments and manual uploads, preserves their provenance, and makes them searchable for cited answers and summaries.

> **Status:** In active development — **Phase 0** (Kind bootstrap, Helm scaffolding, CI/validation, SOPS), **Phase 1** (MinIO, PostgreSQL/`pgvector`, NATS JetStream, schema migrations, backups), **Phase 2** (core ingestion service, `durag import` CLI, idempotent NATS event consumer), **Phase 3** (PDF/DOCX/XLSX parsers, pluggable Docling adapter, quality gate, structure-aware chunking), and **Phase 4** (pinned `all-MiniLM-L6-v2` ONNX embedding service, `pgvector` + `tsvector` RRF hybrid search, metadata filters, and `durag reindex`) are complete. Next up: **Phase 5** (email polling worker) or **Phase 6** (RAG query layer & answer generation). Do not commit plaintext credentials or private documents to this repository.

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
| Embeddings | `sentence-transformers/all-MiniLM-L6-v2` (384-dim ONNX via `fastembed`, Helm-deployed `durag-embedding` service) |
| Event queue | NATS JetStream (file-backed PVC, Helm subchart) |
| Ingestion, Search & CLI | FastAPI + Uvicorn + Click (`durag import`, `durag search`, `durag reindex`, `durag serve-ingestion`, `durag serve-embedding`, `durag run-consumer`) |
| Email ingestion | `google-api-python-client` (Gmail), `msal` + `requests` (Microsoft Graph), `imaplib` (generic IMAP) |
| Parsing | Native local (`pdfplumber`/`pypdf`, `python-docx`, `openpyxl`) + pluggable `Docling` PDF adapter ([evaluation](docs/parser-evaluation.md)) |
| LLM | Ollama (local default) / OpenAI API (optional) |
| Orchestration | LlamaIndex (optional) |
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

# 4. Build and push the durag container image to the local Kind registry
docker build -t localhost:5001/durag:0.5.0 .
docker push localhost:5001/durag:0.5.0

# 5. Deploy durag (MinIO, PostgreSQL/pgvector, NATS, Embedding Service, Ingestion/Search API, Event Consumer, Backups)
helm upgrade --install durag ./charts/durag \
  --namespace durag \
  --create-namespace \
  -f ./charts/durag/values-local.yaml \
  --wait

# 6. Run live in-cluster Helm verification tests (pgvector HNSW, ingestion/parsing E2E, hybrid search & reindex E2E)
helm test durag -n durag --logs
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

### Importing, searching, and reindexing via CLI

```bash
# Forward the Ingestion & Search API port locally
kubectl port-forward -n durag svc/durag-ingestion 8000:8000

# Import one or more PDF, DOCX, or XLSX files with optional tags
durag import report.pdf metrics.xlsx --tags ops,incident

# Run hybrid semantic + keyword search with optional metadata filters
durag search "why did checkout pods enter OOMKilled?" --top-k 5 --tag incident
durag search "ERR_PG_POOL_EXHAUSTED" --type docx --json

# Rebuild all chunks and vector embeddings from archived MinIO originals
durag reindex --json
```

### Installing from the published OCI Helm chart

Each SemVer tag (`vX.Y.Z`) automatically publishes a packaged chart to GitHub Releases and GHCR:

```bash
helm upgrade --install durag oci://ghcr.io/cedricelie/charts/durag \
  --version 0.5.0 \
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
