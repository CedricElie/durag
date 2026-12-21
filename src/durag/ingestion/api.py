"""FastAPI Ingestion Service HTTP API (WBS 2.1-2.4, 2.8, 2.10)."""

from dataclasses import asdict
from datetime import datetime
from typing import Any, List, Optional, Tuple

from durag.config import DuragSettings
from durag.embedding.provider import EmbeddingProvider, build_embedding_provider
from durag.ingestion.service import IngestionService
from durag.retrieval.hybrid import HybridRetriever
from durag.storage.minio_client import MinIOObjectStore
from durag.storage.postgres_repo import (
    MetadataRepository,
    PostgresMetadataRepository,
    SearchFilters,
)
from durag.version import __version__


def _parse_tags(raw_tags: Optional[List[str]]) -> List[str]:
    tags: List[str] = []
    for item in raw_tags or []:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                tags.append(cleaned)
    return sorted(set(tags))


def build_default_service(
    settings: Optional[DuragSettings] = None,
) -> Tuple[IngestionService, PostgresMetadataRepository]:
    """Instantiate production MinIO + PostgreSQL adapters from environment settings."""
    cfg = settings or DuragSettings.from_env()
    repo = PostgresMetadataRepository(cfg.postgres_dsn)
    store = MinIOObjectStore(
        endpoint=cfg.minio_endpoint,
        access_key=cfg.minio_access_key,
        secret_key=cfg.minio_secret_key,
        secure=cfg.minio_secure,
    )
    service = IngestionService(
        repo=repo,
        object_store=store,
        bucket=cfg.minio_bucket,
        max_file_size_bytes=cfg.max_file_size_bytes,
    )
    return service, repo


def create_app(
    *,
    service: Optional[IngestionService] = None,
    repo: Optional[MetadataRepository] = None,
    embedding_provider: Optional[EmbeddingProvider] = None,
    settings: Optional[DuragSettings] = None,
) -> Any:
    """Create the FastAPI application for the durag Ingestion & Search Service."""
    from fastapi import FastAPI, File, Form, HTTPException, UploadFile
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse
    from pydantic import BaseModel

    cfg = settings or DuragSettings.from_env()
    if service is None or repo is None:
        default_service, default_repo = build_default_service(cfg)
        service = service or default_service
        repo = repo or default_repo
    embedder = embedding_provider or build_embedding_provider(cfg)
    retriever = HybridRetriever(repo=repo, embedding_provider=embedder)

    class SearchRequest(BaseModel):
        query: str
        top_k: int = 10
        document_types: Optional[List[str]] = None
        source_types: Optional[List[str]] = None
        tags: Optional[List[str]] = None
        folder_id: Optional[str] = None
        date_from: Optional[datetime] = None
        date_to: Optional[datetime] = None

    class CreateFolderRequest(BaseModel):
        name: str
        parent_id: Optional[str] = None

    class RenameFolderRequest(BaseModel):
        name: str

    class MoveDocumentRequest(BaseModel):
        folder_id: Optional[str] = None

    app = FastAPI(
        title="durag Ingestion Service",
        version=__version__,
        description="Shared document validation, deduplication, provenance, and MinIO archive API.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    def healthz() -> dict:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz")
    def readyz() -> JSONResponse:
        try:
            if repo.ping():
                return JSONResponse(status_code=200, content={"status": "ready"})
        except Exception as exc:
            return JSONResponse(
                status_code=503,
                content={"status": "not_ready", "detail": str(exc)},
            )
        return JSONResponse(status_code=503, content={"status": "not_ready"})

    @app.post("/api/v1/ingest")
    async def ingest_document(
        file: UploadFile = File(...),
        tags: Optional[List[str]] = Form(default=None),
        source_type: str = Form(default="manual_upload"),
        uploaded_by: Optional[str] = Form(default=None),
        folder_id: Optional[str] = Form(default=None),
    ) -> JSONResponse:
        allowed_sources = {"cli_import", "manual_upload", "gmail", "microsoft_graph", "imap"}
        if source_type not in allowed_sources:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported source_type '{source_type}'.",
            )

        target_folder_id = (folder_id or "").strip() or None
        if target_folder_id and repo.get_folder(target_folder_id) is None:
            raise HTTPException(status_code=404, detail="Target folder not found.")

        data = await file.read()
        result = service.ingest_bytes(
            filename=file.filename or "document",
            data=data,
            source_type=source_type,
            tags=_parse_tags(tags),
            folder_id=target_folder_id,
            uploaded_by=uploaded_by,
        )

        status_code = {
            "accepted": 201,
            "duplicate": 200,
            "rejected": 422,
        }.get(result.status, 200)
        return JSONResponse(status_code=status_code, content=result.to_dict())

    @app.get("/api/v1/folders")
    def list_folders() -> dict:
        folders = repo.list_folders()
        return {"count": len(folders), "folders": [f.to_dict() for f in folders]}

    @app.post("/api/v1/folders")
    def create_folder(req: CreateFolderRequest) -> JSONResponse:
        cleaned = (req.name or "").strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="Folder name must not be empty.")
        if req.parent_id and repo.get_folder(req.parent_id) is None:
            raise HTTPException(status_code=404, detail="Parent folder not found.")
        try:
            folder = repo.create_folder(cleaned, parent_id=req.parent_id)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(
                    status_code=409,
                    detail=f"A folder named '{cleaned}' already exists.",
                )
            raise
        return JSONResponse(status_code=201, content=folder.to_dict())

    @app.patch("/api/v1/folders/{folder_id}")
    def rename_folder(folder_id: str, req: RenameFolderRequest) -> dict:
        cleaned = (req.name or "").strip()
        if not cleaned:
            raise HTTPException(status_code=400, detail="Folder name must not be empty.")
        try:
            updated = repo.rename_folder(folder_id, cleaned)
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise HTTPException(
                    status_code=409,
                    detail=f"A folder named '{cleaned}' already exists.",
                )
            raise
        if updated is None:
            raise HTTPException(status_code=404, detail="Folder not found.")
        return updated.to_dict()

    @app.delete("/api/v1/folders/{folder_id}")
    def delete_folder(folder_id: str) -> dict:
        if not repo.delete_folder(folder_id):
            raise HTTPException(status_code=404, detail="Folder not found.")
        return {"deleted": True, "folder_id": folder_id}

    @app.get("/api/v1/documents")
    def list_documents(
        status: Optional[str] = None,
        document_type: Optional[str] = None,
        tag: Optional[str] = None,
        folder_id: Optional[str] = None,
        limit: int = 100,
    ) -> dict:
        unfiled_only = folder_id == "unfiled"
        effective_folder = None if unfiled_only else (folder_id or None)
        docs = repo.list_documents(
            status=status,
            document_type=document_type,
            tag=tag,
            folder_id=effective_folder,
            unfiled_only=unfiled_only,
            limit=max(1, min(limit, 500)),
        )
        items = []
        for doc in docs:
            row = asdict(doc)
            for ts_key in ("created_at", "updated_at"):
                if row.get(ts_key) is not None:
                    row[ts_key] = row[ts_key].isoformat()
            items.append(row)
        return {"count": len(items), "documents": items}

    @app.patch("/api/v1/documents/{document_id}")
    def move_document(document_id: str, req: MoveDocumentRequest) -> dict:
        target_folder_id = (req.folder_id or "").strip() or None
        if target_folder_id and repo.get_folder(target_folder_id) is None:
            raise HTTPException(status_code=404, detail="Target folder not found.")
        updated = repo.move_document_to_folder(document_id, target_folder_id)
        if updated is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return asdict(updated)

    @app.get("/api/v1/documents/{document_id}")
    def get_document(document_id: str) -> dict:
        doc = repo.find_document_by_id(document_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return asdict(doc)

    @app.delete("/api/v1/documents/{document_id}")
    def delete_document(document_id: str) -> dict:
        result = service.delete_document(document_id)
        if result is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        return {"deleted": True, **result.to_dict()}

    @app.get("/api/v1/documents/{document_id}/chunks")
    def get_document_chunks(document_id: str) -> dict:
        doc = repo.find_document_by_id(document_id)
        if doc is None:
            raise HTTPException(status_code=404, detail="Document not found.")
        chunks = repo.list_document_chunks(document_id)
        return {
            "document_id": document_id,
            "status": doc.status,
            "chunk_count": len(chunks),
            "chunks": [asdict(c) for c in chunks],
        }

    @app.post("/api/v1/search")
    def hybrid_search(req: SearchRequest) -> dict:
        if not req.query.strip():
            raise HTTPException(status_code=400, detail="Query must not be empty.")
        filters = SearchFilters(
            document_types=req.document_types,
            source_types=req.source_types,
            tags=req.tags,
            folder_id=req.folder_id or None,
            date_from=req.date_from,
            date_to=req.date_to,
        )
        hits = retriever.search(req.query, top_k=req.top_k, filters=filters)
        return {
            "query": req.query,
            "embedding_model": embedder.model_name,
            "count": len(hits),
            "hits": [h.to_dict() for h in hits],
        }

    @app.get("/api/v1/polling/status")
    def polling_status() -> dict:
        checkpoints = repo.list_sync_checkpoints()
        items = []
        for cp in checkpoints:
            row = asdict(cp)
            if row.get("last_synced_at") is not None:
                row["last_synced_at"] = row["last_synced_at"].isoformat()
            items.append(row)
        return {"count": len(items), "checkpoints": items}

    return app
