"""api-gateway: single entry point - routing, token validation (via auth-service), rate limiting."""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import time
import uuid
from collections import defaultdict, deque
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from .common import CORRELATION_HEADER, correlation_id_var, error_body, log_event, setup_logging

logger = setup_logging()

SERVICES = {
    "auth-service": os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000"),
    "customer-service": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),
    "account-service": os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"),
    "transaction-service": os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"),
    "notification-service": os.getenv("NOTIFICATION_SERVICE_URL", "http://notification-service:8000"),
    "document-service": os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"),
    "ai-assistant-service": os.getenv("AI_SERVICE_URL", "http://ai-assistant-service:8000"),
}
ROUTES = [  # order matters: statement lives in transaction-service
    (re.compile(r"^/auth(/|$)"), "auth-service"),
    (re.compile(r"^/customers(/|$)"), "customer-service"),
    (re.compile(r"^/accounts/[^/]+/statement/?$"), "transaction-service"),
    (re.compile(r"^/accounts(/|$)"), "account-service"),
    (re.compile(r"^/transactions(/|$)"), "transaction-service"),
    (re.compile(r"^/notifications(/|$)"), "notification-service"),
    (re.compile(r"^/documents(/|$)"), "document-service"),
    (re.compile(r"^/ai(/|$)"), "ai-assistant-service"),
]
PUBLIC = {("POST", "/auth/register"), ("POST", "/auth/login")}
ADMIN_ONLY = [(None, re.compile(p)) for p in (r"^/documents", r"^/ai/ingest", r"^/ai/audit", r"^/ai/usage",
                                                r"^/ai/collection", r"^/notifications/all", r"^/customers/[^/]+/kyc")]
ADMIN_ONLY.append(({"GET"}, re.compile(r"^/customers/?$")))  # list all customers; POST /customers is the customer's own profile
HOP_BY_HOP = {"host", "content-length", "connection", "keep-alive", "transfer-encoding", "upgrade", "te", "trailer"}

RATE_LIMIT = int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))
TOKEN_CACHE_SECONDS = float(os.getenv("TOKEN_CACHE_SECONDS", "30"))
_windows: dict[str, deque] = defaultdict(deque)
_token_cache: dict[str, tuple[float, dict]] = {}
client: httpx.AsyncClient | None = None

app = FastAPI(title="api-gateway", version="1.0.0")
STATIC = Path(__file__).parent / "static"


def err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content=error_body(status, code, message),
                        headers={CORRELATION_HEADER: correlation_id_var.get()})


def rate_limited(key: str) -> bool:
    now = time.monotonic()
    window = _windows[key]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= RATE_LIMIT:
        return True
    window.append(now)
    return False


async def validate_token(auth_header: str) -> dict | None:
    """Validate the JWT with auth-service (short cache to avoid a call per request)."""
    key = hashlib.sha256(auth_header.encode()).hexdigest()
    cached = _token_cache.get(key)
    if cached and time.monotonic() - cached[0] < TOKEN_CACHE_SECONDS:
        return cached[1]
    resp = await client.get(f"{SERVICES['auth-service']}/auth/validate",
                            headers={"Authorization": auth_header, CORRELATION_HEADER: correlation_id_var.get()}, timeout=5)
    if resp.status_code != 200:
        return None
    claims = resp.json()
    _token_cache[key] = (time.monotonic(), claims)
    return claims


@app.on_event("startup")
async def startup() -> None:
    global client
    client = httpx.AsyncClient()


@app.on_event("shutdown")
async def shutdown() -> None:
    await client.aclose()


@app.get("/")
async def ui():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
async def health():
    async def check(name: str, url: str):
        try:
            r = await client.get(f"{url}/health", timeout=3)
            body = r.json()
            return name, {"status": body.get("status", "UNKNOWN"), "checks": body.get("checks")}
        except Exception as exc:
            return name, {"status": "DOWN", "error": exc.__class__.__name__}

    results = dict(await asyncio.gather(*(check(n, u) for n, u in SERVICES.items())))
    all_up = all(v["status"] == "UP" for v in results.values())
    return {"service": "api-gateway", "status": "UP" if all_up else "DEGRADED", "services": results}


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(path: str, request: Request):
    cid = request.headers.get(CORRELATION_HEADER) or str(uuid.uuid4())
    token = correlation_id_var.set(cid)
    start = time.perf_counter()
    response = await _proxy(request)
    response.headers[CORRELATION_HEADER] = cid
    log_event(logger, "gateway request", method=request.method, path=request.url.path,
              status=response.status_code, latency_ms=round((time.perf_counter() - start) * 1000, 1))
    correlation_id_var.reset(token)
    return response


async def _proxy(request: Request) -> Response:
    path = "/" + request.url.path.lstrip("/")
    if path.startswith("/internal"):
        return err(404, "NOT_FOUND", "Route not found")
    target = next((svc for rx, svc in ROUTES if rx.match(path)), None)
    if target is None:
        return err(404, "NOT_FOUND", f"No route for {path}")

    client_key = request.client.host if request.client else "anon"
    claims = None
    if (request.method, path.rstrip("/")) not in PUBLIC:
        auth = request.headers.get("Authorization", "")
        if not auth.lower().startswith("bearer "):
            return err(401, "UNAUTHORIZED", "Missing bearer token")
        try:
            claims = await validate_token(auth)
        except httpx.HTTPError:
            return err(503, "AUTH_UNAVAILABLE", "auth-service is unavailable")
        if not claims:
            return err(401, "INVALID_TOKEN", "Token is invalid or expired")
        client_key = f"user:{claims['user_id']}"
        admin_route = any(rx.match(path) and (methods is None or request.method in methods) for methods, rx in ADMIN_ONLY)
        if admin_route and claims.get("role") != "ADMIN":
            return err(403, "FORBIDDEN", "ADMIN role required")

    if rate_limited(client_key):
        return err(429, "RATE_LIMITED", f"Gateway rate limit of {RATE_LIMIT} requests/minute exceeded")

    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP_BY_HOP}
    headers[CORRELATION_HEADER] = correlation_id_var.get()
    headers["X-Forwarded-For"] = request.client.host if request.client else ""
    timeout = 300 if path.startswith("/ai/ingest") else 90 if path.startswith("/ai") else 15
    try:
        upstream = await client.request(request.method, f"{SERVICES[target]}{path}", params=request.query_params,
                                        content=await request.body(), headers=headers, timeout=timeout)
    except httpx.TimeoutException:
        return err(504, "UPSTREAM_TIMEOUT", f"{target} did not respond in time")
    except httpx.HTTPError:
        return err(503, "UPSTREAM_UNAVAILABLE", f"{target} is unavailable")
    passthrough = {k: v for k, v in upstream.headers.items()
                   if k.lower() in ("content-type", "content-disposition", "retry-after") or k.lower().startswith("x-")}
    return Response(content=upstream.content, status_code=upstream.status_code, headers=passthrough)
