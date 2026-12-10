"""Stateful 4-node LangGraph extractor with Postgres checkpoints and human approval.

    router -> retriever -> pydantic_extractor -> verifier -> [INTERRUPT] -> commit_extraction

* State is checkpointed in Postgres by ``AsyncPostgresSaver`` after every node, keyed by
  ``thread_id == run_id``; a run survives process restarts.
* The graph is compiled with ``interrupt_before=["commit_extraction"]``: nothing structured
  is written to the domain tables until a human calls ``POST /api/workflows/{id}/approve``.
* ``tenant_id`` in the state always comes from the verified JWT of the caller that started
  the run, and every DB access inside a node is scoped by it.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import ValidationError
from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.db import AsyncSessionLocal
from app.core.metrics import WORKFLOW_RUNS
from app.core.observability import get_tracer
from app.models import Chunk, Document, ExtractionRun
from app.schemas.workflows import ExtractedField, ExtractionPayload, Verification
from app.services.audit import record_audit
from app.services.llm_router import GenerationRequest, get_llm_router
from app.services.retrieval import hybrid_search
from app.services.text import lexical_relevance, split_sentences

logger = logging.getLogger("tracebase.agents")

COMMIT_NODE = "commit_extraction"
ANALYSIS_NODES = ("router", "retriever", "pydantic_extractor", "verifier")


class ExtractionState(TypedDict, total=False):
    run_id: str
    tenant_id: str
    user_id: str | None
    document_id: str
    instruction: str
    document_title: str
    route: str
    field_plan: dict[str, str]
    evidence: list[dict[str, Any]]
    proposed: dict[str, Any]
    verification: dict[str, Any]
    decision: str | None
    decided_by: str | None
    note: str | None
    committed: bool


# --------------------------------------------------------------------------- field plans

FIELD_PLANS: dict[str, dict[str, str]] = {
    "contract": {
        "parties": "agreement between parties companies",
        "effective_date": "effective date of this agreement",
        "term": "term duration of the agreement months years",
        "payment_terms": "invoices payable within days payment terms",
        "total_value": "total contract value amount USD",
        "governing_law": "governed by the laws of governing law",
        "termination": "terminate termination notice days",
    },
    "invoice": {
        "invoice_number": "invoice number",
        "invoice_date": "invoice date issued",
        "due_date": "due date payment due",
        "total_amount": "total amount due USD",
        "vendor": "vendor supplier billed from",
    },
    "policy": {
        "scope": "policy applies to scope employees",
        "entitlements": "employees receive days weeks entitled accrue",
        "deadlines": "must be reported submitted within hours days",
        "owner": "responsible team owner contact desk",
    },
    "general": {
        "key_dates": "date year month",
        "monetary_amounts": "amount USD cost price total",
        "organizations": "company organization agency department",
        "key_facts": "key important main requirement",
    },
}

_ROUTE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "contract": ("agreement", "contract", "parties", "governing law", "termination", "services"),
    "invoice": ("invoice", "bill to", "amount due", "due date", "subtotal", "remit"),
    "policy": ("policy", "employees", "handbook", "leave", "must", "procedure", "guideline"),
}

_VALUE_PATTERNS: dict[str, re.Pattern[str]] = {
    "date": re.compile(
        r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.? "
        r"\d{1,2},? \d{4}|"
        r"\d{1,2} (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]* \d{4})\b"
    ),
    "money": re.compile(
        r"(?:USD|EUR|GBP|\$|€|£)\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:million|thousand|k|m))?|"
        r"\d[\d,]*(?:\.\d+)?\s?(?:USD|EUR|GBP|dollars|euros)",
        re.IGNORECASE,
    ),
    "duration": re.compile(
        r"\b\d+(?:\.\d+)?\s?(?:business\s|calendar\s)?(?:days?|weeks?|months?|years?|hours?)\b",
        re.IGNORECASE,
    ),
    "percent": re.compile(r"\b\d+(?:\.\d+)?\s?(?:%|percent)", re.IGNORECASE),
    "parties": re.compile(r"\bbetween ([A-Z][\w&.,' -]+?) and ([A-Z][\w&.' -]+?)(?:[.,;]|$)"),
}

_FIELD_KIND: dict[str, str] = {
    "effective_date": "date",
    "invoice_date": "date",
    "due_date": "date",
    "key_dates": "date",
    "total_value": "money",
    "total_amount": "money",
    "monetary_amounts": "money",
    "payment_terms": "duration",
    "term": "duration",
    "termination": "duration",
    "entitlements": "duration",
    "deadlines": "duration",
    "parties": "parties",
}

_MIN_FIELD_RELEVANCE = 0.3


def classify_document(title: str, text: str, instruction: str) -> str:
    haystack = f"{title}\n{text}\n{instruction}".lower()
    scores = {
        route: sum(haystack.count(k) for k in keywords)
        for route, keywords in _ROUTE_KEYWORDS.items()
    }
    best = max(scores, key=lambda r: scores[r])
    return best if scores[best] >= 2 else "general"


def extract_value(field: str, sentence: str) -> str:
    kind = _FIELD_KIND.get(field)
    if kind == "parties":
        m = _VALUE_PATTERNS["parties"].search(sentence)
        if m:
            return f"{m.group(1).strip()}; {m.group(2).strip()}"
    elif kind:
        m = _VALUE_PATTERNS[kind].search(sentence)
        if m:
            return m.group(0).strip()
    return sentence.strip()


def rule_based_extraction(state: ExtractionState) -> ExtractionPayload:
    """Deterministic extractor used offline (mock mode) and as the LLM fallback."""
    fields: list[ExtractedField] = []
    used_quotes: set[str] = set()
    for name, query in state.get("field_plan", {}).items():
        best: tuple[float, str, int] | None = None
        for ev in state.get("evidence", []):
            for sentence in split_sentences(ev["content"]):
                if sentence in used_quotes and name != "parties":
                    continue
                score = lexical_relevance(f"{name.replace('_', ' ')} {query}", sentence)
                kind = _FIELD_KIND.get(name)
                if kind and kind in _VALUE_PATTERNS and _VALUE_PATTERNS[kind].search(sentence):
                    score += 0.25
                if best is None or score > best[0]:
                    best = (score, sentence, int(ev["page"]))
        if best is None or best[0] < _MIN_FIELD_RELEVANCE:
            continue
        _, sentence, page = best
        used_quotes.add(sentence)
        fields.append(
            ExtractedField(
                name=name,
                value=extract_value(name, sentence)[:1000],
                page=page,
                quote=sentence[:2000],
            )
        )
    evidence = state.get("evidence", [])
    summary_src = " ".join(split_sentences(evidence[0]["content"])[:2]) if evidence else ""
    return ExtractionPayload(
        document_type=state.get("route", "general"),
        title=state.get("document_title", "Untitled"),
        summary=summary_src[:2000],
        fields=fields,
    )


# --------------------------------------------------------------------------- nodes


async def router_node(state: ExtractionState) -> ExtractionState:
    tenant_id = uuid.UUID(state["tenant_id"])
    async with AsyncSessionLocal() as db:
        doc = await db.scalar(
            select(Document).where(
                Document.id == uuid.UUID(state["document_id"]), Document.tenant_id == tenant_id
            )
        )
        if doc is None:
            raise LookupError("Document not found for tenant")
        sample = await db.scalars(
            select(Chunk.content)
            .where(Chunk.tenant_id == tenant_id, Chunk.document_id == doc.id)
            .order_by(Chunk.chunk_index)
            .limit(6)
        )
        route = classify_document(doc.title, "\n".join(sample), state.get("instruction", ""))
        title = doc.title
    return {"route": route, "document_title": title, "field_plan": FIELD_PLANS[route]}


async def retriever_node(state: ExtractionState) -> ExtractionState:
    tenant_id = uuid.UUID(state["tenant_id"])
    document_id = uuid.UUID(state["document_id"])
    evidence: dict[str, dict[str, Any]] = {}
    async with AsyncSessionLocal() as db:
        for name, query in state.get("field_plan", {}).items():
            result = await hybrid_search(
                db,
                tenant_id=tenant_id,
                query=f"{name.replace('_', ' ')} {query} {state.get('instruction', '')}",
                document_ids=[document_id],
            )
            for c in result.chunks[:3]:
                evidence.setdefault(
                    str(c.chunk_id),
                    {
                        "chunk_id": str(c.chunk_id),
                        "page": c.page,
                        "section": c.section,
                        "content": c.content,
                    },
                )
        if not evidence:
            rows = await db.scalars(
                select(Chunk)
                .where(Chunk.tenant_id == tenant_id, Chunk.document_id == document_id)
                .order_by(Chunk.chunk_index)
                .limit(8)
            )
            for row in rows:
                evidence[str(row.id)] = {
                    "chunk_id": str(row.id),
                    "page": row.page,
                    "section": row.section,
                    "content": row.content,
                }
    ordered = sorted(evidence.values(), key=lambda e: (e["page"], e["chunk_id"]))[:16]
    return {"evidence": ordered}


async def pydantic_extractor_node(state: ExtractionState) -> ExtractionState:
    router = get_llm_router()
    providers = router.providers()
    payload: ExtractionPayload | None = None
    if providers and providers[0].name != "mock":
        evidence = "\n\n".join(
            f"[p. {e['page']}] {e['content']}" for e in state.get("evidence", [])
        )
        schema = json.dumps(ExtractionPayload.model_json_schema())
        req = GenerationRequest(
            question=state.get("instruction", ""),
            system=(
                "You extract structured data from document excerpts. Respond with JSON only, "
                f"matching this JSON schema: {schema}. Every field's quote must be copied verbatim "
                "from the excerpt on the given page. Omit fields you cannot ground."
            ),
            user_prompt=(
                f"Document: {state.get('document_title')}\nDocument type: {state.get('route')}\n"
                f"Target fields: {', '.join(state.get('field_plan', {}))}\n"
                f"Instruction: {state.get('instruction')}\n\nExcerpts:\n{evidence}"
            ),
            json_mode=True,
            max_tokens=1500,
        )
        try:
            _, raw = await router.complete(req, tier="frontier")
            payload = ExtractionPayload.model_validate_json(raw)
        except (ValidationError, ValueError, RuntimeError) as exc:
            logger.warning("LLM extraction failed validation (%s); using rule-based extractor", exc)
    if payload is None:
        payload = rule_based_extraction(state)
    return {"proposed": payload.model_dump(mode="json")}


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


async def verifier_node(state: ExtractionState) -> ExtractionState:
    """Ground every field: its quote must exist verbatim on the cited page of this document."""
    tenant_id = uuid.UUID(state["tenant_id"])
    payload = ExtractionPayload.model_validate(state.get("proposed", {}))
    issues: list[str] = []
    async with AsyncSessionLocal() as db:
        pages = {f.page for f in payload.fields}
        rows = await db.execute(
            select(Chunk.page, Chunk.content).where(
                Chunk.tenant_id == tenant_id,
                Chunk.document_id == uuid.UUID(state["document_id"]),
                Chunk.page.in_(pages or {0}),
            )
        )
        page_text: dict[int, str] = {}
        for page, content in rows.all():
            page_text[page] = page_text.get(page, "") + " " + _normalize(content)
    grounded = 0
    for f in payload.fields:
        quote_ok = _normalize(f.quote) in page_text.get(f.page, "")
        # Multi-valued fields (e.g. "A; B") are grounded when every part is in the quote.
        value_ok = all(_normalize(part) in _normalize(f.quote) for part in f.value.split(";"))
        f.verified = quote_ok and value_ok
        if f.verified:
            grounded += 1
        elif not quote_ok:
            issues.append(f"{f.name}: quote not found on page {f.page}")
        else:
            issues.append(f"{f.name}: value not contained in its quote")
    if not payload.fields:
        issues.append("No fields could be extracted from the document")
    ratio = grounded / len(payload.fields) if payload.fields else 0.0
    verification = Verification(
        passed=bool(payload.fields) and not issues, grounded_ratio=round(ratio, 4), issues=issues
    )
    return {
        "proposed": payload.model_dump(mode="json"),
        "verification": verification.model_dump(mode="json"),
    }


async def commit_extraction_node(state: ExtractionState) -> ExtractionState:
    """The only node that mutates domain tables. Runs strictly after human approval."""
    decision = state.get("decision")
    if decision not in ("approved", "rejected"):
        raise PermissionError("commit_extraction requires an explicit human decision")
    tenant_id = uuid.UUID(state["tenant_id"])
    run_id = uuid.UUID(state["run_id"])
    decided_by = uuid.UUID(state["decided_by"]) if state.get("decided_by") else None
    async with AsyncSessionLocal() as db:
        run = await db.scalar(
            select(ExtractionRun)
            .where(ExtractionRun.id == run_id, ExtractionRun.tenant_id == tenant_id)
            .with_for_update()
        )
        if run is None:
            raise LookupError("Run not found for tenant")
        run.status = decision
        run.decided_by = decided_by
        run.decided_at = datetime.now(UTC)
        run.decision_note = state.get("note")
        if decision == "approved":
            run.final_result = state.get("proposed")
        record_audit(
            db,
            tenant_id=tenant_id,
            user_id=decided_by,
            action=f"workflow.{decision}",
            resource_type="extraction_run",
            resource_id=run_id,
            details={"fields": len((state.get("proposed") or {}).get("fields", []))},
        )
        await db.commit()
    return {"committed": decision == "approved"}


# --------------------------------------------------------------------------- graph


def build_graph(checkpointer: AsyncPostgresSaver) -> CompiledStateGraph[Any, Any, Any, Any]:
    graph = StateGraph(ExtractionState)
    graph.add_node("router", router_node)
    graph.add_node("retriever", retriever_node)
    graph.add_node("pydantic_extractor", pydantic_extractor_node)
    graph.add_node("verifier", verifier_node)
    graph.add_node(COMMIT_NODE, commit_extraction_node)
    graph.add_edge(START, "router")
    graph.add_edge("router", "retriever")
    graph.add_edge("retriever", "pydantic_extractor")
    graph.add_edge("pydantic_extractor", "verifier")
    graph.add_edge("verifier", COMMIT_NODE)
    graph.add_edge(COMMIT_NODE, END)
    return graph.compile(checkpointer=checkpointer, interrupt_before=[COMMIT_NODE])


async def setup_checkpointer(conn_string: str | None = None) -> None:
    """Create/upgrade the LangGraph checkpoint tables.

    Runs at deploy time (next to ``alembic upgrade head``), never inside a request: the
    saver's migrations use ``CREATE INDEX CONCURRENTLY``, which waits for every open
    transaction in the database and would deadlock against the request's own session.
    """
    async with AsyncPostgresSaver.from_conn_string(
        conn_string or get_settings().sync_database_url
    ) as saver:
        await saver.setup()


@asynccontextmanager
async def open_graph() -> AsyncIterator[CompiledStateGraph[Any, Any, Any, Any]]:
    """Compile the graph against a Postgres checkpointer."""
    async with AsyncPostgresSaver.from_conn_string(get_settings().sync_database_url) as saver:
        yield build_graph(saver)


def _config(run_id: uuid.UUID, recursion_limit: int) -> RunnableConfig:
    return {"configurable": {"thread_id": str(run_id)}, "recursion_limit": recursion_limit}


class WorkflowError(RuntimeError):
    pass


class StepCapExceededError(WorkflowError):
    pass


async def start_extraction(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID | None,
    document_id: uuid.UUID,
    instruction: str,
    source: str = "api",
    max_steps: int = 10,
    timeout_seconds: float | None = None,
) -> uuid.UUID:
    """Create a run, execute the analysis nodes, and stop at the approval interrupt."""
    async with AsyncSessionLocal() as db:
        doc = await db.scalar(
            select(Document.id).where(Document.id == document_id, Document.tenant_id == tenant_id)
        )
        if doc is None:
            raise LookupError("Document not found")
        run = ExtractionRun(
            tenant_id=tenant_id,
            document_id=document_id,
            created_by=user_id,
            status="running",
            source=source,
            instruction=instruction,
            thread_id="pending",
        )
        db.add(run)
        await db.flush()
        run.thread_id = str(run.id)
        record_audit(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            action="workflow.create",
            resource_type="extraction_run",
            resource_id=run.id,
            details={"document_id": str(document_id), "source": source},
        )
        await db.commit()
        run_id = run.id

    initial: ExtractionState = {
        "run_id": str(run_id),
        "tenant_id": str(tenant_id),
        "user_id": str(user_id) if user_id else None,
        "document_id": str(document_id),
        "instruction": instruction,
        "decision": None,
    }
    error: str | None = None
    try:
        async with open_graph() as graph:
            coro = graph.ainvoke(initial, _config(run_id, max_steps))
            with get_tracer().span(
                "workflow.extract",
                input=instruction,
                metadata={"run_id": str(run_id), "source": source, "tenant_id": str(tenant_id)},
            ):
                await asyncio.wait_for(coro, timeout=timeout_seconds)
            snapshot = await graph.aget_state(_config(run_id, max_steps))
            values: dict[str, Any] = dict(snapshot.values)
            if tuple(snapshot.next) != (COMMIT_NODE,):
                error = f"Graph did not reach the approval gate (next={snapshot.next})"
    except GraphRecursionError:
        error = f"Execution cap exceeded: more than {max_steps} steps"
    except TimeoutError:
        error = f"Execution timed out after {timeout_seconds}s"
    except LookupError as exc:
        error = str(exc)
    except Exception as exc:  # never leave a run stuck in "running"
        logger.exception("Extraction run %s failed", run_id)
        error = f"Extraction failed: {type(exc).__name__}"

    async with AsyncSessionLocal() as db:
        run_row = await db.scalar(
            select(ExtractionRun).where(
                ExtractionRun.id == run_id, ExtractionRun.tenant_id == tenant_id
            )
        )
        assert run_row is not None
        if error:
            run_row.status = "failed"
            run_row.error = error
        else:
            run_row.status = "pending_approval"
            run_row.route = values.get("route")
            run_row.proposed_result = values.get("proposed")
            run_row.verification = values.get("verification")
        await db.commit()
    WORKFLOW_RUNS.labels("failed" if error else "pending_approval").inc()
    if error and "cap exceeded" in error:
        raise StepCapExceededError(error)
    if error:
        raise WorkflowError(error)
    return run_id


async def decide_extraction(
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    run_id: uuid.UUID,
    approve: bool,
    note: str | None = None,
) -> None:
    """Resume a paused run with a human decision; only then does commit_extraction run."""
    async with AsyncSessionLocal() as db:
        claimed = await db.scalar(
            update(ExtractionRun)
            .where(
                ExtractionRun.id == run_id,
                ExtractionRun.tenant_id == tenant_id,
                ExtractionRun.status == "pending_approval",
            )
            .values(status="approving")
            .returning(ExtractionRun.id)
        )
        await db.commit()
    if claimed is None:
        raise WorkflowError("Run is not awaiting approval")

    try:
        async with open_graph() as graph:
            config = _config(run_id, 5)
            snapshot = await graph.aget_state(config)
            if tuple(snapshot.next) != (COMMIT_NODE,):
                raise WorkflowError("Checkpoint is not paused at the approval gate")
            if snapshot.values.get("tenant_id") != str(tenant_id):
                raise WorkflowError("Checkpoint tenant mismatch")
            await graph.aupdate_state(
                config,
                {
                    "decision": "approved" if approve else "rejected",
                    "decided_by": str(user_id),
                    "note": note,
                },
            )
            await graph.ainvoke(None, config)
        WORKFLOW_RUNS.labels("approved" if approve else "rejected").inc()
    except Exception:
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(ExtractionRun)
                .where(
                    ExtractionRun.id == run_id,
                    ExtractionRun.tenant_id == tenant_id,
                    ExtractionRun.status == "approving",
                )
                .values(status="pending_approval")
            )
            await db.commit()
        raise
