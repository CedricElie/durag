"""Phase 6 — RAG query routing, grounded answer synthesis, citations, and query API."""

from durag.query.llm import AnswerLLM, ExtractiveFallbackLLM, OllamaLLM, OpenAILLM, build_llm_client
from durag.query.reranker import HttpCrossEncoderReranker, LexicalOverlapReranker, RatedHit, Reranker
from durag.query.router import QueryPlan, QueryRouter
from durag.query.safety import sanitize_evidence_text, sanitize_question
from durag.query.service import AnswerCitation, AnswerResponse, DocumentSummaryResponse, RAGQueryService

__all__ = [
    "AnswerCitation",
    "AnswerLLM",
    "AnswerResponse",
    "DocumentSummaryResponse",
    "ExtractiveFallbackLLM",
    "HttpCrossEncoderReranker",
    "LexicalOverlapReranker",
    "OllamaLLM",
    "OpenAILLM",
    "QueryPlan",
    "QueryRouter",
    "RAGQueryService",
    "RatedHit",
    "Reranker",
    "build_llm_client",
    "sanitize_evidence_text",
    "sanitize_question",
]
