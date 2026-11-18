from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response

from api.deps import (
    get_client_ip,
    get_clock,
    get_current_doctor,
    get_redis,
    get_settings,
    get_uow,
    is_cookie_secure,
    require_csrf,
)
from api.schemas.common import (
    DoctorResponse,
    DoctorSettingsResponse,
    DoctorSettingsUpdateRequest,
    LoginRequest,
    LoginResponse,
    MeResponse,
    TelegramBindTokenResponse,
)
from application.auth import (
    AuthenticatedSession,
    AuthStorePort,
    DoctorProfile,
    create_telegram_bind_token,
    login,
    logout,
    update_doctor_settings,
)
from application.uow import UnitOfWorkFactory
from infrastructure.clock import Clock
from infrastructure.config import Settings

router = APIRouter(tags=["auth"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
RedisDep = Annotated[AuthStorePort, Depends(get_redis)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


def _to_doctor_response(profile: DoctorProfile) -> DoctorResponse:
    return DoctorResponse(
        id=profile.id,
        name=profile.name,
        email=profile.email,
        telegram_bound=profile.telegram_bound,
        llm_enabled=profile.llm_enabled,
    )


def _set_session_cookie(response: Response, settings: Settings, raw_token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=raw_token,
        httponly=True,
        samesite="lax",
        path="/",
        secure=is_cookie_secure(settings),
        max_age=settings.session_ttl_hours * 3600,
    )


@router.post("/auth/login", response_model=LoginResponse)
async def login_doctor(
    body: LoginRequest,
    request: Request,
    response: Response,
    uow_factory: UowDep,
    clock: ClockDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> LoginResponse:
    """Аутентифицирует врача и выставляет HttpOnly-cookie сессии."""
    res = await login(
        uow_factory,
        clock,
        redis,
        email=body.email,
        password=body.password,
        client_ip=get_client_ip(request, settings),
        session_ttl_hours=settings.session_ttl_hours,
    )
    _set_session_cookie(response, settings, res.raw_session_token)
    return LoginResponse(doctor=_to_doctor_response(res.doctor), csrf_token=res.csrf_token)


@router.post("/auth/logout", status_code=204)
async def logout_doctor(
    session: CsrfSessionDep, uow_factory: UowDep, clock: ClockDep, settings: SettingsDep
) -> Response:
    """Отзывает текущую сессию врача и удаляет cookie."""
    await logout(uow_factory, clock, session_id=session.session_id, doctor_id=session.doctor.id)
    resp = Response(status_code=204)
    resp.delete_cookie(
        key=settings.session_cookie_name,
        path="/",
        httponly=True,
        samesite="lax",
        secure=is_cookie_secure(settings),
    )
    return resp


@router.get("/auth/me", response_model=MeResponse)
async def get_me(session: SessionDep, settings: SettingsDep) -> MeResponse:
    """Возвращает профиль текущего врача, флаги ИИ и CSRF-токен."""
    doc = session.doctor
    return MeResponse(
        id=doc.id,
        name=doc.name,
        email=doc.email,
        telegram_bound=doc.telegram_bound,
        llm_enabled=doc.llm_enabled,
        global_llm_enabled=settings.llm_enabled,
        csrf_token=session.csrf_token,
    )


@router.patch("/doctor/settings", response_model=DoctorSettingsResponse)
async def patch_doctor_settings(
    body: DoctorSettingsUpdateRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
) -> DoctorSettingsResponse:
    """Обновляет персональные настройки врача."""
    updated = await update_doctor_settings(
        uow_factory, clock, doctor_id=session.doctor.id, llm_enabled=body.llm_enabled
    )
    return DoctorSettingsResponse(doctor=_to_doctor_response(updated))


@router.post(
    "/doctor/telegram-bind-token",
    status_code=201,
    response_model=TelegramBindTokenResponse,
)
async def issue_telegram_bind_token(
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    redis: RedisDep,
    settings: SettingsDep,
) -> TelegramBindTokenResponse:
    """Выпускает одноразовую ссылку для привязки Telegram врача."""
    res = await create_telegram_bind_token(
        uow_factory,
        clock,
        redis,
        doctor_id=session.doctor.id,
        bot_username=settings.telegram_bot_username,
        ttl_seconds=settings.doctor_bind_ttl_seconds,
    )
    return TelegramBindTokenResponse(bind_url=res.bind_url, expires_at=res.expires_at)


__all__ = ["router"]
