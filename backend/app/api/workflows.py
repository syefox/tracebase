import uuid
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from app.agents.extractor import WorkflowError, decide_extraction, start_extraction
from app.core.security import CurrentTenant, DbSession
from app.models import Document, ExtractionRun
from app.schemas.workflows import (
    CreateWorkflowRequest,
    DecisionRequest,
    RunStatus,
    WorkflowRunOut,
)

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


async def _load_run(db: DbSession, tenant_id: uuid.UUID, run_id: uuid.UUID) -> WorkflowRunOut:
    row = (
        await db.execute(
            select(ExtractionRun, Document.title)
            .join(Document, Document.id == ExtractionRun.document_id)
            .where(ExtractionRun.id == run_id, ExtractionRun.tenant_id == tenant_id)
            .execution_options(populate_existing=True)
        )
    ).first()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    out = WorkflowRunOut.model_validate(row[0])
    out.document_title = row[1]
    return out


@router.post("", response_model=WorkflowRunOut, status_code=status.HTTP_201_CREATED)
async def create_workflow(
    body: CreateWorkflowRequest, ctx: CurrentTenant, db: DbSession
) -> WorkflowRunOut:
    try:
        run_id = await start_extraction(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            document_id=body.document_id,
            instruction=body.instruction,
            source="api",
        )
    except LookupError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found") from exc
    except WorkflowError as exc:
        raise HTTPException(422, str(exc)) from exc
    return await _load_run(db, ctx.tenant_id, run_id)


@router.get("", response_model=list[WorkflowRunOut])
async def list_workflows(
    ctx: CurrentTenant,
    db: DbSession,
    status_filter: Annotated[RunStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[WorkflowRunOut]:
    stmt = (
        select(ExtractionRun, Document.title)
        .join(Document, Document.id == ExtractionRun.document_id)
        .where(ExtractionRun.tenant_id == ctx.tenant_id)
        .order_by(ExtractionRun.created_at.desc())
        .limit(limit)
    )
    if status_filter:
        stmt = stmt.where(ExtractionRun.status == status_filter)
    out: list[WorkflowRunOut] = []
    for run, title in (await db.execute(stmt)).all():
        item = WorkflowRunOut.model_validate(run)
        item.document_title = title
        out.append(item)
    return out


@router.get("/{run_id}", response_model=WorkflowRunOut)
async def get_workflow(run_id: uuid.UUID, ctx: CurrentTenant, db: DbSession) -> WorkflowRunOut:
    return await _load_run(db, ctx.tenant_id, run_id)


async def _decide(
    run_id: uuid.UUID, approve: bool, body: DecisionRequest, ctx: CurrentTenant, db: DbSession
) -> WorkflowRunOut:
    await _load_run(db, ctx.tenant_id, run_id)  # 404 for other tenants
    try:
        await decide_extraction(
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            run_id=run_id,
            approve=approve,
            note=body.note,
        )
    except WorkflowError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await _load_run(db, ctx.tenant_id, run_id)


@router.post("/{run_id}/approve", response_model=WorkflowRunOut)
async def approve_workflow(
    run_id: uuid.UUID, ctx: CurrentTenant, db: DbSession, body: DecisionRequest | None = None
) -> WorkflowRunOut:
    return await _decide(run_id, True, body or DecisionRequest(), ctx, db)


@router.post("/{run_id}/reject", response_model=WorkflowRunOut)
async def reject_workflow(
    run_id: uuid.UUID, ctx: CurrentTenant, db: DbSession, body: DecisionRequest | None = None
) -> WorkflowRunOut:
    return await _decide(run_id, False, body or DecisionRequest(), ctx, db)
