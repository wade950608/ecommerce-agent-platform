"""Qdrant hybrid vector store (Dense + Chinese Bigram Sparse IDF + RRF) for policy RAG."""

from __future__ import annotations

import math
import os
import re
import zlib
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI
from qdrant_client import QdrantClient, models

from rag.chunking import Chunk, load_and_chunk_dir

load_dotenv()

COLLECTION_NAME = os.getenv("QDRANT_COLLECTION", "ecommerce_policies")
LOCAL_HASH_DIM = 1024
_TOKEN_RE = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


@dataclass(slots=True)
class CitationHit:
    citation_id: int
    source: str
    section: str
    score: float
    text: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "citation_id": self.citation_id,
            "source": self.source,
            "section": self.section,
            "score": round(self.score, 4),
            "preview": self.text[:140].replace("\n", " "),
            "text": self.text,
        }


def tokenize_bilingual(text: str) -> list[str]:
    """Keep ASCII words/numbers intact and split Chinese runs into bigrams."""
    tokens: list[str] = []
    for m in _TOKEN_RE.findall(text.lower()):
        if m.isascii():
            tokens.append(m)
        elif len(m) == 1:
            tokens.append(m)
        else:
            for i in range(len(m) - 1):
                tokens.append(m[i : i + 2])
    return tokens


def to_sparse_vector(text: str) -> models.SparseVector:
    """Convert bilingual tokens into a Qdrant SparseVector (TF weights; Qdrant applies IDF)."""
    counts = Counter(tokenize_bilingual(text))
    hashed: dict[int, float] = {}
    for tok, cnt in counts.items():
        idx = zlib.crc32(tok.encode("utf-8")) & 0x7FFFFFFF
        tf = 1.0 + math.log(cnt)
        hashed[idx] = hashed.get(idx, 0.0) + tf
    indices = sorted(hashed.keys())
    values = [hashed[i] for i in indices]
    return models.SparseVector(indices=indices, values=values)


def local_hash_embed(texts: list[str], dim: int = LOCAL_HASH_DIM) -> list[list[float]]:
    """Deterministic bilingual dense feature-hashing embedding for offline/CI fallback."""
    vectors: list[list[float]] = []
    for text in texts:
        vec = [0.0] * dim
        counts = Counter(tokenize_bilingual(text))
        for tok, cnt in counts.items():
            h = zlib.crc32(tok.encode("utf-8"))
            idx = h % dim
            sign = 1.0 if ((h >> 8) & 1) == 0 else -1.0
            vec[idx] += sign * (1.0 + math.log(cnt))
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


class Embedder:
    """Supports ollama, openai, or local_hash dense embeddings."""

    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.provider = (provider or os.getenv("EMBEDDING_PROVIDER", "local_hash")).lower()
        self.model = model or os.getenv("EMBEDDING_MODEL", "qwen3-embedding:0.6b")
        if self.provider == "openai":
            self.base_url = base_url or os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
            self.api_key = api_key or os.getenv("OPENAI_API_KEY", "")
            if self.model == "qwen3-embedding:0.6b":
                self.model = "text-embedding-3-small"
        elif self.provider == "ollama":
            self.base_url = base_url or os.getenv("LOCAL_BASE_URL", "http://127.0.0.1:11434/v1")
            self.api_key = api_key or "ollama"
        else:
            self.base_url = ""
            self.api_key = ""

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if self.provider == "local_hash":
            return local_hash_embed(texts)
        client = OpenAI(base_url=self.base_url, api_key=self.api_key or "ollama", timeout=60)
        resp = client.embeddings.create(model=self.model, input=texts)
        return [item.embedding for item in resp.data]


class PolicyVectorStore:
    """Qdrant hybrid store using dense + sparse (IDF) vectors and RRF fusion via query_points()."""

    def __init__(
        self,
        qdrant_url: str | None = None,
        collection_name: str = COLLECTION_NAME,
        embedder: Embedder | None = None,
    ) -> None:
        url = (
            qdrant_url
            if qdrant_url is not None
            else os.getenv("QDRANT_URL", "http://127.0.0.1:6333")
        )
        self.qdrant_url = url
        self.collection_name = collection_name
        self.embedder = embedder or Embedder()
        if url == ":memory:":
            self.client = QdrantClient(":memory:")
        elif url.startswith("path:"):
            self.client = QdrantClient(path=url[5:])
        else:
            self.client = QdrantClient(url=url, timeout=30)

    def collection_ready(self) -> bool:
        try:
            if not self.client.collection_exists(self.collection_name):
                return False
            info = self.client.get_collection(self.collection_name)
            return (info.points_count or 0) > 0
        except Exception:
            return False

    def ingest_chunks(self, chunks: list[Chunk], recreate: bool = True) -> int:
        if not chunks:
            return 0
        dense_vectors = self.embedder.embed([c.text for c in chunks])
        dim = len(dense_vectors[0])
        if recreate and self.client.collection_exists(self.collection_name):
            self.client.delete_collection(self.collection_name)
        if not self.client.collection_exists(self.collection_name):
            self.client.create_collection(
                collection_name=self.collection_name,
                vectors_config={
                    "dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)
                },
                sparse_vectors_config={
                    "sparse": models.SparseVectorParams(modifier=models.Modifier.IDF)
                },
            )
        points = [
            models.PointStruct(
                id=i + 1,
                vector={
                    "dense": d_vec,
                    "sparse": to_sparse_vector(c.text),
                },
                payload={
                    "source": c.source,
                    "section": c.section,
                    "chunk_index": c.chunk_index,
                    "text": c.text,
                },
            )
            for i, (c, d_vec) in enumerate(zip(chunks, dense_vectors, strict=True))
        ]
        self.client.upsert(collection_name=self.collection_name, points=points)
        return len(points)

    def ingest_dir(self, docs_dir: str | Path, recreate: bool = True) -> int:
        chunks = load_and_chunk_dir(docs_dir)
        return self.ingest_chunks(chunks, recreate=recreate)

    def search(
        self,
        query: str,
        top_k: int = 3,
        source_filter: str | None = None,
        min_score: float = 0.0,
    ) -> list[CitationHit]:
        q_dense = self.embedder.embed([query])[0]
        q_sparse = to_sparse_vector(query)
        flt = None
        if source_filter:
            flt = models.Filter(
                must=[
                    models.FieldCondition(
                        key="source", match=models.MatchValue(value=source_filter)
                    )
                ]
            )
        prefetch_limit = max(top_k * 3, 10)
        res = self.client.query_points(
            collection_name=self.collection_name,
            prefetch=[
                models.Prefetch(query=q_dense, using="dense", limit=prefetch_limit, filter=flt),
                models.Prefetch(query=q_sparse, using="sparse", limit=prefetch_limit, filter=flt),
            ],
            query=models.FusionQuery(fusion=models.Fusion.RRF),
            limit=top_k,
        )
        hits: list[CitationHit] = []
        for idx, pt in enumerate(res.points, start=1):
            score = float(pt.score or 0.0)
            if score < min_score:
                continue
            payload = pt.payload or {}
            hits.append(
                CitationHit(
                    citation_id=idx,
                    source=str(payload.get("source", "unknown")),
                    section=str(payload.get("section", "")),
                    score=score,
                    text=str(payload.get("text", "")),
                )
            )
        return hits
