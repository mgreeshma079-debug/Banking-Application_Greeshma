"""transaction-service: deposit, withdraw, transfer, statement.

Idempotency  - every money movement carries a request_id (required for transfers). The
               request_id is UNIQUE in this service's DB and is also passed to account-service
               as the operation_id, so a retry can never double-debit.
Events       - completion writes an outbox row in the SAME DB transaction as the ledger
               entries; a background relay publishes outbox rows to RabbitMQ. The transfer API
               therefore never waits for notification-service, and no event is lost if the
               broker is briefly down.
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from fastapi import Depends, FastAPI, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import JSON, Boolean, DateTime, Numeric, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .common import (ApiError, CurrentUser, call_service, correlation_id_var, get_current_user, install_common,
                     log_event, setup_logging)
from .db import Base, SessionLocal, db_healthy, get_db, init_db
from .events import publish

logger = setup_logging()
ACCOUNT_SERVICE_URL = os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000")
OUTBOX_INTERVAL = float(os.getenv("OUTBOX_POLL_SECONDS", "2"))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Transaction(Base):
    __tablename__ = "transactions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    request_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(10))
    source_account: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    destination_account: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    description: Mapped[Optional[str]] = mapped_column(String(140), nullable=True)
    status: Mapped[str] = mapped_column(String(10), default="PENDING")
    failure_code: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    failure_reason: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    initiated_by: Mapped[str] = mapped_column(String(36))
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    result: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


class LedgerEntry(Base):
    __tablename__ = "ledger_entries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    transaction_id: Mapped[str] = mapped_column(String(36), index=True)
    account_number: Mapped[str] = mapped_column(String(20), index=True)
    direction: Mapped[str] = mapped_column(String(6))  # CREDIT / DEBIT
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    balance_after: Mapped[Decimal] = mapped_column(Numeric(14, 2))
    kind: Mapped[str] = mapped_column(String(10))
    counterparty_account: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    description: Mapped[Optional[str]] = mapped_column(String(140), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    event_type: Mapped[str] = mapped_column(String(50))
    payload: Mapped[dict] = mapped_column(JSON)
    correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    published: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)


AmountField = Field(gt=0, le=Decimal("10000000"), max_digits=14, decimal_places=2)


class DepositWithdrawRequest(BaseModel):
    account_number: str
    amount: Decimal = AmountField
    request_id: Optional[str] = Field(default=None, max_length=64)
    description: Optional[str] = Field(default=None, max_length=140)


class TransferRequest(BaseModel):
    request_id: str = Field(min_length=8, max_length=64, description="Client-generated idempotency key")
    source_account: str
    destination_account: str
    amount: Decimal = AmountField
    description: Optional[str] = Field(default=None, max_length=140)


EVENT_TYPES = {"DEPOSIT": "deposit.completed", "WITHDRAW": "withdrawal.completed", "TRANSFER": "transfer.completed"}


def txn_response(t: Transaction, replay: bool = False) -> dict:
    r = t.result or {}
    resp = {"transaction_id": t.id, "request_id": t.request_id, "kind": t.kind, "status": t.status,
            "amount": str(t.amount), "source_account": t.source_account, "destination_account": t.destination_account,
            "description": t.description, "created_at": t.created_at, "completed_at": t.completed_at,
            "idempotent_replay": replay}
    # Only reveal the balance of the caller's own account.
    if t.kind == "DEPOSIT" and r.get("destination"):
        resp["balance_after"] = r["destination"]["balance_after"]
    elif r.get("source"):
        resp["balance_after"] = r["source"]["balance_after"]
    return resp


def process(db: Session, user: CurrentUser, kind: str, request_id: str, amount: Decimal,
            source: Optional[str], destination: Optional[str], description: Optional[str]) -> tuple[dict, int]:
    existing = db.scalar(select(Transaction).where(Transaction.request_id == request_id))
    if existing is None:
        existing = Transaction(request_id=request_id, kind=kind, amount=amount, source_account=source,
                               destination_account=destination, description=description,
                               initiated_by=user.user_id, correlation_id=correlation_id_var.get())
        db.add(existing)
        try:
            db.commit()
        except IntegrityError:  # concurrent request with the same key
            db.rollback()
            existing = db.scalar(select(Transaction).where(Transaction.request_id == request_id))
    else:
        if existing.initiated_by != user.user_id:
            raise ApiError(409, "REQUEST_ID_CONFLICT", "request_id already used by another user")
        same = (existing.kind == kind and existing.amount == amount.quantize(Decimal("0.01"))
                and existing.source_account == source and existing.destination_account == destination)
        if not same:
            raise ApiError(409, "IDEMPOTENCY_KEY_REUSED", "request_id was already used with a different payload")
        if existing.status == "COMPLETED":
            log_event(logger, "idempotent replay - not re-applied", request_id=request_id)
            return txn_response(existing, replay=True), 200
        if existing.status == "FAILED":
            raise ApiError(422, existing.failure_code or "TRANSACTION_FAILED", existing.failure_reason or "Transaction failed")
        # PENDING (e.g. previous attempt timed out) -> safe to retry; account-service is idempotent too.

    try:
        applied = call_service("POST", f"{ACCOUNT_SERVICE_URL}/internal/accounts/apply", user=user, json={
            "operation_id": request_id, "kind": kind, "amount": str(amount),
            "source_account": source, "destination_account": destination}).json()
    except ApiError as err:
        if err.status in (400, 403, 404, 409, 422):
            existing.status, existing.failure_code, existing.failure_reason = "FAILED", err.code, err.message
            existing.completed_at = utcnow()
            db.commit()
            log_event(logger, "transaction rejected", request_id=request_id, kind=kind, code=err.code)
        else:
            log_event(logger, "transaction left pending - retry with same request_id", logging.WARNING,
                      request_id=request_id, code=err.code)
        raise

    now = utcnow()
    existing.status, existing.result, existing.completed_at = "COMPLETED", applied, now
    src, dst = applied.get("source"), applied.get("destination")
    if src:
        db.add(LedgerEntry(transaction_id=existing.id, account_number=src["account_number"], direction="DEBIT",
                           amount=amount, balance_after=Decimal(src["balance_after"]), kind=kind,
                           counterparty_account=dst["account_number"] if dst else None, description=description, created_at=now))
    if dst:
        db.add(LedgerEntry(transaction_id=existing.id, account_number=dst["account_number"], direction="CREDIT",
                           amount=amount, balance_after=Decimal(dst["balance_after"]), kind=kind,
                           counterparty_account=src["account_number"] if src else None, description=description, created_at=now))
    db.add(OutboxEvent(event_type=EVENT_TYPES[kind], correlation_id=correlation_id_var.get(), payload={
        "transaction_id": existing.id, "request_id": request_id, "kind": kind, "amount": str(amount), "currency": "INR",
        "source_account": src["account_number"] if src else None, "source_user_id": src["user_id"] if src else None,
        "destination_account": dst["account_number"] if dst else None,
        "destination_user_id": dst["user_id"] if dst else None, "completed_at": now.isoformat()}))
    db.commit()  # ledger + status + outbox row are atomic
    log_event(logger, "transaction completed", request_id=request_id, kind=kind, amount=str(amount))
    return txn_response(existing), 201


# ------------------------------------------------------------------ outbox relay
def relay_outbox_once() -> int:
    sent = 0
    with SessionLocal() as db:
        events = db.scalars(select(OutboxEvent).where(OutboxEvent.published.is_(False))
                            .order_by(OutboxEvent.created_at).limit(50)).all()
        for ev in events:
            try:
                publish(ev.event_type, ev.payload, correlation_id=ev.correlation_id, event_id=ev.id)
                ev.published, ev.published_at = True, utcnow()
                sent += 1
            except Exception as exc:
                ev.attempts += 1
                logger.warning("outbox publish failed (%s): %s", ev.event_type, exc.__class__.__name__)
                break
            finally:
                db.commit()
    return sent


def outbox_loop() -> None:
    while True:
        try:
            relay_outbox_once()
        except Exception as exc:  # pragma: no cover
            logger.warning("outbox relay error: %s", exc)
        time.sleep(OUTBOX_INTERVAL)


app = FastAPI(title="transaction-service", version="1.0.0")
install_common(app, logger)


@app.on_event("startup")
def startup() -> None:
    init_db(logger)
    threading.Thread(target=outbox_loop, daemon=True, name="outbox-relay").start()


@app.get("/health")
def health(db: Session = Depends(get_db)):
    ok = db_healthy()
    pending = db.query(OutboxEvent).filter(OutboxEvent.published.is_(False)).count() if ok else None
    return {"service": "transaction-service", "status": "UP" if ok else "DEGRADED",
            "checks": {"database": "UP" if ok else "DOWN"}, "outbox_pending": pending}


@app.post("/transactions/deposit", status_code=201)
def deposit(body: DepositWithdrawRequest, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    resp, _ = process(db, user, "DEPOSIT", body.request_id or str(uuid.uuid4()), body.amount, None, body.account_number, body.description)
    return resp


@app.post("/transactions/withdraw", status_code=201)
def withdraw(body: DepositWithdrawRequest, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    resp, _ = process(db, user, "WITHDRAW", body.request_id or str(uuid.uuid4()), body.amount, body.account_number, None, body.description)
    return resp


@app.post("/transactions/transfer", status_code=201)
def transfer(body: TransferRequest, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    dest = call_service("GET", f"{ACCOUNT_SERVICE_URL}/internal/accounts/{body.destination_account}/exists", user=user).json()
    if not dest["exists"]:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", f"Destination account {body.destination_account} not found")
    resp, status = process(db, user, "TRANSFER", body.request_id, body.amount, body.source_account,
                           body.destination_account, body.description)
    return JSONResponse(status_code=status, content=jsonable_encoder(resp))


@app.get("/accounts/{account_number}/statement")
def statement(account_number: str,
              from_: Optional[date] = Query(default=None, alias="from", description="YYYY-MM-DD inclusive"),
              to: Optional[date] = Query(default=None, description="YYYY-MM-DD inclusive"),
              limit: int = Query(default=100, ge=1, le=500),
              user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    # Ownership is decided by account-service (owner of the account data) -> 403/404 propagate.
    acct = call_service("GET", f"{ACCOUNT_SERVICE_URL}/accounts/{account_number}", user=user).json()
    q = select(LedgerEntry).where(LedgerEntry.account_number == account_number)
    if from_:
        q = q.where(LedgerEntry.created_at >= datetime.combine(from_, dtime.min, tzinfo=timezone.utc))
    if to:
        q = q.where(LedgerEntry.created_at < datetime.combine(to + timedelta(days=1), dtime.min, tzinfo=timezone.utc))
    entries = db.scalars(q.order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc()).limit(limit)).all()
    return {
        "account_number": account_number, "account_type": acct["account_type"], "currency": acct["currency"],
        "current_balance": acct["balance"], "from": from_, "to": to, "count": len(entries),
        "transactions": [{
            "transaction_id": e.transaction_id, "date": e.created_at, "kind": e.kind, "direction": e.direction,
            "amount": str(e.amount), "running_balance": str(e.balance_after),
            "counterparty_account": e.counterparty_account, "description": e.description} for e in entries],
    }
