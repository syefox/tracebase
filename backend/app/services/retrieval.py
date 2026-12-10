"""Hybrid retrieval: pgvector cosine + Postgres full-text (ts_rank_cd), fused with
Reciprocal Rank Fusion (k=60), then cross-encoder reranking (top 50 -> top 5) and an
abstention threshold. Every query is hard-scoped to the caller's tenant.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol

from sqlalchemy import func, literal_column, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models import Chunk, Document
from app.services.llm_router import EmbeddingService, get_embedding_service
from app.services.text import STOPWORDS, tokenize

logger = logging.getLogger("tracebase.retrieval")


@dataclass(slots=True)
class RetrievedChunk:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    page: int
    section: str | None
    content: str
    vector_rank: int | None = None
    fts_rank: int | None = None
    rrf_score: float = 0.0
    rerank_score: float = 0.0

    @property
    def label(self) -> str:
        return f"[{self.title}, p. {self.page}]"


@dataclass(slots=True)
class RetrievalResult:
    query: str
    chunks: list[RetrievedChunk]
    candidates: int
    abstain: bool
    top_score: float
    threshold: float = 0.0
    diagnostics: dict[str, object] = field(default_factory=dict)


class Reranker(Protocol):
    name: str

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


class LexicalCrossEncoder:
    """Dependency-free, deterministic joint query/passage scorer (default, offline)."""

    name = "lexical-cross-encoder"

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        from app.services.text import lexical_relevance

        return [lexical_relevance(query, p) for p in passages]


class SentenceTransformersCrossEncoder:  # pragma: no cover - optional heavy dependency
    """Neural cross-encoder (install ``sentence-transformers`` and set RERANKER=cross-encoder)."""

    name = "cross-encoder/ms-marco-MiniLM-L-6-v2"

    def __init__(self) -> None:
        from sentence_transformers import CrossEncoder

        self._model = CrossEncoder(self.name)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        import math

        logits = self._model.predict([(query, p) for p in passages])
        return [1.0 / (1.0 + math.exp(-float(x))) for x in logits]


_reranker: Reranker | None = None


def get_reranker(settings: Settings | None = None) -> Reranker:
    global _reranker
    if _reranker is None:
        settings = settings or get_settings()
        if settings.reranker == "cross-encoder":
            try:
                _reranker = SentenceTransformersCrossEncoder()
            except Exception:  # pragma: no cover
                logger.warning("sentence-transformers unavailable; using lexical cross-encoder")
                _reranker = LexicalCrossEncoder()
        else:
            _reranker = LexicalCrossEncoder()
    return _reranker


def build_tsquery(query: str) -> str | None:
    """OR-combined prefix-free tsquery from sanitized tokens (safe: only [a-z0-9])."""
    terms = [t for t in dict.fromkeys(tokenize(query)) if t not in STOPWORDS and t.isalnum()]
    return " | ".join(terms[:32]) or None


def reciprocal_rank_fusion(
    rankings: Sequence[Sequence[uuid.UUID]], k: int = 60
) -> dict[uuid.UUID, float]:
    scores: dict[uuid.UUID, float] = {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, start=1):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
    return scores


def _base_select(tenant_id: uuid.UUID, document_ids: Sequence[uuid.UUID] | None) -> Any:
    stmt = (
        select(Chunk, Document.title)
        .join(
            Document, (Document.id == Chunk.document_id) & (Document.tenant_id == Chunk.tenant_id)
        )
        .where(Chunk.tenant_id == tenant_id)
    )
    if document_ids:
        stmt = stmt.where(Chunk.document_id.in_(list(document_ids)))
    return stmt


_iterative_scan_supported: bool | None = None


async def _tune_vector_search(db: AsyncSession) -> None:
    """Make HNSW + tenant filter return enough rows (pgvector >= 0.8 iterative scans)."""
    global _iterative_scan_supported
    if _iterative_scan_supported is None:
        version = await db.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        )
        parts = [int(p) for p in str(version or "0.0").split(".")[:2]]
        _iterative_scan_supported = (parts[0], parts[1] if len(parts) > 1 else 0) >= (0, 8)
    await db.execute(text("SET LOCAL hnsw.ef_search = 200"))
    if _iterative_scan_supported:
        await db.execute(text("SET LOCAL hnsw.iterative_scan = relaxed_order"))


async def hybrid_search(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    query: str,
    document_ids: Sequence[uuid.UUID] | None = None,
    embedder: EmbeddingService | None = None,
    reranker: Reranker | None = None,
    settings: Settings | None = None,
) -> RetrievalResult:
    settings = settings or get_settings()
    embedder = embedder or get_embedding_service()
    reranker = reranker or get_reranker(settings)
    n = settings.retrieval_candidates

    query_vec = await embedder.embed_one(query)
    await _tune_vector_search(db)
    distance = Chunk.embedding.cosine_distance(query_vec)
    vector_result = await db.execute(
        _base_select(tenant_id, document_ids).order_by(distance).limit(n)
    )
    vector_rows: list[tuple[Chunk, str]] = [(r[0], r[1]) for r in vector_result.all()]

    fts_rows: list[tuple[Chunk, str]] = []
    tsq = build_tsquery(query)
    if tsq:
        ts_query = func.to_tsquery(literal_column("'english'::regconfig"), tsq)
        rank = func.ts_rank_cd(Chunk.tsv, ts_query)
        fts_result = await db.execute(
            _base_select(tenant_id, document_ids)
            .where(Chunk.tsv.op("@@")(ts_query))
            .order_by(rank.desc())
            .limit(n)
        )
        fts_rows = [(r[0], r[1]) for r in fts_result.all()]

    by_id: dict[uuid.UUID, RetrievedChunk] = {}
    vector_ids: list[uuid.UUID] = []
    fts_ids: list[uuid.UUID] = []
    for ids, rows, attr in (
        (vector_ids, vector_rows, "vector_rank"),
        (fts_ids, fts_rows, "fts_rank"),
    ):
        for position, (chunk, title) in enumerate(rows, start=1):
            if chunk.tenant_id != tenant_id:  # defence in depth; SQL already filters
                continue
            ids.append(chunk.id)
            item = by_id.setdefault(
                chunk.id,
                RetrievedChunk(
                    chunk_id=chunk.id,
                    document_id=chunk.document_id,
                    title=title,
                    page=chunk.page,
                    section=chunk.section,
                    content=chunk.content,
                ),
            )
            setattr(item, attr, position)

    fused = reciprocal_rank_fusion([vector_ids, fts_ids], k=settings.rrf_k)
    candidates = sorted(by_id.values(), key=lambda c: fused[c.chunk_id], reverse=True)[:n]
    for c in candidates:
        c.rrf_score = round(fused[c.chunk_id], 6)

    if candidates:
        passages = [" ".join(x for x in (c.section or "", c.content) if x) for c in candidates]
        for c, score in zip(candidates, reranker.score(query, passages), strict=True):
            c.rerank_score = round(float(score), 6)
        candidates.sort(key=lambda c: (c.rerank_score, c.rrf_score), reverse=True)

    top = candidates[: settings.rerank_top_k]
    top_score = top[0].rerank_score if top else 0.0
    return RetrievalResult(
        query=query,
        chunks=top,
        candidates=len(candidates),
        abstain=top_score < settings.abstention_threshold,
        top_score=top_score,
        threshold=settings.abstention_threshold,
        diagnostics={
            "vector_hits": len(vector_ids),
            "fts_hits": len(fts_ids),
            "reranker": reranker.name,
        },
    )
