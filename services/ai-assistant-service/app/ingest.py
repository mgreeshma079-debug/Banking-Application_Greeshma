"""Ingestion pipeline: Azure Blob Storage (via document-service) -> extract -> chunk -> embed -> Qdrant.

Re-ingestion is idempotent:
  * chunk point IDs are deterministic: uuid5(blob_path | content_hash | chunk_index)
  * an unchanged blob (same SHA-256 content hash) is skipped - no new embeddings
  * a changed blob gets new chunks upserted first, then chunks with the old hash deleted
  * chunks of blobs that no longer exist in the container are removed
"""
from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Optional

from qdrant_client.http import models as qm

from .audit import IngestionRun
from .chunking import chunk_pages
from .common import CurrentUser, call_service, correlation_id_var, log_event
from .config import settings
from .db import SessionLocal
from .extract import extract_pages
from .llm import LLMClient
from .vectorstore import VectorStore

logger = logging.getLogger("ingest")
NAMESPACE = uuid.UUID("6f1c5c1e-2b7a-4b8e-9a51-0d6c1b9e7a11")


def run_ingestion(user: CurrentUser, llm: LLMClient, store: VectorStore, chunk_size: Optional[int] = None,
                  chunk_overlap: Optional[int] = None, collection: Optional[str] = None, force: bool = False) -> dict:
    size = chunk_size or settings.chunk_size_tokens
    overlap = chunk_overlap if chunk_overlap is not None else settings.chunk_overlap_tokens
    collection = collection or settings.collection
    started = time.perf_counter()
    run = IngestionRun(triggered_by=user.user_id, correlation_id=correlation_id_var.get(), collection=collection,
                       chunk_size=size, chunk_overlap=overlap)
    log_event(logger, "ingestion started", collection=collection, chunk_size=size, chunk_overlap=overlap, force=force)

    listing = call_service("GET", f"{settings.document_service_url}/documents", user=user, timeout=30).json()
    docs = listing["documents"]
    if not store.exists(collection):
        probe, _ = llm.embed(["dimension probe"], purpose="dimension-probe")
        store.ensure_collection(collection, len(probe[0]))
        log_event(logger, "vector collection created", collection=collection, dim=len(probe[0]))
    previous_paths = store.blob_paths(collection)

    results, total_embedding_tokens = [], 0
    for d in docs:
        name, blob_path = d["name"], d["blob_path"]
        try:
            resp = call_service("GET", f"{settings.document_service_url}/documents/{name}", user=user, timeout=60)
            content = resp.content
            content_hash = hashlib.sha256(content).hexdigest()
            # fingerprint = content + chunking config: changing chunk size also triggers a clean re-index
            fingerprint = f"{content_hash}:{size}:{overlap}"
            prev_fp = store.doc_fingerprint(collection, blob_path)
            if prev_fp == fingerprint and not force:
                results.append({"document": name, "status": "unchanged", "chunks": None})
                log_event(logger, "document unchanged - skipped", document=name)
                continue
            pages = extract_pages(name, content)
            chunks = chunk_pages(pages, size, overlap)
            if not chunks:
                results.append({"document": name, "status": "failed", "error": "no extractable text"})
                continue
            vectors, emb_tokens = llm.embed([c.text for c in chunks], purpose=f"ingest:{name}")
            total_embedding_tokens += emb_tokens
            now = datetime.now(timezone.utc).isoformat()
            points = []
            for c, v in zip(chunks, vectors):
                chunk_id = f"{name}#c{c.index:04d}"
                points.append(qm.PointStruct(
                    id=str(uuid.uuid5(NAMESPACE, f"{blob_path}|{fingerprint}|{c.index}")), vector=v,
                    payload={"document": name, "blob_path": blob_path, "page": c.page_start, "page_start": c.page_start,
                             "page_end": c.page_end, "chunk_id": chunk_id, "chunk_index": c.index, "text": c.text,
                             "token_count": c.token_count, "content_hash": content_hash, "etag": d.get("etag"),
                             "upload_date": d.get("uploaded_at") or str(d.get("last_modified")), "ingested_at": now,
                             "chunk_size": size, "chunk_overlap": overlap, "fingerprint": fingerprint}))
            store.upsert(collection, points)
            store.delete_stale(collection, blob_path, fingerprint)
            status = "reindexed" if prev_fp else "indexed"
            results.append({"document": name, "status": status, "pages": len(pages), "chunks": len(chunks),
                            "embedding_tokens": emb_tokens})
            log_event(logger, "document ingested", document=name, blob_path=blob_path, status=status, pages=len(pages),
                      chunks=len(chunks), embedding_tokens=emb_tokens)
        except Exception as exc:
            logger.exception("ingestion failed for %s", name)
            results.append({"document": name, "status": "failed", "error": f"{exc.__class__.__name__}: {str(exc)[:200]}"})

    current_paths = {d["blob_path"] for d in docs}
    removed = sorted(previous_paths - current_paths)
    for path in removed:
        store.delete_blob(collection, path)
        log_event(logger, "removed chunks of deleted blob", blob_path=path)

    stats = store.stats(collection)
    summary = {"collection": collection, "chunk_size": size, "chunk_overlap": overlap, "documents_in_blob": len(docs),
               "results": results, "removed_documents": removed, "embedding_tokens": total_embedding_tokens,
               "embedding_cost_usd": settings.cost_usd(0, 0, total_embedding_tokens),
               "total_chunks_in_collection": stats["points"], "chunks_per_document": stats["documents"],
               "duration_s": round(time.perf_counter() - started, 2)}
    run.finished_at, run.summary = datetime.now(timezone.utc), summary
    with SessionLocal() as db:
        db.add(run)
        db.commit()
    log_event(logger, "ingestion finished", collection=collection, total_chunks=stats["points"],
              embedding_tokens=total_embedding_tokens)
    return {"ingestion_run_id": run.id, **summary}
