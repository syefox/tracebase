"""Idempotent demo workspace seed so the UI works on first boot."""

import logging
from pathlib import Path

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import AsyncSessionLocal
from app.models import User
from app.services.accounts import register_account
from app.services.ingestion import ingest_document

logger = logging.getLogger("tracebase.seed")

SAMPLE_CORPUS = Path(__file__).resolve().parents[2] / "evals" / "corpus"


async def seed_demo_workspace() -> None:
    settings = get_settings()
    async with AsyncSessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == settings.demo_email))
        if user is None:
            user, _ = await register_account(
                db,
                email=settings.demo_email,
                password=settings.demo_password,
                organization=settings.demo_tenant_name,
                full_name="Demo User",
            )
            logger.info("Seeded demo account %s", settings.demo_email)
        tenant_id, user_id = user.tenant_id, user.id
        # SHA-256 dedup makes this a no-op after the first boot.
        for path in sorted(SAMPLE_CORPUS.glob("*.md")):
            result = await ingest_document(
                db, tenant_id=tenant_id, user_id=user_id, filename=path.name, data=path.read_bytes()
            )
            if not result.duplicate:
                logger.info("Seeded demo document %s", result.document.title)
