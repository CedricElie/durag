"""Extraction quality gate for flagging empty, encrypted, or low-confidence docs (WBS 3.6)."""

from __future__ import annotations

from dataclasses import dataclass, field

from durag.parsing.base import ParsedDocument

DEFAULT_MIN_TEXT_LENGTH = 20
DEFAULT_MIN_CONFIDENCE = 0.5
MAX_REPLACEMENT_CHAR_RATIO = 0.10


@dataclass(frozen=True)
class QualityAssessment:
    """Result of evaluating a ParsedDocument against minimum extraction quality thresholds."""

    passed: bool
    recommended_status: str  # "parsed" | "needs_review"
    reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str | None:
        return "; ".join(self.reasons) if self.reasons else None


def evaluate_extraction_quality(
    parsed: ParsedDocument,
    *,
    min_text_length: int = DEFAULT_MIN_TEXT_LENGTH,
    min_confidence: float = DEFAULT_MIN_CONFIDENCE,
) -> QualityAssessment:
    """Detect encrypted, empty, garbled, or low-confidence extractions."""
    reasons: list[str] = []

    if parsed.is_encrypted:
        reasons.append("Document is encrypted and could not be extracted.")

    total_chars = parsed.total_text_length
    if not parsed.elements or total_chars < min_text_length:
        reasons.append(
            f"Extracted text is too short ({total_chars} chars < {min_text_length} minimum); "
            "possible empty, corrupt, or image-only document."
        )

    if parsed.confidence < min_confidence:
        reasons.append(
            f"Extraction confidence ({parsed.confidence:.2f}) is below threshold "
            f"({min_confidence:.2f})."
        )

    if total_chars > 0:
        all_text = "".join(el.text for el in parsed.elements)
        bad_chars = all_text.count("\ufffd")
        bad_ratio = bad_chars / len(all_text)
        if bad_ratio > MAX_REPLACEMENT_CHAR_RATIO:
            reasons.append(
                f"High ratio of undecodable characters ({bad_ratio:.1%}) in extracted text."
            )

    if reasons:
        return QualityAssessment(
            passed=False,
            recommended_status="needs_review",
            reasons=reasons,
            warnings=list(parsed.warnings),
        )

    return QualityAssessment(
        passed=True,
        recommended_status="parsed",
        reasons=[],
        warnings=list(parsed.warnings),
    )
