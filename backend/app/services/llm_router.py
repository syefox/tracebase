"""Hybrid model router: OpenAI / Anthropic / Ollama with a deterministic offline mock.

* ``LLM_PROVIDER=mock`` (default) runs fully offline and deterministically.
* ``LLM_PROVIDER=openai|anthropic|ollama`` pins a provider (mock is the last-resort fallback).
* ``LLM_PROVIDER=auto`` tries Anthropic -> OpenAI -> Ollama (whichever is configured) -> mock.

Each request is also routed to a *tier*: short factual look-ups go to a compact model,
long / analytical questions go to a frontier model.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import logging
import math
import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol

import httpx

from app.core.config import Settings, get_settings
from app.services.text import content_terms, lexical_relevance, split_sentences

logger = logging.getLogger("tracebase.llm")

Tier = Literal["compact", "frontier"]

ABSTENTION_MESSAGE = "Insufficient evidence in uploaded documents."

RAG_SYSTEM_PROMPT = f"""You are Tracebase, a meticulous document analyst.
Answer ONLY from the numbered context passages supplied by the user.
Rules:
1. After every sentence that uses a passage, cite it exactly as its label, e.g. [Title, p. 3].
2. Never use outside or parametric knowledge. Never invent citations, titles or pages.
3. If the passages do not contain the answer, reply with exactly: {ABSTENTION_MESSAGE}
4. Be concise: at most 4 sentences."""


@dataclass(frozen=True, slots=True)
class ContextBlock:
    label: str  # "[Title, p. 3]"
    text: str


@dataclass(slots=True)
class GenerationRequest:
    question: str
    contexts: Sequence[ContextBlock] = ()
    system: str = RAG_SYSTEM_PROMPT
    max_tokens: int = 600
    json_mode: bool = False
    user_prompt: str | None = None

    def render_user_prompt(self) -> str:
        if self.user_prompt is not None:
            return self.user_prompt
        passages = "\n\n".join(
            f"Passage {i} {c.label}:\n{c.text}" for i, c in enumerate(self.contexts, start=1)
        )
        return f"Context passages:\n\n{passages}\n\nQuestion: {self.question}"


@dataclass(frozen=True, slots=True)
class RouteDecision:
    provider: str
    model: str
    tier: Tier


class LLMProvider(Protocol):
    name: str

    def model_for(self, tier: Tier) -> str: ...

    def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]: ...


# --------------------------------------------------------------------------- providers


def _cite(sentence: str, label: str) -> str:
    """Attach the citation inside the sentence: 'Claim [Title, p. 2].'"""
    body = sentence.rstrip()
    punct = body[-1] if body and body[-1] in ".!?" else "."
    body = body[:-1] if body and body[-1] in ".!?" else body
    return f"{body} {label}{punct}"


class MockProvider:
    """Deterministic extractive 'LLM': selects the best-supported sentences and cites them."""

    name = "mock"

    def model_for(self, tier: Tier) -> str:
        return f"mock-extractive-{tier}"

    def answer(self, req: GenerationRequest) -> str:
        if req.json_mode:
            return json.dumps({"question": req.question})
        candidates: list[tuple[int, int, str, str]] = []
        for rank, ctx in enumerate(req.contexts):
            for pos, sentence in enumerate(split_sentences(ctx.text)):
                if len(sentence) >= 12 and not sentence.startswith("#"):
                    candidates.append((rank, pos, sentence, ctx.label))
        # Query terms that are rare among candidate sentences are the most discriminative.
        q_terms = set(content_terms(req.question))
        sentence_terms = [set(content_terms(c[2])) for c in candidates]
        df = {t: sum(t in st for st in sentence_terms) for t in q_terms}
        idf_total = sum(1.0 / d for d in df.values() if d) or 1.0
        scored: list[tuple[float, int, int, str, str]] = []
        for (rank, pos, sentence, label), terms in zip(candidates, sentence_terms, strict=True):
            base = lexical_relevance(req.question, sentence)
            if base <= 0:
                continue
            rare = sum(1.0 / df[t] for t in q_terms & terms if df[t]) / idf_total
            scored.append((base + 0.5 * rare, rank, pos, sentence, label))
        if not scored:
            return ABSTENTION_MESSAGE
        scored.sort(key=lambda s: (-s[0], s[1], s[2]))
        best = scored[0]
        picked = [best]
        for cand in scored[1:]:
            if cand[0] >= best[0] * 0.85 and cand[3] != best[3]:
                picked.append(cand)
                break
        picked.sort(key=lambda s: (s[1], s[2]))
        return " ".join(_cite(s[3], s[4]) for s in picked)

    async def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]:
        text = self.answer(req)
        for match in re.finditer(r"\S+\s*", text):
            yield match.group(0)


class OpenAIProvider:
    name = "openai"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def model_for(self, tier: Tier) -> str:
        s = self.settings
        return s.openai_frontier_model if tier == "frontier" else s.openai_compact_model

    async def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]:
        payload: dict[str, object] = {
            "model": model,
            "stream": True,
            "max_tokens": req.max_tokens,
            "temperature": 0,
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.render_user_prompt()},
            ],
        }
        if req.json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {"Authorization": f"Bearer {self.settings.openai_api_key}"}
        url = f"{self.settings.openai_base_url.rstrip('/')}/chat/completions"
        async with (
            httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client,
            client.stream("POST", url, json=payload, headers=headers) as resp,
        ):
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                delta = json.loads(data)["choices"][0].get("delta", {}).get("content")
                if delta:
                    yield delta


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def model_for(self, tier: Tier) -> str:
        s = self.settings
        return s.anthropic_frontier_model if tier == "frontier" else s.anthropic_compact_model

    async def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]:
        payload = {
            "model": model,
            "max_tokens": req.max_tokens,
            "stream": True,
            "system": req.system,
            "messages": [{"role": "user", "content": req.render_user_prompt()}],
        }
        headers = {
            "x-api-key": self.settings.anthropic_api_key or "",
            "anthropic-version": "2023-06-01",
        }
        url = f"{self.settings.anthropic_base_url.rstrip('/')}/v1/messages"
        async with (
            httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client,
            client.stream("POST", url, json=payload, headers=headers) as resp,
        ):
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.startswith("data:"):
                    continue
                event = json.loads(line[5:].strip())
                if event.get("type") == "content_block_delta":
                    text = event.get("delta", {}).get("text")
                    if text:
                        yield text


class OllamaProvider:
    name = "ollama"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def model_for(self, tier: Tier) -> str:
        s = self.settings
        return s.ollama_frontier_model if tier == "frontier" else s.ollama_compact_model

    async def stream(self, req: GenerationRequest, model: str) -> AsyncIterator[str]:
        payload: dict[str, object] = {
            "model": model,
            "stream": True,
            "options": {"temperature": 0, "num_predict": req.max_tokens},
            "messages": [
                {"role": "system", "content": req.system},
                {"role": "user", "content": req.render_user_prompt()},
            ],
        }
        if req.json_mode:
            payload["format"] = "json"
        url = f"{(self.settings.ollama_base_url or '').rstrip('/')}/api/chat"
        async with (
            httpx.AsyncClient(timeout=self.settings.llm_timeout_seconds) as client,
            client.stream("POST", url, json=payload) as resp,
        ):
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line.strip():
                    continue
                chunk = json.loads(line)
                text = chunk.get("message", {}).get("content")
                if text:
                    yield text
                if chunk.get("done"):
                    break


# --------------------------------------------------------------------------- router

_FRONTIER_HINTS = re.compile(
    r"\b(compare|contrast|versus|vs\.?|trade-?offs?|analy[sz]e|implications?|why|evaluate|"
    r"synthesi[sz]e|differences?|pros and cons|step[- ]by[- ]step)\b",
    re.IGNORECASE,
)


@dataclass
class LLMRouter:
    settings: Settings = field(default_factory=get_settings)

    def providers(self) -> list[LLMProvider]:
        s = self.settings
        available: dict[str, LLMProvider] = {}
        if s.anthropic_api_key:
            available["anthropic"] = AnthropicProvider(s)
        if s.openai_api_key:
            available["openai"] = OpenAIProvider(s)
        if s.ollama_base_url:
            available["ollama"] = OllamaProvider(s)
        mock = MockProvider()
        if s.llm_provider == "mock":
            return [mock]
        if s.llm_provider == "auto":
            return [*available.values(), mock]
        pinned = available.get(s.llm_provider)
        if pinned is None:
            logger.warning("LLM_PROVIDER=%s is not configured; using mock", s.llm_provider)
            return [mock]
        return [pinned, mock]

    def choose_tier(self, question: str) -> Tier:
        words = len(question.split())
        if words >= self.settings.router_frontier_min_words or _FRONTIER_HINTS.search(question):
            return "frontier"
        if question.count("?") > 1:
            return "frontier"
        return "compact"

    async def stream(
        self, req: GenerationRequest, tier: Tier | None = None
    ) -> tuple[RouteDecision, AsyncIterator[str]]:
        """Pick the first provider that starts streaming successfully (fallback chain)."""
        chosen_tier = tier or self.choose_tier(req.question)
        last_error: Exception | None = None
        for provider in self.providers():
            model = provider.model_for(chosen_tier)
            iterator = provider.stream(req, model).__aiter__()
            try:
                first = await iterator.__anext__()
            except StopAsyncIteration:
                first = ""
            except Exception as exc:  # network / auth / quota -> next provider
                logger.warning("Provider %s failed (%s); falling back", provider.name, exc)
                last_error = exc
                continue
            return RouteDecision(provider.name, model, chosen_tier), _prepend(first, iterator)
        raise RuntimeError(f"All LLM providers failed: {last_error}")

    async def complete(
        self, req: GenerationRequest, tier: Tier | None = None
    ) -> tuple[RouteDecision, str]:
        decision, iterator = await self.stream(req, tier)
        parts = [part async for part in iterator]
        return decision, "".join(parts)


async def _prepend(first: str, rest: AsyncIterator[str]) -> AsyncIterator[str]:
    if first:
        yield first
    async for item in rest:
        yield item


def get_llm_router() -> LLMRouter:
    return LLMRouter()


# --------------------------------------------------------------------------- embeddings


def _mock_embed(text: str, dim: int) -> list[float]:
    """Feature-hashed bag of stemmed unigrams + bigrams, L2-normalised (deterministic)."""
    vec = [0.0] * dim
    terms = content_terms(text)
    features: list[tuple[str, float]] = [(t, 1.0) for t in terms]
    features += [(f"{a}_{b}", 0.5) for a, b in itertools.pairwise(terms)]
    for feat, weight in features:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vec[idx] += sign * weight
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


def _fit_dim(vec: Sequence[float], dim: int) -> list[float]:
    out = list(vec[:dim]) + [0.0] * max(0, dim - len(vec))
    norm = math.sqrt(sum(v * v for v in out)) or 1.0
    return [v / norm for v in out]


@dataclass
class EmbeddingService:
    settings: Settings = field(default_factory=get_settings)
    batch_size: int = 64

    @property
    def provider(self) -> str:
        s = self.settings
        if s.embedding_provider == "auto":
            if s.openai_api_key:
                return "openai"
            if s.ollama_base_url:
                return "ollama"
            return "mock"
        if s.embedding_provider == "openai" and not s.openai_api_key:
            return "mock"
        if s.embedding_provider == "ollama" and not s.ollama_base_url:
            return "mock"
        return s.embedding_provider

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            out.extend(await self._embed_batch(texts[start : start + self.batch_size]))
        return out

    async def embed_one(self, text: str) -> list[float]:
        return (await self.embed([text]))[0]

    async def _embed_batch(self, batch: Sequence[str]) -> list[list[float]]:
        s = self.settings
        dim = s.embedding_dim
        provider = self.provider
        if provider == "mock":
            return [_mock_embed(t, dim) for t in batch]
        async with httpx.AsyncClient(timeout=s.llm_timeout_seconds) as client:
            if provider == "openai":
                resp = await client.post(
                    f"{s.openai_base_url.rstrip('/')}/embeddings",
                    headers={"Authorization": f"Bearer {s.openai_api_key}"},
                    json={"model": s.openai_embedding_model, "input": list(batch)},
                )
                resp.raise_for_status()
                data = sorted(resp.json()["data"], key=lambda d: d["index"])
                return [_fit_dim(d["embedding"], dim) for d in data]
            resp = await client.post(
                f"{(s.ollama_base_url or '').rstrip('/')}/api/embed",
                json={"model": s.ollama_embedding_model, "input": list(batch)},
            )
            resp.raise_for_status()
            return [_fit_dim(e, dim) for e in resp.json()["embeddings"]]


def get_embedding_service() -> EmbeddingService:
    return EmbeddingService()
