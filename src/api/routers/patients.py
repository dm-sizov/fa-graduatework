from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from api.deps import (
    get_clock,
    get_current_doctor,
    get_dispatcher,
    get_settings,
    get_uow,
    require_csrf,
)
from api.schemas.clinical import CreateConsultationResponse, CreateDoctorConsultationRequest
from api.schemas.patients import (
    CreatePatientRequest,
    CreatePatientResponse,
    InviteResponse,
    PatientDetailResponse,
    PatientListResponse,
    PatientMetricsResponse,
    PatientStatus,
    PatientSummary,
    QuietHoursSchema,
    TriageListResponse,
    UpdatePatientRequest,
)
from application.auth import AuthenticatedSession
from application.consultations import open_and_load_doctor_consultation
from application.onboarding import (
    UpdatePatientCommand,
    create_invite_for_patient,
    create_patient_with_optional_plan,
    get_patient_detail,
    list_patient_metrics,
    list_patient_triage,
    list_patients,
    update_and_load_patient,
)
from application.ports import TaskDispatcher
from application.uow import UnitOfWorkFactory
from domain.ids import EscalationId, PatientId, ProtocolTemplateId
from infrastructure.clock import Clock
from infrastructure.config import Settings

router = APIRouter(prefix="/patients", tags=["patients"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
DispatcherDep = Annotated[TaskDispatcher, Depends(get_dispatcher)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]
CsrfSessionDep = Annotated[AuthenticatedSession, Depends(require_csrf)]


@router.get("", response_model=PatientListResponse)
async def get_patients(
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    status: PatientStatus | None = None,
    search: Annotated[str | None, Query(max_length=120)] = None,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> PatientListResponse:
    """Возвращает список пациентов врача с фильтрацией и сводными показателями."""
    page = await list_patients(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        status=status,
        search=search,
        cursor=cursor,
        limit=limit,
    )
    return PatientListResponse.model_validate(page)


def _quiet_hours_dict(qh: QuietHoursSchema | None) -> dict[str, str] | None:
    if qh is None:
        return None
    return {"start": qh.start, "end": qh.end}


@router.post("", status_code=201, response_model=CreatePatientResponse)
async def post_patient(
    body: CreatePatientRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    settings: SettingsDep,
    dispatcher: DispatcherDep,
) -> CreatePatientResponse:
    """Создаёт пациента, инвайт-ссылку и опционально стартовый план из шаблона."""
    tpl_id = ProtocolTemplateId(body.template_id) if body.template_id is not None else None
    res = await create_patient_with_optional_plan(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        display_name=body.display_name,
        timezone=body.timezone,
        template_id=tpl_id,
        quiet_hours=_quiet_hours_dict(body.quiet_hours),
        invite_ttl_hours=settings.invite_ttl_hours,
        bot_username=settings.telegram_bot_username,
        dispatcher=dispatcher,
    )
    return CreatePatientResponse.model_validate(res)


@router.get("/{id}", response_model=PatientDetailResponse)
async def get_patient(
    id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
) -> PatientDetailResponse:
    """Возвращает карточку пациента и фиксирует факт просмотра в аудите."""
    rec = await get_patient_detail(
        uow_factory, clock, doctor_id=session.doctor.id, patient_id=PatientId(id)
    )
    return PatientDetailResponse.model_validate(rec)


@router.patch("/{id}", response_model=PatientSummary)
async def patch_patient(
    id: UUID,
    body: UpdatePatientRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> PatientSummary:
    """Обновляет профиль пациента и пересчитывает будущие напоминания."""
    cmd = UpdatePatientCommand(
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        display_name=body.display_name,
        timezone=body.timezone,
        quiet_hours=_quiet_hours_dict(body.quiet_hours),
        update_quiet_hours="quiet_hours" in body.model_fields_set,
    )
    rec = await update_and_load_patient(uow_factory, clock, cmd, dispatcher=dispatcher)
    return PatientSummary.model_validate(rec)


@router.post("/{id}/consultations", status_code=201, response_model=CreateConsultationResponse)
async def post_patient_consultation(
    id: UUID,
    body: CreateDoctorConsultationRequest,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    dispatcher: DispatcherDep,
) -> CreateConsultationResponse:
    """Открывает консультацию по инициативе врача для выбранного пациента."""
    esc_id = EscalationId(body.escalation_id) if body.escalation_id is not None else None
    cons = await open_and_load_doctor_consultation(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        body=body.body,
        escalation_id=esc_id,
        dispatcher=dispatcher,
    )
    return CreateConsultationResponse.model_validate({"consultation": cons})


@router.post("/{id}/invites", status_code=201, response_model=InviteResponse)
async def post_patient_invite(
    id: UUID,
    session: CsrfSessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    settings: SettingsDep,
) -> InviteResponse:
    """Выпускает новую одноразовую ссылку-приглашение для пациента."""
    res = await create_invite_for_patient(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        invite_ttl_hours=settings.invite_ttl_hours,
        bot_username=settings.telegram_bot_username,
    )
    return InviteResponse(invite_url=res.invite_link or res.raw_token, expires_at=res.expires_at)


@router.get("/{id}/triage", response_model=TriageListResponse)
async def get_patient_triage(
    id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
    cursor: Annotated[str | None, Query(max_length=256)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> TriageListResponse:
    """Возвращает историю оценок триажа пациента."""
    page = await list_patient_triage(
        uow_factory,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        cursor=cursor,
        limit=limit,
    )
    return TriageListResponse.model_validate(page)


@router.get("/{id}/metrics", response_model=PatientMetricsResponse)
async def get_patient_metrics(
    id: UUID,
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    metric_key: Annotated[str | None, Query(max_length=64)] = None,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> PatientMetricsResponse:
    """Возвращает определения показателей плана и дневник измерений пациента."""
    res = await list_patient_metrics(
        uow_factory,
        clock,
        doctor_id=session.doctor.id,
        patient_id=PatientId(id),
        metric_key=metric_key,
        days=days,
    )
    return PatientMetricsResponse.model_validate(res)


__all__ = ["router"]
