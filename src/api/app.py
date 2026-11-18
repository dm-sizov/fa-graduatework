from __future__ import annotations

import inspect
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import redis.asyncio as aioredis
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException as StarletteHTTPException

from api.deps import ApiRuntime
from api.routers.attachments import router as attachments_router
from api.routers.auth import router as auth_router
from api.routers.consultations import router as consultations_router
from api.routers.escalations import router as escalations_router
from api.routers.health import router as health_router
from api.routers.llm import router as llm_router
from api.routers.metrics import router as metrics_router
from api.routers.patients import router as patients_router
from api.routers.plans import router as plans_router
from api.routers.protocols import router as protocols_router
from api.schemas.common import ErrorDetail, ErrorEnvelope
from application.auth import AuthStorePort, RedisAuthStore
from application.ports import NullTaskDispatcher, TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import (
    ConflictError,
    ConsentRequiredError,
    DomainError,
    FeatureDisabledError,
    ForbiddenError,
    InvalidStateTransitionError,
    NotFoundError,
    RateLimitExceededError,
    UnauthorizedError,
    ValidationError,
)
from infrastructure.clock import Clock, DemoOffsetClock, SystemClock
from infrastructure.config import Settings, get_settings
from infrastructure.db.session import create_engine, create_session_factory
from infrastructure.logging import bind_correlation_id, configure_logging, get_logger
from infrastructure.storage import AttachmentStorage

logger = get_logger(__name__)

_REQUEST_ID_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_HTTP_STATUS_CODES: dict[int, str] = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMIT_EXCEEDED",
    503: "SERVICE_UNAVAILABLE",
}

_STRIPPED_DETAIL_KEYS: frozenset[str] = frozenset({"storage_key", "path"})


def _resolve_request_id(request: Request) -> str:
    raw = (request.headers.get("X-Request-ID") or "").strip()
    if raw and _REQUEST_ID_RE.fullmatch(raw) is not None:
        return raw
    return uuid4().hex


def _apply_security_headers(response: Response, request_id: str) -> Response:
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers.setdefault("Cache-Control", "private, no-store")
    return response


def _error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    envelope = ErrorEnvelope(error=ErrorDetail(code=code, message=message, details=details or {}))
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(),
        headers=headers,
    )


def _map_domain_error_status(exc: DomainError) -> int:
    if isinstance(exc, UnauthorizedError):
        return 401
    if isinstance(exc, ForbiddenError):
        return 403
    if isinstance(exc, NotFoundError):
        return 404
    if isinstance(
        exc,
        (
            ConflictError,
            InvalidStateTransitionError,
            FeatureDisabledError,
            ConsentRequiredError,
        ),
    ):
        return 409
    if isinstance(exc, ValidationError):
        return 422
    if isinstance(exc, RateLimitExceededError):
        return 429
    if exc.code == "SERVICE_UNAVAILABLE":
        return 503
    return 500


def _build_runtime(
    *,
    settings: Settings | None,
    uow_factory: UnitOfWorkFactory | None,
    clock: Clock | None,
    auth_store: AuthStorePort | None,
    storage: AttachmentStorage | None,
    dispatcher: TaskDispatcher | None,
) -> tuple[ApiRuntime, object | None, bool]:
    cfg = settings if settings is not None else get_settings()
    resolved_clock: Clock
    if clock is not None:
        resolved_clock = clock
    elif cfg.demo_clock_offset_seconds != 0:
        resolved_clock = DemoOffsetClock(timedelta(seconds=cfg.demo_clock_offset_seconds))
    else:
        resolved_clock = SystemClock()

    engine: AsyncEngine | None = None
    if uow_factory is not None:
        resolved_uow = uow_factory
    else:
        engine = create_engine(cfg.database_url)
        resolved_uow = UnitOfWorkFactory(create_session_factory(engine))

    owns_auth_store = False
    if auth_store is not None:
        resolved_auth_store = auth_store
    else:
        client = aioredis.Redis.from_url(
            cfg.redis_url,
            socket_timeout=3.0,
            socket_connect_timeout=3.0,
            max_connections=50,
        )
        resolved_auth_store = RedisAuthStore(client)
        owns_auth_store = True

    resolved_storage = storage if storage is not None else AttachmentStorage(cfg.uploads_dir)

    resolved_dispatcher: TaskDispatcher
    owned_schedule_source: object | None = None
    owns_broker = False
    if dispatcher is not None:
        resolved_dispatcher = dispatcher
    elif cfg.app_env == "test":
        resolved_dispatcher = NullTaskDispatcher()
    else:
        from worker.scheduler import create_schedule_source
        from worker.tasks import TaskiqTaskDispatcher

        owned_schedule_source = create_schedule_source(cfg)
        resolved_dispatcher = TaskiqTaskDispatcher(owned_schedule_source, resolved_clock)
        owns_broker = True

    runtime = ApiRuntime(
        settings=cfg,
        uow_factory=resolved_uow,
        clock=resolved_clock,
        auth_store=resolved_auth_store,
        storage=resolved_storage,
        dispatcher=resolved_dispatcher,
        engine=engine,
        owns_auth_store=owns_auth_store,
    )
    return runtime, owned_schedule_source, owns_broker


def _register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _handle_domain_error(_request: Request, exc: Exception) -> JSONResponse:
        if not isinstance(exc, DomainError):
            raise exc
        status_code = _map_domain_error_status(exc)
        headers: dict[str, str] | None = None
        if status_code == 429:
            retry_after = exc.details.get("retry_after_seconds")
            if isinstance(retry_after, int) and not isinstance(retry_after, bool):
                headers = {"Retry-After": str(retry_after)}
        safe_details = {
            key: value for key, value in exc.details.items() if key not in _STRIPPED_DETAIL_KEYS
        }
        return _error_response(
            status_code=status_code,
            code=exc.code,
            message=exc.message,
            details=safe_details,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_request: Request, exc: Exception) -> JSONResponse:
        if not isinstance(exc, RequestValidationError):
            raise exc
        safe_errors: list[dict[str, object]] = [
            {
                "loc": list(err.get("loc", ())),
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            }
            for err in exc.errors()
        ]
        return _error_response(
            status_code=422,
            code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": safe_errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(_request: Request, exc: Exception) -> JSONResponse:
        if not isinstance(exc, StarletteHTTPException):
            raise exc
        code = _HTTP_STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
        message = exc.detail if isinstance(exc.detail, str) else "HTTP error."
        headers = dict(exc.headers) if exc.headers else None
        return _error_response(
            status_code=exc.status_code,
            code=code,
            message=message,
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        req_id = getattr(request.state, "request_id", None)
        resolved_id = req_id if isinstance(req_id, str) else _resolve_request_id(request)
        logger.error(
            "api_unhandled_error",
            error_type=type(exc).__name__,
            correlation_id=resolved_id,
        )
        resp = _error_response(
            status_code=500,
            code="INTERNAL_SERVER_ERROR",
            message="Internal server error.",
        )
        _apply_security_headers(resp, resolved_id)
        return resp


def create_app(
    *,
    settings: Settings | None = None,
    uow_factory: UnitOfWorkFactory | None = None,
    clock: Clock | None = None,
    auth_store: AuthStorePort | None = None,
    storage: AttachmentStorage | None = None,
    dispatcher: TaskDispatcher | None = None,
    extra_routers: Sequence[APIRouter] = (),
) -> FastAPI:
    """Фабрика FastAPI-приложения кабинета врача (поддерживает запуск без аргументов и DI)."""
    pre_populated = uow_factory is not None and auth_store is not None

    @asynccontextmanager
    async def _lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        if getattr(app_instance.state, "runtime", None) is None:
            rt, sched_source, owns_broker = _build_runtime(
                settings=settings,
                uow_factory=uow_factory,
                clock=clock,
                auth_store=auth_store,
                storage=storage,
                dispatcher=dispatcher,
            )
            if rt.settings.app_env != "test":
                configure_logging(rt.settings.log_level)
            app_instance.state.runtime = rt
            app_instance.state.schedule_source = sched_source
            app_instance.state.owns_broker = owns_broker
        try:
            yield
        finally:
            rt_obj: object = getattr(app_instance.state, "runtime", None)
            sched_obj: object = getattr(app_instance.state, "schedule_source", None)
            owns_broker_flag = bool(getattr(app_instance.state, "owns_broker", False))
            if sched_obj is not None:
                shutdown_fn = getattr(sched_obj, "shutdown", None)
                if callable(shutdown_fn):
                    res = shutdown_fn()
                    if inspect.isawaitable(res):
                        await res
                pool = getattr(sched_obj, "_connection_pool", None)
                disconnect_fn = getattr(pool, "disconnect", None) if pool is not None else None
                if callable(disconnect_fn):
                    disc_res = disconnect_fn()
                    if inspect.isawaitable(disc_res):
                        await disc_res
            if owns_broker_flag:
                from worker.broker import broker as worker_broker

                await worker_broker.shutdown()
            if isinstance(rt_obj, ApiRuntime):
                if rt_obj.owns_auth_store:
                    await rt_obj.auth_store.aclose()
                if rt_obj.engine is not None:
                    await rt_obj.engine.dispose()

    app = FastAPI(
        title="Adherence Prototype API",
        version="0.1.0",
        lifespan=_lifespan,
    )

    if pre_populated:
        rt, sched_source, owns_broker = _build_runtime(
            settings=settings,
            uow_factory=uow_factory,
            clock=clock,
            auth_store=auth_store,
            storage=storage,
            dispatcher=dispatcher,
        )
        app.state.runtime = rt
        app.state.schedule_source = sched_source
        app.state.owns_broker = owns_broker

    @app.middleware("http")
    async def _security_and_correlation_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = _resolve_request_id(request)
        request.state.request_id = req_id
        with bind_correlation_id(req_id):
            response = await call_next(request)
        return _apply_security_headers(response, req_id)

    _register_exception_handlers(app)

    for router in (
        health_router,
        auth_router,
        protocols_router,
        patients_router,
        plans_router,
        consultations_router,
        attachments_router,
        escalations_router,
        metrics_router,
        llm_router,
        *extra_routers,
    ):
        app.include_router(router, prefix="/api/v1")

    return app


__all__ = ["create_app"]
