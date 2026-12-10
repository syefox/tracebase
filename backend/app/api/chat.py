import json
from collections.abc import AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import AsyncSessionLocal
from app.core.metrics import record_rag
from app.core.observability import get_tracer
from app.core.rate_limit import limiter
from app.core.security import CurrentTenant, DbSession
from app.schemas.chat import ChatRequest, ChatResponse, CitationOut, RouteOut
from app.services.audit import record_audit
from app.services.llm_router import ABSTENTION_MESSAGE
from app.services.rag import RagAnswer, abstention, answer_question, citations_for, start_rag

router = APIRouter(prefix="/api/chat", tags=["chat"])
settings = get_settings()


def to_response(result: RagAnswer) -> ChatResponse:
    return ChatResponse(
        answer=result.answer,
        abstained=result.abstained,
        citations=[CitationOut.model_validate(c, from_attributes=True) for c in result.citations],
        route=RouteOut(
            provider=result.route.provider, model=result.route.model, tier=result.route.tier
        ),
        top_score=result.top_score,
        latency_ms=result.latency_ms,
    )


def _sse(event: str, data: object) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@router.post("", response_model=ChatResponse)
@limiter.limit(settings.rate_limit_chat)
async def chat(
    request: Request, body: ChatRequest, ctx: CurrentTenant, db: DbSession
) -> ChatResponse:
    with get_tracer().span(
        "rag.chat", input=body.question, metadata={"tenant_id": str(ctx.tenant_id)}
    ) as span:
        result = await answer_question(
            db, tenant_id=ctx.tenant_id, question=body.question, document_ids=body.document_ids
        )
        span.update(output=result.answer, metadata=_trace_meta(result))
    _audit(db, ctx, body.question, result)
    await db.commit()
    return to_response(result)


@router.post("/stream")
@limiter.limit(settings.rate_limit_chat)
async def chat_stream(
    request: Request, body: ChatRequest, ctx: CurrentTenant, db: DbSession
) -> StreamingResponse:
    """Server-Sent Events: meta -> citations -> token* -> done (validated final answer)."""
    session = await start_rag(
        db, tenant_id=ctx.tenant_id, question=body.question, document_ids=body.document_ids
    )

    async def events() -> AsyncIterator[str]:
        if session.abstain:
            result = abstention(session.retrieval, session.skipped_route())
            yield _sse(
                "meta", {"route": _route(result), "abstained": True, "top_score": result.top_score}
            )
            yield _sse("citations", [])
            yield _sse("token", {"text": ABSTENTION_MESSAGE})
        else:
            try:
                route, iterator = await session.stream()
            except RuntimeError as exc:
                yield _sse("error", {"detail": str(exc)})
                return
            yield _sse(
                "meta",
                {
                    "route": {"provider": route.provider, "model": route.model, "tier": route.tier},
                    "abstained": False,
                    "top_score": session.retrieval.top_score,
                },
            )
            yield _sse(
                "citations",
                [
                    CitationOut.model_validate(c, from_attributes=True).model_dump(mode="json")
                    for c in citations_for(session.retrieval.chunks)
                ],
            )
            parts: list[str] = []
            async for token in iterator:
                parts.append(token)
                yield _sse("token", {"text": token})
            result = session.finalize(route, "".join(parts))
        # The request-scoped session may already be closed once streaming begins,
        # so the audit row is written with a dedicated session.
        with get_tracer().span(
            "rag.chat_stream", input=body.question, metadata=_trace_meta(result)
        ) as span:
            span.update(output=result.answer)
        async with AsyncSessionLocal() as audit_db:
            _audit(audit_db, ctx, body.question, result)
            await audit_db.commit()
        yield _sse("done", to_response(result).model_dump(mode="json"))

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _route(result: RagAnswer) -> dict[str, str]:
    return {
        "provider": result.route.provider,
        "model": result.route.model,
        "tier": result.route.tier,
    }


def _trace_meta(result: RagAnswer) -> dict[str, object]:
    return {
        "abstained": result.abstained,
        "top_score": result.top_score,
        "provider": result.route.provider,
        "model": result.route.model,
        "tier": result.route.tier,
        "citations": [c.ref for c in result.citations],
        "retrieval": result.retrieval.diagnostics,
    }


def _audit(db: AsyncSession, ctx: CurrentTenant, question: str, result: RagAnswer) -> None:
    record_rag(result.abstained, result.top_score, result.route.provider, result.route.tier)
    record_audit(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="chat.query",
        resource_type="chat",
        details={
            "question": question[:500],
            "abstained": result.abstained,
            "top_score": result.top_score,
            "citations": [c.ref for c in result.citations],
            "provider": result.route.provider,
        },
    )
