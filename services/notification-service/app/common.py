"""Shared service plumbing (each service keeps its own copy - no shared code dependency).

Provides: JSON structured logging with correlation IDs, a correlation-ID middleware,
structured JSON error responses, JWT verification dependencies and an HTTP client
helper with timeouts and clear upstream error mapping.
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
import jwt
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

SERVICE_NAME = os.getenv("SERVICE_NAME", "service")
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "5"))
CORRELATION_HEADER = "X-Correlation-ID"

correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


# --------------------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "service": SERVICE_NAME,
            "correlation_id": correlation_id_var.get(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    for noisy in ("uvicorn.access", "httpx", "httpcore", "pika", "azure", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(SERVICE_NAME)


def log_event(logger: logging.Logger, msg: str, level: int = logging.INFO, **fields: Any) -> None:
    logger.log(level, msg, extra={"extra_fields": fields})


# --------------------------------------------------------------------------- errors
class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details


def error_body(status: int, code: str, message: str, details: Any = None) -> dict:
    return {
        "error": {
            "status": status,
            "code": code,
            "message": message,
            "details": details,
            "correlation_id": correlation_id_var.get(),
            "service": SERVICE_NAME,
        }
    }


def install_common(app: FastAPI, logger: logging.Logger) -> None:
    """Install correlation-ID middleware and JSON error handlers."""

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        cid = request.headers.get(CORRELATION_HEADER) or str(uuid.uuid4())
        token = correlation_id_var.set(cid)
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # pragma: no cover - safety net
            logger.exception("unhandled error")
            response = JSONResponse(status_code=500, content=error_body(500, "INTERNAL_ERROR", "Unexpected server error"))
        elapsed_ms = round((time.perf_counter() - start) * 1000, 1)
        response.headers[CORRELATION_HEADER] = cid
        if request.url.path != "/health":
            log_event(logger, "request", method=request.method, path=request.url.path,
                      status=response.status_code, latency_ms=elapsed_ms)
        correlation_id_var.reset(token)
        return response

    @app.exception_handler(ApiError)
    async def api_error_handler(_: Request, exc: ApiError):
        return JSONResponse(status_code=exc.status, content=error_body(exc.status, exc.code, exc.message, exc.details))

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(_: Request, exc: StarletteHTTPException):
        code = {401: "UNAUTHORIZED", 403: "FORBIDDEN", 404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(status_code=exc.status_code, content=error_body(exc.status_code, code, str(exc.detail)))

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(_: Request, exc: RequestValidationError):
        details = [{"field": ".".join(str(p) for p in e.get("loc", [])), "message": e.get("msg")} for e in exc.errors()]
        return JSONResponse(status_code=422, content=error_body(422, "VALIDATION_ERROR", "Request validation failed", details))

    @app.exception_handler(Exception)
    async def unhandled_handler(_: Request, exc: Exception):
        logger.exception("unhandled error: %s", exc)
        return JSONResponse(status_code=500, content=error_body(500, "INTERNAL_ERROR", "Unexpected server error"))


# --------------------------------------------------------------------------- auth
class CurrentUser(dict):
    @property
    def user_id(self) -> str:
        return self["user_id"]

    @property
    def role(self) -> str:
        return self["role"]

    @property
    def username(self) -> str:
        return self.get("username", "")

    @property
    def token(self) -> str:
        return self.get("token", "")

    @property
    def is_admin(self) -> bool:
        return self["role"] == "ADMIN"


def decode_token(token: str) -> CurrentUser:
    if not JWT_SECRET:
        raise ApiError(500, "CONFIG_ERROR", "JWT_SECRET is not configured")
    try:
        claims = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.ExpiredSignatureError:
        raise ApiError(401, "TOKEN_EXPIRED", "Access token has expired")
    except jwt.InvalidTokenError:
        raise ApiError(401, "INVALID_TOKEN", "Access token is invalid")
    return CurrentUser(user_id=claims["sub"], role=claims.get("role", "CUSTOMER"),
                       username=claims.get("username", ""), token=token)


def get_current_user(request: Request) -> CurrentUser:
    auth = request.headers.get("Authorization", "")
    if not auth.lower().startswith("bearer "):
        raise ApiError(401, "UNAUTHORIZED", "Missing bearer token")
    return decode_token(auth.split(" ", 1)[1].strip())


def require_admin(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not user.is_admin:
        raise ApiError(403, "FORBIDDEN", "ADMIN role required")
    return user


# --------------------------------------------------------------------------- outbound HTTP
def outbound_headers(user: Optional[CurrentUser] = None) -> dict:
    headers = {CORRELATION_HEADER: correlation_id_var.get()}
    if user is not None and user.token:
        headers["Authorization"] = f"Bearer {user.token}"
    return headers


def call_service(method: str, url: str, user: Optional[CurrentUser] = None,
                 timeout: float = HTTP_TIMEOUT_SECONDS, **kwargs) -> httpx.Response:
    """Synchronous REST call with timeout. Upstream failures become clear ApiErrors.

    Non-2xx upstream responses are re-raised with the upstream status and error code so
    that e.g. a 403 from account-service surfaces as a 403 to the client.
    """
    headers = outbound_headers(user)
    headers.update(kwargs.pop("headers", {}) or {})
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, headers=headers, **kwargs)
    except httpx.TimeoutException:
        raise ApiError(504, "UPSTREAM_TIMEOUT", f"Timed out calling {url.split('/')[2]}")
    except httpx.HTTPError as exc:
        raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"Could not reach {url.split('/')[2]}: {exc.__class__.__name__}")
    if resp.status_code >= 400:
        try:
            err = resp.json().get("error", {})
        except ValueError:
            err = {}
        raise ApiError(resp.status_code, err.get("code", "UPSTREAM_ERROR"),
                       err.get("message", f"Upstream returned {resp.status_code}"), err.get("details"))
    return resp
