"""Azure OpenAI client wrapper.

* Chat completions + embeddings via the official `openai` SDK (AzureOpenAI).
* Logs prompt/completion/total tokens for EVERY call (read from the response `usage` field).
* Retries 429 (honouring Retry-After), timeouts, connection errors and 5xx with exponential
  back-off + jitter. SDK-internal retries are disabled so the policy is ours and testable.
* Content-filter results (prompt blocked -> 400 code=content_filter, or completion
  finish_reason == "content_filter") raise ContentFilteredError for graceful handling.
"""
from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import openai
from openai import AzureOpenAI

from .common import ApiError, log_event
from .config import Settings

logger = logging.getLogger("llm")


class ContentFilteredError(Exception):
    def __init__(self, stage: str, details: Any = None):
        super().__init__(f"content filtered at {stage}")
        self.stage = stage
        self.details = details


class LLMUnavailableError(ApiError):
    def __init__(self, message: str, code: str = "LLM_UNAVAILABLE"):
        super().__init__(503, code, message)


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    llm_calls: int = 0

    def add_chat(self, u) -> None:
        if u is None:
            return
        self.prompt_tokens += u.prompt_tokens or 0
        self.completion_tokens += u.completion_tokens or 0
        self.total_tokens += u.total_tokens or 0
        self.llm_calls += 1

    def as_dict(self, s: Settings) -> dict:
        return {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens, "embedding_tokens": self.embedding_tokens,
                "llm_calls": self.llm_calls,
                "estimated_cost_usd": s.cost_usd(self.prompt_tokens, self.completion_tokens, self.embedding_tokens)}


@dataclass
class ChatResult:
    message: Any
    finish_reason: str
    usage: Any
    latency_ms: float
    params: dict = field(default_factory=dict)

    @property
    def content(self) -> str:
        return self.message.content or ""


def _is_content_filter(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    body = getattr(exc, "body", None)
    text = f"{code} {body} {exc}".lower()
    return "content_filter" in text or "responsibleaipolicyviolation" in text


class LLMClient:
    def __init__(self, s: Settings, client: Optional[Any] = None, sleep: Callable[[float], None] = time.sleep):
        self.s = s
        self.sleep = sleep
        self._client = client

    @property
    def client(self):
        if self._client is None:
            if not self.s.azure_configured:
                raise ApiError(503, "AZURE_OPENAI_NOT_CONFIGURED", "Azure OpenAI settings are missing in the environment")
            self._client = AzureOpenAI(azure_endpoint=self.s.azure_endpoint, api_key=self.s.azure_api_key,
                                       api_version=self.s.azure_api_version, timeout=self.s.llm_timeout_seconds,
                                       max_retries=0)
        return self._client

    @property
    def embed_client(self):
        """Same client as chat, unless a separate embedding resource is configured."""
        separate = self.s.embedding_endpoint and "<" not in self.s.embedding_endpoint and self.s.embedding_api_key
        if not separate:
            return self.client
        if getattr(self, "_embed_client", None) is None:
            self._embed_client = AzureOpenAI(azure_endpoint=self.s.embedding_endpoint, api_key=self.s.embedding_api_key,
                                             api_version=self.s.azure_api_version, timeout=self.s.llm_timeout_seconds,
                                             max_retries=0)
        return self._embed_client

    # ------------------------------------------------------------------ retry policy
    def _backoff(self, attempt: int, retry_after: Optional[str] = None) -> float:
        if retry_after:
            try:
                return min(float(retry_after), 30.0)
            except ValueError:
                pass
        return min(self.s.llm_backoff_base_seconds * (2 ** attempt), 20.0) + random.uniform(0, 0.5)

    def _with_retry(self, op: str, fn: Callable[[], Any]) -> Any:
        last_exc: Optional[Exception] = None
        for attempt in range(self.s.llm_max_retries + 1):
            try:
                return fn()
            except openai.RateLimitError as exc:
                last_exc = exc
                retry_after = exc.response.headers.get("retry-after") if getattr(exc, "response", None) is not None else None
                wait = self._backoff(attempt, retry_after)
                log_event(logger, "azure openai rate limited (429)", logging.WARNING, op=op, attempt=attempt + 1, wait_s=round(wait, 2))
            except (openai.APITimeoutError, openai.APIConnectionError) as exc:
                last_exc = exc
                wait = self._backoff(attempt)
                log_event(logger, "azure openai timeout/connection error", logging.WARNING, op=op, attempt=attempt + 1,
                          error=exc.__class__.__name__, wait_s=round(wait, 2))
            except openai.InternalServerError as exc:
                last_exc = exc
                wait = self._backoff(attempt)
                log_event(logger, "azure openai 5xx", logging.WARNING, op=op, attempt=attempt + 1, wait_s=round(wait, 2))
            except openai.BadRequestError as exc:
                if _is_content_filter(exc):
                    log_event(logger, "azure openai content filter (prompt)", logging.WARNING, op=op)
                    raise ContentFilteredError("input", getattr(exc, "body", None))
                raise ApiError(502, "LLM_BAD_REQUEST", f"Azure OpenAI rejected the request: {getattr(exc, 'message', str(exc))[:300]}")
            except (openai.AuthenticationError, openai.PermissionDeniedError, openai.NotFoundError) as exc:
                raise ApiError(502, "LLM_CONFIG_ERROR", f"Azure OpenAI configuration error ({exc.__class__.__name__}). "
                                                        "Check endpoint, key, API version and deployment names.")
            if attempt < self.s.llm_max_retries:
                self.sleep(wait)
        if isinstance(last_exc, openai.RateLimitError):
            raise LLMUnavailableError("Azure OpenAI rate limit persisted after retries; please try again shortly", "LLM_RATE_LIMITED")
        if isinstance(last_exc, openai.APITimeoutError):
            raise LLMUnavailableError("Azure OpenAI timed out after retries", "LLM_TIMEOUT")
        raise LLMUnavailableError(f"Azure OpenAI unavailable after retries ({last_exc.__class__.__name__})")

    # ------------------------------------------------------------------ chat
    def chat(self, messages: list[dict], *, temperature: float, top_p: float, max_tokens: int,
             purpose: str, json_mode: bool = False, tools: Optional[list] = None,
             tool_choice: Optional[str] = None) -> ChatResult:
        kwargs: dict[str, Any] = {"model": self.s.chat_deployment, "messages": messages}
        params = {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens}
        if self.s.send_sampling_params:
            kwargs["temperature"], kwargs["top_p"] = temperature, top_p
        kwargs["max_completion_tokens" if self.s.use_max_completion_tokens else "max_tokens"] = max_tokens
        if self.s.reasoning_effort:
            kwargs["reasoning_effort"] = self.s.reasoning_effort
            params["reasoning_effort"] = self.s.reasoning_effort
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice or "auto"

        start = time.perf_counter()
        resp = self._with_retry(f"chat:{purpose}", lambda: self.client.chat.completions.create(**kwargs))
        latency = round((time.perf_counter() - start) * 1000, 1)
        choice = resp.choices[0]
        u = resp.usage
        log_event(logger, "llm chat call", purpose=purpose, deployment=self.s.chat_deployment,
                  prompt_tokens=getattr(u, "prompt_tokens", None), completion_tokens=getattr(u, "completion_tokens", None),
                  total_tokens=getattr(u, "total_tokens", None), finish_reason=choice.finish_reason, latency_ms=latency,
                  estimated_cost_usd=self.s.cost_usd(getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0),
                  **params)
        if choice.finish_reason == "content_filter":
            raise ContentFilteredError("output")
        return ChatResult(message=choice.message, finish_reason=choice.finish_reason, usage=u, latency_ms=latency, params=params)

    # ------------------------------------------------------------------ embeddings
    def embed(self, texts: list[str], purpose: str = "embed", batch_size: int = 16) -> tuple[list[list[float]], int]:
        if not self.s.embedding_configured:
            raise ApiError(503, "EMBEDDING_NOT_CONFIGURED", "AZURE_OPENAI_EMBEDDING_DEPLOYMENT is not set in the environment")
        vectors: list[list[float]] = []
        tokens = 0
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            start = time.perf_counter()
            resp = self._with_retry(f"embed:{purpose}", lambda: self.embed_client.embeddings.create(model=self.s.embedding_deployment, input=batch))
            used = getattr(resp.usage, "total_tokens", 0) or getattr(resp.usage, "prompt_tokens", 0) or 0
            tokens += used
            vectors.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
            log_event(logger, "llm embedding call", purpose=purpose, deployment=self.s.embedding_deployment,
                      inputs=len(batch), prompt_tokens=used, total_tokens=used,
                      latency_ms=round((time.perf_counter() - start) * 1000, 1))
        return vectors, tokens
