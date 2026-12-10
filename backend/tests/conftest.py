"""Shared fixtures: an isolated ``<db>_test`` database migrated with Alembic."""

import asyncio
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from pathlib import Path

import asyncpg
import pytest

_BASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql+asyncpg://tracebase:tracebase_dev_password@localhost:5432/tracebase"
)
_PREFIX, _BASE_DB = _BASE_URL.rsplit("/", 1)
_TEST_DB = f"{_BASE_DB.split('?')[0]}_test"
TEST_DATABASE_URL = f"{_PREFIX}/{_TEST_DB}"

os.environ.update(
    {
        "DATABASE_URL": TEST_DATABASE_URL,
        "ENVIRONMENT": "test",
        "RATE_LIMIT_ENABLED": "false",
        "LLM_PROVIDER": "mock",
        "EMBEDDING_PROVIDER": "mock",
        "SEED_DEMO": "false",
        "LANGFUSE_PUBLIC_KEY": "",
        "LANGFUSE_SECRET_KEY": "",
    }
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


async def _recreate_test_database() -> None:
    admin_dsn = _BASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    conn = await asyncpg.connect(admin_dsn)
    try:
        await conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = $1 AND pid <> pg_backend_pid()",
            _TEST_DB,
        )
        await conn.execute(f'DROP DATABASE IF EXISTS "{_TEST_DB}"')
        await conn.execute(f'CREATE DATABASE "{_TEST_DB}"')
    finally:
        await conn.close()


def pytest_sessionstart(session: pytest.Session) -> None:
    asyncio.run(_recreate_test_database())
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env={**os.environ, "ALEMBIC_DATABASE_URL": TEST_DATABASE_URL},
        check=True,
    )
    sync_url = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
    subprocess.run(
        [sys.executable, "-m", "app.cli.setup_checkpointer", sync_url],
        cwd=BACKEND_DIR,
        env=dict(os.environ),
        check=True,
    )


@pytest.fixture
async def client() -> AsyncGenerator["httpx.AsyncClient", None]:  # noqa: F821
    import httpx

    from app.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


AuthHeaders = dict[str, str]
RegisterFn = Callable[..., Awaitable[AuthHeaders]]


@pytest.fixture
def register(client: "httpx.AsyncClient") -> RegisterFn:  # noqa: F821
    async def _register(
        organization: str | None = None, password: str = "s3cure-pass!"
    ) -> AuthHeaders:
        email = f"user-{uuid.uuid4().hex[:10]}@example.com"
        resp = await client.post(
            "/api/auth/register",
            json={
                "email": email,
                "password": password,
                "organization": organization or f"Org {uuid.uuid4().hex[:6]}",
            },
        )
        assert resp.status_code == 201, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    return _register
