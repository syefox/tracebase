"""Application settings loaded from the environment (12-factor)."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LLMProvider = Literal["mock", "openai", "anthropic", "ollama", "auto"]

DEV_JWT_SECRET = "dev-only-insecure-jwt-secret-change-me-please-0123456789"  # noqa: S105


class Settings(BaseSettings):
    app_name: str = "Tracebase API"
    environment: Literal["development", "test", "production"] = "development"
    database_url: str
    cors_origins: list[str] = ["http://localhost:3000"]

    # --- Auth -------------------------------------------------------------
    jwt_secret: str = DEV_JWT_SECRET
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 60 * 12
    jwt_issuer: str = "tracebase"
    # Shared secret the Next.js server uses to exchange a verified OAuth identity
    # (GitHub/Google via Auth.js) for a backend JWT. Unset = endpoint disabled.
    oauth_exchange_secret: str | None = None

    # --- Demo seed ----------------------------------------------------------
    seed_demo: bool = True
    demo_email: str = "demo@tracebase.dev"
    demo_password: str = "tracebase-demo"  # noqa: S105
    demo_tenant_name: str = "Demo Workspace"

    # --- LLM / embeddings ---------------------------------------------------
    llm_provider: LLMProvider = "mock"
    embedding_provider: Literal["mock", "openai", "ollama", "auto"] = "mock"
    embedding_dim: int = 1536
    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_compact_model: str = "gpt-4o-mini"
    openai_frontier_model: str = "gpt-4o"
    openai_embedding_model: str = "text-embedding-3-small"
    anthropic_api_key: str | None = None
    anthropic_base_url: str = "https://api.anthropic.com"
    anthropic_compact_model: str = "claude-haiku-5-5"
    anthropic_frontier_model: str = "claude-sonnet-5-5"
    ollama_base_url: str | None = None
    ollama_compact_model: str = "llama3.2"
    ollama_frontier_model: str = "llama3.1:8b"
    ollama_embedding_model: str = "nomic-embed-text"
    llm_timeout_seconds: float = 60.0
    router_frontier_min_words: int = 25

    # --- Retrieval ----------------------------------------------------------
    abstention_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    retrieval_candidates: int = 50
    rerank_top_k: int = 5
    reranker: Literal["lexical", "cross-encoder"] = "lexical"
    rrf_k: int = 60
    chunk_target_chars: int = 900
    chunk_overlap_chars: int = 150
    max_upload_bytes: int = 20 * 1024 * 1024

    # --- Agents / MCP -------------------------------------------------------
    mcp_tool_timeout_seconds: float = 30.0
    mcp_max_steps: int = 5
    mcp_allowed_hosts: list[str] = ["localhost:8000", "127.0.0.1:8000", "backend:8000", "test"]
    public_base_url: str = "http://localhost:8000"

    # --- Rate limiting ------------------------------------------------------
    rate_limit_enabled: bool = True
    rate_limit_default: str = "300/minute"
    rate_limit_auth: str = "20/minute"
    rate_limit_chat: str = "30/minute"
    rate_limit_upload: str = "20/minute"

    # --- Observability ------------------------------------------------------
    langfuse_public_key: str | None = None
    langfuse_secret_key: str | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    metrics_token: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator(
        "openai_api_key",
        "anthropic_api_key",
        "ollama_base_url",
        "oauth_exchange_secret",
        "langfuse_public_key",
        "langfuse_secret_key",
        "metrics_token",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("jwt_secret")
    @classmethod
    def _secret_length(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET must be at least 32 characters")
        return value

    @property
    def sync_database_url(self) -> str:
        """libpq-style URL (used by psycopg / the LangGraph checkpointer)."""
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)

    def assert_production_safe(self) -> None:
        if self.environment == "production" and self.jwt_secret == DEV_JWT_SECRET:
            raise RuntimeError("Refusing to start in production with the development JWT secret")


@lru_cache
def get_settings() -> Settings:
    return Settings()
