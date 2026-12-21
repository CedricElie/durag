# Work Breakdown Structure (WBS)

Detailed project plan for delivering durag as a usable system deployed on a local Kubernetes cluster.

Each phase produces a working, testable increment. Later phases depend on earlier ones but tasks within a phase can often run in parallel.

---

## Phase 0 — Project bootstrap, local Kubernetes environment, and Helm scaffolding ✅ *(Completed — v0.1.0)*

Set up the development environment, repository structure, local K8s cluster, and the primary Helm chart (`charts/durag`) before writing application code. All Kubernetes resources must be defined and packaged via Helm from day one.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 0.1 | Done | Provision local Kubernetes cluster (k3s, minikube, or kind) | Running cluster with `kubectl` access (`day-0/bootstrap.sh`, `day-0/bootstrap.ps1`) | — |
| 0.2 | Done | Scaffold primary `durag` Helm chart (`charts/durag`) with `Chart.yaml`, base `values.yaml`, `templates/_helpers.tpl`, `.helmignore`, and linting CI | Buildable, lintable Helm chart structure | 0.1 |
| 0.3 | Done | Set up container registry (local or private) | Local registry (`localhost:5001`) wired into Kind cluster | 0.1 |
| 0.4 | Done | Configure Helm release namespace and resource quotas in chart templates/values | `durag` namespace with `ResourceQuota` and `LimitRange` managed via Helm | 0.2 |
| 0.5 | Done | Set up Python project structure (`pyproject.toml`, linting, tests) | Buildable Python package in `src/durag/` | — |
| 0.6 | Done | Create base multi-stage `Dockerfile` for durag services | Non-root Python 3.11 image aligned with Helm `image.tag` values | 0.5 |
| 0.7 | Done | Set up Two-Tier validation strategy (Tier 1: fast local pre-flight runner `scripts/validate.sh`; Tier 2: GitHub Actions CI pipeline) | Local validation in <3s and green PR CI + SemVer release pipelines | 0.2, 0.6 |
| 0.8 | Done | Implement Kubernetes secret management using SOPS / helm-secrets (with age encryption) | Secrets workflow integrated with Helm values (`.sops.yaml`, `templates/secrets.yaml`) and documented | 0.2 |
| 0.9 | Paused | Agree data policy: retention, backup targets, encryption-at-rest, model hosting (PAUSED - deferred) | Signed-off policy document | — |

**Exit criteria:** ✅ `helm lint charts/durag` passes; base chart installs via `helm upgrade --install durag ./charts/durag --namespace durag --create-namespace`; secrets and namespace quotas are managed declaratively.

---

## Phase 1 — Storage infrastructure on Kubernetes via Helm ✅ *(Completed — v0.2.0)*

Deploy stateful backing services as Helm dependencies/subcharts under `charts/durag`.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 1.1 | Done | Add MinIO as a Helm chart dependency in `Chart.yaml` with values for persistence and single/multi-node | MinIO (`5.4.0`, `pgsty/silo` drop-in) deployed via `helm dependency build` with PVC storage (`values-local.yaml` single-node, `values-prod.yaml` multi-node) | 0.1, 0.2 |
| 1.2 | Done | Create `durag-raw-documents` bucket and bucket policy via Helm post-install hook or MinIO provisioning Job | Bucket automatically provisioned (private, versioning enabled) via `templates/minio-provision-job.yaml` | 1.1 |
| 1.3 | Done | Configure MinIO bucket notifications (`ObjectCreated`, `ObjectRemoved`) via Helm values/job | `put,delete` events on `originals/` flowing to NATS JetStream (`DURAG_DOCUMENTS`) | 1.2 |
| 1.4 | Done | Add PostgreSQL with pgvector as a Helm chart dependency (Bitnami or CloudNativePG) with PV storage | Bitnami PostgreSQL 18 (`18.12.32`) running with portable `pgvector 0.8.7` overlay and PVC storage | 0.1, 0.2 |
| 1.5 | Done | Create metadata registry schema migrations (packaged as a Helm pre-upgrade/install migration Job) | `files/migrations/001_initial_schema.sql` executed idempotently via `templates/db-migrate-job.yaml` | 1.4 |
| 1.6 | Done | Verify pgvector indexing and vector extension in PostgreSQL Helm deployment | HNSW cosine & `tsvector` GIN indexes verified in-cluster via `helm test` (`templates/tests/test-pgvector.yaml`) | 1.4, 1.5 |
| 1.7 | Done | Add durable event queue (Redis Streams or NATS) as a Helm chart dependency | NATS JetStream (`nats/nats:2.15.3`) with file-backed PVC and `templates/nats-init-job.yaml` | 0.2, 1.3 |
| 1.8 | Done | Manage MinIO and PostgreSQL service accounts and credentials via Helm-managed K8s Secrets | SOPS-compatible `durag-secrets` + least-privilege `durag-raw-documents-rw` MinIO IAM user (`durag-app`) and `durag` DB role | 1.1, 0.8 |
| 1.9 | Done | Package backup CronJobs into Helm chart templates (MinIO mirror + pg_dump to backup PVC) | Automated daily `pg_dump` + `mc mirror` CronJobs (`templates/backup-cronjobs.yaml`, `templates/backup-pvc.yaml`) | 1.1, 1.4 |

**Exit criteria:** ✅ Running `helm upgrade --install durag ./charts/durag` provisions MinIO, PostgreSQL/`pgvector`, and NATS JetStream; schema migrations and bucket/stream provisioning run via Helm hooks; backups are scheduled and verified.

---

## Phase 2 — Core ingestion service and CLI import ✅ *(Completed — v0.3.0)*

Build the shared ingestion pipeline that every document source (CLI, Web UI, polling worker) uses, packaged into the `durag` Helm chart.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 2.1 | Done | Implement ingestion service: validate file type, size, content signature | `src/durag/ingestion/validation.py` with size, extension, and PDF/DOCX/XLSX magic-byte validation | 0.5 |
| 2.2 | Done | Implement SHA-256 content hashing and deduplication check against metadata registry | `src/durag/ingestion/hashing.py` + SHA-256 deduplication and provenance linking in `service.py` | 2.1, 1.5 |
| 2.3 | Done | Implement MinIO upload: generate object key (`originals/<type>/YYYY/MM/DD/<uuid>_<safe-name>`) | `build_object_key()` + `src/durag/storage/minio_client.py` | 2.1, 1.2 |
| 2.4 | Done | Record provenance and pending metadata in PostgreSQL on upload | `src/durag/storage/postgres_repo.py` creates `pending` document + provenance row before MinIO write completes | 2.3, 1.5 |
| 2.5 | Done | Implement CLI import command (`durag import <file> [--tags ...]`) | `src/durag/cli.py` (`durag import` via HTTP API or `--direct`, plus `serve-ingestion` and `run-consumer`) | 2.1–2.4 |
| 2.6 | Done | Implement event consumer: listen to MinIO object events from the durable queue | `src/durag/worker/consumer.py` durable NATS JetStream pull subscriber with explicit ack/nak | 1.7 |
| 2.7 | Done | Make event consumer idempotent: check object existence/version, deduplicate event IDs | Atomic `ingestion_events` deduplication + `stat_object` existence/version check + `ObjectRemoved` tombstoning | 2.6, 1.5 |
| 2.8 | Done | Implement per-file status reporting (accepted, duplicate, rejected, reason) | Structured `IngestionResult` rendered per-file with summary counts and `--json` mode in CLI | 2.5 |
| 2.9 | Done | Write integration tests: import → MinIO → event → metadata row | 17 unit tests (`tests/test_validation.py`, `tests/test_ingestion_pipeline.py`) + live K8s E2E `helm test` (`templates/tests/test-ingestion-e2e.yaml`) | 2.1–2.7 |
| 2.10 | Done | Package Ingestion Service into Helm chart (`templates/ingestion-deployment.yaml`, `service.yaml`) | FastAPI service (`src/durag/ingestion/api.py`) packaged in `ingestion-deployment.yaml` and `ingestion-service.yaml` | 2.9, 0.2, 0.6 |
| 2.11 | Done | Package Event Consumer Worker into Helm chart (`templates/event-consumer-deployment.yaml`) | Worker Deployment (`event-consumer-deployment.yaml`) with liveness/readiness heartbeat probes | 2.10, 0.2 |

**Exit criteria:** ✅ `durag import report.pdf` stores the original in MinIO, creates a metadata record, and the Helm-deployed event worker picks up the NATS JetStream event and transitions document status.

---

## Phase 3 — Document parsing and chunking ✅ *(Completed — v0.4.0)*

Extract structured content from documents and partition into searchable chunks, managed within the Helm-packaged worker environment.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 3.1 | Done | Evaluate Docling vs. Unstructured vs. LlamaParse against representative test documents | Comparison report with quality scores ([docs/parser-evaluation.md](parser-evaluation.md)) | 0.9 |
| 3.2 | Done | Implement parser interface (abstract adapter pattern) | Swappable `DocumentParser` & `ParserRegistry` in `src/durag/parsing/base.py` | 0.5 |
| 3.3 | Done | Implement chosen parser adapter (PDF native default + pluggable Docling adapter) | `src/durag/parsing/pdf_parser.py` (`pdfplumber`/`pypdf`) + `docling_parser.py` (`DURAG_PDF_PARSER=docling`) | 3.1, 3.2 |
| 3.4 | Done | Implement parser adapter for DOCX | `src/durag/parsing/docx_parser.py` (`python-docx` preserving heading hierarchy & tables) | 3.2 |
| 3.5 | Done | Implement parser adapter for XLSX | `src/durag/parsing/xlsx_parser.py` (`openpyxl` read-only/data-only per-sheet tables with headers & row ranges) | 3.2 |
| 3.6 | Done | Implement quality gate: detect empty, encrypted, or low-confidence extraction | `src/durag/parsing/quality.py` flagging low-quality/encrypted/scanned docs as `needs_review` | 3.3–3.5 |
| 3.7 | Done | Implement structure-aware chunking with overlap and metadata attachment | `src/durag/parsing/chunker.py` attaching `document_id`, page/sheet/section, provenance, and `parser_version` | 3.3–3.5 |
| 3.8 | Done | Wire parser + chunker into the event consumer worker | `consumer.py` downloads from MinIO → parses → quality gates → chunks → persists to `document_chunks` (`002_add_parsed_status.sql`) | 2.6, 3.7 |
| 3.9 | Done | Configure parser runtime dependencies / sidecar in worker Helm template and values | `parser.*` settings in `values.yaml`/`configmap.yaml` + optional `parser-cache-pvc.yaml` for Docling models | 3.3, 0.2, 0.6 |
| 3.10 | Done | Write parser quality tests against the evaluation corpus | Corpus quality unit tests (`tests/test_parsing_quality.py`, 23 tests) + live K8s DOCX/XLSX/empty-PDF E2E `helm test` | 3.8 |

**Exit criteria:** ✅ Importing a PDF/DOCX/XLSX produces metadata-rich chunks stored in `document_chunks`; low-quality/empty/encrypted documents are flagged `needs_review`; worker runs seamlessly via Helm release.

---

## Phase 4 — Search index and hybrid retrieval ✅ *(Completed — v0.5.0)*

Build the searchable index that powers the read path, packaged and configured via Helm.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 4.1 | Done | Choose and pin embedding model (e.g., `sentence-transformers` or Ollama embeddings) | Pinned multilingual `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (384-dim ONNX via `fastembed`, upgraded in `v0.6.2`) recorded in `config.py` and `values.yaml` | 0.9 |
| 4.2 | Done | Implement embedding generation for chunks | Swappable `EmbeddingProvider` (`FastEmbedProvider`, `HttpEmbeddingProvider`, `OllamaEmbeddingProvider`, `HashEmbeddingProvider`) in `src/durag/embedding/provider.py` | 4.1, 3.7 |
| 4.3 | Done | Store embeddings in pgvector (or Qdrant) with chunk metadata as payload | 384-dim vectors & `embedding_model` persisted in `document_chunks` with HNSW cosine index (`postgres_repo.py`) | 4.2, 1.6 |
| 4.4 | Done | Implement BM25 / sparse keyword index (pg `tsvector` or Qdrant sparse vectors) | PostgreSQL `tsvector` GIN index + `websearch_to_tsquery` / `ts_rank_cd` keyword search (`search_sparse`) | 3.7, 1.4 or 1.6 |
| 4.5 | Done | Implement hybrid retrieval: combine dense + sparse scores | Weighted Reciprocal Rank Fusion (`HybridRetriever`, `fuse_ranked_results`) in `src/durag/retrieval/hybrid.py` + `POST /api/v1/search` + `durag search` | 4.3, 4.4 |
| 4.6 | Done | Add metadata filters (date range, document type, source, project/tags) | `SearchFilters` (`document_types`, `source_types`, `tags`, `date_from`, `date_to`) enforced across dense & sparse SQL queries | 4.5 |
| 4.7 | Done | Wire embedding + indexing into the event consumer (parse → chunk → embed → index) | `consumer.py` embeds chunks via `durag-embedding` and transitions documents to `indexed` | 4.3, 3.8 |
| 4.8 | Done | Implement index rebuild command (`durag reindex`) from archived originals | `src/durag/retrieval/reindex.py` + `durag reindex` rebuilding chunks & vectors from MinIO originals without data loss | 4.7, 2.3 |
| 4.9 | Done | Package embedding model service into Helm chart (`templates/embedding-deployment.yaml` or Ollama subchart) | `embedding-deployment.yaml`, `embedding-service.yaml`, `embedding-cache-pvc.yaml` with CPU/GPU node affinity values | 4.1, 0.2, 0.6 |
| 4.10 | Done | Write retrieval quality tests: known queries → expected documents in top-k | `tests/test_hybrid_retrieval.py` (Recall@1 = 100%, filter & reindex checks) + live K8s `templates/tests/test-hybrid-search-e2e.yaml` | 4.5 |

**Exit criteria:** ✅ Imported documents are automatically embedded and indexed; hybrid search returns relevant passages for test queries in the Helm-deployed stack, and `durag reindex` rebuilds the index cleanly from MinIO originals.

---

## Phase 5 — Email polling worker ✅ *(Completed — v0.6.0, disabled by default via `pollingWorker.enabled: false`)*

Implement the scheduled email ingestion service, packaged as a configurable Helm template.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 5.1 | Done | Implement provider adapter interface | `EmailProviderAdapter`, `EmailMessage`, `EmailAttachment` in `src/durag/polling/base.py` | 0.5 |
| 5.2 | Done | Implement Gmail adapter (`google-api-python-client`, `gmail.readonly`, label filter) | `src/durag/polling/gmail_adapter.py` | 5.1 |
| 5.3 | Done | Implement Microsoft Graph adapter (`msal` + `httpx`, `Mail.Read`, folder/category filter) | `src/durag/polling/graph_adapter.py` | 5.1 |
| 5.4 | Done | Implement generic IMAP adapter (`imaplib` + `email`, folder + SEARCH filter) | `src/durag/polling/imap_adapter.py` | 5.1 |
| 5.5 | Done | Implement checkpoint persistence (historyId / deltaLink / IMAP UID) in PostgreSQL | `SyncCheckpoint` CRUD in `src/durag/storage/postgres_repo.py` | 5.2–5.4, 1.5 |
| 5.6 | Done | Implement historical backfill mode (full scan, then switch to incremental) | Backfill → incremental cursor transition in `src/durag/polling/worker.py` | 5.5 |
| 5.7 | Done | Wire attachment downloads into the shared ingestion pipeline (validate → hash → MinIO → event) | `EmailPollingWorker` feeds `IngestionService` | 5.2–5.4, 2.1–2.4 |
| 5.8 | Done | Record email provenance (provider, message_id, subject, sender, received_date, filename) | Email provenance fields persisted via `service.py` / `postgres_repo.py` | 5.7 |
| 5.9 | Done | Handle throttling, pagination, transient failures, and non-fatal per-attachment errors | `src/durag/polling/retry.py` backoff + per-attachment isolation | 5.7 |
| 5.10 | Done | Implement configurable schedule (cron expression or sleep interval) | CronJob schedule / Deployment interval in `values.yaml` & `durag run-poller` | 5.7 |
| 5.11 | Done | Implement on-demand CLI trigger (`durag poll --provider gmail --now`) | `durag poll` in `src/durag/cli.py` + `GET /api/v1/polling/status` | 5.10 |
| 5.12 | Done | Manage OAuth credentials and email secrets in Helm templates (`templates/secrets.yaml` or external-secrets) | Email credentials wired into `templates/secrets.yaml`, `secrets.example.yaml`, `.sops.yaml` | 0.8 |
| 5.13 | Done | Package polling worker into Helm chart (`templates/polling-worker.yaml`, toggleable as CronJob or Deployment) | `charts/durag/templates/polling-worker.yaml` (off by default) | 5.10, 0.2, 0.6 |
| 5.14 | Done | Write integration tests against a test mailbox with known attachments | `tests/test_email_polling.py` + live K8s `templates/tests/test-polling-e2e.yaml` | 5.7 |

**Exit criteria:** ✅ The polling worker can be enabled via Helm values, syncs labeled email attachments incrementally with checkpoints, and indexes attachments with full email provenance.

---

## Phase 6 — RAG query layer and answer generation ✅ *(Completed — v0.6.0)*

Build the read path: question → retrieval → LLM → cited answer, packaged as Helm services.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 6.1 | Done | Integrate Ollama into the Helm chart with configurable model-pulling initContainer | `templates/ollama-deployment.yaml`, `ollama-service.yaml`, `ollama-pvc.yaml` (`qwen2.5:3b` local & prod) | 0.1, 0.2 |
| 6.2 | Done | Implement query router: classify question type (narrative vs. structured/spreadsheet vs. summary) | `QueryRouter` & `QueryPlan` in `src/durag/query/router.py` | 4.5 |
| 6.3 | Done | Implement retrieval pipeline: query → hybrid search → candidate passages | `RAGQueryService` in `src/durag/query/service.py` with `±1` neighbor chunk expansion (`v0.6.2`), smart follow-up detection, KB-aware typo correction, & folder-aware catalog listing (`v0.6.3`) | 4.5, 6.2 |
| 6.4 | Done | Implement calibrated chunk accuracy rating & ONNX cross-encoder reranker (≥ 50% primary threshold) | `HttpCrossEncoderReranker` (`Xenova/ms-marco-MiniLM-L-6-v2` at `POST /v1/rerank`) + `LexicalOverlapReranker` fallback (`src/durag/query/reranker.py`, `v0.6.2`) | 6.3 |
| 6.5 | Done | Implement answer synthesis: bounded excerpts + question → Ollama (or OpenAI API) | `OllamaLLM`, `OpenAILLM`, `ExtractiveFallbackLLM` in `src/durag/query/llm.py` with sharp Markdown/table prompts (`v0.6.2`) | 6.1, 6.3 |
| 6.6 | Done | Implement citation generation: stable source IDs resolved to filename, page, provenance (used-only) | `AnswerCitation` with `accuracy_score`, unused chunk/file stripping & sequential renumbering (`v0.6.1`) | 6.5, 1.5 |
| 6.7 | Done | Implement uncertainty handling: best-effort highest-score replies + `< 40%` very-low certainty label | Replies with highest-scoring chunk(s) when below 50%, flags `low_certainty` (`< 40%`), & renders `Certainty level: very low` badge in UI (`v0.6.2`) | 6.5 |
| 6.8 | Done | Implement hierarchical summarization for long documents | `summarize_document()` + `POST /api/v1/summarize/{document_id}` | 6.5 |
| 6.9 | Done | Add optional OpenAI API backend (configurable via Helm values, explicit data-sharing approval required) | `OpenAILLM` guarded by `DURAG_ALLOW_EXTERNAL_LLM=true` | 6.5, 0.8 |
| 6.10 | Done | Implement CLI query command (`durag ask "question" [--filters ...]`) | `durag ask` & `durag serve-query` in `src/durag/cli.py` | 6.5, 6.6 |
| 6.11 | Done | Implement prompt-injection defenses: context size limits, input sanitization | `src/durag/query/safety.py` + degenerate tag-only output guard | 6.5 |
| 6.12 | Done | Package Query Service into Helm chart (`templates/query-deployment.yaml`, `query-service.yaml`) | FastAPI Query Service (`src/durag/query/api.py`) packaged in Helm | 6.10, 0.2, 0.6 |
| 6.13 | Done | Write answer quality tests: known questions → expected citations, abstention on unknowns | `tests/test_query_pipeline.py` + live K8s `templates/tests/test-query-e2e.yaml` | 6.10 |

**Exit criteria:** ✅ `durag ask` and `POST /api/v1/ask` return natural-language grounded answers citing the exact document, page/sheet, and source via the Helm-managed Ollama + Query stack, and abstain when evidence is missing.

---

## Phase 7 — Web UI ✅ *(Completed — v0.6.0, 7.8 deferred while email polling is paused)*

Build the user-facing interface for document upload, folders, and conversational question answering, packaged into the `durag` Helm chart.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 7.1 | Done | Choose frontend framework and set up project (Vite + React + TypeScript) | Clean white conversational SPA in `ui/` | — |
| 7.2 | Done | Implement drag-and-drop / file-selection upload UI | Drag-and-drop on Upload page and directly inside Chat composer (`ui/src/App.tsx`) | 2.10, 7.1 |
| 7.3 | Done | Show per-file upload status (accepted, duplicate, indexing, needs review, rejected) | Live polling toast strip & queue with real-time status badges | 7.2, 2.8 |
| 7.4 | Done | Implement conversational question/answer interface with persistent sessions | Multi-turn chat with Markdown/GFM tables & `< 40%` certainty badges (`v0.6.2`), persisted in PostgreSQL (`003_add_chat_sessions.sql`), sidebar history, rename/delete | 6.12, 7.1 |
| 7.5 | Done | Render citations as clickable links resolved to filename, page/sheet, source, and date | Inline `[S#]` citation pills + expandable Sources tray opening highlighted Chunk Inspector | 7.4 |
| 7.6 | Done | Add metadata & folder filter controls (folder, document type, tags, excerpt count) | Chat Filters bar, Hybrid Search filters, and folder-scoped retrieval (`004_add_folders.sql`) | 7.4, 4.6 |
| 7.7 | Done | Implement document browser with Knowledge Base folders, status, provenance & summaries | Folder CRUD, drag-to-move, inline folder selector, permanent Delete + duplicate Replace (`v0.6.3`), Chunk Inspector, & Summarize modal | 1.5, 7.1 |
| 7.8 | Deferred | Implement polling worker status dashboard (last run, documents processed, errors) | Deferred while email polling is on halt (`GET /api/v1/polling/status` backend ready) | 5.13, 7.1 |
| 7.9 | Done | Build and containerize frontend | Multi-stage `ui/Dockerfile` (Node 20 → unprivileged NGINX reverse proxy) | 7.1–7.7 |
| 7.10 | Done | Package Web UI into Helm chart (`templates/ui-deployment.yaml`, `ui-service.yaml`, `ingress.yaml`) | `ui-deployment.yaml`, `ui-service.yaml`, `ingress.yaml` in `charts/durag` | 7.9, 0.2, 0.6 |

**Exit criteria:** ✅ A user can open the white conversational UI deployed via Helm, create folders, upload documents, wait for live indexing, chat with multi-turn memory, review saved sessions, and click verified citations.

---

## Phase 8 — Production hardening and operations *(In progress — 8.1 completed; v1.0.0 GA shipped with Phases 0–7 + 8.1)*

Make the system reliable, secure, and maintainable for long-term use through Helm chart configurations and Day-2 operations.

| ID | Status | Task | Deliverable | Depends on |
|---|---|---|---|---|
| 8.1 | Done | Implement deletion operation (remove indexed chunks, extracted content, and original per retention policy) | `DELETE /api/v1/documents/{id}`, `durag delete`, MinIO + PG cascade delete, & UI Delete/Replace (`v0.6.3`) | 2.10, 4.7 |
| 8.2 | Pending | Package bucket reconciliation into Helm chart templates (`templates/reconciliation-cronjob.yaml`) | Automated cron job detecting inventory drift | 1.5, 1.2, 0.2 |
| 8.3 | Pending | Add structured logging (JSON) across all services | Logs queryable; no secrets or document content logged | All services |
| 8.4 | Pending | Integrate Prometheus & Grafana monitoring via Helm (`ServiceMonitor` templates and subchart values) | Helm values enable dashboards for ingestion, queue depth, retrieval latency | 0.2 |
| 8.5 | Pending | Standardize health checks, readiness, and liveness probes across all Helm deployment templates | K8s automatically restarts unhealthy pods | All deployments |
| 8.6 | Pending | Implement backup restoration test (MinIO + PostgreSQL) as a runbook and automated test | Documented and tested restore procedure | 1.9 |
| 8.7 | Pending | Package NetworkPolicies and PodDisruptionBudgets in Helm chart (`templates/networkpolicies.yaml`) | In-cluster traffic isolated; pod availability safeguarded | 0.2 |
| 8.8 | Pending | Parameterize all CPU/memory requests and limits across `values.yaml` and `values-prod.yaml` | Workloads resource-bounded and predictable | All deployments |
| 8.9 | Pending | Implement dead-letter handling for failed events | Failed events visible and retryable | 1.7, 2.6 |
| 8.10 | Pending | Run end-to-end evaluation: extraction coverage, retrieval relevance, citation correctness, latency | Quality report against representative corpus | 3.10, 4.10, 6.13 |
| 8.11 | Pending | Write operational runbook for Helm lifecycle: install, values profiles, upgrades, rollback, secret rotation | Runbook in `docs/` covering `helm upgrade`, `helm rollback`, and chart versioning | All |

**Exit criteria:** The complete system is deployed and upgraded solely via `helm upgrade --install`, handles pod restarts and retries gracefully, and has working monitoring and backup restoration.

---

## Phase summary

```mermaid
gantt
	title durag delivery phases
	dateFormat YYYY-MM-DD
	axisFormat %b

	section Foundation
	Phase 0 - Bootstrap & Helm / K8s   :p0, 2026-10-21, 10d
	Phase 1 - Storage via Helm         :p1, after p0, 12d

	section Core pipeline
	Phase 2 - Ingestion service & CLI   :p2, after p1, 14d
	Phase 3 - Parsing & chunking        :p3, after p2, 14d
	Phase 4 - Search index & retrieval  :p4, after p3, 12d

	section Email & query
	Phase 5 - Email polling worker      :p5, after p2, 14d
	Phase 6 - RAG query & answers       :p6, after p4, 14d

	section Interface & ops
	Phase 7 - Web UI                    :p7, after p6, 14d
	Phase 8 - Production hardening      :p8, after p6, 12d
```

> **Note:** Phase 5 (polling worker) can run in parallel with Phases 3–4 since it feeds into the same ingestion pipeline. Phase 7 (Web UI) and Phase 8 (hardening) can also overlap.

---

## Helm chart architecture and packaging

All Kubernetes workloads and infrastructure are packaged and managed through a single primary Helm chart: `charts/durag`.

```
charts/durag/
├── Chart.yaml                       # Chart metadata, versioning, subchart dependencies
├── Chart.lock                       # Pinned subchart dependency lockfile (minio, postgresql, nats)
├── values.yaml                      # Base default values and component toggle flags
├── values-local.yaml                # Local Kind overrides (storage/compute nodeSelectors, single-node MinIO)
├── values-prod.yaml                 # Production overrides (multi-node distributed MinIO, HA replicas, larger PVCs)
├── secrets.example.yaml             # Example SOPS-compatible secrets file
├── files/
│   └── migrations/
│       ├── 001_initial_schema.sql   # PostgreSQL metadata registry schema & pgvector HNSW/tsvector indexes
│       ├── 002_add_parsed_status.sql # Adds 'parsed' lifecycle status between 'processing' and 'indexed'
│       ├── 003_add_chat_sessions.sql # Persistent conversational chat sessions and message history
│       └── 004_add_folders.sql      # Knowledge Base folders and documents.folder_id organization
├── templates/
│   ├── _helpers.tpl                 # Standard labels, naming helpers, and secret resolution helpers
│   ├── serviceaccount.yaml          # Dedicated durag ServiceAccount
│   ├── resourcequota.yaml           # Namespace ResourceQuota definitions
│   ├── limitrange.yaml              # Namespace container LimitRange defaults
│   ├── secrets.yaml                 # Helm-managed SOPS-compatible Secret (durag-secrets)
│   ├── configmap.yaml               # Shared cluster configuration (MinIO, PostgreSQL, NATS, Parser, Embedding, LLM)
│   ├── db-migrations-configmap.yaml # Bundles files/migrations/*.sql for the migration Job
│   ├── db-migrate-job.yaml          # Helm hook (weight 0): idempotent PostgreSQL schema migrations
│   ├── nats-init-job.yaml           # Helm hook (weight 1): durable NATS JetStream stream setup
│   ├── minio-provision-job.yaml     # Helm hook (weight 2): bucket, versioning, IAM, and notifications
│   ├── ingestion-deployment.yaml    # Ingestion & Folder/Search FastAPI Deployment (Phase 2/4/7)
│   ├── ingestion-service.yaml       # Ingestion ClusterIP Service (port 8000)
│   ├── event-consumer-deployment.yaml # Idempotent NATS JetStream Event Consumer & Parser/Embedder Worker (Phases 2–4)
│   ├── embedding-deployment.yaml    # Dedicated ONNX Embedding Model Deployment (Phase 4.9)
│   ├── embedding-service.yaml       # Embedding ClusterIP Service (port 8002, Phase 4.9)
│   ├── embedding-cache-pvc.yaml     # Optional PVC for ONNX embedding model cache (Phase 4.9)
│   ├── parser-cache-pvc.yaml        # Optional PVC for Docling ML model cache (Phase 3.9)
│   ├── polling-worker.yaml          # Optional Email Polling CronJob/Deployment (Phase 5, disabled by default)
│   ├── ollama-pvc.yaml              # PVC for cached Ollama models (Phase 6.1)
│   ├── ollama-deployment.yaml       # Local Ollama Deployment with pull-model initContainer (Phase 6.1)
│   ├── ollama-service.yaml          # Ollama ClusterIP Service (port 11434, Phase 6.1)
│   ├── query-deployment.yaml        # RAG Query, Chat Sessions & Summarization Deployment (Phase 6.12)
│   ├── query-service.yaml           # Query ClusterIP Service (port 8001, Phase 6.12)
│   ├── ui-deployment.yaml           # Conversational Web UI NGINX Deployment (Phase 7.10)
│   ├── ui-service.yaml              # Web UI ClusterIP Service (port 3000, Phase 7.10)
│   ├── ingress.yaml                 # Optional Ingress routing UI, Query, and Ingestion APIs (Phase 7.10)
│   ├── backup-pvc.yaml              # Backup PVC + one-time WaitForFirstConsumer init Job (Phase 1)
│   ├── backup-cronjobs.yaml         # Daily PostgreSQL pg_dump & MinIO mc mirror CronJobs (Phase 1)
│   ├── tests/
│   │   ├── test-pgvector.yaml       # Helm test: pgvector HNSW + tsvector hybrid query verification
│   │   ├── test-ingestion-e2e.yaml  # Helm test: durag import -> MinIO -> NATS -> parse -> quality gate -> PG E2E
│   │   ├── test-hybrid-search-e2e.yaml # Helm test: ONNX embedding, semantic+keyword hybrid search, filters & reindex E2E
│   │   ├── test-polling-e2e.yaml    # Helm test: IMAP polling -> provenance -> checkpoint E2E
│   │   └── test-query-e2e.yaml      # Helm test: live Ollama `durag ask`, cited answer & abstention E2E
│   └── ... (Phase 8 templates: networkpolicies, servicemonitors, reconciliation-cronjob)
```

### Dependency management (`Chart.yaml`)

Third-party backing services are managed as Helm subcharts/dependencies in `Chart.yaml` and locked in `Chart.lock`:
- **MinIO (`5.4.0`):** `https://charts.min.io/` (`minio`, configured with `pgsty/silo` & `pgsty/mc` drop-in images, PVCs, and NATS JetStream bucket notifications)
- **PostgreSQL / pgvector (`18.12.32`):** `https://charts.bitnami.com/bitnami` (`postgresql`, PostgreSQL 18 with portable `pgvector 0.8.7` overlay and PVC storage)
- **Event Queue (`2.15.3`):** `https://nats-io.github.io/k8s/helm/charts/` (`nats`, JetStream enabled with file-backed PVC)
- **Ollama (Phase 6, planned):** `ollama/ollama` (optional local inference engine with PVC model cache)
- **Monitoring (Phase 8, planned):** `prometheus-community/kube-prometheus-stack`

### Packaging & deployment commands

```bash
# Add chart repositories and download locked subchart dependencies
helm repo add minio https://charts.min.io/ --force-update
helm repo add bitnami https://charts.bitnami.com/bitnami --force-update
helm repo add nats https://nats-io.github.io/k8s/helm/charts/ --force-update
helm dependency build ./charts/durag

# Lint chart syntax and template validity across all profiles
helm lint ./charts/durag
helm lint ./charts/durag -f ./charts/durag/values-local.yaml
helm lint ./charts/durag -f ./charts/durag/values-prod.yaml

# Dry-run template generation
helm template durag ./charts/durag -f ./charts/durag/values-local.yaml --debug

# Install or upgrade on local Kubernetes (k3s / kind / minikube)
helm upgrade --install durag ./charts/durag \
  --namespace durag \
  --create-namespace \
  -f ./charts/durag/values-local.yaml \
  --wait

# Run live Helm verification tests (pgvector + E2E ingestion)
helm test durag -n durag --logs

# Package locally or install published OCI release (GHCR)
helm package ./charts/durag --destination ./dist/
helm upgrade --install durag oci://ghcr.io/cedricelie/charts/durag --version 1.0.0 -n durag -f ./charts/durag/values-local.yaml
```

---

## Kubernetes resource map (Helm packaged)

Summary of all workloads deployed to the `durag` namespace, mapped directly to their Helm packaging source.

| Resource | K8s kind | Helm Packaging Source | Phase | Notes |
|---|---|---|---|---|
| MinIO | StatefulSet / Service | Dependency: `minio/minio` | 1 | PVC-backed; bucket notifications enabled |
| PostgreSQL | StatefulSet / Service | Dependency: `bitnami/postgresql` | 1 | pgvector extension enabled; PVC-backed |
| Event queue | StatefulSet or Deployment | Dependency: `bitnami/redis` (or NATS) | 1 | Durable stream for MinIO bucket events |
| Ingestion service | Deployment + Service | `charts/durag/templates/ingestion-*.yaml` | 2 | Shared API for CLI, Web UI, and polling worker |
| Event consumer worker | Deployment | `charts/durag/templates/consumer-deployment.yaml` | 2 | Processes MinIO events → parse → chunk → index |
| Embedding model | Deployment + Service | `charts/durag/templates/embedding-*.yaml` (or Ollama subchart) | 4 | CPU / GPU node affinity via `values.yaml` |
| Polling worker | CronJob or Deployment | `charts/durag/templates/polling-worker.yaml` | 5 | Scheduled email ingestion, toggled via values |
| Query service | Deployment + Service | `charts/durag/templates/query-*.yaml` | 6 | REST/gRPC API for grounded Q&A |
| Ollama (LLM engine) | Deployment + Service | Dependency: `ollama/ollama` | 6 | Local model serving with PVC model cache |
| Web UI | Deployment + Service | `charts/durag/templates/ui-*.yaml` | 7 | Ingress or NodePort for browser access |
| Ingress | Ingress | `charts/durag/templates/ingress.yaml` | 7 | Single entrypoint routing to UI and Ingestion API |
| Backup jobs | CronJob | `charts/durag/templates/backup-cronjobs.yaml` | 1, 8 | MinIO + PostgreSQL backups to local/remote PV |
| Reconciliation job | CronJob | `charts/durag/templates/reconciliation-cronjob.yaml` | 8 | Periodic MinIO inventory ↔ metadata audit |
| Network isolation | NetworkPolicy | `charts/durag/templates/networkpolicies.yaml` | 8 | Intra-namespace zero-trust network boundaries |
| Monitoring | ServiceMonitor | `charts/durag/templates/servicemonitors.yaml` | 8 | Prometheus metrics scraping and alerting |

---

## Contributors

- [Cedric KOUEKAM](https://github.com/CedricElie)
- [Guylaine NGOUDJO](https://github.com/ngoug)

