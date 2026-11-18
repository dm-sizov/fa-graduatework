from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response

from api.deps import get_clock, get_current_doctor, get_uow
from api.schemas.clinical import DailyAdherencePointResponse, MetricsOverviewResponse
from application.auth import AuthenticatedSession
from application.metrics import export_anonymized_csv, get_doctor_overview
from application.uow import UnitOfWorkFactory
from infrastructure.clock import Clock

router = APIRouter(prefix="/metrics", tags=["metrics"])

UowDep = Annotated[UnitOfWorkFactory, Depends(get_uow)]
ClockDep = Annotated[Clock, Depends(get_clock)]
SessionDep = Annotated[AuthenticatedSession, Depends(get_current_doctor)]

_CSV_HEADERS: dict[str, str] = {
    "Content-Disposition": 'attachment; filename="adherence_metrics.csv"',
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, no-store",
}


@router.get("/overview", response_model=MetricsOverviewResponse)
async def get_metrics_overview(
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> MetricsOverviewResponse:
    """Возвращает сводные показатели приверженности и нагрузки по пациентам врача."""
    report = await get_doctor_overview(uow_factory, clock, doctor_id=session.doctor.id, days=days)
    ov = report.overview
    return MetricsOverviewResponse(
        adherence_rate=ov.adherence_rate,
        on_time_rate=ov.on_time_rate,
        delivery_within_60s_rate=ov.delivery_within_60s_rate,
        remote_resolution_rate=ov.remote_resolution_rate,
        avg_first_response_min=ov.avg_first_response_min,
        open_escalations=report.open_escalations,
        open_consultations=report.open_consultations,
        escalations_by_reason=report.escalations_by_reason,
        daily_series=[DailyAdherencePointResponse.model_validate(p) for p in report.daily_series],
    )


@router.get(
    "/export.csv",
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
async def get_metrics_export_csv(
    session: SessionDep,
    uow_factory: UowDep,
    clock: ClockDep,
    days: Annotated[int, Query(ge=1, le=365)] = 30,
) -> Response:
    """Экспортирует обезличенные метрики пациентов текущего врача в формате CSV."""
    csv_text = await export_anonymized_csv(
        uow_factory, clock, doctor_id=session.doctor.id, days=days
    )
    return Response(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers=_CSV_HEADERS,
    )


__all__ = ["router"]
