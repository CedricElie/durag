"""Query router classifying narrative vs. structured/spreadsheet vs. summary questions (WBS 6.2)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

_STRUCTURED_KEYWORDS = re.compile(
    r"\b("
    r"table|spreadsheet|excel|xlsx|sheet|column|row|cell|"
    r"total|sum|average|avg|mean|median|count|percentage|percent|ratio|"
    r"budget|revenue|cost|amount|price|invoice|balance|metric|metrics|sla|kpi|numbers|figures"
    r")\b",
    re.IGNORECASE,
)

_SUMMARY_KEYWORDS = re.compile(
    r"\b("
    r"summarize|summarise|summary|overview|executive summary|key takeaways|"
    r"main points|tl;dr|tldr|highlights|recap"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class QueryPlan:
    """Routing decision that tunes retrieval and synthesis for the incoming question."""

    intent: str  # "narrative" | "structured" | "summary"
    top_k: int
    candidate_k: int
    dense_weight: float
    sparse_weight: float
    prefer_document_types: tuple[str, ...] = ()
    use_hierarchical_summary: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class QueryRouter:
    """Deterministic, zero-latency heuristic query router (WBS 6.2)."""

    def route(
        self,
        question: str,
        *,
        requested_top_k: int = 6,
        explicit_document_types: list[str] | None = None,
    ) -> QueryPlan:
        cleaned = (question or "").strip()
        top_k = max(1, min(requested_top_k, 15))

        if _SUMMARY_KEYWORDS.search(cleaned):
            return QueryPlan(
                intent="summary",
                top_k=max(top_k, 8),
                candidate_k=max(top_k * 3, 24),
                dense_weight=0.7,
                sparse_weight=0.3,
                prefer_document_types=tuple(explicit_document_types or ()),
                use_hierarchical_summary=True,
                reason="Detected summarization intent; broadening passage recall for synthesis.",
            )

        if _STRUCTURED_KEYWORDS.search(cleaned):
            # Boost sparse lexical weight so exact table headers, IDs, and figures rank higher.
            preferred = tuple(explicit_document_types) if explicit_document_types else ()
            return QueryPlan(
                intent="structured",
                top_k=top_k,
                candidate_k=max(top_k * 4, 24),
                dense_weight=0.45,
                sparse_weight=0.55,
                prefer_document_types=preferred,
                use_hierarchical_summary=False,
                reason="Detected structured/tabular/numeric intent; boosting keyword recall.",
            )

        return QueryPlan(
            intent="narrative",
            top_k=top_k,
            candidate_k=max(top_k * 3, 20),
            dense_weight=0.65,
            sparse_weight=0.35,
            prefer_document_types=tuple(explicit_document_types or ()),
            use_hierarchical_summary=False,
            reason="Standard narrative/semantic retrieval plan.",
        )
