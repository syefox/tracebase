"""Tenant + user provisioning shared by the auth API and the demo seed."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models import Tenant, User
from app.services.audit import record_audit


class EmailAlreadyRegisteredError(Exception):
    pass


async def register_account(
    db: AsyncSession,
    *,
    email: str,
    password: str,
    organization: str,
    full_name: str | None = None,
) -> tuple[User, Tenant]:
    normalized = email.strip().lower()
    if await db.scalar(select(User.id).where(User.email == normalized)) is not None:
        raise EmailAlreadyRegisteredError(normalized)
    tenant = Tenant(name=organization)
    db.add(tenant)
    await db.flush()
    user = User(
        tenant_id=tenant.id,
        email=normalized,
        password_hash=hash_password(password),
        full_name=full_name,
        role="owner",
    )
    db.add(user)
    await db.flush()
    record_audit(
        db,
        tenant_id=tenant.id,
        user_id=user.id,
        action="auth.register",
        resource_type="user",
        resource_id=user.id,
    )
    await db.commit()
    return user, tenant
