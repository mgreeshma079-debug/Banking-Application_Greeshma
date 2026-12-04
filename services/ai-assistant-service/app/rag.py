"""RAG query pipeline: embed -> retrieve top-k -> threshold -> prompt -> generate -> validate JSON -> cite."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Literal, Optional, Union

from pydantic import BaseModel, Field, ValidationError

from . import prompts
from .chunking import count_tokens
from .common import log_event
from .config import settings
from .llm import LLMClient, Usage
from .vectorstore import Hit, VectorStore

logger = logging.getLogger("rag")
NOT_FOUND_ANSWER = ("I could not find this in the bank's documents. Please contact customer service or visit a branch "
                    "for help with this question.")


class SourceRef(BaseModel):
    document: str = Field(min_length=1)
    page: Optional[Union[int, str]] = None


class RagAnswer(BaseModel):
    """Schema the model must return; validated before anything reaches the client."""
    answer_found: bool
    answer: str = Field(min_length=1, max_length=4000)
    sources: list[SourceRef] = Field(default_factory=list)
    confidence: Literal["high", "medium", "low"]


@dataclass
class RagOptions:
    top_k: int = field(default_factory=lambda: settings.top_k)
    threshold: float = field(default_factory=lambda: settings.similarity_threshold)
    prompt_version: str = field(default_factory=lambda: settings.rag_prompt_version)
    temperature: float = field(default_factory=lambda: settings.rag_temperature)
    top_p: float = field(default_factory=lambda: settings.rag_top_p)
    max_tokens: int = field(default_factory=lambda: settings.rag_max_tokens)
    collection: str = field(default_factory=lambda: settings.collection)


@dataclass
class RagResult:
    answer: str
    answer_found: bool
    sources: list[dict]
    confidence: str
    retrieved: list[dict]
    outcome: str                 # ANSWERED / NOT_FOUND / NO_SOURCE_NO_ANSWER / INVALID_OUTPUT
    prompt_id: Optional[str] = None
    format_valid: Optional[bool] = None
    raw_output: Optional[str] = None
    latency_ms: float = 0.0


def retrieve(llm: LLMClient, store: VectorStore, question: str, opts: RagOptions, usage: Usage) -> list[Hit]:
    vectors, tokens = llm.embed([question], purpose="query")
    usage.embedding_tokens += tokens
    return store.search(opts.collection, vectors[0], opts.top_k)


def build_context(hits: list[Hit]) -> tuple[str, list[Hit]]:
    """Format retrieved chunks, dropping the lowest-ranked ones if the context budget is exceeded."""
    blocks, used, kept = [], 0, []
    for i, h in enumerate(hits, start=1):
        p = h.payload
        page = p["page_start"] if p["page_start"] == p["page_end"] else f"{p['page_start']}-{p['page_end']}"
        block = f"<source id=\"S{i}\" document=\"{p['document']}\" page=\"{page}\">\n{p['text']}\n</source>"
        t = count_tokens(block)
        if kept and used + t > settings.max_context_tokens:
            log_event(logger, "context budget reached - dropping lower-ranked chunks", kept=len(kept), budget=settings.max_context_tokens)
            break
        blocks.append(block)
        kept.append(h)
        used += t
    return "\n\n".join(blocks), kept


def _parse(raw: str) -> RagAnswer:
    text = raw.strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    return RagAnswer.model_validate(json.loads(text))


def _match_sources(model_sources: list[SourceRef], hits: list[Hit]) -> list[dict]:
    """Keep only citations that point at a retrieved chunk (prevents invented sources)."""
    out, seen = [], set()
    for s in model_sources:
        doc_hits = [h for h in hits if h.payload["document"].lower() == s.document.strip().lower()]
        if not doc_hits:
            continue
        chosen = doc_hits[0]
        try:
            page = int(str(s.page).split("-")[0]) if s.page is not None else None
        except ValueError:
            page = None
        for h in doc_hits:
            if page is not None and h.payload["page_start"] <= page <= h.payload["page_end"]:
                chosen = h
                break
        key = (chosen.payload["document"], page or chosen.payload["page_start"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"document": chosen.payload["document"], "page": page or chosen.payload["page_start"],
                    "chunk_id": chosen.payload["chunk_id"], "blob_path": chosen.payload["blob_path"],
                    "score": round(chosen.score, 4)})
    return out


def answer_question(llm: LLMClient, store: VectorStore, question: str, opts: RagOptions, usage: Usage) -> RagResult:
    start = time.perf_counter()
    hits = retrieve(llm, store, question, opts, usage)
    retrieved = [{"document": h.payload["document"], "page": h.payload["page_start"], "chunk_id": h.payload["chunk_id"],
                  "score": round(h.score, 4), "passed_threshold": h.score >= opts.threshold} for h in hits]
    passing = [h for h in hits if h.score >= opts.threshold]
    log_event(logger, "retrieval", top_k=opts.top_k, threshold=opts.threshold, hits=len(hits), passing=len(passing),
              best_score=retrieved[0]["score"] if retrieved else None)

    if not passing:  # do NOT call the model to guess
        return RagResult(answer=NOT_FOUND_ANSWER, answer_found=False, sources=[], confidence="low", retrieved=retrieved,
                         outcome="NOT_FOUND", latency_ms=round((time.perf_counter() - start) * 1000, 1))

    context, kept = build_context(passing)
    tpl = prompts.load("rag_answer", opts.prompt_version)
    messages = tpl.render(context=context, question=question)
    json_mode = tpl.output == "json"
    res = llm.chat(messages, temperature=opts.temperature, top_p=opts.top_p, max_tokens=opts.max_tokens,
                   purpose="rag_answer", json_mode=json_mode)
    usage.add_chat(res.usage)
    raw = res.content

    if not json_mode:  # plain-text template (experiment baseline only)
        return RagResult(answer=raw.strip(), answer_found=True, sources=[], confidence="unknown", retrieved=retrieved,
                         outcome="ANSWERED_UNSTRUCTURED", prompt_id=tpl.id, format_valid=False, raw_output=raw,
                         latency_ms=round((time.perf_counter() - start) * 1000, 1))

    try:
        parsed = _parse(raw)
        format_valid = True
    except (ValueError, ValidationError) as exc:
        log_event(logger, "invalid JSON from model - repairing once", logging.WARNING, error=str(exc)[:200])
        repair = messages + [{"role": "assistant", "content": raw},
                             {"role": "user", "content": "Your previous reply was not valid JSON for the required schema "
                              "{answer_found: bool, answer: string, sources: [{document, page}], confidence: high|medium|low}. "
                              "Return only the corrected JSON object."}]
        res2 = llm.chat(repair, temperature=0.0, top_p=1.0, max_tokens=opts.max_tokens, purpose="rag_answer_repair", json_mode=True)
        usage.add_chat(res2.usage)
        try:
            parsed = _parse(res2.content)
            format_valid = False
        except (ValueError, ValidationError):
            return RagResult(answer=NOT_FOUND_ANSWER, answer_found=False, sources=[], confidence="low", retrieved=retrieved,
                             outcome="INVALID_OUTPUT", prompt_id=tpl.id, format_valid=False, raw_output=raw,
                             latency_ms=round((time.perf_counter() - start) * 1000, 1))

    sources = _match_sources(parsed.sources, kept)
    latency = round((time.perf_counter() - start) * 1000, 1)
    if not parsed.answer_found:
        return RagResult(answer=NOT_FOUND_ANSWER, answer_found=False, sources=[], confidence="low", retrieved=retrieved,
                         outcome="NOT_FOUND", prompt_id=tpl.id, format_valid=format_valid, raw_output=raw, latency_ms=latency)
    if not sources:  # grounding guardrail: no source -> no answer
        log_event(logger, "grounding guardrail: answer had no valid source - withheld", logging.WARNING)
        return RagResult(answer=NOT_FOUND_ANSWER, answer_found=False, sources=[], confidence="low", retrieved=retrieved,
                         outcome="NO_SOURCE_NO_ANSWER", prompt_id=tpl.id, format_valid=format_valid, raw_output=raw, latency_ms=latency)
    return RagResult(answer=parsed.answer, answer_found=True, sources=sources, confidence=parsed.confidence,
                     retrieved=retrieved, outcome="ANSWERED", prompt_id=tpl.id, format_valid=format_valid,
                     raw_output=raw, latency_ms=latency)
