"""Prometheus metrics (exposed at GET /metrics)."""

import time
from collections.abc import Awaitable, Callable

from prometheus_client import CollectorRegistry, Counter, Histogram
from starlette.requests import Request
from starlette.responses import Response

REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS = Counter(
    "tracebase_http_requests_total",
    "HTTP requests by method, route template and status code",
    ["method", "route", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "tracebase_http_request_duration_seconds",
    "HTTP request latency by route template",
    ["route"],
    registry=REGISTRY,
)
RAG_QUERIES = Counter(
    "tracebase_rag_queries_total",
    "RAG questions by outcome (answered / abstained)",
    ["outcome"],
    registry=REGISTRY,
)
RAG_TOP_SCORE = Histogram(
    "tracebase_rag_top_rerank_score",
    "Top reranked relevance score per question",
    buckets=(0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0),
    registry=REGISTRY,
)
LLM_ROUTES = Counter(
    "tracebase_llm_requests_total",
    "LLM generations by provider and tier",
    ["provider", "tier"],
    registry=REGISTRY,
)
DOCUMENTS_INGESTED = Counter(
    "tracebase_documents_ingested_total",
    "Uploads by dedup outcome",
    ["duplicate"],
    registry=REGISTRY,
)
WORKFLOW_RUNS = Counter(
    "tracebase_workflow_runs_total",
    "Extraction workflow transitions",
    ["event"],
    registry=REGISTRY,
)


def record_rag(abstained: bool, top_score: float, provider: str, tier: str) -> None:
    RAG_QUERIES.labels("abstained" if abstained else "answered").inc()
    RAG_TOP_SCORE.observe(top_score)
    if provider != "none":
        LLM_ROUTES.labels(provider, tier).inc()


async def metrics_middleware(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    start = time.perf_counter()
    response = await call_next(request)
    route = request.scope.get("route")
    template = getattr(route, "path", None) or (
        "/mcp" if request.url.path.startswith("/mcp") else "unmatched"
    )
    HTTP_REQUESTS.labels(request.method, template, str(response.status_code)).inc()
    HTTP_LATENCY.labels(template).observe(time.perf_counter() - start)
    return response
