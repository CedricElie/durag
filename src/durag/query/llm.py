"""Swappable LLM answer-synthesis backends: Ollama (local default), OpenAI (opt-in), and extractive fallback (WBS 6.1, 6.5, 6.9)."""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

from durag.config import DuragSettings

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LLMResult:
    """Output returned by an AnswerLLM provider."""

    text: str
    model: str
    backend: str


class AnswerLLM(ABC):
    """Abstract text-generation backend for grounded RAG answer synthesis."""

    backend_name: str
    model_name: str

    @abstractmethod
    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 512,
    ) -> LLMResult:
        """Generate a completion given system and user prompts."""

    def health_check(self) -> tuple[bool, str]:
        """Return (is_healthy, detail)."""
        return True, "ok"


class OllamaLLM(AnswerLLM):
    """Local autonomous Ollama HTTP backend (`POST /api/chat`)."""

    backend_name = "ollama"

    def __init__(
        self,
        base_url: str,
        model_name: str = "qwen2.5:0.5b",
        *,
        timeout: float = 120.0,
        num_ctx: int = 4096,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self.model_name = model_name
        self._timeout = timeout
        self._num_ctx = num_ctx

    def health_check(self) -> tuple[bool, str]:
        import httpx

        try:
            with httpx.Client(timeout=5.0) as client:
                resp = client.get(f"{self._base_url}/api/tags")
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
            has_model = any(
                m == self.model_name or m.startswith(f"{self.model_name}:")
                for m in models
            )
            if has_model:
                return True, f"Ollama ready with model '{self.model_name}'"
            return True, f"Ollama reachable; available models: {models}"
        except Exception as exc:
            return False, f"Ollama unreachable at {self._base_url}: {exc}"

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 512,
    ) -> LLMResult:
        import httpx

        payload = {
            "model": self.model_name,
            "stream": False,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "options": {
                "temperature": temperature,
                "repeat_penalty": 1.1,
                "num_predict": max_tokens,
                "num_ctx": self._num_ctx,
            },
        }
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(f"{self._base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()

        content = (data.get("message") or {}).get("content", "").strip()
        return LLMResult(text=content, model=self.model_name, backend=self.backend_name)


class OpenAILLM(AnswerLLM):
    """Optional OpenAI-compatible external LLM backend (WBS 6.9).

    Explicitly requires ``allow_external_sharing=True`` so private documents are
    never transmitted off-cluster by accident.
    """

    backend_name = "openai"

    def __init__(
        self,
        *,
        api_key: str,
        model_name: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        allow_external_sharing: bool = False,
        timeout: float = 60.0,
    ) -> None:
        if not allow_external_sharing:
            raise PermissionError(
                "External LLM backend 'openai' is disabled unless "
                "DURAG_ALLOW_EXTERNAL_LLM=true (explicit data-sharing approval)."
            )
        if not api_key:
            raise ValueError("OPENAI_API_KEY must be set when using the openai backend.")
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self.model_name = model_name
        self._timeout = timeout

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 512,
    ) -> LLMResult:
        import httpx

        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self.model_name,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        with httpx.Client(timeout=self._timeout) as client:
            resp = client.post(
                f"{self._base_url}/chat/completions", headers=headers, json=payload
            )
            resp.raise_for_status()
            data = resp.json()

        choices = data.get("choices") or []
        content = ""
        if choices:
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
        return LLMResult(text=content, model=self.model_name, backend=self.backend_name)


class ExtractiveFallbackLLM(AnswerLLM):
    """Deterministic zero-dependency extractive synthesizer for offline tests & fallback."""

    backend_name = "extractive"
    model_name = "durag-extractive-v1"

    _EVIDENCE_BLOCK_RE = re.compile(
        r"(?:<evidence\s+id=\"(S\d+)\"[^>]*>(.*?)</evidence>|\[(S\d+)\]\s+File:[^\n]*\n(.*?)(?=\n\n\[S\d+\]\s+File:|\n\nAnswer|\Z))",
        re.DOTALL,
    )

    def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.1,
        max_tokens: int = 512,
    ) -> LLMResult:
        _ = (system_prompt, temperature, max_tokens)
        raw_matches = self._EVIDENCE_BLOCK_RE.findall(user_prompt)
        blocks = [
            (m[0] or m[2], m[1] or m[3])
            for m in raw_matches
            if (m[0] or m[2]) and (m[1] or m[3]).strip()
        ]
        if not blocks:
            return LLMResult(
                text="I could not find sufficient evidence in the indexed documents to answer this question.",
                model=self.model_name,
                backend=self.backend_name,
            )

        bullets: list[str] = []
        for sid, raw_text in blocks[:4]:
            snippet = " ".join(raw_text.split())
            if len(snippet) > 240:
                snippet = snippet[:237].rstrip() + "..."
            bullets.append(f"- {snippet} [{sid}]")

        answer = "Based on the retrieved document excerpts:\n" + "\n".join(bullets)
        return LLMResult(text=answer, model=self.model_name, backend=self.backend_name)


def build_llm_client(settings: DuragSettings | None = None) -> AnswerLLM:
    """Construct the configured AnswerLLM provider from runtime settings."""
    cfg = settings or DuragSettings.from_env()
    backend = cfg.llm_backend.strip().lower()
    if backend == "ollama":
        return OllamaLLM(
            base_url=cfg.ollama_url,
            model_name=cfg.llm_model,
            timeout=cfg.llm_timeout_seconds,
            num_ctx=cfg.llm_num_ctx,
        )
    if backend == "openai":
        return OpenAILLM(
            api_key=cfg.openai_api_key,
            model_name=cfg.llm_model,
            base_url=cfg.openai_base_url,
            allow_external_sharing=cfg.allow_external_llm,
            timeout=cfg.llm_timeout_seconds,
        )
    if backend == "extractive":
        return ExtractiveFallbackLLM()
    raise ValueError(f"Unsupported LLM backend '{cfg.llm_backend}'.")
