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
            sparse_bonus = (
                0.25 * _clamp(term_coverage * 2.0)
                if (hit.sparse_score or 0.0) > 0.0
                else 0.0
            )

            lexical_norm = _clamp(
                0.75 * term_coverage + 0.25 * bigram_bonus + heading_bonus + sparse_bonus
            )
            dense_raw = hit.dense_score if hit.dense_score is not None else 0.0
            dense_norm = _clamp((dense_raw - 0.26) / 0.36)

            abs_signal = _clamp(
                max(dense_norm, lexical_norm, 0.60 * dense_norm + 0.55 * lexical_norm)
            )
            norm_rrf = hit.fused_score / max_rrf
            rank_score = 0.65 * abs_signal + 0.35 * norm_rrf
            scored_entries.append((hit, abs_signal, rank_score))

        scored_entries.sort(key=lambda item: (item[2], item[1]), reverse=True)
        best_rank = max((item[2] for item in scored_entries), default=1.0) or 1.0

        rated: list[RatedHit] = []
        for hit, abs_signal, rank_score in scored_entries[:top_k]:
            rel_ratio = _clamp(rank_score / best_rank)
            accuracy = round(_clamp(abs_signal * (0.70 + 0.30 * rel_ratio)), 4)
            rated.append(RatedHit(hit=hit, accuracy_score=accuracy))
        return rated

    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        return [item.hit for item in self.rate_and_rerank(query, hits, top_k=top_k)]


class HttpCrossEncoderReranker(Reranker):
    """ONNX Cross-Encoder reranker backed by durag-embedding's `/v1/rerank` endpoint.

    Combines deep cross-attention relevance probabilities with lexical/metadata signals
    and gracefully falls back to `LexicalOverlapReranker` if the service is unreachable.
    """

    name = "onnx-cross-encoder-v1"

    def __init__(
        self,
        base_url: str,
        *,
        model_name: str = "Xenova/ms-marco-MiniLM-L-6-v2",
        timeout: float = 30.0,
        fallback: Reranker | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._timeout = timeout
        self._fallback = fallback or LexicalOverlapReranker()

    def rate_and_rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[RatedHit]:
        if not hits or top_k <= 0:
            return []

        lexical_rated = self._fallback.rate_and_rerank(query, hits, top_k=len(hits))
        lex_by_id = {r.hit.chunk_id: r.accuracy_score for r in lexical_rated}

        try:
            import httpx

            passages = [
                f"{h.original_filename} | {h.section_heading or ''}\n{(h.content or '')[:1200]}"
                for h in hits
            ]
            with httpx.Client(timeout=self._timeout) as client:
                resp = client.post(
                    f"{self._base_url}/v1/rerank",
                    json={
                        "query": query,
                        "documents": passages,
                        "model": self._model_name,
                    },
                )
                resp.raise_for_status()
                results = resp.json().get("results") or []

            if len(results) != len(hits):
                return lexical_rated[:top_k]

            blended: list[RatedHit] = []
            for item in results:
                idx = int(item["index"])
                hit = hits[idx]
                ce_prob = _clamp(float(item.get("relevance_score", 0.0)))
                lex_score = lex_by_id.get(hit.chunk_id, 0.0)
                # Blend ONNX cross-encoder probability with calibrated dense/lexical signal
                # (preserves strong multilingual & exact-code hits while boosting cross-attention precision)
                combined = round(
                    _clamp(max(0.70 * ce_prob + 0.30 * lex_score, 0.55 * ce_prob + 0.45 * lex_score)),
                    4,
                )
                blended.append(RatedHit(hit=hit, accuracy_score=combined))

            blended.sort(key=lambda r: r.accuracy_score, reverse=True)
            return blended[:top_k]
        except Exception:
            return lexical_rated[:top_k]

    def rerank(
        self, query: str, hits: list[HybridSearchHit], *, top_k: int
    ) -> list[HybridSearchHit]:
        return [item.hit for item in self.rate_and_rerank(query, hits, top_k=top_k)]
