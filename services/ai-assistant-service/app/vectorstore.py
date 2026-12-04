"""Qdrant vector database wrapper (local container)."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm


@dataclass
class Hit:
    score: float
    payload: dict
    id: str


class VectorStore:
    def __init__(self, url: str):
        self.client = QdrantClient(url=url, timeout=30)

    def healthy(self) -> bool:
        try:
            self.client.get_collections()
            return True
        except Exception:
            return False

    def exists(self, collection: str) -> bool:
        return self.client.collection_exists(collection)

    def ensure_collection(self, collection: str, dim: int) -> None:
        if self.exists(collection):
            return
        self.client.create_collection(collection, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE))
        for f in ("blob_path", "document", "content_hash", "fingerprint"):
            self.client.create_payload_index(collection, field_name=f, field_schema=qm.PayloadSchemaType.KEYWORD)

    @staticmethod
    def _blob_filter(blob_path: str) -> qm.Filter:
        return qm.Filter(must=[qm.FieldCondition(key="blob_path", match=qm.MatchValue(value=blob_path))])

    def doc_fingerprint(self, collection: str, blob_path: str) -> str | None:
        """Fingerprint (content hash + chunk config) of the indexed version of a blob, if any."""
        points, _ = self.client.scroll(collection, scroll_filter=self._blob_filter(blob_path), limit=1,
                                       with_payload=["fingerprint", "content_hash"], with_vectors=False)
        if not points:
            return None
        return points[0].payload.get("fingerprint") or points[0].payload.get("content_hash")

    def upsert(self, collection: str, points: list[qm.PointStruct]) -> None:
        for i in range(0, len(points), 64):
            self.client.upsert(collection, points=points[i:i + 64], wait=True)

    def delete_stale(self, collection: str, blob_path: str, keep_fingerprint: str) -> None:
        """Delete chunks of a blob from older versions (different content or chunking config)."""
        self.client.delete(collection, points_selector=qm.FilterSelector(filter=qm.Filter(
            must=[qm.FieldCondition(key="blob_path", match=qm.MatchValue(value=blob_path))],
            must_not=[qm.FieldCondition(key="fingerprint", match=qm.MatchValue(value=keep_fingerprint))])), wait=True)

    def delete_blob(self, collection: str, blob_path: str) -> None:
        self.client.delete(collection, points_selector=qm.FilterSelector(filter=self._blob_filter(blob_path)), wait=True)

    def _all_payloads(self, collection: str, fields: list[str]) -> list[dict]:
        out, offset = [], None
        while True:
            points, offset = self.client.scroll(collection, limit=256, offset=offset, with_payload=fields, with_vectors=False)
            out.extend(p.payload for p in points)
            if offset is None:
                return out

    def blob_paths(self, collection: str) -> set[str]:
        if not self.exists(collection):
            return set()
        return {p["blob_path"] for p in self._all_payloads(collection, ["blob_path"])}

    def search(self, collection: str, vector: list[float], top_k: int) -> list[Hit]:
        if not self.exists(collection):
            return []
        res = self.client.query_points(collection, query=vector, limit=top_k, with_payload=True)
        return [Hit(score=p.score, payload=p.payload, id=str(p.id)) for p in res.points]

    def stats(self, collection: str) -> dict:
        if not self.exists(collection):
            return {"collection": collection, "exists": False, "points": 0, "documents": {}}
        info = self.client.get_collection(collection)
        payloads = self._all_payloads(collection, ["document", "upload_date", "ingested_at", "chunk_size"])
        per_doc = Counter(p["document"] for p in payloads)
        return {"collection": collection, "exists": True, "points": self.client.count(collection, exact=True).count,
                "vector_size": info.config.params.vectors.size, "distance": str(info.config.params.vectors.distance),
                "documents": dict(sorted(per_doc.items())), "document_count": len(per_doc)}
