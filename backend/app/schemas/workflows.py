import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.common import ORMResponse, StrictRequest

DocumentType = Literal["contract", "invoice", "policy", "general"]
RunStatus = Literal["running", "pending_approval", "approving", "approved", "rejected", "failed"]


class ExtractedField(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    value: str = Field(min_length=1, max_length=1000)
    page: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=2000)
    verified: bool = False


class ExtractionPayload(BaseModel):
    """The structured, Pydantic-validated output of the extractor node."""

    document_type: DocumentType
    title: str
    summary: str = Field(max_length=2000)
    fields: list[ExtractedField] = Field(default_factory=list, max_length=40)


class Verification(BaseModel):
    passed: bool
    grounded_ratio: float = Field(ge=0.0, le=1.0)
    issues: list[str] = Field(default_factory=list)


class CreateWorkflowRequest(StrictRequest):
    document_id: uuid.UUID
    instruction: str = Field(
        default="Extract the key facts, parties, dates and amounts.", min_length=3, max_length=1000
    )


class DecisionRequest(StrictRequest):
    note: str | None = Field(default=None, max_length=1000)


class WorkflowRunOut(ORMResponse):
    id: uuid.UUID
    document_id: uuid.UUID
    document_title: str | None = None
    status: RunStatus
    source: str
    instruction: str
    route: str | None
    proposed_result: dict[str, Any] | None
    verification: dict[str, Any] | None
    final_result: dict[str, Any] | None
    error: str | None
    created_at: datetime
    decided_at: datetime | None
    decision_note: str | None
