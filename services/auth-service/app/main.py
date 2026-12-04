"""auth-service: registration, login, JWT issue/validation, roles (CUSTOMER, ADMIN)."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, FastAPI, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import DateTime, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .common import (JWT_ALGORITHM, JWT_SECRET, ApiError, CurrentUser, get_current_user,
                     install_common, log_event, setup_logging)
from .db import Base, SessionLocal, db_healthy, get_db, init_db
from .events import publish_best_effort

logger = setup_logging()
TOKEN_TTL_MINUTES = int(os.getenv("JWT_TTL_MINUTES", "60"))


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[str] = mapped_column(String(20), default="CUSTOMER")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[a-zA-Z0-9_.-]+$")
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    username: str
    password: str


def hash_password(pw: str) -> str:
    return bcrypt.hashpw(pw.encode(), bcrypt.gensalt()).decode()


def verify_password(pw: str, hashed: str) -> bool:
    return bcrypt.checkpw(pw.encode(), hashed.encode())


def issue_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    claims = {"sub": user.id, "username": user.username, "role": user.role,
              "iat": now, "exp": now + timedelta(minutes=TOKEN_TTL_MINUTES), "iss": "auth-service"}
    return jwt.encode(claims, JWT_SECRET, algorithm=JWT_ALGORITHM)


def seed_admin() -> None:
    username = os.getenv("ADMIN_USERNAME", "admin")
    password = os.getenv("ADMIN_PASSWORD")
    if not password:
        logger.warning("ADMIN_PASSWORD not set - no admin user seeded")
        return
    with SessionLocal() as db:
        if db.scalar(select(User).where(User.username == username)):
            return
        db.add(User(username=username, email=f"{username}@bank.local", password_hash=hash_password(password), role="ADMIN"))
        db.commit()
        logger.info("admin user seeded")


app = FastAPI(title="auth-service", version="1.0.0")
install_common(app, logger)


@app.on_event("startup")
def startup() -> None:
    init_db(logger)
    seed_admin()


@app.get("/health")
def health():
    ok = db_healthy()
    return {"service": "auth-service", "status": "UP" if ok else "DEGRADED", "checks": {"database": "UP" if ok else "DOWN"}}


@app.post("/auth/register", status_code=201)
def register(body: RegisterRequest, db: Session = Depends(get_db)):
    user = User(username=body.username, email=str(body.email).lower(), password_hash=hash_password(body.password), role="CUSTOMER")
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(409, "USER_EXISTS", "Username or email is already registered")
    log_event(logger, "user registered", user_id=user.id)
    return {"user_id": user.id, "username": user.username, "role": user.role}


@app.post("/auth/login")
def login(body: LoginRequest, request: Request, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.username == body.username))
    if not user or not verify_password(body.password, user.password_hash):
        log_event(logger, "login failed")
        raise ApiError(401, "INVALID_CREDENTIALS", "Invalid username or password")
    token = issue_token(user)
    log_event(logger, "login success", user_id=user.id)
    publish_best_effort("user.login", {"user_id": user.id, "username": user.username,
                                       "client_ip": request.client.host if request.client else None})
    return {"access_token": token, "token_type": "Bearer", "expires_in": TOKEN_TTL_MINUTES * 60,
            "user_id": user.id, "role": user.role}


@app.get("/auth/validate")
def validate(user: CurrentUser = Depends(get_current_user)):
    """Used by the api-gateway to validate a bearer token."""
    return {"valid": True, "user_id": user.user_id, "username": user.username, "role": user.role}


@app.get("/auth/me")
def me(user: CurrentUser = Depends(get_current_user), db: Session = Depends(get_db)):
    u = db.get(User, user.user_id)
    if not u:
        raise ApiError(404, "NOT_FOUND", "User not found")
    return {"user_id": u.id, "username": u.username, "email": u.email, "role": u.role, "created_at": u.created_at}
