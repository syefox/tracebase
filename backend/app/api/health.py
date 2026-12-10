from fastapi import APIRouter, HTTPException, Request, status

from app.core.db import check_db_connection
from app.core.rate_limit import limiter

router = APIRouter(tags=["health"])


@router.get("/health")
@limiter.exempt
async def health_check(request: Request) -> dict[str, str]:
    try:
        is_connected = await check_db_connection()
        if not is_connected:
            raise RuntimeError("Database ping returned unexpected result")
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Database unavailable: {exc}",
        ) from exc
