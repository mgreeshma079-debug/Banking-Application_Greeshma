"""Audit store (ai-db): one row per AI request + one row per ingestion run.

Only MASKED text is ever written here - never raw user input.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, func, select
from sqlalchemy.orm import Mapped, mapped_column

from .common import correlation_id_var, log_event
from .db import Base, SessionLocal

logger = logging.getLogger("audit")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class AuditLog(Base):
    __tablename__ = "ai_audit_log"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    endpoint: Mapped[str] = mapped_column(String(50))
    use_case: Mapped[str] = mapped_column(String(40))
    prompt_template: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    prompt_version: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    model_deployment: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    embedding_deployment: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    parameters: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    embedding_tokens: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    retrieved_sources: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    tool_calls: Mapped[Optional[list]] = mapped_column(JSON, nullable=True)
    guardrail_outcome: Mapped[str] = mapped_column(String(40), index=True)
    guardrail_details: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    masked_question: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    answer_preview: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    confidence: Mapped[Optional[str]] = mapped_column(String(10), nullable=True)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="OK")


class IngestionRun(Base):
    __tablename__ = "ingestion_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(36))
    correlation_id: Mapped[str] = mapped_column(String(64))
    collection: Mapped[str] = mapped_column(String(80))
    chunk_size: Mapped[int] = mapped_column(Integer)
    chunk_overlap: Mapped[int] = mapped_column(Integer)
    summary: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)


def write_audit(**fields: Any) -> str:
    fields.setdefault("correlation_id", correlation_id_var.get())
    row = AuditLog(**fields)
    try:
        with SessionLocal() as db:
            db.add(row)
            db.commit()
    except Exception as exc:  # audit failure must be visible but not crash the response
        logger.error("AUDIT WRITE FAILED: %s", exc)
    log_event(logger, "ai audit", audit_id=row.id, user_id=fields.get("user_id"), use_case=fields.get("use_case"),
              guardrail_outcome=fields.get("guardrail_outcome"), prompt_version=fields.get("prompt_version"),
              total_tokens=fields.get("total_tokens"), escalated=fields.get("escalated", False))
    return row.id


def audit_to_dict(a: AuditLog) -> dict:
    return {c.name: getattr(a, c.name) for c in AuditLog.__table__.columns}


def recent_audit(limit: int = 20, outcome: Optional[str] = None) -> list[dict]:
    with SessionLocal() as db:
        q = select(AuditLog).order_by(AuditLog.timestamp.desc()).limit(limit)
        if outcome:
            q = q.where(AuditLog.guardrail_outcome == outcome)
        return [audit_to_dict(a) for a in db.scalars(q)]


def usage_summary() -> dict:
    with SessionLocal() as db:
        rows = db.execute(select(AuditLog.use_case, func.count(), func.avg(AuditLog.prompt_tokens),
                                 func.avg(AuditLog.completion_tokens), func.avg(AuditLog.embedding_tokens),
                                 func.avg(AuditLog.estimated_cost_usd), func.avg(AuditLog.latency_ms))
                          .where(AuditLog.llm_calls > 0).group_by(AuditLog.use_case)).all()
    return {r[0]: {"requests": r[1], "avg_prompt_tokens": round(r[2] or 0, 1), "avg_completion_tokens": round(r[3] or 0, 1),
                   "avg_embedding_tokens": round(r[4] or 0, 1), "avg_cost_usd": round(r[5] or 0, 6),
                   "cost_per_1000_questions_usd": round((r[5] or 0) * 1000, 4), "avg_latency_ms": round(r[6] or 0, 1)}
            for r in rows}
