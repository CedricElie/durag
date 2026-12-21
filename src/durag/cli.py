"""CLI entrypoint for durag (WBS 2.5, 2.8, 2.10, 2.11)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

from durag.config import DuragSettings
from durag.ingestion.service import IngestionResult
from durag.version import __version__


def parse_tags(raw_tags: tuple[str, ...] | list[str]) -> list[str]:
    """Flatten comma-separated and repeated --tags values into a sorted unique list."""
    tags: list[str] = []
    for item in raw_tags:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                tags.append(cleaned)
    return sorted(set(tags))


def format_result_line(result: IngestionResult) -> str:
    """Format a single per-file ingestion status line for human-readable CLI output."""
    badge = result.status.upper()
    parts = [f"[{badge:<9}] {result.filename}"]
    if result.document_id:
        parts.append(f"id={result.document_id}")
    if result.object_key:
        parts.append(f"key={result.object_key}")
    if result.content_sha256:
        parts.append(f"sha256={result.content_sha256[:12]}")
    if result.reason:
        parts.append(f"reason={result.reason}")
    return " | ".join(parts)


def format_summary(results: list[IngestionResult]) -> str:
    """Format aggregate counts across all imported files."""
    accepted = sum(1 for r in results if r.status == "accepted")
    duplicate = sum(1 for r in results if r.status == "duplicate")
    rejected = sum(1 for r in results if r.status == "rejected")
    return (
        f"Summary: {len(results)} file(s) processed "
        f"({accepted} accepted, {duplicate} duplicate, {rejected} rejected)"
    )


def import_file_via_api(
    path: Path,
    *,
    api_url: str,
    tags: list[str],
    uploaded_by: str | None = None,
    timeout: float = 60.0,
) -> IngestionResult:
    """Submit a local file to the durag Ingestion Service HTTP API."""
    import httpx

    endpoint = f"{api_url.rstrip('/')}/api/v1/ingest"
    data = path.read_bytes()
    form_data: dict[str, Any] = {"source_type": "cli_import"}
    if tags:
        form_data["tags"] = tags
    if uploaded_by:
        form_data["uploaded_by"] = uploaded_by

    with httpx.Client(timeout=timeout) as client:
        response = client.post(
            endpoint,
            files={"file": (path.name, data, "application/octet-stream")},
            data=form_data,
        )

    if response.status_code not in {200, 201, 422}:
        return IngestionResult(
            filename=path.name,
            status="rejected",
            reason=f"Ingestion API returned HTTP {response.status_code}: {response.text}",
            size_bytes=len(data),
            tags=tags,
        )

    payload = response.json()
    return IngestionResult(
        filename=payload.get("filename", path.name),
        status=payload.get("status", "rejected"),
        reason=payload.get("reason"),
        document_id=payload.get("document_id"),
        provenance_id=payload.get("provenance_id"),
        bucket=payload.get("bucket"),
        object_key=payload.get("object_key"),
        object_version=payload.get("object_version"),
        content_sha256=payload.get("content_sha256"),
        document_type=payload.get("document_type"),
        detected_mime=payload.get("detected_mime"),
        size_bytes=int(payload.get("size_bytes", len(data))),
        tags=list(payload.get("tags", tags)),
    )


def run_import_files(
    paths: list[Path],
    *,
    tags: list[str],
    submit_fn: Callable[[Path, list[str]], IngestionResult],
) -> list[IngestionResult]:
    """Process a batch of local file paths and return structured per-file results."""
    results: list[IngestionResult] = []
    for path in paths:
        if not path.exists():
            results.append(
                IngestionResult(
                    filename=path.name,
                    status="rejected",
                    reason=f"File not found: {path}",
                    tags=tags,
                )
            )
            continue
        if not path.is_file():
            results.append(
                IngestionResult(
                    filename=path.name,
                    status="rejected",
                    reason=f"Path is not a regular file: {path}",
                    tags=tags,
                )
            )
            continue
        results.append(submit_fn(path, tags))
    return results


def build_cli() -> Any:
    """Build the Click command group for durag."""
    import click

    @click.group()
    @click.version_option(version=__version__, prog_name="durag")
    def cli() -> None:
        """durag - Private, long-lived operational knowledge base."""

    @cli.command()
    def info() -> None:
        """Display environment and version information."""
        click.echo(f"durag version: {__version__}")
        click.echo("Status: Phase 6 RAG Q&A + Phase 7 Web UI ready")

    @cli.command(name="import")
    @click.argument("files", nargs=-1, required=True, type=click.Path(path_type=Path))
    @click.option(
        "--tags",
        "-t",
        multiple=True,
        help="Optional tags to attach (repeatable or comma-separated).",
    )
    @click.option(
        "--api-url",
        default=None,
        help="Ingestion Service API base URL (default: $DURAG_API_URL or http://localhost:8000).",
    )
    @click.option(
        "--direct",
        is_flag=True,
        default=False,
        help="Import directly to MinIO and PostgreSQL instead of calling the HTTP API.",
    )
    @click.option(
        "--uploaded-by",
        default=None,
        help="Optional uploader identifier recorded in provenance.",
    )
    @click.option(
        "--json",
        "as_json",
        is_flag=True,
        default=False,
        help="Output machine-readable JSON per-file status report.",
    )
    def import_cmd(
        files: tuple[Path, ...],
        tags: tuple[str, ...],
        api_url: str | None,
        direct: bool,
        uploaded_by: str | None,
        as_json: bool,
    ) -> None:
        """Import one or more PDF/DOCX/XLSX files into durag."""
        settings = DuragSettings.from_env()
        parsed_tags = parse_tags(tags)
        uploader = uploaded_by or os.environ.get("USER") or os.environ.get("USERNAME")

        if direct:
            from durag.ingestion.api import build_default_service

            service, _ = build_default_service(settings)

            def submit(path: Path, file_tags: list[str]) -> IngestionResult:
                return service.ingest_bytes(
                    filename=path.name,
                    data=path.read_bytes(),
                    source_type="cli_import",
                    tags=file_tags,
                    uploaded_by=uploader,
                )
        else:
            target_url = api_url or settings.api_url

            def submit(path: Path, file_tags: list[str]) -> IngestionResult:
                return import_file_via_api(
                    path,
                    api_url=target_url,
                    tags=file_tags,
                    uploaded_by=uploader,
                )

        results = run_import_files(list(files), tags=parsed_tags, submit_fn=submit)

        if as_json:
            click.echo(json.dumps([r.to_dict() for r in results], indent=2))
        else:
            for result in results:
                click.echo(format_result_line(result))
            click.echo(format_summary(results))

        if any(r.status == "rejected" for r in results):
            sys.exit(1)

    @cli.command(name="serve-ingestion")
    @click.option("--host", default="0.0.0.0", show_default=True)
    @click.option("--port", default=8000, type=int, show_default=True)
    def serve_ingestion(host: str, port: int) -> None:
        """Run the durag Ingestion & Search HTTP API."""
        import uvicorn

        from durag.ingestion.api import create_app

        app = create_app()
        uvicorn.run(app, host=host, port=port)

    @cli.command(name="serve-embedding")
    @click.option("--host", default="0.0.0.0", show_default=True)
    @click.option("--port", default=8002, type=int, show_default=True)
    def serve_embedding(host: str, port: int) -> None:
        """Run the durag ONNX Embedding Model HTTP Service."""
        import uvicorn

        from durag.embedding.api import create_embedding_app

        app = create_embedding_app()
        uvicorn.run(app, host=host, port=port)

    @cli.command(name="serve-query")
    @click.option("--host", default="0.0.0.0", show_default=True)
    @click.option("--port", default=8001, type=int, show_default=True)
    def serve_query(host: str, port: int) -> None:
        """Run the durag Phase 6 RAG Query & Answer Generation HTTP Service."""
        import uvicorn

        from durag.query.api import create_query_app

        app = create_query_app()
        uvicorn.run(app, host=host, port=port)

    @cli.command(name="ask")
    @click.argument("question")
    @click.option("--top-k", default=6, show_default=True, type=int)
    @click.option("--type", "doc_types", multiple=True, help="Filter by document type (pdf, docx, xlsx).")
    @click.option("--source", "source_types", multiple=True, help="Filter by source type (cli_import, manual_upload, gmail, ...).")
    @click.option("--tag", "tags", multiple=True, help="Filter by tag (repeatable or comma-separated).")
    @click.option("--no-rerank", is_flag=True, default=False, help="Disable passage reranking.")
    @click.option("--query-url", default=None, help="Query Service API base URL (default: $DURAG_QUERY_API_URL or http://localhost:8001).")
    @click.option("--direct", is_flag=True, default=False, help="Run RAG query directly against PostgreSQL + Ollama instead of calling the HTTP Query Service.")
    @click.option("--json", "as_json", is_flag=True, default=False, help="Output structured JSON answer with citations.")
    def ask_cmd(
        question: str,
        top_k: int,
        doc_types: tuple[str, ...],
        source_types: tuple[str, ...],
        tags: tuple[str, ...],
        no_rerank: bool,
        query_url: str | None,
        direct: bool,
        as_json: bool,
    ) -> None:
        """Ask a question and receive a grounded answer with citations (WBS 6.10)."""
        settings = DuragSettings.from_env()
        parsed_tags = parse_tags(tags)
        payload: dict[str, Any] = {
            "question": question,
            "top_k": top_k,
            "document_types": list(doc_types) or None,
            "source_types": list(source_types) or None,
            "tags": parsed_tags or None,
            "use_reranker": not no_rerank,
        }

        if direct:
            from durag.query.api import build_default_query_service
            from durag.storage.postgres_repo import SearchFilters

            query_service, _ = build_default_query_service(settings)
            ans = query_service.ask(
                question,
                top_k=top_k,
                filters=SearchFilters(
                    document_types=payload["document_types"],
                    source_types=payload["source_types"],
                    tags=payload["tags"],
                ),
                use_reranker=not no_rerank,
            )
            result_data = ans.to_dict()
        else:
            import httpx

            target = f"{(query_url or settings.query_api_url).rstrip('/')}/api/v1/ask"
            with httpx.Client(timeout=settings.llm_timeout_seconds + 15.0) as client:
                resp = client.post(target, json=payload)
                resp.raise_for_status()
                result_data = resp.json()

        if as_json:
            click.echo(json.dumps(result_data, indent=2))
            return

        intent = (result_data.get("query_plan") or {}).get("intent", "narrative")
        click.echo(
            f"Answer ({result_data.get('llm_backend')}/{result_data.get('llm_model')}, intent={intent}):"
        )
        click.echo(result_data.get("answer", ""))
        if result_data.get("abstained"):
            click.echo("\n[Notice: Model abstained due to insufficient/uncertain evidence.]")
        citations = result_data.get("citations") or []
        if citations:
            click.echo("\nCitations:")
            for c in citations:
                loc = []
                if c.get("page_number"):
                    loc.append(f"p.{c['page_number']}")
                if c.get("sheet_name"):
                    loc.append(f"sheet:{c['sheet_name']}")
                if c.get("section_heading"):
                    loc.append(c["section_heading"])
                if c.get("source_type"):
                    loc.append(f"via {c['source_type']}")
                loc_str = f" ({', '.join(loc)})" if loc else ""
                marker = "*" if c.get("referenced_in_answer") else " "
                click.echo(f" {marker} [{c['source_id']}] {c['original_filename']}{loc_str}")

    @cli.command(name="search")
    @click.argument("query")
    @click.option("--top-k", default=5, show_default=True, type=int)
    @click.option("--type", "doc_types", multiple=True, help="Filter by document type (pdf, docx, xlsx).")
    @click.option("--source", "source_types", multiple=True, help="Filter by source type (cli_import, manual_upload, gmail, ...).")
    @click.option("--tag", "tags", multiple=True, help="Filter by tag (repeatable or comma-separated).")
    @click.option("--api-url", default=None, help="Search API base URL.")
    @click.option("--direct", is_flag=True, default=False, help="Query PostgreSQL + embedding provider directly.")
    @click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON search hits.")
    def search_cmd(
        query: str,
        top_k: int,
        doc_types: tuple[str, ...],
        source_types: tuple[str, ...],
        tags: tuple[str, ...],
        api_url: str | None,
        direct: bool,
        as_json: bool,
    ) -> None:
        """Run hybrid semantic + keyword search across indexed documents."""
        settings = DuragSettings.from_env()
        parsed_tags = parse_tags(tags)
        payload: dict[str, Any] = {
            "query": query,
            "top_k": top_k,
            "document_types": list(doc_types) or None,
            "source_types": list(source_types) or None,
            "tags": parsed_tags or None,
        }

        if direct:
            from durag.embedding.provider import build_embedding_provider
            from durag.retrieval.hybrid import HybridRetriever
            from durag.storage.postgres_repo import PostgresMetadataRepository, SearchFilters

            repo = PostgresMetadataRepository(settings.postgres_dsn)
            embedder = build_embedding_provider(settings)
            retriever = HybridRetriever(repo=repo, embedding_provider=embedder)
            hits = retriever.search(
                query,
                top_k=top_k,
                filters=SearchFilters(
                    document_types=payload["document_types"],
                    source_types=payload["source_types"],
                    tags=payload["tags"],
                ),
            )
            result_data = {
                "query": query,
                "embedding_model": embedder.model_name,
                "count": len(hits),
                "hits": [h.to_dict() for h in hits],
            }
        else:
            import httpx

            target = f"{(api_url or settings.api_url).rstrip('/')}/api/v1/search"
            with httpx.Client(timeout=60.0) as client:
                resp = client.post(target, json=payload)
                resp.raise_for_status()
                result_data = resp.json()

        if as_json:
            click.echo(json.dumps(result_data, indent=2))
            return

        click.echo(
            f"Found {result_data['count']} hit(s) for {query!r} "
            f"(model={result_data.get('embedding_model', 'unknown')}):"
        )
        for idx, hit in enumerate(result_data["hits"], start=1):
            loc = []
            if hit.get("page_number"):
                loc.append(f"p.{hit['page_number']}")
            if hit.get("sheet_name"):
                loc.append(f"sheet={hit['sheet_name']}")
            if hit.get("section_heading"):
                loc.append(f"sec={hit['section_heading']}")
            loc_str = f" ({', '.join(loc)})" if loc else ""
            snippet = (hit["content"] or "").replace("\n", " ")[:140]
            click.echo(
                f"  {idx}. [{hit['fused_score']:.4f}] {hit['original_filename']}{loc_str} -> {snippet}"
            )

    @cli.command(name="reindex")
    @click.option("--document-id", "document_ids", multiple=True, help="Reindex specific document UUID(s).")
    @click.option("--type", "doc_types", multiple=True, help="Reindex specific document type(s) (pdf, docx, xlsx).")
    @click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON summary.")
    def reindex_cmd(
        document_ids: tuple[str, ...],
        doc_types: tuple[str, ...],
        as_json: bool,
    ) -> None:
        """Rebuild chunks and vector embeddings from archived originals in MinIO."""
        from durag.embedding.provider import build_embedding_provider
        from durag.parsing.base import build_default_registry
        from durag.retrieval.reindex import ReindexService
        from durag.storage.minio_client import MinIOObjectStore
        from durag.storage.postgres_repo import PostgresMetadataRepository

        settings = DuragSettings.from_env()
        repo = PostgresMetadataRepository(settings.postgres_dsn)
        store = MinIOObjectStore(
            endpoint=settings.minio_endpoint,
            access_key=settings.minio_access_key,
            secret_key=settings.minio_secret_key,
            secure=settings.minio_secure,
        )
        embedder = build_embedding_provider(settings)
        svc = ReindexService(
            repo=repo,
            object_store=store,
            embedding_provider=embedder,
            parser_registry=build_default_registry(pdf_backend=settings.pdf_parser_backend),
            max_chunk_chars=settings.chunk_max_chars,
            overlap_chars=settings.chunk_overlap_chars,
            min_text_length=settings.min_extracted_chars,
            min_confidence=settings.min_extraction_confidence,
        )
        summary = svc.reindex_all(
            document_ids=list(document_ids) or None,
            document_types=list(doc_types) or None,
        )

        if as_json:
            click.echo(json.dumps(summary.to_dict(), indent=2))
        else:
            click.echo(
                f"Reindex complete ({summary.embedding_model}): "
                f"{summary.indexed}/{summary.total_documents} indexed, "
                f"{summary.needs_review} needs_review, {summary.failed} failed, "
                f"{summary.total_chunks} total chunk(s)."
            )

        if summary.failed > 0:
            sys.exit(1)

    @cli.command(name="poll")
    @click.option(
        "--provider",
        "providers",
        multiple=True,
        help="Email provider to poll (gmail, microsoft_graph, imap, or all). Defaults to DURAG_POLL_PROVIDERS.",
    )
    @click.option(
        "--now",
        is_flag=True,
        default=True,
        help="Run an immediate one-shot poll tick.",
    )
    @click.option(
        "--backfill",
        is_flag=True,
        default=False,
        help="Force a full historical backfill scan instead of incremental sync.",
    )
    @click.option("--max-messages", default=None, type=int, help="Max messages per page/batch.")
    @click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON poll summary.")
    def poll_cmd(
        providers: tuple[str, ...],
        now: bool,
        backfill: bool,
        max_messages: int | None,
        as_json: bool,
    ) -> None:
        """Run an on-demand email polling sync for configured provider(s) (WBS 5.11)."""
        from durag.ingestion.api import build_default_service
        from durag.polling.worker import EmailPollingWorker, build_provider_adapter

        _ = now
        settings = DuragSettings.from_env()
        selected = list(providers) if providers else list(settings.poll_providers)
        if not selected or "all" in [p.lower() for p in selected]:
            selected = list(settings.poll_providers) or ["imap"]

        ingestion_service, repo = build_default_service(settings)
        worker = EmailPollingWorker(repo=repo, ingestion_service=ingestion_service)
        batch_size = max_messages or settings.poll_max_messages

        summaries = []
        for provider_name in selected:
            adapter = build_provider_adapter(provider_name, settings)
            summaries.append(
                worker.poll_provider(adapter, backfill=backfill, max_messages=batch_size)
            )

        if as_json:
            click.echo(json.dumps([s.to_dict() for s in summaries], indent=2))
        else:
            for s in summaries:
                click.echo(
                    f"[{s.status.upper()}] {s.provider} ({s.account_id}) mode={s.mode} | "
                    f"messages={s.messages_seen} accepted={s.attachments_accepted} "
                    f"duplicate={s.attachments_duplicate} rejected={s.attachments_rejected} "
                    f"failed={s.attachments_failed} cursor={s.cursor_value or '-'}"
                )

        if any(s.status != "ok" for s in summaries):
            sys.exit(1)

    @cli.command(name="run-poller")
    @click.option("--interval", default=None, type=int, help="Poll sleep interval in seconds.")
    @click.option("--provider", "providers", multiple=True, help="Override configured provider(s).")
    def run_poller_cmd(interval: int | None, providers: tuple[str, ...]) -> None:
        """Run the scheduled email polling worker daemon loop (WBS 5.10)."""
        from durag.polling.worker import run_poller_loop

        run_poller_loop(
            providers=list(providers) if providers else None,
            interval_seconds=interval,
        )

    @cli.command(name="delete")
    @click.argument("document_id")
    @click.option(
        "--api-url",
        default=None,
        help="Ingestion Service HTTP URL (defaults to DURAG_INGESTION_API_URL or direct MinIO/PG).",
    )
    @click.option(
        "--direct",
        is_flag=True,
        help="Delete directly via PostgreSQL + MinIO instead of calling the Ingestion API.",
    )
    @click.option("--json", "as_json", is_flag=True, help="Output structured JSON.")
    def delete_cmd(
        document_id: str,
        api_url: str | None,
        direct: bool,
        as_json: bool,
    ) -> None:
        """Delete a document from MinIO, PostgreSQL metadata, and the search index (WBS 8.1)."""
        settings = DuragSettings.from_env()
        target_api = None if direct else (api_url or settings.ingestion_api_url)

        if target_api:
            import httpx

            with httpx.Client(timeout=30.0) as client:
                resp = client.delete(
                    f"{target_api.rstrip('/')}/api/v1/documents/{document_id}"
                )
                if resp.status_code == 404:
                    click.echo(f"Document '{document_id}' not found.", err=True)
                    sys.exit(1)
                resp.raise_for_status()
                payload = resp.json()
        else:
            from durag.ingestion.api import build_default_service

            service, _ = build_default_service(settings)
            result = service.delete_document(document_id)
            if result is None:
                click.echo(f"Document '{document_id}' not found.", err=True)
                sys.exit(1)
            payload = {"deleted": True, **result.to_dict()}

        if as_json:
            click.echo(json.dumps(payload, indent=2))
        else:
            click.echo(
                f"Deleted {payload['original_filename']} ({payload['document_id']}) "
                f"— removed {payload['deleted_chunks']} chunk(s), "
                f"minio={payload['deleted_from_minio']}."
            )

    @cli.command(name="run-consumer")
    def run_consumer() -> None:
        """Run the idempotent NATS JetStream MinIO event consumer worker."""
        import asyncio

        from durag.worker.consumer import run_worker_forever

        asyncio.run(run_worker_forever())

    return cli


def main() -> None:
    """Main CLI entrypoint with graceful fallback if click is not yet installed."""
    try:
        cli = build_cli()
        cli()
    except ImportError:
        if "--version" in sys.argv or "-v" in sys.argv:
            print(f"durag {__version__}")
        else:
            print(f"durag version: {__version__}")
            print(
                "Notice: Install dependencies via 'pip install .' to enable the full CLI interface."
            )


if __name__ == "__main__":
    main()
