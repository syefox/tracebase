"""Streamable HTTP MCP server (official ``mcp`` Python SDK).

Exposes, scoped to the caller's tenant:

* resource  ``tracebase://documents/{document_id}`` - document metadata + page-tagged text
* tool      ``create_extraction_task`` - Pydantic-validated; starts the LangGraph extractor,
  which stops at the human-approval gate (nothing is committed by the tool itself).

Authentication: the SDK's bearer middleware calls :class:`TracebaseTokenVerifier`, which
verifies the Tracebase JWT *and* re-checks the user/tenant pair in Postgres. Tools read the
tenant from the verified ``AccessToken`` only, never from tool arguments.
"""

from __future__ import annotations

import json
import uuid
from typing import Annotated

from fastapi import HTTPException
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from starlette.applications import Starlette

from app.agents.extractor import StepCapExceededError, WorkflowError, start_extraction
from app.core.config import get_settings
from app.core.db import AsyncSessionLocal
from app.core.security import resolve_tenant_context
from app.models import Chunk, Document, ExtractionRun
from app.services.audit import record_audit

MCP_SCOPE = "tracebase"


class CreateExtractionTaskInput(BaseModel):
    """Validated arguments of the ``create_extraction_task`` tool."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    document_id: uuid.UUID
    instruction: str = Field(min_length=3, max_length=1000)


class ExtractionTaskResult(BaseModel):
    run_id: str
    status: str
    document_id: str
    fields_proposed: int
    verification_passed: bool | None
    approval_url: str
    message: str


class TracebaseTokenVerifier:
    """Verifies a Tracebase JWT and confirms the user still belongs to the claimed tenant."""

    async def verify_token(self, token: str) -> AccessToken | None:
        async with AsyncSessionLocal() as db:
            try:
                ctx = await resolve_tenant_context(token, db)
            except HTTPException:
                return None
        return AccessToken(
            token=token,
            client_id=str(ctx.user_id),
            subject=str(ctx.user_id),
            scopes=[MCP_SCOPE],
            claims={"tid": str(ctx.tenant_id)},
        )


def _caller() -> tuple[uuid.UUID, uuid.UUID]:
    token = get_access_token()
    if token is None or not token.claims or "tid" not in token.claims or not token.subject:
        raise PermissionError("Authentication required")
    return uuid.UUID(str(token.claims["tid"])), uuid.UUID(token.subject)


async def read_document_resource(document_id: str) -> str:
    tenant_id, user_id = _caller()
    try:
        doc_uuid = uuid.UUID(document_id)
    except ValueError as exc:
        raise ResourceNotFoundError("document_id must be a UUID") from exc
    async with AsyncSessionLocal() as db:
        doc = await db.scalar(
            select(Document).where(Document.id == doc_uuid, Document.tenant_id == tenant_id)
        )
        if doc is None:
            raise ResourceNotFoundError("Document not found")
        chunks = await db.scalars(
            select(Chunk)
            .where(Chunk.tenant_id == tenant_id, Chunk.document_id == doc.id)
            .order_by(Chunk.page, Chunk.chunk_index)
        )
        pages: dict[int, list[str]] = {}
        for c in chunks:
            pages.setdefault(c.page, []).append(c.content)
        record_audit(
            db,
            tenant_id=tenant_id,
            user_id=user_id,
            action="mcp.resource.read",
            resource_type="document",
            resource_id=doc.id,
        )
        await db.commit()
    return json.dumps(
        {
            "id": str(doc.id),
            "title": doc.title,
            "filename": doc.filename,
            "mime_type": doc.mime_type,
            "sha256": doc.file_hash,
            "page_count": doc.page_count,
            "pages": [
                {"page": p, "citation": f"[{doc.title}, p. {p}]", "text": "\n\n".join(parts)}
                for p, parts in sorted(pages.items())
            ],
        }
    )


async def create_extraction_task(
    document_id: Annotated[str, Field(description="UUID of a document in your workspace")],
    instruction: Annotated[
        str, Field(min_length=3, max_length=1000, description="What to extract")
    ] = "Extract the key facts, parties, dates and amounts.",
) -> ExtractionTaskResult:
    """Start a structured extraction. It pauses for human approval before any DB write."""
    tenant_id, user_id = _caller()
    try:
        args = CreateExtractionTaskInput(document_id=document_id, instruction=instruction)
    except ValidationError as exc:
        raise ToolError(f"Invalid arguments: {exc.errors(include_url=False)}") from exc
    settings = get_settings()
    try:
        run_id = await start_extraction(
            tenant_id=tenant_id,
            user_id=user_id,
            document_id=args.document_id,
            instruction=args.instruction,
            source="mcp",
            max_steps=settings.mcp_max_steps,
            timeout_seconds=settings.mcp_tool_timeout_seconds,
        )
    except LookupError as exc:
        raise ToolError("Document not found") from exc
    except StepCapExceededError as exc:
        raise ToolError(str(exc)) from exc
    except WorkflowError as exc:
        raise ToolError(f"Extraction failed: {exc}") from exc
    async with AsyncSessionLocal() as db:
        run = await db.scalar(
            select(ExtractionRun).where(
                ExtractionRun.id == run_id, ExtractionRun.tenant_id == tenant_id
            )
        )
        assert run is not None
        fields = len((run.proposed_result or {}).get("fields", []))
        passed = (run.verification or {}).get("passed")
        status = run.status
    return ExtractionTaskResult(
        run_id=str(run_id),
        status=status,
        document_id=str(args.document_id),
        fields_proposed=fields,
        verification_passed=passed,
        approval_url=f"/dashboard/approvals?run={run_id}",
        message="Extraction proposed. A human must approve it before it is committed.",
    )


def create_mcp_server() -> MCPServer:
    settings = get_settings()
    server = MCPServer(
        name="tracebase",
        instructions=(
            "Tracebase document operations. Read tenant documents via "
            "tracebase://documents/{document_id} and propose structured extractions with "
            "create_extraction_task (human approval required before commit)."
        ),
        token_verifier=TracebaseTokenVerifier(),
        auth=AuthSettings(
            issuer_url=settings.public_base_url,
            resource_server_url=f"{settings.public_base_url.rstrip('/')}/mcp",
            required_scopes=[MCP_SCOPE],
            # Tracebase JWTs are verified (signature, issuer, user/tenant) by the verifier.
            validate_token_resource=False,
        ),
    )
    server.resource(
        "tracebase://documents/{document_id}",
        name="document",
        description="A tenant document with page-tagged text and citation labels.",
        mime_type="application/json",
    )(read_document_resource)
    server.tool(
        name="create_extraction_task",
        description=(
            "Start a LangGraph extraction for a document. Validated input; capped at "
            f"{settings.mcp_max_steps} graph steps and {settings.mcp_tool_timeout_seconds:.0f}s. "
            "Results stay pending until a human approves them."
        ),
    )(create_extraction_task)
    return server


def build_mcp_app(server: MCPServer) -> Starlette:
    settings = get_settings()
    return server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.mcp_allowed_hosts,
            allowed_origins=settings.cors_origins,
        ),
    )
