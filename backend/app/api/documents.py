import uuid

from fastapi import APIRouter, File, HTTPException, Request, UploadFile, status
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.metrics import DOCUMENTS_INGESTED
from app.core.rate_limit import limiter
from app.core.security import CurrentTenant, DbSession
from app.models import Chunk, Document
from app.schemas.documents import (
    DeleteResponse,
    DocumentOut,
    DocumentPageOut,
    PageChunkOut,
    UploadResponse,
)
from app.services.audit import record_audit
from app.services.ingestion import IngestionError, ingest_document

router = APIRouter(prefix="/api/documents", tags=["documents"])
settings = get_settings()


async def get_owned_document(
    db: DbSession, tenant_id: uuid.UUID, document_id: uuid.UUID
) -> Document:
    """Fetch a document only if it belongs to the caller's tenant (else 404, never 403)."""
    doc = await db.scalar(
        select(Document).where(Document.id == document_id, Document.tenant_id == tenant_id)
    )
    if doc is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    return doc


@router.post("/upload", response_model=UploadResponse)
@limiter.limit(settings.rate_limit_upload)
async def upload_document(
    request: Request,
    ctx: CurrentTenant,
    db: DbSession,
    file: UploadFile = File(...),
) -> UploadResponse:
    data = await file.read(settings.max_upload_bytes + 1)
    try:
        result = await ingest_document(
            db,
            tenant_id=ctx.tenant_id,
            user_id=ctx.user_id,
            filename=file.filename or "upload",
            data=data,
        )
    except IngestionError as exc:
        code = (
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE if "maximum upload size" in str(exc) else 422
        )
        raise HTTPException(code, str(exc)) from exc
    DOCUMENTS_INGESTED.labels(str(result.duplicate).lower()).inc()
    return UploadResponse(
        document=DocumentOut.model_validate(result.document), duplicate=result.duplicate
    )


@router.get("", response_model=list[DocumentOut])
async def list_documents(ctx: CurrentTenant, db: DbSession) -> list[DocumentOut]:
    docs = await db.scalars(
        select(Document)
        .where(Document.tenant_id == ctx.tenant_id)
        .order_by(Document.created_at.desc())
    )
    return [DocumentOut.model_validate(d) for d in docs]


@router.get("/{document_id}", response_model=DocumentOut)
async def get_document(document_id: uuid.UUID, ctx: CurrentTenant, db: DbSession) -> DocumentOut:
    return DocumentOut.model_validate(await get_owned_document(db, ctx.tenant_id, document_id))


@router.get("/{document_id}/pages/{page}", response_model=DocumentPageOut)
async def get_document_page(
    document_id: uuid.UUID, page: int, ctx: CurrentTenant, db: DbSession
) -> DocumentPageOut:
    doc = await get_owned_document(db, ctx.tenant_id, document_id)
    if page < 1 or page > max(doc.page_count, 1):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Page not found")
    chunks = await db.scalars(
        select(Chunk)
        .where(
            Chunk.tenant_id == ctx.tenant_id,
            Chunk.document_id == doc.id,
            Chunk.page == page,
        )
        .order_by(Chunk.chunk_index)
    )
    return DocumentPageOut(
        document_id=doc.id,
        title=doc.title,
        page=page,
        page_count=doc.page_count,
        chunks=[PageChunkOut.model_validate(c) for c in chunks],
    )


@router.delete("/{document_id}", response_model=DeleteResponse)
async def delete_document(
    document_id: uuid.UUID, ctx: CurrentTenant, db: DbSession
) -> DeleteResponse:
    doc = await get_owned_document(db, ctx.tenant_id, document_id)
    await db.execute(
        delete(Chunk).where(Chunk.tenant_id == ctx.tenant_id, Chunk.document_id == doc.id)
    )
    await db.delete(doc)
    record_audit(
        db,
        tenant_id=ctx.tenant_id,
        user_id=ctx.user_id,
        action="document.delete",
        resource_type="document",
        resource_id=document_id,
        details={"filename": doc.filename},
    )
    await db.commit()
    return DeleteResponse(deleted=True)
