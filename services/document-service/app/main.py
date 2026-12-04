"""document-service: upload, list, fetch and delete bank policy documents in Azure Blob Storage.

Azure Blob Storage is this service's data store (container `bank-policies` by default).
All endpoints require the ADMIN role.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone

from azure.core.exceptions import AzureError, ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings
from fastapi import Depends, FastAPI, File, UploadFile
from fastapi.responses import Response

from .common import ApiError, CurrentUser, install_common, log_event, require_admin, setup_logging

logger = setup_logging()
CONNECTION_STRING = os.getenv("AZURE_STORAGE_CONNECTION_STRING", "")
CONTAINER = os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "20")) * 1024 * 1024
ALLOWED = {".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/markdown",
           ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}

_container_client = None


def container():
    global _container_client
    if _container_client is None:
        if not CONNECTION_STRING or "<" in CONNECTION_STRING:
            raise ApiError(503, "BLOB_NOT_CONFIGURED", "AZURE_STORAGE_CONNECTION_STRING is not configured")
        svc = BlobServiceClient.from_connection_string(CONNECTION_STRING)
        cc = svc.get_container_client(CONTAINER)
        try:
            cc.create_container()
            logger.info("created blob container %s", CONTAINER)
        except ResourceExistsError:
            pass
        _container_client = cc
    return _container_client


def safe_name(name: str) -> str:
    base = os.path.basename(name or "").strip()
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.")
    if not base:
        raise ApiError(422, "INVALID_NAME", "Invalid document name")
    return base[:200]


def blob_info(b) -> dict:
    meta = b.metadata or {}
    return {"name": b.name, "blob_path": f"{CONTAINER}/{b.name}", "size_bytes": b.size, "etag": str(b.etag).strip('"'),
            "last_modified": b.last_modified, "content_type": b.content_settings.content_type if b.content_settings else None,
            "uploaded_by": meta.get("uploaded_by"), "uploaded_at": meta.get("uploaded_at")}


app = FastAPI(title="document-service", version="1.0.0")
install_common(app, logger)


@app.get("/health")
def health():
    configured = bool(CONNECTION_STRING) and "<" not in CONNECTION_STRING
    status = "NOT_CONFIGURED"
    if configured:
        try:
            container().get_container_properties()
            status = "UP"
        except Exception as exc:
            status = f"DOWN ({exc.__class__.__name__})"
    return {"service": "document-service", "status": "UP" if status == "UP" else "DEGRADED",
            "checks": {"azure_blob_storage": status, "container": CONTAINER}}


@app.post("/documents", status_code=201)
async def upload(file: UploadFile = File(...), admin: CurrentUser = Depends(require_admin)):
    name = safe_name(file.filename)
    ext = os.path.splitext(name)[1].lower()
    if ext not in ALLOWED:
        raise ApiError(415, "UNSUPPORTED_TYPE", f"Allowed types: {', '.join(sorted(ALLOWED))}")
    data = await file.read()
    if not data:
        raise ApiError(422, "EMPTY_FILE", "Uploaded file is empty")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ApiError(413, "FILE_TOO_LARGE", f"Max upload size is {MAX_UPLOAD_BYTES // (1024 * 1024)} MB")
    try:
        bc = container().get_blob_client(name)
        bc.upload_blob(data, overwrite=True, content_settings=ContentSettings(content_type=ALLOWED[ext]),
                       metadata={"uploaded_by": admin.username or admin.user_id,
                                 "uploaded_at": datetime.now(timezone.utc).isoformat()})
        props = bc.get_blob_properties()
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage error: {exc.__class__.__name__}")
    log_event(logger, "document uploaded", blob=name, size=len(data), by=admin.user_id)
    return {**blob_info(props), "name": name}


@app.get("/documents")
def list_documents(_: CurrentUser = Depends(require_admin)):
    try:
        blobs = [blob_info(b) for b in container().list_blobs(include=["metadata"])]
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage error: {exc.__class__.__name__}")
    return {"container": CONTAINER, "count": len(blobs), "documents": blobs}


@app.get("/documents/{name}")
def fetch_document(name: str, _: CurrentUser = Depends(require_admin)):
    name = safe_name(name)
    try:
        bc = container().get_blob_client(name)
        props = bc.get_blob_properties()
        data = bc.download_blob().readall()
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document {name} not found")
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage error: {exc.__class__.__name__}")
    info = blob_info(props)
    return Response(content=data, media_type=info["content_type"] or "application/octet-stream", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Blob-ETag": info["etag"],
        "X-Blob-Last-Modified": str(info["last_modified"]), "X-Blob-Path": info["blob_path"]})


@app.delete("/documents/{name}")
def delete_document(name: str, admin: CurrentUser = Depends(require_admin)):
    name = safe_name(name)
    try:
        container().delete_blob(name)
    except ResourceNotFoundError:
        raise ApiError(404, "DOCUMENT_NOT_FOUND", f"Document {name} not found")
    except AzureError as exc:
        raise ApiError(502, "BLOB_ERROR", f"Azure Blob Storage error: {exc.__class__.__name__}")
    log_event(logger, "document deleted", blob=name, by=admin.user_id)
    return {"deleted": name, "note": "Run POST /ai/ingest to remove its chunks from the vector database"}
