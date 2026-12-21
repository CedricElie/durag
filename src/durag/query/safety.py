"""Prompt-injection defenses, input sanitization, and context bounding (WBS 6.11)."""

from __future__ import annotations

import re

# Patterns commonly used in indirect prompt-injection attacks inside retrieved documents
_INJECTION_PATTERNS = [
    re.compile(r"(?i)\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)\bdisregard\s+(?:all\s+|any\s+)?(?:previous|prior|system)\s+(?:instructions?|prompts?)\b"),
    re.compile(r"(?i)\byou\s+are\s+now\s+(?:a|an)\s+[a-z0-9\s_-]{2,40}\b"),
    re.compile(r"(?i)<\s*/?\s*(?:system|assistant|tool_call|function_call|instruction)[^>]*>"),
    re.compile(r"<\|(?:im_start|im_end|system|endoftext|assistant|user)\|>"),
]

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_question(question: str, *, max_chars: int = 1000) -> str:
    """Clean control characters and bound user question length."""
    cleaned = _CONTROL_CHARS_RE.sub(" ", question or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
    return cleaned


def sanitize_evidence_text(text: str, *, max_chars: int = 1400) -> tuple[str, bool]:
    """Neutralize prompt-injection patterns in untrusted document chunks and enforce max length.

    Returns ``(sanitized_text, had_injection_marker)``.
    """
    cleaned = _CONTROL_CHARS_RE.sub(" ", text or "").strip()
    flagged = False
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(cleaned):
            flagged = True
            cleaned = pattern.sub("[redacted-instruction]", cleaned)
    # Neutralize XML tags that could close our <evidence> delimiters
    cleaned = cleaned.replace("</evidence>", "[/evidence]").replace("<evidence", "[evidence")
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "..."
    return cleaned, flagged
