from pydantic import BaseModel, ConfigDict


class StrictRequest(BaseModel):
    """Base for request bodies: unknown fields (e.g. ``tenant_id``) are rejected."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ORMResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)
