"""customer-service: customer profile and KYC status."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Literal, Optional

from fastapi import Depends, FastAPI
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import Date, DateTime, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .common import ApiError, CurrentUser, get_current_user, install_common, log_event, require_admin, setup_logging
from .db import Base, db_healthy, get_db, init_db

logger = setup_logging()


class Customer(Base):
    __tablename__ = "customers"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    email: Mapped[str] = mapped_column(String(255))
    phone: Mapped[str] = mapped_column(String(20))
    address: Mapped[Optional[str]] = mapped_column(String(300), nullable=True)
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date, nullable=True)
    kyc_status: Mapped[str] = mapped_column(String(20), default="PENDING")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class CustomerIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: str = Field(pattern=r"^\+?[0-9]{10,15}$")
    address: Optional[str] = Field(default=None, max_length=300)
    date_of_birth: Optional[date] = None


class KycUpdate(BaseModel):
    kyc_status: Literal["PENDING", "VERIFIED", "REJECTED"]


def to_dict(c: Customer) -> dict:
    return {"customer_id": c.id, "user_id": c.user_id, "full_name": c.full_name, "email": c.email,
            "phone": c.phone, "address": c.address, "date_of_birth": c.date_of_birth,
            "kyc_status": c.kyc_status, "created_at": c.created_at, "updated_at": c.updated_at}


app = FastAPI(title="customer-service", version="1.0.0")
install_common(app, logger)


@app.on_event("startup")
def startup() -> None:
    init_db(logger)


@app.get("/health")
def health():
    ok = db_healthy()
    return {"service": "customer-service", "status": "UP" if ok else "DEGRADED", "checks": {"database": "UP" if ok else "DOWN"}}


@app.post("/customers", status_code=201)
def create_profile(body: CustomerIn, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    customer = Customer(user_id=user.user_id, **body.model_dump())
    db.add(customer)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "PROFILE_EXISTS", "A customer profile already exists for this user")
    log_event(logger, "customer profile created", user_id=user.user_id, customer_id=customer.id)
    return to_dict(customer)


@app.get("/customers/me")
def get_me(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.scalar(select(Customer).where(Customer.user_id == user.user_id))
    if not c:
        raise ApiError(404, "PROFILE_NOT_FOUND", "No customer profile exists for this user. Create one with POST /customers")
    return to_dict(c)


@app.put("/customers/me")
def update_me(body: CustomerIn, user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    c = db.scalar(select(Customer).where(Customer.user_id == user.user_id))
    if not c:
        raise ApiError(404, "PROFILE_NOT_FOUND", "No customer profile exists for this user")
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    c.updated_at = datetime.now(timezone.utc)
    db.commit()
    return to_dict(c)


@app.get("/customers")
def list_customers(_: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    return [to_dict(c) for c in db.scalars(select(Customer).order_by(Customer.created_at.desc()))]


@app.patch("/customers/{customer_id}/kyc")
def update_kyc(customer_id: str, body: KycUpdate, admin: CurrentUser = Depends(require_admin), db: Session = Depends(get_db)):
    c = db.get(Customer, customer_id)
    if not c:
        raise ApiError(404, "NOT_FOUND", "Customer not found")
    c.kyc_status = body.kyc_status
    c.updated_at = datetime.now(timezone.utc)
    db.commit()
    log_event(logger, "kyc status updated", customer_id=c.id, kyc_status=c.kyc_status, by=admin.user_id)
    return to_dict(c)
