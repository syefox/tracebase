"""Langfuse tracing hooks. A graceful no-op unless LANGFUSE_* keys are set *and* the optional
``langfuse`` package is installed (``pip install .[observability]``)."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from app.core.config import get_settings

logger = logging.getLogger("tracebase.observability")


class _NoopSpan:
    def update(self, **_: Any) -> None:
        return None


class Tracer:
    def __init__(self) -> None:
        self._client: Any | None = None
        settings = get_settings()
        if settings.langfuse_public_key and settings.langfuse_secret_key:
            try:
                from langfuse import Langfuse

                self._client = Langfuse(
                    public_key=settings.langfuse_public_key,
                    secret_key=settings.langfuse_secret_key,
                    host=settings.langfuse_host,
                )
                logger.info("Langfuse tracing enabled (%s)", settings.langfuse_host)
            except Exception as exc:  # package missing or misconfigured -> no-op
                logger.warning("Langfuse unavailable (%s); tracing disabled", exc)
                self._client = None

    @property
    def enabled(self) -> bool:
        return self._client is not None

    @contextmanager
    def span(
        self, name: str, *, input: Any = None, metadata: dict[str, Any] | None = None
    ) -> Iterator[Any]:
        """Trace a unit of work; yields an object with ``.update(output=..., metadata=...)``."""
        if self._client is None:
            yield _NoopSpan()
            return
        try:
            cm = self._client.start_as_current_span(name=name, input=input, metadata=metadata)
            span = cm.__enter__()
        except Exception as exc:  # never let tracing break a request
            logger.debug("Langfuse span start failed: %s", exc)
            yield _NoopSpan()
            return
        try:
            yield span
        finally:
            try:
                cm.__exit__(None, None, None)
            except Exception as exc:  # pragma: no cover
                logger.debug("Langfuse span end failed: %s", exc)

    def flush(self) -> None:
        if self._client is not None:
            try:
                self._client.flush()
            except Exception:  # pragma: no cover
                logger.debug("Langfuse flush failed", exc_info=True)


_tracer: Tracer | None = None


def get_tracer() -> Tracer:
    global _tracer
    if _tracer is None:
        _tracer = Tracer()
    return _tracer
