import uuid

from pydantic import BaseModel, Field

from app.schemas.common import StrictRequest


class ChatRequest(StrictRequest):
    question: str = Field(min_length=1, max_length=2000)
    document_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


class CitationOut(BaseModel):
    ref: str
    document_id: uuid.UUID
    title: str
    page: int
    chunk_id: uuid.UUID
    score: float
    snippet: str


class RouteOut(BaseModel):
    provider: str
    model: str
    tier: str


class ChatResponse(BaseModel):
    answer: str
    abstained: bool
    citations: list[CitationOut]
    route: RouteOut
    top_score: float
    latency_ms: int
