"""ai-assistant-service: chat endpoint, RAG pipeline, prompt management, guardrails, audit log."""
from __future__ import annotations

from typing import Optional

from fastapi import Depends, FastAPI, Query
from pydantic import BaseModel, Field

from . import prompts
from .assistant import handle
from .audit import recent_audit, usage_summary
from .common import ApiError, CurrentUser, get_current_user, install_common, require_admin, setup_logging
from .config import settings
from .db import db_healthy, init_db
from .ingest import run_ingestion
from .llm import LLMClient
from .rag import RagOptions
from .vectorstore import VectorStore

logger = setup_logging()
llm = LLMClient(settings)
store = VectorStore(settings.qdrant_url)

app = FastAPI(title="ai-assistant-service", version="1.0.0")
install_common(app, logger)


class ChatOptions(BaseModel):
    """ADMIN-only overrides, used for experiments and demos."""
    temperature: Optional[float] = Field(default=None, ge=0, le=2)
    top_p: Optional[float] = Field(default=None, gt=0, le=1)
    max_tokens: Optional[int] = Field(default=None, ge=16, le=4000)
    top_k: Optional[int] = Field(default=None, ge=1, le=20)
    similarity_threshold: Optional[float] = Field(default=None, ge=0, le=1)
    prompt_version: Optional[str] = Field(default=None, pattern=r"^v\d+$")
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z0-9_]+$")


class ChatRequest(BaseModel):
    question: str = Field(min_length=1)
    options: Optional[ChatOptions] = None


class ExplainRequest(BaseModel):
    account_number: Optional[str] = Field(default=None, pattern=r"^[A-Z]{2}\d{10}$")
    count: int = Field(default=3, ge=1, le=20)
    question: Optional[str] = None


class IngestRequest(BaseModel):
    chunk_size: Optional[int] = Field(default=None, ge=100, le=2000)
    chunk_overlap: Optional[int] = Field(default=None, ge=0, le=500)
    collection: Optional[str] = Field(default=None, pattern=r"^[a-z0-9_]+$")
    force: bool = False


def rag_options(o: Optional[ChatOptions], user: CurrentUser) -> Optional[RagOptions]:
    if o is None or not any(v is not None for v in o.model_dump().values()):
        return None
    if not user.is_admin:
        raise ApiError(403, "FORBIDDEN", "Only ADMIN may override model or retrieval options")
    opts = RagOptions()
    for src, dst in (("temperature", "temperature"), ("top_p", "top_p"), ("max_tokens", "max_tokens"), ("top_k", "top_k"),
                     ("similarity_threshold", "threshold"), ("prompt_version", "prompt_version"), ("collection", "collection")):
        v = getattr(o, src)
        if v is not None:
            setattr(opts, dst, v)
    return opts


@app.on_event("startup")
def startup() -> None:
    init_db(logger)
    if not settings.azure_configured:
        logger.warning("Azure OpenAI is not configured - AI endpoints will return 503 until .env is filled in")


@app.get("/health")
def health():
    db_ok, q_ok = db_healthy(), store.healthy()
    return {"service": "ai-assistant-service", "status": "UP" if db_ok and q_ok else "DEGRADED",
            "checks": {"audit_db": "UP" if db_ok else "DOWN", "vector_db": "UP" if q_ok else "DOWN",
                       "azure_openai_chat": "CONFIGURED" if settings.azure_configured else "NOT_CONFIGURED",
                       "azure_openai_embedding": "CONFIGURED" if settings.embedding_configured else "NOT_CONFIGURED"}}


@app.post("/ai/chat")
def chat(body: ChatRequest, user: CurrentUser = Depends(get_current_user)):
    return handle(user, llm, store, body.question, endpoint="/ai/chat", rag_opts=rag_options(body.options, user))


@app.post("/ai/explain-transactions")
def explain(body: ExplainRequest, user: CurrentUser = Depends(get_current_user)):
    question = body.question or f"Explain my last {body.count} transactions in plain language."
    return handle(user, llm, store, question, endpoint="/ai/explain-transactions", force_route="transaction_explanation",
                  account_number=body.account_number, count=body.count)


@app.post("/ai/ingest")
def ingest(body: IngestRequest = IngestRequest(), admin: CurrentUser = Depends(require_admin)):
    return run_ingestion(admin, llm, store, chunk_size=body.chunk_size, chunk_overlap=body.chunk_overlap,
                         collection=body.collection, force=body.force)


@app.get("/ai/collection/stats")
def collection_stats(collection: Optional[str] = None, _: CurrentUser = Depends(require_admin)):
    return store.stats(collection or settings.collection)


@app.get("/ai/audit")
def audit(limit: int = Query(default=20, le=200), outcome: Optional[str] = None, _: CurrentUser = Depends(require_admin)):
    return recent_audit(limit, outcome)


@app.get("/ai/usage")
def usage(_: CurrentUser = Depends(require_admin)):
    return {"pricing_usd_per_1m_tokens": {"input": settings.price_input_per_1m, "output": settings.price_output_per_1m,
                                          "embedding": settings.price_embedding_per_1m},
            "by_use_case": usage_summary()}


@app.get("/ai/prompts")
def list_prompts(_: CurrentUser = Depends(get_current_user)):
    return {"active": {"rag_answer": settings.rag_prompt_version, "transaction_explainer": settings.explain_prompt_version},
            "templates": prompts.catalogue()}


@app.get("/ai/config")
def ai_config(_: CurrentUser = Depends(get_current_user)):
    s = settings
    return {"chat_deployment": s.chat_deployment, "embedding_deployment": s.embedding_deployment,
            "rag": {"chunk_size_tokens": s.chunk_size_tokens, "chunk_overlap_tokens": s.chunk_overlap_tokens, "top_k": s.top_k,
                    "similarity_threshold": s.similarity_threshold, "max_context_tokens": s.max_context_tokens},
            "generation": {"policy_qa": {"temperature": s.rag_temperature, "top_p": s.rag_top_p, "max_tokens": s.rag_max_tokens},
                           "transaction_explanation": {"temperature": s.explain_temperature, "top_p": s.explain_top_p,
                                                       "max_tokens": s.explain_max_tokens}},
            "limits": {"max_input_chars": s.max_input_chars, "max_input_tokens": s.max_input_tokens,
                       "ai_rate_limit_per_minute": s.ai_rate_limit_per_minute}}
