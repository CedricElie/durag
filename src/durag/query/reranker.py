"""Optional passage reranker layer (WBS 6.4)."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

from dataclasses import dataclass

from durag.retrieval.hybrid import HybridSearchHit

_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "what", "when", "where",
        "which", "who", "how", "why", "are", "was", "were", "have", "has", "had",
        "about", "into", "your", "their", "there", "been", "does", "did", "can",
    }
)


@dataclass(frozen=True)
class RatedHit:
    """Candidate passage annotated with a calibrated 0.0–1.0 accuracy/relevance rating."""

    hit: HybridSearchHit
    accuracy_score: float  # 0.0 .. 1.0 (e.g. 0.94 == 94% relevance/accuracy)


def _clamp(value: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, value))


class Reranker(ABC):
    """Pluggable passage reranker applied after hybrid retrieval."""

    name: str = "base"

    @abstractmethod
    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        """Return hits reordered by query-passage relevance."""

    def rate_and_rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[RatedHit]:
        """Return hits with calibrated 0.0–1.0 accuracy ratings, ordered best-first."""
        ordered = self.rerank(query, hits, top_k=top_k)
        return [RatedHit(hit=h, accuracy_score=1.0) for h in ordered]


class LexicalOverlapReranker(Reranker):
    """Lightweight query-term coverage + dense/sparse calibrated accuracy scorer & reranker.

    Produces a 0.0–1.0 accuracy rating per chunk combining:
    - Calibrated dense semantic similarity (`dense_score`)
    - Exact query-term, bigram, section-heading, and sparse FTS (`sparse_score`) coverage
    - Relative strength against the highest-scoring candidate (gated by absolute relevance)
    """

    name = "lexical-overlap-v2"

    def rate_and_rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[RatedHit]:
        if not hits or top_k <= 0:
            return []

        q_tokens = [
            t for t in _WORD_RE.findall((query or "").lower()) if t not in _STOPWORDS
        ]
        q_set = set(q_tokens)
        bigrams = {
            f"{q_tokens[i]} {q_tokens[i + 1]}" for i in range(len(q_tokens) - 1)
        }
        max_rrf = max((h.fused_score for h in hits), default=1.0) or 1.0

        scored_entries: list[tuple[HybridSearchHit, float, float]] = []
        for hit in hits:
            text_lower = (hit.content or "").lower()
            meta_lower = " ".join(
                part
                for part in (
                    hit.original_filename,
                    hit.section_heading or "",
                    hit.sheet_name or "",
                    " ".join(hit.tags or ()),
                )
                if part
            ).lower()
            combined_lower = f"{text_lower} {meta_lower}"
            content_tokens = set(_WORD_RE.findall(text_lower))
            combined_tokens = set(_WORD_RE.findall(combined_lower))

            if q_set:
                # Require at least one content match or strong dense similarity so filename-only hits don't dominate
                content_overlap = len(q_set & content_tokens) / len(q_set)
                combined_overlap = len(q_set & combined_tokens) / len(q_set)
                term_coverage = (
                    0.50 * content_overlap + 0.50 * combined_overlap
                    if content_overlap > 0.0
                    else 0.35 * combined_overlap
                )
            else:
                term_coverage = 0.0
            bigram_bonus = (
                sum(1 for bg in bigrams if bg in combined_lower) / len(bigrams)
                if bigrams
                else 0.0
            )
            heading_lower = (hit.section_heading or "").lower()
            heading_bonus = (
                0.20
                if heading_lower and any(tok in heading_lower for tok in q_set)
                else 0.0
            )
            sparse_bonus = 0.25 if (hit.sparse_score or 0.0) > 0.0 else 0.0

            lexical_norm = _clamp(
                0.75 * term_coverage + 0.25 * bigram_bonus + heading_bonus + sparse_bonus
            )
            dense_raw = hit.dense_score if hit.dense_score is not None else 0.0
            dense_norm = _clamp((dense_raw - 0.18) / 0.40)

            abs_signal = _clamp(
                max(dense_norm, lexical_norm, 0.60 * dense_norm + 0.55 * lexical_norm)
            )
            norm_rrf = hit.fused_score / max_rrf
            rank_score = 0.65 * abs_signal + 0.35 * norm_rrf
            scored_entries.append((hit, abs_signal, rank_score))

        scored_entries.sort(key=lambda item: (item[2], item[1]), reverse=True)
        best_abs = max((item[1] for item in scored_entries), default=0.0)
        best_rank = max((item[2] for item in scored_entries), default=1.0) or 1.0
        quality_gate = _clamp(best_abs / 0.52)

        rated: list[RatedHit] = []
        for hit, abs_signal, rank_score in scored_entries[:top_k]:
            rel_ratio = _clamp(rank_score / best_rank)
            accuracy = round(
                _clamp((0.55 * abs_signal + 0.45 * rel_ratio) * quality_gate), 4
            )
            rated.append(RatedHit(hit=hit, accuracy_score=accuracy))
        return rated

    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        return [item.hit for item in self.rate_and_rerank(query, hits, top_k=top_k)]
