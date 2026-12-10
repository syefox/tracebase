import hmac

from fastapi import APIRouter, Header, HTTPException, Request, status
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.core.config import get_settings
from app.core.metrics import REGISTRY
from app.core.rate_limit import limiter

router = APIRouter(tags=["observability"])


@router.get("/metrics", include_in_schema=False)
@limiter.exempt
async def metrics(request: Request, authorization: str = Header(default="")) -> Response:
    token = get_settings().metrics_token
    if token and not hmac.compare_digest(authorization, f"Bearer {token}"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Metrics token required")
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
