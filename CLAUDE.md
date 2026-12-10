# CLAUDE.md — Complete Autonomous Build Specification for Tracebase

## Mission

Build `tracebase` end-to-end as a production-grade, portfolio-ready **Multi-Tenant Cited RAG & Agentic Document Operations Platform** inside this repository on **Windows**, executing sequentially through all 6 phases and verifying every phase with live Docker boots, automated tests, and linters before advancing.

## Current State & Immediate First Fix

- **Already Completed:**
  - `docker-compose.yml`, `.env`, `.env.example`, `.gitignore`, `db/init.sql` (`CREATE EXTENSION IF NOT EXISTS vector;`).
  - `db` (`pgvector/pgvector:pg16`) boots healthy with `vector` installed.
  - `backend/` (`pyproject.toml`, `Dockerfile`, `app/core/config.py`, `app/core/db.py`, `app/api/health.py`, `app/main.py`) builds and passes `GET http://localhost:8000/health` -> `{"status":"ok","database":"connected"}`.
- **Current Blocker (Fix in Phase 1):**
  - `frontend/` is empty (`frontend/package.json` does not exist yet), causing `docker compose up --build` to fail at `COPY package.json ./`.

## Locked Architecture & Stack (Strict — Do Not Deviate)

- **Host OS:** Windows (use cross-platform/PowerShell-safe commands; never rely on bash-only heredocs or POSIX paths).
- **Frontend:** Next.js 15 (App Router), React 19, TypeScript (`strict: true`), Tailwind CSS, shadcn/ui components, Auth.js (Credentials + GitHub/Google OAuth ready), Vitest.
- **Backend:** Python 3.12, FastAPI, Pydantic v2, `pydantic-settings`, SQLAlchemy 2.0 (async) + `asyncpg`, Alembic, `pypdf`, `slowapi`, Pytest, `pytest-asyncio`, `httpx`, `ruff`, `mypy`.
- **Database:** PostgreSQL 16 + `pgvector` (`vector(1536)` HNSW index + `tsvector` GIN index).
- **AI, RAG & Agents:**
  - Hybrid retrieval: `pgvector` cosine similarity + Postgres `ts_rank_cd` full-text search combined via Reciprocal Rank Fusion (RRF, $k=60$), followed by cross-encoder reranking (top 50 -> top 5).
  - Hybrid LLM Router: configurable OpenAI / Anthropic / local Ollama fallback (with deterministic mock/local provider fallback when cloud API keys are unset so tests and local demos run offline).
  - Stateful Agent: 4-node LangGraph workflow (`router` -> `retriever` -> `pydantic_extractor` -> `verifier`) backed by `AsyncPostgresSaver` checkpoints with `interrupt_before` database mutations for human-in-the-loop approval.
  - MCP Server: Official `mcp` Python SDK over Streamable HTTP exposing 1 read resource (`tracebase://documents/{id}`) and 1 Pydantic-validated write tool (`create_extraction_task`) with timeouts and a 5-step execution cap.
  - Observability & Evals: Langfuse tracing hooks (graceful no-op if keys unset), `/metrics` endpoint, and a 50+ question golden evaluation suite (RAGAS/DeepEval-style retrieval recall, citation faithfulness, and abstention accuracy) runnable in CI.
- **CI/CD:** GitHub Actions (`.github/workflows/ci.yml`).

## Target Directory Structure

```text
tracebase/
├── CLAUDE.md
├── README.md
├── Makefile
├── docker-compose.yml
├── .env.example
├── .gitignore
├── .github/workflows/ci.yml
├── db/init.sql
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/versions/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/
│   │   │   ├── config.py
│   │   │   ├── db.py
│   │   │   ├── security.py      # JWT issue/verify + password hashing + tenant_id dependency
│   │   │   └── rate_limit.py    # slowapi limiter
│   │   ├── models/              # Tenant, User, Document, Chunk, ExtractionRun, AuditLog
│   │   ├── schemas/             # Pydantic v2 request/response, citations, agent & MCP contracts
│   │   ├── api/                 # health.py, auth.py, documents.py, chat.py, workflows.py, metrics.py
│   │   ├── services/
│   │   │   ├── ingestion.py     # SHA-256 dedup, page-aware PDF/MD parser, structure-aware chunker, batch embeddings
│   │   │   ├── retrieval.py     # pgvector + FTS RRF fusion, cross-encoder reranker, abstention threshold
│   │   │   └── llm_router.py    # hybrid model router (Ollama / compact vs frontier + offline mock mode)
│   │   ├── agents/
│   │   │   └── extractor.py     # 4-node LangGraph + AsyncPostgresSaver + interrupt_before commit
│   │   └── mcp_server/
│   │       └── server.py        # Streamable HTTP MCP server (resource + validated write tool)
│   ├── evals/
│   │   ├── golden_dataset.json  # 55 curated Q&A + unanswerable abstention cases
│   │   └── run_evals.py         # automated faithfulness, citation & abstention gate
│   └── tests/
│       ├── conftest.py
│       ├── test_health_auth.py
│       ├── test_tenant_isolation.py
│       ├── test_ingestion_rag.py
│       ├── test_langgraph_hitl.py
│       └── test_mcp_server.py
└── frontend/
    ├── Dockerfile
    ├── package.json
    ├── tsconfig.json
    ├── next.config.ts
    ├── tailwind.config.ts
    ├── src/
    │   ├── app/
    │   │   ├── layout.tsx
    │   │   ├── page.tsx                 # Landing + live health indicator + quick login
    │   │   ├── login/page.tsx
    │   │   └── dashboard/
    │   │       ├── layout.tsx           # Protected shell + sidebar navigation
    │   │       ├── page.tsx             # Documents upload & table
    │   │       ├── chat/page.tsx        # Streaming SSE cited RAG chat + clickable page drawer
    │   │       └── approvals/page.tsx   # Pending LangGraph extraction runs + Approve/Reject actions
    │   ├── components/
    │   └── lib/
    │       ├── api.ts                   # Strictly typed API client with JWT header injection
    │       └── auth.ts
    └── tests/
        └── dashboard.test.tsx
```
