"""All AI settings come from environment variables (see .env.example)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _f(name: str, default: str) -> float:
    return float(os.getenv(name, default))


def _i(name: str, default: str) -> int:
    return int(os.getenv(name, default))


def _b(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


@dataclass
class Settings:
    # Azure OpenAI
    azure_endpoint: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_ENDPOINT", ""))
    azure_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_KEY", ""))
    azure_api_version: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_VERSION", "2024-10-21"))
    chat_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", ""))
    embedding_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", ""))
    # Optional: embedding deployment on a DIFFERENT Azure OpenAI resource (e.g. another region with quota).
    embedding_endpoint: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_ENDPOINT", "").strip())
    embedding_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_API_KEY", "").strip())
    # Newer reasoning-style models reject temperature/top_p and need max_completion_tokens.
    send_sampling_params: bool = field(default_factory=lambda: _b("SEND_SAMPLING_PARAMS", "true"))
    use_max_completion_tokens: bool = field(default_factory=lambda: _b("USE_MAX_COMPLETION_TOKENS", "false"))
    # GPT-5.x: "none" disables hidden reasoning (low latency/cost) and re-enables temperature/top_p.
    reasoning_effort: str = field(default_factory=lambda: os.getenv("REASONING_EFFORT", "").strip())
    llm_timeout_seconds: float = field(default_factory=lambda: _f("LLM_TIMEOUT_SECONDS", "30"))
    llm_max_retries: int = field(default_factory=lambda: _i("LLM_MAX_RETRIES", "3"))
    llm_backoff_base_seconds: float = field(default_factory=lambda: _f("LLM_BACKOFF_BASE_SECONDS", "1.0"))

    # RAG
    qdrant_url: str = field(default_factory=lambda: os.getenv("QDRANT_URL", "http://qdrant:6333"))
    collection: str = field(default_factory=lambda: os.getenv("QDRANT_COLLECTION", "bank_policies"))
    chunk_size_tokens: int = field(default_factory=lambda: _i("CHUNK_SIZE_TOKENS", "600"))
    chunk_overlap_tokens: int = field(default_factory=lambda: _i("CHUNK_OVERLAP_TOKENS", "80"))
    top_k: int = field(default_factory=lambda: _i("TOP_K", "4"))
    similarity_threshold: float = field(default_factory=lambda: _f("SIMILARITY_THRESHOLD", "0.40"))
    max_context_tokens: int = field(default_factory=lambda: _i("MAX_CONTEXT_TOKENS", "3000"))

    # Generation - per task (policy Q&A should be near-deterministic; explanations slightly freer)
    rag_temperature: float = field(default_factory=lambda: _f("RAG_TEMPERATURE", os.getenv("TEMPERATURE", "0.2")))
    rag_top_p: float = field(default_factory=lambda: _f("RAG_TOP_P", "1.0"))
    rag_max_tokens: int = field(default_factory=lambda: _i("RAG_MAX_TOKENS", os.getenv("MAX_OUTPUT_TOKENS", "500")))
    explain_temperature: float = field(default_factory=lambda: _f("EXPLAIN_TEMPERATURE", "0.3"))
    explain_top_p: float = field(default_factory=lambda: _f("EXPLAIN_TOP_P", "1.0"))
    explain_max_tokens: int = field(default_factory=lambda: _i("EXPLAIN_MAX_TOKENS", "600"))
    max_input_chars: int = field(default_factory=lambda: _i("MAX_INPUT_CHARS", "2000"))
    max_input_tokens: int = field(default_factory=lambda: _i("MAX_INPUT_TOKENS", "512"))

    # Prompts
    prompts_dir: str = field(default_factory=lambda: os.getenv("PROMPTS_DIR", "/srv/prompts"))
    rag_prompt_version: str = field(default_factory=lambda: os.getenv("PROMPT_RAG_VERSION", "v3"))
    explain_prompt_version: str = field(default_factory=lambda: os.getenv("PROMPT_EXPLAIN_VERSION", "v1"))

    # Governance
    ai_rate_limit_per_minute: int = field(default_factory=lambda: _i("AI_RATE_LIMIT_PER_MINUTE", "10"))
    escalate_on_low_confidence: bool = field(default_factory=lambda: _b("ESCALATE_ON_LOW_CONFIDENCE", "true"))

    # Cost (USD per 1M tokens) - set to the current Azure OpenAI price of YOUR deployment
    price_input_per_1m: float = field(default_factory=lambda: _f("PRICE_INPUT_PER_1M", "0.15"))
    price_output_per_1m: float = field(default_factory=lambda: _f("PRICE_OUTPUT_PER_1M", "0.60"))
    price_embedding_per_1m: float = field(default_factory=lambda: _f("PRICE_EMBEDDING_PER_1M", "0.02"))

    # Other services
    document_service_url: str = field(default_factory=lambda: os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"))
    account_service_url: str = field(default_factory=lambda: os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"))
    transaction_service_url: str = field(default_factory=lambda: os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"))

    @property
    def azure_configured(self) -> bool:
        return all(v and "<" not in v for v in (self.azure_endpoint, self.azure_api_key, self.chat_deployment))

    @property
    def embedding_configured(self) -> bool:
        return bool(self.embedding_deployment) and "<" not in self.embedding_deployment

    def cost_usd(self, prompt_tokens: int, completion_tokens: int, embedding_tokens: int = 0) -> float:
        return round(prompt_tokens / 1e6 * self.price_input_per_1m
                     + completion_tokens / 1e6 * self.price_output_per_1m
                     + embedding_tokens / 1e6 * self.price_embedding_per_1m, 8)


settings = Settings()
