# Tracebase

**Multi-tenant cited RAG and agentic document operations.** Upload PDFs and Markdown, ask questions that are answered *only* from your documents with page-level `[Title, p. X]` citations (or a hard abstention), and run structured extractions that pause for human approval before anything is written to the database. The same capabilities are exposed to AI agents through a Streamable HTTP MCP server.

Everything runs offline out of the box (`LLM_PROVIDER=mock`): tests, evals and the demo need no API keys.

---

## The problem

Teams want to put LLMs on top of contracts, policies and reports, but the usual demo stack fails the moment it meets production:

| Failure mode | What Tracebase does |
|---|---|
| Answers can't be checked | Every claim carries a `[Title, p. X]` citation that is validated against the retrieved chunks. Fabricated citations are stripped, and an answer with no valid citation is never returned. |
| The model "fills in" from memory | Hard abstention: if the top reranked relevance is below `ABSTENTION_THRESHOLD`, generation is skipped and the API returns `Insufficient evidence in uploaded documents.` |
| One customer's data leaks into another's | `tenant_id` is on every domain row, is derived only from the verified JWT, and scopes every query (SQL, vector, full-text, agent state, MCP). |
| Agents write to the DB unsupervised | LangGraph checkpoints every step to Postgres and interrupts *before* the commit node until a human approves. |
| Re-uploads duplicate data and cost | SHA-256 per `(tenant_id, file_hash)`: identical bytes return the existing record without re-chunking or re-embedding. |
| "It works on my laptop" | 62 backend tests, 7 frontend tests and a 55-case golden eval run in CI against real Postgres + pgvector. |

## Architecture

```text
                       ┌──────────────────────────────────────────────────────────┐
  Browser ──────────▶  │ Next.js 15 (App Router, React 19, Tailwind, shadcn/ui)    │
                       │  Auth.js (Credentials + GitHub/Google) ─▶ backend JWT     │
                       │  /dashboard  Documents · Cited chat (SSE) · Approvals    │
                       └───────────────┬──────────────────────────────────────────┘
                                       │ Bearer JWT (sub=user, tid=tenant)
  MCP client ──── Streamable HTTP ─────┤
  (Claude, IDEs)  /mcp                 ▼
                       ┌──────────────────────────────────────────────────────────┐
                       │ FastAPI  (slowapi rate limits · /metrics · Langfuse hooks)│
                       │                                                          │
                       │  auth ─▶ TenantContext(user, tenant_id)  ◀── JWT only     │
                       │                                                          │
                       │  ingestion: SHA-256 dedup → page-aware parse (pypdf/MD)  │
                       │             → structure-aware chunks → batch embeddings  │
                       │                                                          │
                       │  retrieval: pgvector cosine ─┐                           │
                       │             ts_rank_cd FTS ──┴▶ RRF (k=60) → top 50      │
                       │             → cross-encoder rerank → top 5 → abstain?    │
                       │                                                          │
                       │  llm_router: compact|frontier tier ·                     │
                       │      Anthropic → OpenAI → Ollama → mock (fallback chain) │
                       │                                                          │
                       │  LangGraph: router → retriever → pydantic_extractor      │
                       │             → verifier ─▶ ⏸ interrupt_before ─▶ commit   │
                       │             (AsyncPostgresSaver checkpoints)             │
                       │                                                          │
                       │  MCP: resource tracebase://documents/{id}                │
                       │       tool create_extraction_task (validated, 5 steps,   │
                       │       timeout) ─▶ same LangGraph, same approval gate     │
                       └───────────────┬──────────────────────────────────────────┘
                                       ▼
                       ┌──────────────────────────────────────────────────────────┐
                       │ PostgreSQL 16 + pgvector                                  │
                       │ tenants · users · documents · chunks(vector(1536) HNSW,  │
                       │ tsvector GIN) · extraction_runs · audit_logs ·           │
                       │ LangGraph checkpoints                                    │
                       └──────────────────────────────────────────────────────────┘
```

## Quick start (one command)

Prerequisites: Docker Desktop.

```powershell
Copy-Item .env.example .env
```

```powershell
docker compose up --build
```

| Service | URL |
|---|---|
| Web app | http://localhost:3000 (click **Quick login** for the seeded demo workspace) |
| API docs | http://localhost:8000/docs |
| Health | http://localhost:8000/health → `{"status":"ok","database":"connected"}` |
| Metrics | http://localhost:8000/metrics |
| MCP | http://localhost:8000/mcp (Streamable HTTP, `Authorization: Bearer <JWT>`) |

The backend container runs `alembic upgrade head`, creates the LangGraph checkpoint tables, and seeds `demo@tracebase.dev` / `tracebase-demo` with the six sample documents in `backend/evals/corpus`.

### Use real models

Set any of these in `.env` and restart the backend:

```dotenv
LLM_PROVIDER=auto            # or openai | anthropic | ollama
ANTHROPIC_API_KEY=...
OPENAI_API_KEY=...
OLLAMA_BASE_URL=http://host.docker.internal:11434
EMBEDDING_PROVIDER=openai    # re-ingest documents after changing embedding providers
RERANKER=cross-encoder       # optional: pip install sentence-transformers
```

`auto` tries Anthropic, then OpenAI, then Ollama, then the deterministic mock; a provider that fails before its first token is skipped. Short look-ups route to the compact model and analytical questions (`compare`, `why`, long or multi-part questions) to the frontier model.

## API overview

| Method | Path | Notes |
|---|---|---|
| POST | `/api/auth/register` | Creates a new tenant + owner, returns a JWT |
| POST | `/api/auth/login` | Rate limited (20/min) |
| GET | `/api/auth/me` | User and tenant from the verified token |
| POST | `/api/documents/upload` | PDF / Markdown / text; `{"document":…, "duplicate":bool}` |
| GET | `/api/documents`, `/api/documents/{id}` | Tenant-scoped |
| GET | `/api/documents/{id}/pages/{page}` | Source text for the citation drawer |
| DELETE | `/api/documents/{id}` | Audited |
| POST | `/api/chat` | JSON answer with citations, route and top score |
| POST | `/api/chat/stream` | SSE: `meta` → `citations` → `token`* → `done` (validated answer) |
| POST | `/api/workflows` | Start an extraction; returns at the approval gate |
| GET | `/api/workflows?status=pending_approval` | List runs |
| POST | `/api/workflows/{id}/approve`, `/reject` | Resume the checkpoint with a human decision |
| GET | `/metrics` | Prometheus; optionally protected by `METRICS_TOKEN` |
| POST | `/mcp` | MCP Streamable HTTP endpoint |

Markdown pagination: `<!-- page: N -->` starts page N, `<!-- pagebreak -->` or a form feed breaks pages; without markers, pages are cut at paragraph boundaries every ~3,500 characters.

## Security and multi-tenancy design

* **Tenant identity comes only from the JWT.** `get_tenant_context` verifies signature, issuer and expiry, then re-loads the user with `WHERE id = sub AND tenant_id = tid`; a validly signed token with a swapped `tid` is rejected. Request models use `extra="forbid"`, so a smuggled `tenant_id` field is a 422.
* **Every domain table** (`users`, `documents`, `chunks`, `extraction_runs`, `audit_logs`) has a non-null, indexed `tenant_id` FK to `tenants.id` (asserted by a schema test). Every query filters on it, including the vector and full-text searches, the LangGraph nodes and the MCP handlers. Cross-tenant lookups return 404, never 403.
* **Fail-closed RAG.** Low evidence means abstention before any model is called; model output is post-validated and fabricated citations are removed.
* **Human in the loop.** `commit_extraction` is the only node that writes structured results, it runs only after `POST /approve`, and the approval atomically claims the run (`pending_approval → approving`) so double-approvals get 409.
* **MCP.** The SDK's bearer middleware calls a `TokenVerifier` that verifies the Tracebase JWT and the user/tenant pair in Postgres. Tools read the tenant from the verified access token, never from arguments. The write tool is Pydantic-validated, capped at 5 graph steps (`recursion_limit`) and a timeout, and still stops at the approval gate. DNS-rebinding protection is on.
* **Abuse controls.** slowapi limits per bearer token or IP (auth 20/min, chat 30/min, upload 20/min, default 300/min); uploads are size-limited and type-checked (PDF magic bytes).
* **Auditing.** Registration, login, upload, delete, chat queries, MCP reads and every workflow transition are written to `audit_logs`.
* **Secrets.** The app refuses to start in `ENVIRONMENT=production` with the development JWT secret; passwords use bcrypt; login timing is equalised for unknown emails.

## Evaluation results

`backend/evals/run_evals.py` ingests the six-document corpus into a throw-away tenant, runs the 55 golden cases (40 answerable with expected document and page, 15 that must abstain) through the production retrieval and generation path, and fails if citation or abstention accuracy is below 90%.

Latest run, offline mock mode (`LLM_PROVIDER=mock`, `EMBEDDING_PROVIDER=mock`, lexical cross-encoder, threshold 0.5):

| Metric | Result |
|---|---|
| Retrieval recall@5 | **100%** (40/40) |
| Answer correctness | **97.5%** (39/40) |
| Citation accuracy (expected `[Title, p. X]` cited, no fabrications) | **97.5%** |
| Citation faithfulness (cited sentences supported by the cited page) | **100%** |
| Abstention accuracy (all 55 cases) | **98.2%** |
| Hallucination rate on unanswerable questions | **0%** (0/15) |
| False abstention rate | 2.5% (1/40) |
| Latency p50 / p95 | ~7 ms / ~10 ms |

The one miss is a vocabulary gap the offline lexical models can't bridge ("minimum password length" vs. "at least 14 characters"): the system abstains rather than guessing. Real embeddings plus the neural cross-encoder close this class of gap. Reports are written to `backend/evals/results/latest.{json,md}`.

## Development

All checks run inside the containers:

```powershell
docker compose exec backend ruff check .
```

```powershell
docker compose exec backend mypy app
```

```powershell
docker compose exec backend pytest -q
```

```powershell
docker compose exec backend python evals/run_evals.py
```

```powershell
docker compose exec frontend npx tsc --noEmit
```

```powershell
docker compose exec frontend npx vitest run
```

`make check` runs the same set from Git Bash or WSL. Tests create and migrate an isolated `<db>_test` database on each run.

CI (`.github/workflows/ci.yml`) runs ruff, ruff format, mypy, Alembic, pytest and the eval gate against a pgvector service container, then `tsc`, Vitest and `next build` for the frontend, and builds both Docker images.

## Repository layout

```text
backend/
  app/
    api/            health, auth, documents, chat (SSE), workflows, metrics
    core/           config, db, security (JWT + tenant dependency), rate_limit, metrics, observability
    models/         Tenant, User, Document, Chunk, ExtractionRun, AuditLog
    schemas/        Pydantic v2 request/response contracts
    services/       ingestion, retrieval (RRF + rerank), rag, llm_router, text, audit, seed
    agents/         extractor.py: 4-node LangGraph + AsyncPostgresSaver + interrupt_before
    mcp_server/     server.py: Streamable HTTP MCP (resource + validated write tool)
  alembic/          migrations
  evals/            corpus/, golden_dataset.json (55 cases), run_evals.py
  tests/            health/auth, tenant isolation, ingestion/RAG, LangGraph HITL, MCP, routing
frontend/
  src/app/          landing, login, dashboard (documents, chat, approvals)
  src/components/   shadcn-style UI, citation drawer, run cards
  src/lib/          api.ts (typed client + SSE parser), auth.ts (Auth.js)
  tests/            Vitest + Testing Library
```

## Known limitations

* The offline mock models are lexical: they are deterministic and good for tests and demos, not a substitute for real embeddings on paraphrased questions.
* Scanned PDFs need OCR before upload (no text layer means a 422).
* OAuth sign-in requires `OAUTH_EXCHANGE_SECRET` on both services; each new OAuth user gets their own workspace.
* Rate-limit counters are in memory per process; use a Redis storage URI for multi-replica deployments.
