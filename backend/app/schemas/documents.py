import uuid
from datetime import datetime

from pydantic import BaseModel

from app.schemas.common import ORMResponse


class DocumentOut(ORMResponse):
    id: uuid.UUID
    title: str
    filename: str
    mime_type: str
    file_hash: str
    size_bytes: int
    page_count: int
    chunk_count: int
    status: str
    created_at: datetime


class UploadResponse(BaseModel):
    document: DocumentOut
    duplicate: bool


class PageChunkOut(ORMResponse):
    id: uuid.UUID
    chunk_index: int
    section: str | None
    content: str


class DocumentPageOut(BaseModel):
    document_id: uuid.UUID
    title: str
    page: int
    page_count: int
    chunks: list[PageChunkOut]


class DeleteResponse(BaseModel):
    deleted: bool
