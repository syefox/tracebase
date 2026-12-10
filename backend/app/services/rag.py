"""Cited answer generation with hard abstention and citation validation."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.llm_router import (
    ABSTENTION_MESSAGE,
    ContextBlock,
    GenerationRequest,
    LLMRouter,
    RouteDecision,
    get_llm_router,
)
from app.services.retrieval import RetrievalResult, RetrievedChunk, hybrid_search

CITATION_RE = re.compile(r"\[([^\[\]]+?), p\. ?(\d+)\]")


@dataclass(slots=True)
class CitationRef:
    ref: str
    document_id: uuid.UUID
    title: str
    page: int
    chunk_id: uuid.UUID
    score: float
    snippet: str


@dataclass(slots=True)
class RagAnswer:
    answer: str
    abstained: bool
    citations: list[CitationRef]
    route: RouteDecision
    top_score: float
    retrieval: RetrievalResult
    latency_ms: int = 0
    invalid_citations: list[str] = field(default_factory=list)


def citations_for(chunks: Sequence[RetrievedChunk]) -> list[CitationRef]:
    seen: set[tuple[uuid.UUID, int]] = set()
    out: list[CitationRef] = []
    for c in chunks:
        key = (c.document_id, c.page)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            CitationRef(
                ref=c.label,
                document_id=c.document_id,
                title=c.title,
                page=c.page,
                chunk_id=c.chunk_id,
                score=c.rerank_score,
                snippet=c.content[:280],
            )
        )
    return out


def validate_citations(
    answer: str, chunks: Sequence[RetrievedChunk]
) -> tuple[str, list[CitationRef], list[str]]:
    """Keep only citations that match retrieved chunk metadata; strip fabricated ones."""
    allowed = {(c.title.strip().lower(), c.page) for c in chunks}
    by_key = {(c.title.strip().lower(), c.page): c for c in reversed(list(chunks))}
    valid: list[RetrievedChunk] = []
    invalid: list[str] = []

    def _check(match: re.Match[str]) -> str:
        key = (match.group(1).strip().lower(), int(match.group(2)))
        if key in allowed:
            valid.append(by_key[key])
            return f"[{by_key[key].title}, p. {key[1]}]"
        invalid.append(match.group(0))
        return ""

    cleaned = re.sub(r"\s{2,}", " ", CITATION_RE.sub(_check, answer)).strip()
    return cleaned, citations_for(valid), invalid


def abstention(retrieval: RetrievalResult, route: RouteDecision) -> RagAnswer:
    return RagAnswer(
        answer=ABSTENTION_MESSAGE,
        abstained=True,
        citations=[],
        route=route,
        top_score=retrieval.top_score,
        retrieval=retrieval,
    )


@dataclass
class RagSession:
    """One question: retrieval up-front, then streamed generation, then validation."""

    question: str
    retrieval: RetrievalResult
    router: LLMRouter
    started: float = field(default_factory=time.perf_counter)

    @property
    def abstain(self) -> bool:
        return self.retrieval.abstain or not self.retrieval.chunks

    def request(self) -> GenerationRequest:
        return GenerationRequest(
            question=self.question,
            contexts=[ContextBlock(c.label, c.content) for c in self.retrieval.chunks],
        )

    def skipped_route(self) -> RouteDecision:
        return RouteDecision(
            "none", "abstained-before-generation", self.router.choose_tier(self.question)
        )

    async def stream(self) -> tuple[RouteDecision, AsyncIterator[str]]:
        return await self.router.stream(self.request())

    def finalize(self, route: RouteDecision, raw_answer: str) -> RagAnswer:
        latency = int((time.perf_counter() - self.started) * 1000)
        text = raw_answer.strip()
        if not text or ABSTENTION_MESSAGE.lower().rstrip(".") in text.lower():
            result = abstention(self.retrieval, route)
            result.latency_ms = latency
            return result
        cleaned, cites, invalid = validate_citations(text, self.retrieval.chunks)
        if not cites:
            # Fail closed: an answer that cannot be grounded is never returned.
            result = abstention(self.retrieval, route)
            result.invalid_citations = invalid
            result.latency_ms = latency
            return result
        return RagAnswer(
            answer=cleaned,
            abstained=False,
            citations=cites,
            route=route,
            top_score=self.retrieval.top_score,
            retrieval=self.retrieval,
            latency_ms=latency,
            invalid_citations=invalid,
        )


async def start_rag(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    question: str,
    document_ids: Sequence[uuid.UUID] | None = None,
    router: LLMRouter | None = None,
) -> RagSession:
    retrieval = await hybrid_search(
        db, tenant_id=tenant_id, query=question, document_ids=document_ids
    )
    return RagSession(question=question, retrieval=retrieval, router=router or get_llm_router())


async def answer_question(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    question: str,
    document_ids: Sequence[uuid.UUID] | None = None,
    router: LLMRouter | None = None,
) -> RagAnswer:
    session = await start_rag(
        db, tenant_id=tenant_id, question=question, document_ids=document_ids, router=router
    )
    if session.abstain:
        result = abstention(session.retrieval, session.skipped_route())
        result.latency_ms = int((time.perf_counter() - session.started) * 1000)
        return result
    route, iterator = await session.stream()
    raw = "".join([part async for part in iterator])
    return session.finalize(route, raw)
