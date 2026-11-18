from __future__ import annotations

import hmac
import ipaddress
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncEngine

from application.auth import AuthenticatedSession, AuthStorePort, resolve_session
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.errors import ForbiddenError, UnauthorizedError
from infrastructure.clock import Clock
from infrastructure.config import Settings
from infrastructure.logging import get_logger
from infrastructure.storage import AttachmentStorage

logger = get_logger(__name__)


@dataclass(slots=True)
class ApiRuntime:
    """Контейнер разделяемых зависимостей HTTP-приложения на время жизни процесса."""

    settings: Settings
    uow_factory: UnitOfWorkFactory
    clock: Clock
    auth_store: AuthStorePort
    storage: AttachmentStorage
    dispatcher: TaskDispatcher
    engine: AsyncEngine | None = None
    owns_auth_store: bool = False


def get_runtime(request: Request) -> ApiRuntime:
    runtime: object = getattr(request.app.state, "runtime", None)
    if not isinstance(runtime, ApiRuntime):
        raise RuntimeError("API runtime is not initialized.")
    return runtime


def get_uow(request: Request) -> UnitOfWorkFactory:
    return get_runtime(request).uow_factory


def get_clock(request: Request) -> Clock:
    return get_runtime(request).clock


def get_redis(request: Request) -> AuthStorePort:
    return get_runtime(request).auth_store


def get_storage(request: Request) -> AttachmentStorage:
    return get_runtime(request).storage


def get_settings(request: Request) -> Settings:
    return get_runtime(request).settings


def get_dispatcher(request: Request) -> TaskDispatcher:
    return get_runtime(request).dispatcher


def is_cookie_secure(settings: Settings) -> bool:
    return settings.session_cookie_secure or settings.app_env == "prod"


def _is_trusted_proxy(peer_ip: str, trusted_raw: str) -> bool:
    if not trusted_raw.strip():
        return False
    try:
        peer_addr: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(
            peer_ip.strip()
        )
    except ValueError:
        return False
    mapped_v4 = peer_addr.ipv4_mapped if isinstance(peer_addr, ipaddress.IPv6Address) else None
    for raw_tok in trusted_raw.split(","):
        tok = raw_tok.strip()
        if not tok:
            continue
        try:
            net: ipaddress.IPv4Network | ipaddress.IPv6Network = ipaddress.ip_network(
                tok, strict=False
            )
        except ValueError:
            continue
        if peer_addr in net or (mapped_v4 is not None and mapped_v4 in net):
            return True
    return False


def get_client_ip(request: Request, settings: Settings | None = None) -> str:
    """Извлекает IP клиента из X-Real-IP доверенного прокси либо из сокета."""
    peer = request.client.host if request.client is not None else ""
    cfg = settings
    if cfg is None:
        app: object = getattr(request, "app", None)
        state: object = getattr(app, "state", None) if app is not None else None
        rt: object = getattr(state, "runtime", None) if state is not None else None
        if isinstance(rt, ApiRuntime):
            cfg = rt.settings
    if peer and cfg is not None and _is_trusted_proxy(peer, cfg.trusted_proxy_ips):
        x_real = (request.headers.get("X-Real-IP") or "").strip()
        if x_real:
            try:
                ipaddress.ip_address(x_real)
            except ValueError:
                pass
            else:
                return x_real
    return peer or "unknown"


async def get_current_doctor(
    request: Request,
    uow_factory: Annotated[UnitOfWorkFactory, Depends(get_uow)],
    clock: Annotated[Clock, Depends(get_clock)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthenticatedSession:
    """Проверяет HttpOnly-сессию врача по cookie и возвращает контекст авторизации."""
    raw_token = request.cookies.get(settings.session_cookie_name)
    if not raw_token:
        raise UnauthorizedError("Authentication required.")
    return await resolve_session(uow_factory, clock, raw_session_token=raw_token)


def require_csrf(
    request: Request,
    session: Annotated[AuthenticatedSession, Depends(get_current_doctor)],
) -> AuthenticatedSession:
    """Проверяет заголовок X-CSRF-Token константным сравнением поверх активной сессии."""
    header = request.headers.get("X-CSRF-Token")
    if not header or not hmac.compare_digest(
        header.encode("utf-8"),
        session.csrf_token.encode("utf-8"),
    ):
        logger.warning("api_csrf_rejected")
        raise ForbiddenError("Invalid or missing CSRF token.", code="CSRF_INVALID")
    return session


__all__ = [
    "ApiRuntime",
    "get_client_ip",
    "get_clock",
    "get_current_doctor",
    "get_dispatcher",
    "get_redis",
    "get_runtime",
    "get_settings",
    "get_storage",
    "get_uow",
    "is_cookie_secure",
    "require_csrf",
]
