from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from api.deps import get_redis, get_uow
from api.schemas.common import HealthLiveResponse, HealthReadyResponse
from application.auth import AuthStorePort
from application.uow import UnitOfWorkFactory, check_db_ready
from infrastructure.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/health", tags=["health"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
RedisDep = Annotated[AuthStorePort, Depends(get_redis)]


async def _check_redis_ready(auth_store: AuthStorePort) -> bool:
    try:
        return await auth_store.ping()
    except Exception:
        return False


@router.get("/live", response_model=HealthLiveResponse)
async def health_live() -> HealthLiveResponse:
    """Проба живучести HTTP-процесса без внешних обращений."""
    return HealthLiveResponse()


@router.get("/ready", response_model=HealthReadyResponse)
async def health_ready(
    uow_factory: UowDep,
    redis: RedisDep,
) -> HealthReadyResponse | JSONResponse:
    """Проверяет доступность PostgreSQL и Redis перед приёмом трафика."""
    db_ok = await check_db_ready(uow_factory)
    redis_ok = await _check_redis_ready(redis)
    if db_ok and redis_ok:
        return HealthReadyResponse(status="ok", db=True, redis=True)
    logger.warning("health_ready_degraded", db=db_ok, redis=redis_ok)
    payload = HealthReadyResponse(status="degraded", db=db_ok, redis=redis_ok).model_dump()
    return JSONResponse(status_code=503, content=payload)


__all__ = ["router"]
