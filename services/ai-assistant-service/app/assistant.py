"""Orchestrates one assistant request: guardrails -> route -> RAG or tools -> output checks -> audit."""
from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from dataclasses import asdict
from typing import Optional

from . import guardrails as g
from .audit import write_audit
from .chunking import count_tokens
from .common import ApiError, CurrentUser, correlation_id_var, log_event
from .config import settings
from .llm import ContentFilteredError, LLMClient, Usage
from .rag import RagOptions, answer_question
from .tools import explain_transactions
from .vectorstore import VectorStore

logger = logging.getLogger("assistant")
CONTENT_FILTER_MSG = ("I'm unable to respond to that message because it was flagged by the content safety filter. "
                      "Please rephrase your question about the bank's products or services.")
_rate_windows: dict[str, deque] = defaultdict(deque)


def enforce_rate_limit(user: CurrentUser) -> None:
    """Per-user sliding-window limit on the AI endpoints (AI_RATE_LIMIT_PER_MINUTE)."""
    now = time.monotonic()
    w = _rate_windows[user.user_id]
    while w and now - w[0] > 60:
        w.popleft()
    if len(w) >= settings.ai_rate_limit_per_minute:
        write_audit(user_id=user.user_id, endpoint="ai", use_case="rate_limit", guardrail_outcome="RATE_LIMITED",
                    status="REJECTED", model_deployment=settings.chat_deployment)
        raise ApiError(429, "AI_RATE_LIMITED", f"AI assistant limit of {settings.ai_rate_limit_per_minute} requests per minute "
                                               "reached. Please wait a moment.")
    w.append(now)


def enforce_input_size(question: str) -> int:
    """Reject (not truncate) oversized input: truncating a question can silently change its meaning."""
    if len(question) > settings.max_input_chars:
        raise ApiError(413, "INPUT_TOO_LARGE", f"Question is {len(question)} characters; the limit is {settings.max_input_chars}.")
    tokens = count_tokens(question)
    if tokens > settings.max_input_tokens:
        raise ApiError(413, "INPUT_TOO_LARGE", f"Question is {tokens} tokens; the limit is {settings.max_input_tokens}.")
    return tokens


def _escalation(reason: str) -> dict:
    ref = "ESC-" + uuid.uuid4().hex[:8].upper()
    log_event(logger, "human escalation", logging.WARNING, reference=ref, reason=reason)
    return {"escalated": True, "reference": ref, "reason": reason, "message": g.REFUSALS["ESCALATED"].format(ref=ref)}


def _response(*, answer: str, use_case: str, check: g.InputCheck, outcome: str, usage: Usage, start: float,
              sources: Optional[list] = None, confidence: Optional[str] = None, escalation: Optional[dict] = None,
              tool_calls: Optional[list] = None, prompt_id: Optional[str] = None, params: Optional[dict] = None,
              retrieved: Optional[list] = None, input_tokens: int = 0) -> dict:
    return {
        "answer": answer,
        "sources": sources or [],
        "confidence": confidence,
        "use_case": use_case,
        "guardrails": {"outcome": outcome, "pii_masked": check.pii_types, "flags": check.flags,
                       "masked_question": check.masked_text, "reason": check.reason or None},
        "escalation": escalation or {"escalated": False},
        "tool_calls": tool_calls or [],
        "retrieval": retrieved or [],
        "usage": {**usage.as_dict(settings), "input_question_tokens": input_tokens},
        "model": {"chat_deployment": settings.chat_deployment, "embedding_deployment": settings.embedding_deployment,
                  "prompt": prompt_id, "parameters": params or {}},
        "disclaimer": g.DISCLAIMER,
        "latency_ms": round((time.perf_counter() - start) * 1000, 1),
        "correlation_id": correlation_id_var.get(),
    }


def _audit(user: CurrentUser, endpoint: str, resp: dict, status: str = "OK") -> None:
    prompt = resp["model"].get("prompt") or ""
    name, _, version = prompt.partition("@")
    write_audit(user_id=user.user_id, endpoint=endpoint, use_case=resp["use_case"], prompt_template=name or None,
                prompt_version=version or None, model_deployment=settings.chat_deployment,
                embedding_deployment=settings.embedding_deployment, parameters=resp["model"].get("parameters"),
                prompt_tokens=resp["usage"]["prompt_tokens"], completion_tokens=resp["usage"]["completion_tokens"],
                total_tokens=resp["usage"]["total_tokens"], embedding_tokens=resp["usage"]["embedding_tokens"],
                llm_calls=resp["usage"]["llm_calls"], estimated_cost_usd=resp["usage"]["estimated_cost_usd"],
                latency_ms=resp["latency_ms"], retrieved_sources=resp["sources"] or resp["retrieval"] or None,
                tool_calls=resp["tool_calls"] or None, guardrail_outcome=resp["guardrails"]["outcome"],
                guardrail_details={k: resp["guardrails"][k] for k in ("pii_masked", "flags", "reason")},
                masked_question=resp["guardrails"]["masked_question"], answer_preview=resp["answer"][:500],
                confidence=resp["confidence"], escalated=resp["escalation"]["escalated"], status=status)


def handle(user: CurrentUser, llm: LLMClient, store: VectorStore, question: str, endpoint: str,
           force_route: Optional[str] = None, rag_opts: Optional[RagOptions] = None,
           account_number: Optional[str] = None, count: Optional[int] = None) -> dict:
    start = time.perf_counter()
    enforce_rate_limit(user)
    input_tokens = enforce_input_size(question)
    usage = Usage()
    check = g.check_input(question)  # masks PII FIRST - nothing below ever sees raw PII
    if check.pii_types:
        log_event(logger, "pii masked in input", pii_types=check.pii_types)

    if not check.allowed:
        escalation = _escalation(check.reason) if check.outcome == "ESCALATED" else None
        if check.outcome == "BLOCKED_PROMPT_INJECTION":
            log_event(logger, "prompt injection blocked", logging.WARNING, user_id=user.user_id,
                      masked_question=check.masked_text[:200])
        answer = escalation["message"] if escalation else g.REFUSALS[check.outcome]
        resp = _response(answer=answer, use_case="guardrail", check=check, outcome=check.outcome, usage=usage,
                         start=start, escalation=escalation, input_tokens=input_tokens)
        _audit(user, endpoint, resp, status="BLOCKED" if check.outcome.startswith("BLOCKED") else "REFUSED")
        return resp

    route = force_route or check.route
    try:
        if route == "transaction_explanation":
            r = explain_transactions(llm, user, check.masked_text, usage, account_number=account_number, count=count)
            outcome = "TOOL_ACCESS_DENIED" if r["access_denied"] else "ALLOWED"
            resp = _response(answer=r["answer"], use_case="transaction_explanation", check=check, outcome=outcome,
                             usage=usage, start=start, tool_calls=r["tool_calls"], prompt_id=r["prompt_id"],
                             confidence="n/a", input_tokens=input_tokens,
                             params={"temperature": settings.explain_temperature, "top_p": settings.explain_top_p,
                                     "max_tokens": settings.explain_max_tokens})
        else:
            opts = rag_opts or RagOptions()
            r = answer_question(llm, store, check.masked_text, opts, usage)
            outcome = {"ANSWERED": "ALLOWED"}.get(r.outcome, r.outcome)
            answer = r.answer
            if r.outcome == "NOT_FOUND" and not g.is_banking_related(check.masked_text):
                outcome, answer = "REFUSED_OUT_OF_SCOPE", g.REFUSALS["REFUSED_OUT_OF_SCOPE"]
            answer, out_pii = g.check_output(answer)
            if out_pii:
                check.flags.append("OUTPUT_PII_MASKED")
            escalation = None
            if r.outcome == "ANSWERED" and r.confidence == "low" and settings.escalate_on_low_confidence:
                escalation = _escalation("low model confidence")
                answer = f"{answer}\n\n{escalation['message']}"
            resp = _response(answer=answer, use_case="policy_qa", check=check, outcome=outcome, usage=usage, start=start,
                             sources=r.sources, confidence=r.confidence, escalation=escalation, prompt_id=r.prompt_id,
                             retrieved=r.retrieved, input_tokens=input_tokens,
                             params={"temperature": opts.temperature, "top_p": opts.top_p, "max_tokens": opts.max_tokens,
                                     "top_k": opts.top_k, "similarity_threshold": opts.threshold})
    except ContentFilteredError as cf:
        resp = _response(answer=CONTENT_FILTER_MSG, use_case=route, check=check, outcome="CONTENT_FILTERED",
                         usage=usage, start=start, input_tokens=input_tokens)
        resp["guardrails"]["reason"] = f"Azure OpenAI content filter triggered on {cf.stage}"
        _audit(user, endpoint, resp, status="FILTERED")
        return resp
    except ApiError as err:
        resp = _response(answer="", use_case=route, check=check, outcome="ERROR", usage=usage, start=start,
                         input_tokens=input_tokens)
        resp["guardrails"]["reason"] = err.code
        _audit(user, endpoint, resp, status="ERROR")
        raise
    _audit(user, endpoint, resp)
    return resp
