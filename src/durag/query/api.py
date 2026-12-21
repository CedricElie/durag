"""FastAPI HTTP Query Service for Phase 6 RAG Q&A and hierarchical summarization (WBS 6.12)."""

import logging
from typing import Any, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from durag.config import DuragSettings
from durag.embedding.provider import build_embedding_provider
from durag.query.llm import build_llm_client
from durag.query.reranker import HttpCrossEncoderReranker, LexicalOverlapReranker
from durag.query.service import RAGQueryService
from durag.retrieval.hybrid import HybridRetriever
from durag.storage.postgres_repo import PostgresMetadataRepository, SearchFilters
from durag.version import __version__

logger = logging.getLogger(__name__)


class AskRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=15)
    document_types: Optional[List[str]] = None
    source_types: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    folder_id: Optional[str] = None
    use_reranker: bool = True


class SummarizeRequest(BaseModel):
    max_sections: int = Field(default=8, ge=1, le=20)


class CreateChatRequest(BaseModel):
    title: str = Field(default="New chat", max_length=120)


class RenameChatRequest(BaseModel):
    title: str = Field(..., min_length=1, max_length=120)


class SendChatMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(default=6, ge=1, le=15)
    document_types: Optional[List[str]] = None
    source_types: Optional[List[str]] = None
    tags: Optional[List[str]] = None
    folder_id: Optional[str] = None
    use_reranker: bool = True


def _derive_session_title(first_message: str) -> str:
    cleaned = " ".join((first_message or "").split()).strip()
    if len(cleaned) <= 56:
        return cleaned or "New chat"
    return cleaned[:53].rstrip() + "..."


def build_default_query_service(
    settings: Optional[DuragSettings] = None,
) -> tuple[RAGQueryService, PostgresMetadataRepository]:
    cfg = settings or DuragSettings.from_env()
    repo = PostgresMetadataRepository(cfg.postgres_dsn)
    embedder = build_embedding_provider(cfg)
    retriever = HybridRetriever(repo=repo, embedding_provider=embedder)
    llm = build_llm_client(cfg)
    reranker = (
        HttpCrossEncoderReranker(
            base_url=cfg.embedding_url,
            model_name=cfg.reranker_model,
        )
        if cfg.reranker_backend.strip().lower() == "http"
        else LexicalOverlapReranker()
    )
    service = RAGQueryService(
        repo=repo,
        retriever=retriever,
        llm=llm,
        reranker=reranker,
        max_context_chars=cfg.llm_max_context_chars,
        min_retrieval_score=cfg.min_retrieval_score,
        min_chunk_accuracy=cfg.min_chunk_accuracy,
        low_certainty_threshold=cfg.low_certainty_threshold,
        neighbor_chunk_window=cfg.neighbor_chunk_window,
    )
    return service, repo


def create_query_app(
    *,
    query_service: Optional[RAGQueryService] = None,
    repo: Optional[PostgresMetadataRepository] = None,
    settings: Optional[DuragSettings] = None,
) -> FastAPI:
    cfg = settings or DuragSettings.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )

    if query_service is None or repo is None:
        query_service, repo = build_default_query_service(cfg)

    app = FastAPI(
        title="durag Query Service",
        version=__version__,
        description="Grounded RAG question-answering, citation resolution, and hierarchical summarization.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {
            "status": "ok",
            "version": __version__,
            "llm_backend": query_service.llm.backend_name,
            "llm_model": query_service.llm.model_name,
        }

    @app.get("/readyz")
    def readyz() -> dict[str, Any]:
        if not repo.ping():
            raise HTTPException(status_code=503, detail="PostgreSQL unavailable")
        llm_ok, llm_detail = query_service.llm.health_check()
        return {
            "status": "ready",
            "postgres": "ok",
            "llm_backend": query_service.llm.backend_name,
            "llm_model": query_service.llm.model_name,
            "llm_ready": llm_ok,
            "llm_detail": llm_detail,
        }

    @app.get("/api/v1/query/status")
    def query_status() -> dict[str, Any]:
        llm_ok, llm_detail = query_service.llm.health_check()
        return {
            "version": __version__,
            "llm_backend": query_service.llm.backend_name,
            "llm_model": query_service.llm.model_name,
            "llm_ready": llm_ok,
            "llm_detail": llm_detail,
            "embedding_model": cfg.embedding_model,
        }

    @app.post("/api/v1/ask")
    def ask_question(payload: AskRequest) -> dict[str, Any]:
        filters = SearchFilters(
            document_types=payload.document_types,
            source_types=payload.source_types,
            tags=payload.tags,
            folder_id=payload.folder_id or None,
        )
        result = query_service.ask(
            payload.question,
            top_k=payload.top_k,
            filters=filters,
            use_reranker=payload.use_reranker,
        )
        return result.to_dict()

    @app.post("/api/v1/summarize/{document_id}")
    def summarize_document(
        document_id: str, payload: Optional[SummarizeRequest] = None
    ) -> dict[str, Any]:
        max_sections = payload.max_sections if payload else 8
        try:
            result = query_service.summarize_document(
                document_id, max_sections=max_sections
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        return result.to_dict()

    # ------------------------------------------------------------------
    # Persistent Conversational Chat Sessions API
    # ------------------------------------------------------------------

    @app.get("/api/v1/chats")
    def list_chats(limit: int = 50) -> dict[str, Any]:
        sessions = repo.list_chat_sessions(limit=limit)
        return {
            "count": len(sessions),
            "sessions": [s.to_dict() for s in sessions],
        }

    @app.post("/api/v1/chats")
    def create_chat(payload: Optional[CreateChatRequest] = None) -> dict[str, Any]:
        title = payload.title if payload else "New chat"
        session = repo.create_chat_session(title=title)
        return session.to_dict()

    @app.get("/api/v1/chats/{session_id}")
    def get_chat(session_id: str) -> dict[str, Any]:
        session = repo.get_chat_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Chat session not found")
        messages = repo.list_chat_messages(session_id)
        return {
            "session": session.to_dict(),
            "messages": [m.to_dict() for m in messages],
        }

    @app.patch("/api/v1/chats/{session_id}")
    def rename_chat(session_id: str, payload: RenameChatRequest) -> dict[str, Any]:
        session = repo.rename_chat_session(session_id, payload.title)
        if session is None:
            raise HTTPException(status_code=404, detail="Chat session not found")
        return session.to_dict()

    @app.delete("/api/v1/chats/{session_id}")
    def delete_chat(session_id: str) -> dict[str, Any]:
        if not repo.delete_chat_session(session_id):
            raise HTTPException(status_code=404, detail="Chat session not found")
        return {"deleted": True, "session_id": session_id}

    @app.post("/api/v1/chats/{session_id}/messages")
    def send_chat_message(
        session_id: str, payload: SendChatMessageRequest
    ) -> dict[str, Any]:
        session = repo.get_chat_session(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="Chat session not found")

        prior_messages = repo.list_chat_messages(session_id, limit=20)
        history = [{"role": m.role, "content": m.content} for m in prior_messages[-6:]]

        user_msg = repo.add_chat_message(
            session_id=session_id,
            role="user",
            content=payload.content.strip(),
        )

        if session.title == "New chat" and len(prior_messages) == 0:
            derived = _derive_session_title(payload.content)
            renamed = repo.rename_chat_session(session_id, derived)
            if renamed is not None:
                session = renamed

        filters = SearchFilters(
            document_types=payload.document_types,
            source_types=payload.source_types,
            tags=payload.tags,
            folder_id=payload.folder_id or None,
        )
        ans = query_service.ask(
            payload.content,
            top_k=payload.top_k,
            filters=filters,
            use_reranker=payload.use_reranker,
            history=history,
        )

        stored_plan = {
            **ans.query_plan.to_dict(),
            "certainty_score": ans.certainty_score,
            "low_certainty": ans.low_certainty,
        }
        assistant_msg = repo.add_chat_message(
            session_id=session_id,
            role="assistant",
            content=ans.answer,
            abstained=ans.abstained,
            citations=[c.to_dict() for c in ans.citations],
            query_plan=stored_plan,
            llm_backend=ans.llm_backend,
            llm_model=ans.llm_model,
            warnings=list(ans.warnings),
        )
        updated_session = repo.get_chat_session(session_id) or session
        return {
            "session": updated_session.to_dict(),
            "user_message": user_msg.to_dict(),
            "assistant_message": assistant_msg.to_dict(),
        }

    return app
