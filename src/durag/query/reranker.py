"""Optional passage reranker layer (WBS 6.4)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from durag.retrieval.hybrid import HybridSearchHit

_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "what", "when", "where",
        "which", "who", "how", "why", "are", "was", "were", "have", "has", "had",
        "about", "into", "your", "their", "there", "been", "does", "did", "can",
    }
)


class Reranker(ABC):
    """Pluggable passage reranker applied after hybrid retrieval."""

    name: str = "base"

    @abstractmethod
    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        """Return hits reordered by query-passage relevance."""


class LexicalOverlapReranker(Reranker):
    """Lightweight, zero-dependency query-term coverage + RRF score reranker.

    Boosts passages that contain exact query terms and bigrams alongside the hybrid
    RRF score without requiring a heavyweight cross-encoder runtime on CPU-only nodes.
    """

    name = "lexical-overlap-v1"

    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        if not hits or top_k <= 0:
            return []

        q_tokens = [t for t in _WORD_RE.findall((query or "").lower()) if t not in _STOPWORDS]
        if not q_tokens:
            return hits[:top_k]

        q_set = set(q_tokens)
        bigrams = {
            f"{q_tokens[i]} {q_tokens[i + 1]}" for i in range(len(q_tokens) - 1)
        }
        max_rrf = max((h.fused_score for h in hits), default=1.0) or 1.0

        def score_hit(hit: HybridSearchHit) -> float:
            text_lower = (hit.content or "").lower()
            doc_tokens = set(_WORD_RE.findall(text_lower))
            term_coverage = len(q_set & doc_tokens) / len(q_set)
            bigram_bonus = (
                sum(1 for bg in bigrams if bg in text_lower) / len(bigrams)
                if bigrams
                else 0.0
            )
            heading_lower = (hit.section_heading or "").lower()
            heading_bonus = (
                0.15
                if heading_lower and any(tok in heading_lower for tok in q_set)
                else 0.0
            )
            norm_rrf = hit.fused_score / max_rrf
            return 0.55 * norm_rrf + 0.30 * term_coverage + 0.15 * bigram_bonus + heading_bonus

        ranked = sorted(hits, key=score_hit, reverse=True)
        return ranked[:top_k]
