import hmac
import secrets

from fastapi import APIRouter, Header, HTTPException, Request, status
from sqlalchemy import select

from app.core.config import get_settings
from app.core.rate_limit import limiter
from app.core.security import (
    CurrentTenant,
    DbSession,
    create_access_token,
    hash_password,
    verify_password,
)
from app.models import Tenant, User
from app.schemas.auth import (
    LoginRequest,
    MeResponse,
    OAuthExchangeRequest,
    RegisterRequest,
    TenantOut,
    TokenResponse,
    UserOut,
)
from app.services.accounts import EmailAlreadyRegisteredError, register_account
from app.services.audit import record_audit

router = APIRouter(prefix="/api/auth", tags=["auth"])
settings = get_settings()

# Equalise login timing for unknown emails (defence against user enumeration).
_DUMMY_HASH = hash_password("tracebase-timing-equaliser")


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(settings.rate_limit_auth)
async def register(request: Request, body: RegisterRequest, db: DbSession) -> TokenResponse:
    try:
        user, tenant = await register_account(
            db,
            email=body.email,
            password=body.password,
            organization=body.organization,
            full_name=body.full_name,
        )
    except EmailAlreadyRegisteredError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "Email is already registered") from exc
    token, expires_in = create_access_token(user.id, tenant.id)
    return TokenResponse(access_token=token, expires_in=expires_in)


@router.post("/login", response_model=TokenResponse)
@limiter.limit(settings.rate_limit_auth)
async def login(request: Request, body: LoginRequest, db: DbSession) -> TokenResponse:
    user = await db.scalar(select(User).where(User.email == body.email.strip().lower()))
    if user is None:
        verify_password(body.password, _DUMMY_HASH)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid email or password")
    record_audit(
        db,
        tenant_id=user.tenant_id,
        user_id=user.id,
        action="auth.login",
        resource_type="user",
        resource_id=user.id,
    )
    await db.commit()
    token, expires_in = create_access_token(user.id, user.tenant_id)
    return TokenResponse(access_token=token, expires_in=expires_in)


@router.get("/me", response_model=MeResponse)
async def me(ctx: CurrentTenant, db: DbSession) -> MeResponse:
    tenant = await db.get(Tenant, ctx.tenant_id)
    if tenant is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Tenant no longer exists")
    return MeResponse(
        user=UserOut.model_validate(ctx.user),
        tenant=TenantOut.model_validate(tenant),
    )


@router.post("/oauth/exchange", response_model=TokenResponse, include_in_schema=False)
@limiter.limit(settings.rate_limit_auth)
async def oauth_exchange(
    request: Request,
    body: OAuthExchangeRequest,
    db: DbSession,
    x_exchange_secret: str = Header(default=""),
) -> TokenResponse:
    """Server-to-server: Auth.js has verified an OAuth identity; issue a backend JWT.

    New OAuth users get their own fresh tenant (never joined to an existing one).
    """
    expected = settings.oauth_exchange_secret
    if not expected or not hmac.compare_digest(x_exchange_secret, expected):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")
    email = body.email.strip().lower()
    user = await db.scalar(select(User).where(User.email == email))
    if user is None:
        user, _tenant = await register_account(
            db,
            email=email,
            password=secrets.token_urlsafe(32),
            organization=f"{body.full_name or email.split('@')[0]}'s workspace",
            full_name=body.full_name,
        )
    token, expires_in = create_access_token(user.id, user.tenant_id)
    return TokenResponse(access_token=token, expires_in=expires_in)
