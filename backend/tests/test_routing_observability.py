"""Hybrid router, provider fallback, rate limiting, /metrics and tracing hooks."""

from collections.abc import AsyncIterator

import httpx
import pytest

from app.core.config import Settings, get_settings
from app.core.observability import Tracer
from app.core.rate_limit import limiter
from app.services.llm_router import (
    ContextBlock,
    EmbeddingService,
    GenerationRequest,
    LLMRouter,
    MockProvider,
    Tier,
)
from tests.conftest import RegisterFn


def _settings(**overrides: object) -> Settings:
    return get_settings().model_copy(update=overrides)


def test_tier_routing_compact_vs_frontier() -> None:
    router = LLMRouter(settings=_settings())
    assert router.choose_tier("What is the paid leave allowance?") == "compact"
    assert router.choose_tier("Compare the leave policy with the travel policy") == "frontier"
    assert router.choose_tier("Why did revenue grow?") == "frontier"
    long_q = " ".join(["word"] * 30) + "?"
    assert router.choose_tier(long_q) == "frontier"


def test_provider_selection() -> None:
    assert [p.name for p in LLMRouter(settings=_settings(llm_provider="mock")).providers()] == [
        "mock"
    ]
    # Pinned but unconfigured -> safe mock fallback.
    assert [p.name for p in LLMRouter(settings=_settings(llm_provider="openai")).providers()] == [
        "mock"
    ]
    auto = LLMRouter(
        settings=_settings(
            llm_provider="auto",
            anthropic_api_key="sk-ant-test",
            openai_api_key="sk-test",
            ollama_base_url="http://ollama:11434",
        )
    )
    assert [p.name for p in auto.providers()] == ["anthropic", "openai", "ollama", "mock"]
    pinned = LLMRouter(settings=_settings(llm_provider="anthropic", anthropic_api_key="sk-ant-x"))
    assert [p.name for p in pinned.providers()] == ["anthropic", "mock"]
    assert pinned.providers()[0].model_for("compact") == get_settings().anthropic_compact_model


class _BrokenProvider:
    name = "broken"

    def model_for(self, tier: Tier) -> str:
        return f"broken-{tier}"

    async def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]:
        raise httpx.ConnectError("provider down")
        yield ""  # pragma: no cover


async def test_router_falls_back_to_next_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    router = LLMRouter(settings=_settings())
    monkeypatch.setattr(router, "providers", lambda: [_BrokenProvider(), MockProvider()])
    req = GenerationRequest(
        question="How many days of leave?",
        contexts=[ContextBlock("[Handbook, p. 2]", "Employees accrue 25 days of leave per year.")],
    )
    decision, text = await router.complete(req)
    assert decision.provider == "mock"
    assert "25 days" in text and "[Handbook, p. 2]" in text


async def test_router_raises_when_every_provider_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    router = LLMRouter(settings=_settings())
    monkeypatch.setattr(router, "providers", lambda: [_BrokenProvider()])
    with pytest.raises(RuntimeError, match="All LLM providers failed"):
        await router.complete(GenerationRequest(question="q"))


def test_mock_provider_cites_inside_sentence_and_abstains() -> None:
    mock = MockProvider()
    answer = mock.answer(
        GenerationRequest(
            question="What is the hotel cap per night?",
            contexts=[
                ContextBlock("[Travel, p. 2]", "Hotel stays are capped at 180 dollars per night.")
            ],
        )
    )
    assert answer == "Hotel stays are capped at 180 dollars per night [Travel, p. 2]."
    none = mock.answer(GenerationRequest(question="Who painted the Mona Lisa?", contexts=[]))
    assert none == "Insufficient evidence in uploaded documents."


def test_embedding_provider_falls_back_to_mock_without_keys() -> None:
    assert EmbeddingService(settings=_settings(embedding_provider="openai")).provider == "mock"
    assert EmbeddingService(settings=_settings(embedding_provider="auto")).provider == "mock"
    keyed = EmbeddingService(settings=_settings(embedding_provider="auto", openai_api_key="sk"))
    assert keyed.provider == "openai"


def test_tracer_is_noop_without_keys() -> None:
    tracer = Tracer()
    assert tracer.enabled is False
    with tracer.span("test", input="x") as span:
        span.update(output="y")
    tracer.flush()


async def test_metrics_endpoint_exposes_counters(
    client: httpx.AsyncClient, register: RegisterFn
) -> None:
    headers = await register()
    await client.post("/api/chat", headers=headers, json={"question": "Who painted the Mona Lisa?"})
    resp = await client.get("/metrics")
    assert resp.status_code == 200
    body = resp.text
    assert "tracebase_http_requests_total" in body
    assert 'tracebase_rag_queries_total{outcome="abstained"}' in body
    assert 'route="/api/chat"' in body


async def test_metrics_token_protection(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "metrics_token", "scrape-secret")
    assert (await client.get("/metrics")).status_code == 401
    ok = await client.get("/metrics", headers={"Authorization": "Bearer scrape-secret"})
    assert ok.status_code == 200


async def test_login_rate_limit_returns_429(client: httpx.AsyncClient) -> None:
    limiter.enabled = True
    limiter.reset()
    try:
        codes = []
        for _ in range(25):
            resp = await client.post(
                "/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-pass"}
            )
            codes.append(resp.status_code)
        assert codes[0] == 401
        assert 429 in codes
        assert codes.index(429) == 20  # RATE_LIMIT_AUTH = 20/minute
        assert (await client.get("/health")).status_code == 200  # exempt
    finally:
        limiter.reset()
        limiter.enabled = False
