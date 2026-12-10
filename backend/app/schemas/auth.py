import uuid
from datetime import datetime

from pydantic import EmailStr, Field

from app.schemas.common import ORMResponse, StrictRequest


class RegisterRequest(StrictRequest):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str | None = Field(default=None, max_length=200)
    organization: str = Field(min_length=2, max_length=200)


class LoginRequest(StrictRequest):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class TokenResponse(ORMResponse):
    access_token: str
    token_type: str = "bearer"  # noqa: S105
    expires_in: int


class TenantOut(ORMResponse):
    id: uuid.UUID
    name: str


class UserOut(ORMResponse):
    id: uuid.UUID
    email: str
    full_name: str | None
    role: str
    created_at: datetime


class MeResponse(ORMResponse):
    user: UserOut
    tenant: TenantOut


class OAuthExchangeRequest(StrictRequest):
    email: EmailStr
    full_name: str | None = Field(default=None, max_length=200)
