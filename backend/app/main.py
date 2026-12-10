import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware

from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.documents import router as documents_router
from app.api.health import router as health_router
from app.api.metrics import router as metrics_router
from app.api.workflows import router as workflows_router
from app.core.config import get_settings
from app.core.db import engine
from app.core.metrics import metrics_middleware
from app.core.observability import get_tracer
from app.core.rate_limit import limiter
from app.mcp_server.server import build_mcp_app, create_mcp_server
from app.services.seed import seed_demo_workspace

settings = get_settings()
mcp_server = create_mcp_server()
mcp_app = build_mcp_app(mcp_server)
logger = logging.getLogger("tracebase")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None, None]:
    settings.assert_production_safe()
    if settings.seed_demo and settings.environment != "test":
        try:
            await seed_demo_workspace()
        except Exception:  # pragma: no cover - seed must never block startup
            logger.exception("Demo seed failed")
    async with mcp_server.session_manager.run():
        yield
    get_tracer().flush()
    await engine.dispose()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)

app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]
app.add_middleware(SlowAPIMiddleware)
app.middleware("http")(metrics_middleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_router)
app.include_router(metrics_router)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(workflows_router)

# Streamable HTTP MCP endpoint at /mcp (plus its OAuth protected-resource metadata).
# Mounted last so every FastAPI route above takes precedence.
app.mount("/", mcp_app)
