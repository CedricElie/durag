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
        click.echo("Status: Phase 2 core ingestion service & CLI import ready")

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
        """Run the durag Ingestion Service HTTP API."""
        import uvicorn

        from durag.ingestion.api import create_app

        app = create_app()
        uvicorn.run(app, host=host, port=port)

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
