"""account-service: open account, view balance, list accounts.

Balances are owned by this service. Money movement is applied through the internal
endpoint POST /internal/accounts/apply which is:
  * atomic   - both legs of a transfer update in ONE database transaction with row locks
  * idempotent - keyed by operation_id (the client's request ID); a replay returns the
                 stored result instead of debiting twice.
"""
from __future__ import annotations

import os
import secrets
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional

from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, Numeric, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .common import (ApiError, CurrentUser, call_service, get_current_user, install_common, log_event,
                     setup_logging)
from .db import Base, db_healthy, get_db, init_db

logger = setup_logging()
CUSTOMER_SERVICE_URL = os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000")
REQUIRE_PROFILE = os.getenv("REQUIRE_CUSTOMER_PROFILE", "true").lower() == "true"


class Account(Base):
    __tablename__ = "accounts"
    account_number: Mapped[str] = mapped_column(String(20), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    customer_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    account_type: Mapped[str] = mapped_column(String(10))
    balance: Mapped[Decimal] = mapped_column(Numeric(14, 2), default=Decimal("0.00"))
    currency: Mapped[str] = mapped_column(String(3), default="INR")
    status: Mapped[str] = mapped_column(String(10), default="ACTIVE")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AppliedOperation(Base):
    """Idempotency ledger: one row per applied money movement."""
    __tablename__ = "applied_operations"
    operation_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    result: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class OpenAccountRequest(BaseModel):
    account_type: Literal["SAVINGS", "CURRENT"]


class ApplyRequest(BaseModel):
    operation_id: str = Field(min_length=1, max_length=64)
    kind: Literal["DEPOSIT", "WITHDRAW", "TRANSFER"]
    amount: Decimal = Field(gt=0, max_digits=14, decimal_places=2)
    source_account: Optional[str] = None       # debited (WITHDRAW, TRANSFER)
    destination_account: Optional[str] = None  # credited (DEPOSIT, TRANSFER)


def to_dict(a: Account) -> dict:
    return {"account_number": a.account_number, "account_type": a.account_type, "balance": str(a.balance),
            "currency": a.currency, "status": a.status, "user_id": a.user_id, "customer_id": a.customer_id,
            "created_at": a.created_at}


def new_account_number(db: Session, account_type: str) -> str:
    prefix = "SB" if account_type == "SAVINGS" else "CA"
    while True:
        number = prefix + "".join(secrets.choice("0123456789") for _ in range(10))
        if not db.get(Account, number):
            return number


def load_owned(db: Session, number: str, user: CurrentUser) -> Account:
    acct = db.get(Account, number)
    if not acct:
        raise ApiError(404, "ACCOUNT_NOT_FOUND", f"Account {number} not found")
    if acct.user_id != user.user_id and not user.is_admin:
        log_event(logger, "forbidden account access", user_id=user.user_id, account=number)
        raise ApiError(403, "FORBIDDEN", "You do not have access to this account")
    return acct


app = FastAPI(title="account-service", version="1.0.0")
install_common(app, logger)


@app.on_event("startup")
def startup() -> None:
    init_db(logger)


@app.get("/health")
def health():
    ok = db_healthy()
    return {"service": "account-service", "status": "UP" if ok else "DEGRADED", "checks": {"database": "UP" if ok else "DOWN"}}


@app.post("/accounts", status_code=201)
def open_account(body: OpenAccountRequest, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    customer_id = None
    if REQUIRE_PROFILE:
        # Synchronous REST call (with timeout) to customer-service - the profile is owned there.
        profile = call_service("GET", f"{CUSTOMER_SERVICE_URL}/customers/me", user=user).json()
        customer_id = profile["customer_id"]
    acct = Account(account_number=new_account_number(db, body.account_type), user_id=user.user_id,
                   customer_id=customer_id, account_type=body.account_type, balance=Decimal("0.00"))
    db.add(acct)
    db.commit()
    log_event(logger, "account opened", user_id=user.user_id, account=acct.account_number, type=acct.account_type)
    return to_dict(acct)


@app.get("/accounts")
def list_accounts(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    q = select(Account).order_by(Account.created_at)
    if not user.is_admin:
        q = q.where(Account.user_id == user.user_id)
    return [to_dict(a) for a in db.scalars(q)]


@app.get("/accounts/{account_number}")
def get_account(account_number: str, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    return to_dict(load_owned(db, account_number, user))


@app.get("/internal/accounts/{account_number}/exists")
def account_exists(account_number: str, _: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    """Lets transaction-service validate a transfer destination without exposing its owner/balance."""
    acct = db.get(Account, account_number)
    return {"account_number": account_number, "exists": bool(acct and acct.status == "ACTIVE")}


@app.post("/internal/accounts/apply")
def apply_operation(body: ApplyRequest, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    # Idempotency: a replayed operation_id returns the original result.
    prior = db.get(AppliedOperation, body.operation_id)
    if prior:
        log_event(logger, "idempotent replay", operation_id=body.operation_id)
        return {**prior.result, "replayed": True}

    if body.kind == "DEPOSIT" and not body.destination_account:
        raise ApiError(422, "VALIDATION_ERROR", "destination_account is required for DEPOSIT")
    if body.kind in ("WITHDRAW", "TRANSFER") and not body.source_account:
        raise ApiError(422, "VALIDATION_ERROR", "source_account is required")
    if body.kind == "TRANSFER":
        if not body.destination_account:
            raise ApiError(422, "VALIDATION_ERROR", "destination_account is required for TRANSFER")
        if body.source_account == body.destination_account:
            raise ApiError(422, "SAME_ACCOUNT", "Source and destination accounts must differ")

    numbers = sorted({n for n in (body.source_account, body.destination_account) if n})
    # Lock rows in a consistent order to avoid deadlocks between concurrent transfers.
    locked = {a.account_number: a for a in db.scalars(
        select(Account).where(Account.account_number.in_(numbers)).order_by(Account.account_number).with_for_update())}
    for n in numbers:
        if n not in locked:
            raise ApiError(404, "ACCOUNT_NOT_FOUND", f"Account {n} not found")
        if locked[n].status != "ACTIVE":
            raise ApiError(422, "ACCOUNT_INACTIVE", f"Account {n} is not active")

    amount = body.amount.quantize(Decimal("0.01"))
    src = locked.get(body.source_account) if body.source_account else None
    dst = locked.get(body.destination_account) if body.destination_account else None

    # Ownership: the caller must own the account they deposit to / debit from.
    owned = dst if body.kind == "DEPOSIT" else src
    if owned.user_id != user.user_id and not user.is_admin:
        raise ApiError(403, "FORBIDDEN", "You do not have access to this account")

    if src is not None:
        if src.balance < amount:
            raise ApiError(422, "INSUFFICIENT_FUNDS",
                           f"Insufficient funds: available balance is {src.balance} {src.currency}, requested {amount}",
                           {"available_balance": str(src.balance), "requested": str(amount)})
        src.balance = src.balance - amount
    if dst is not None:
        dst.balance = dst.balance + amount

    result = {
        "operation_id": body.operation_id, "kind": body.kind, "amount": str(amount),
        "source": {"account_number": src.account_number, "user_id": src.user_id, "balance_after": str(src.balance)} if src else None,
        "destination": {"account_number": dst.account_number, "user_id": dst.user_id, "balance_after": str(dst.balance)} if dst else None,
        "applied_at": datetime.now(timezone.utc).isoformat(),
    }
    db.add(AppliedOperation(operation_id=body.operation_id, kind=body.kind, result=result))
    try:
        db.commit()  # balances + idempotency record committed atomically
    except IntegrityError:
        db.rollback()  # concurrent duplicate - return the winner's result
        prior = db.get(AppliedOperation, body.operation_id)
        return {**prior.result, "replayed": True}
    log_event(logger, "operation applied", operation_id=body.operation_id, kind=body.kind, amount=str(amount))
    return {**result, "replayed": False}
