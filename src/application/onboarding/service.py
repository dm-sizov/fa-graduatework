from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_doctor_audit, append_event_log, safe_dispatch
from application.onboarding._helpers import (
    DEFAULT_CONSENT_VERSION,
    ConsumeInviteResult,
    CreateInviteResult,
    CreatePatientAndInviteResult,
    RecordConsentsResult,
    build_invite_link,
    generate_invite_token,
    hash_token,
    validate_quiet_hours,
)
from application.onboarding._lifecycle import (
    DELETED_PATIENT_DISPLAY_NAME,
    DeleteResult,
    StopResult,
    ToggleMedNamesResult,
    TogglePauseResult,
    erase_patient_data_delete,
    toggle_medication_names,
    toggle_pause,
    withdraw_consent_stop,
)
from application.ports import TaskDispatcher
from application.reminders.schedule_sync import recalculate_patient_occurrences_in_tx
from application.uow import UnitOfWorkFactory
from domain.errors import (
    ConflictError,
    ConsentRequiredError,
    InvalidStateTransitionError,
    NotFoundError,
    ValidationError,
)
from domain.ids import (
    ConsentId,
    DoctorId,
    InviteId,
    OccurrenceId,
    PatientId,
    PatientPseudoId,
)
from infrastructure.clock import Clock
from infrastructure.db.models import Consent, Doctor, Invite, Patient, Plan


@dataclass(frozen=True, slots=True)
class UpdatePatientCommand:
    doctor_id: DoctorId
    patient_id: PatientId
    display_name: str | None = None
    timezone: str | None = None
    quiet_hours: dict[str, str] | None = None
    update_quiet_hours: bool = False


@dataclass(frozen=True, slots=True)
class UpdatePatientResult:
    id: PatientId
    pseudo_id: PatientPseudoId
    display_name: str
    timezone: str
    status: str
    quiet_hours: dict[str, str] | None
    show_medication_names: bool
    telegram_connected: bool
    created_at: datetime
    rescheduled_occurrences: int


async def create_patient_and_invite_in_tx(
    session: AsyncSession,
    *,
    now: datetime,
    doctor_id: DoctorId,
    clean_name: str,
    timezone: str,
    validated_qh: Mapping[str, object] | None,
    invite_ttl_hours: int,
    bot_username: str,
) -> tuple[Patient, CreatePatientAndInviteResult]:
    """Создаёт пациента и одноразовый инвайт в открытой транзакции без коммита."""
    expires_at = now + timedelta(hours=invite_ttl_hours)
    raw_token, token_hash = generate_invite_token()
    patient_id = PatientId(uuid4())
    pseudo_id = PatientPseudoId(uuid4())
    invite_id = InviteId(uuid4())

    doctor = await session.get(Doctor, doctor_id)
    if doctor is None or not doctor.is_active:
        raise NotFoundError("Doctor not found.")
    patient = Patient(
        id=patient_id,
        doctor_id=doctor_id,
        pseudo_id=pseudo_id,
        display_name=clean_name,
        telegram_user_id=None,
        timezone=timezone,
        status="invited",
        quiet_hours=dict(validated_qh) if validated_qh is not None else None,
        locale="ru",
        show_medication_names=False,
        created_at=now,
    )
    session.add(patient)
    await session.flush()
    session.add(
        Invite(
            id=invite_id,
            patient_id=patient_id,
            token_hash=token_hash,
            expires_at=expires_at,
            used_at=None,
            created_at=now,
        )
    )
    append_doctor_audit(
        session,
        now=now,
        doctor_id=doctor_id,
        actor_kind="doctor",
        action="create_patient",
        entity="patient",
        entity_id=patient_id,
    )
    append_event_log(
        session,
        now=now,
        actor_type="doctor",
        actor_id=doctor_id,
        patient_pseudo_id=pseudo_id,
        event_type="patient_invited",
        payload={"invite_id": str(invite_id)},
    )
    result = CreatePatientAndInviteResult(
        patient_id=patient_id,
        patient_pseudo_id=pseudo_id,
        invite_id=invite_id,
        raw_token=raw_token,
        invite_link=build_invite_link(bot_username, raw_token),
        expires_at=expires_at,
    )
    return patient, result


async def create_patient_and_invite(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: DoctorId,
    display_name: str,
    timezone: str = "Europe/Moscow",
    quiet_hours: dict[str, str] | None = None,
    invite_ttl_hours: int = 72,
    bot_username: str = "",
) -> CreatePatientAndInviteResult:
    """Создаёт карточку пациента и одноразовый инвайт; сырой токен возвращается один раз."""
    clean_name = display_name.strip()
    if not clean_name or len(clean_name) > 120:
        raise ValidationError("display_name must be a non-blank string up to 120 characters.")
    if isinstance(invite_ttl_hours, bool) or invite_ttl_hours < 1:
        raise ValidationError("invite_ttl_hours must be >= 1.")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValidationError(f"Invalid IANA timezone: {timezone!r}.") from exc
    validated_qh = validate_quiet_hours(quiet_hours)

    now = clock.now()
    async with uow_factory() as uow:
        _, result = await create_patient_and_invite_in_tx(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            clean_name=clean_name,
            timezone=timezone,
            validated_qh=validated_qh,
            invite_ttl_hours=invite_ttl_hours,
            bot_username=bot_username,
        )
        await uow.commit()

    return result


async def create_invite_for_patient(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    doctor_id: DoctorId,
    patient_id: PatientId,
    invite_ttl_hours: int = 72,
    bot_username: str = "",
) -> CreateInviteResult:
    if isinstance(invite_ttl_hours, bool) or invite_ttl_hours < 1:
        raise ValidationError("invite_ttl_hours must be >= 1.")

    now = clock.now()
    expires_at = now + timedelta(hours=invite_ttl_hours)
    raw_token, token_hash = generate_invite_token()
    invite_id = InviteId(uuid4())

    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient)
            .where(Patient.id == patient_id, Patient.doctor_id == doctor_id)
            .with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.deleted_at is not None:
            raise InvalidStateTransitionError("Cannot invite a deleted patient.")
        if patient.status == "withdrawn":
            patient.status = "invited"

        await uow.session.execute(
            update(Invite)
            .where(
                Invite.patient_id == patient.id,
                Invite.used_at.is_(None),
                Invite.expires_at > now,
            )
            .values(expires_at=now)
        )
        uow.session.add(
            Invite(
                id=invite_id,
                patient_id=patient.id,
                token_hash=token_hash,
                expires_at=expires_at,
                used_at=None,
                created_at=now,
            )
        )
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=doctor_id,
            actor_kind="doctor",
            action="create_invite",
            entity="invite",
            entity_id=invite_id,
        )
        append_event_log(
            uow.session,
            now=now,
            actor_type="doctor",
            actor_id=doctor_id,
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="invite_reissued",
            payload={"invite_id": str(invite_id)},
        )
        await uow.commit()

    return CreateInviteResult(
        invite_id=invite_id,
        patient_id=patient_id,
        raw_token=raw_token,
        invite_link=build_invite_link(bot_username, raw_token),
        expires_at=expires_at,
    )


async def consume_invite(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    raw_token: str,
    telegram_user_id: int,
) -> ConsumeInviteResult:
    clean_token = raw_token.strip()
    if not clean_token:
        raise ValidationError("Invite token must not be empty.")
    if isinstance(telegram_user_id, bool) or telegram_user_id <= 0:
        raise ValidationError("telegram_user_id must be a positive integer.")

    now = clock.now()
    token_hash = hash_token(clean_token)

    async with uow_factory() as uow:
        # Сначала находим patient_id без блокировки, затем блокируем Patient и Invite по порядку
        invite_patient_id = await uow.session.scalar(
            select(Invite.patient_id).where(Invite.token_hash == token_hash)
        )
        if invite_patient_id is None:
            raise NotFoundError("Invite token is invalid or expired.")

        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == invite_patient_id).with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.deleted_at is not None:
            raise InvalidStateTransitionError("Cannot bind a deleted patient.")
        if patient.status == "withdrawn":
            patient.status = "invited"

        invite = await uow.session.scalar(
            select(Invite).where(Invite.token_hash == token_hash).with_for_update()
        )
        if invite is None or invite.used_at is not None or invite.expires_at <= now:
            raise NotFoundError("Invite token is invalid or expired.")

        existing_owner = await uow.session.scalar(
            select(Patient.id).where(
                Patient.telegram_user_id == telegram_user_id,
                Patient.id != patient.id,
            )
        )
        if existing_owner is not None:
            raise ConflictError("Telegram user is already linked to another patient.")

        invite.used_at = now
        patient.telegram_user_id = telegram_user_id
        append_event_log(
            uow.session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="invite_consumed",
            payload={"invite_id": str(invite.id)},
        )
        result = ConsumeInviteResult(
            patient_id=PatientId(patient.id),
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            display_name=patient.display_name,
            status=patient.status,
        )
        try:
            await uow.commit()
        except IntegrityError as exc:
            await uow.rollback()
            if "uq_patient_telegram_user_id" in str(exc.orig or exc):
                raise ConflictError("Telegram user is already linked to another patient.") from exc
            raise
    return result


async def record_consents(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    patient_id: PatientId,
    reminders_accepted: bool,
    doctor_sharing_accepted: bool,
    version: str = DEFAULT_CONSENT_VERSION,
    dispatcher: TaskDispatcher | None = None,
) -> RecordConsentsResult:
    if not (reminders_accepted is True and doctor_sharing_accepted is True):
        raise ConsentRequiredError("Both reminders and doctor_sharing consents are required.")

    now = clock.now()
    rem_id, doc_id = ConsentId(uuid4()), ConsentId(uuid4())

    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient).where(Patient.id == patient_id).with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.deleted_at is not None:
            raise InvalidStateTransitionError("Deleted patient cannot record consents.")

        active_consents = (
            await uow.session.scalars(
                select(Consent).where(
                    Consent.patient_id == patient.id,
                    Consent.withdrawn_at.is_(None),
                )
            )
        ).all()
        active_by_scope = {row.scope: ConsentId(row.id) for row in active_consents}
        if "reminders" in active_by_scope and "doctor_sharing" in active_by_scope:
            if patient.status in ("invited", "withdrawn"):
                patient.status = "active"
                await uow.session.execute(
                    update(Plan)
                    .where(Plan.patient_id == patient.id, Plan.status == "paused")
                    .values(status="active", updated_at=now)
                )
                await uow.commit()
            return RecordConsentsResult(
                patient_id=patient_id,
                status=patient.status,
                consent_ids=(active_by_scope["reminders"], active_by_scope["doctor_sharing"]),
            )

        uow.session.add(
            Consent(
                id=rem_id,
                patient_id=patient.id,
                version=version,
                scope="reminders",
                given_at=now,
                withdrawn_at=None,
            )
        )
        uow.session.add(
            Consent(
                id=doc_id,
                patient_id=patient.id,
                version=version,
                scope="doctor_sharing",
                given_at=now,
                withdrawn_at=None,
            )
        )
        prev_status = patient.status
        patient.status = "active"
        if prev_status in ("withdrawn", "invited"):
            await uow.session.execute(
                update(Plan)
                .where(Plan.patient_id == patient.id, Plan.status == "paused")
                .values(status="active", updated_at=now)
            )
        append_event_log(
            uow.session,
            now=now,
            actor_type="patient",
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="consents_recorded",
            payload={"version": version, "scopes": ["reminders", "doctor_sharing"]},
        )
        await uow.commit()

    if dispatcher is not None:
        await safe_dispatch(
            dispatcher.enqueue_materialize_reminders(),
            task_name="materialize_reminders",
        )
    return RecordConsentsResult(
        patient_id=patient_id,
        status="active",
        consent_ids=(rem_id, doc_id),
    )


async def update_patient_profile(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    command: UpdatePatientCommand,
    *,
    dispatcher: TaskDispatcher | None = None,
) -> UpdatePatientResult:
    """Обновляет профиль пациента и пересчитывает будущие неотправленные напоминания."""
    should_update_qh = command.update_quiet_hours or command.quiet_hours is not None
    if command.display_name is None and command.timezone is None and not should_update_qh:
        raise ValidationError("At least one field must be provided for update.")

    clean_name: str | None = None
    if command.display_name is not None:
        clean_name = command.display_name.strip()
        if not clean_name or len(clean_name) > 120:
            raise ValidationError("display_name must be a non-blank string up to 120 characters.")

    clean_tz: str | None = None
    if command.timezone is not None:
        clean_tz = command.timezone.strip()
        if not clean_tz or len(clean_tz) > 64:
            raise ValidationError("timezone must be a non-blank string up to 64 characters.")
        try:
            ZoneInfo(clean_tz)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValidationError(f"Invalid IANA timezone: {clean_tz!r}.") from exc

    validated_qh = validate_quiet_hours(command.quiet_hours) if should_update_qh else None
    now = clock.now()
    tz_changed = False
    rescheduled: tuple[tuple[OccurrenceId, datetime, datetime], ...] = ()

    async with uow_factory() as uow:
        patient = await uow.session.scalar(
            select(Patient)
            .where(Patient.id == command.patient_id, Patient.doctor_id == command.doctor_id)
            .with_for_update()
        )
        if patient is None:
            raise NotFoundError("Patient not found.")
        if patient.status == "withdrawn":
            raise InvalidStateTransitionError("Cannot update a withdrawn patient.")

        updated_fields: list[str] = []
        if clean_name is not None and clean_name != patient.display_name:
            patient.display_name = clean_name
            updated_fields.append("display_name")
        if clean_tz is not None and clean_tz != patient.timezone:
            patient.timezone = clean_tz
            tz_changed = True
            updated_fields.append("timezone")

        qh_changed = False
        current_qh = _extract_quiet_hours(patient.quiet_hours)
        if should_update_qh and validated_qh != current_qh:
            patient.quiet_hours = validated_qh
            qh_changed = True
            updated_fields.append("quiet_hours")

        rescheduled = await recalculate_patient_occurrences_in_tx(
            uow.session,
            patient=patient,
            now=now,
            timezone_changed=tz_changed,
            quiet_hours_changed=qh_changed,
        )
        append_doctor_audit(
            uow.session,
            now=now,
            doctor_id=command.doctor_id,
            actor_kind="doctor",
            action="update_patient",
            entity="patient",
            entity_id=patient.id,
        )
        append_event_log(
            uow.session,
            now=now,
            actor_type="doctor",
            actor_id=command.doctor_id,
            patient_pseudo_id=PatientPseudoId(patient.pseudo_id),
            event_type="patient_updated",
            payload={"updated_fields": updated_fields},
        )
        result = UpdatePatientResult(
            id=PatientId(patient.id),
            pseudo_id=PatientPseudoId(patient.pseudo_id),
            display_name=patient.display_name,
            timezone=patient.timezone,
            status=patient.status,
            quiet_hours=_extract_quiet_hours(patient.quiet_hours),
            show_medication_names=patient.show_medication_names,
            telegram_connected=patient.telegram_user_id is not None,
            created_at=patient.created_at,
            rescheduled_occurrences=len(rescheduled),
        )
        await uow.commit()

    if dispatcher is not None:
        for occ_id, next_send_at, window_end in rescheduled:
            await safe_dispatch(
                dispatcher.schedule_send_reminder(occ_id, next_send_at),
                task_name="send_reminder",
            )
            if tz_changed:
                await safe_dispatch(
                    dispatcher.schedule_close_window(occ_id, window_end),
                    task_name="close_window",
                )
    return result


def _extract_quiet_hours(raw: dict[str, object] | None) -> dict[str, str] | None:
    if raw is None:
        return None
    start, end = raw.get("start"), raw.get("end")
    return {"start": start, "end": end} if isinstance(start, str) and isinstance(end, str) else None


__all__ = [
    "DEFAULT_CONSENT_VERSION",
    "DELETED_PATIENT_DISPLAY_NAME",
    "ConsumeInviteResult",
    "CreateInviteResult",
    "CreatePatientAndInviteResult",
    "DeleteResult",
    "RecordConsentsResult",
    "StopResult",
    "ToggleMedNamesResult",
    "TogglePauseResult",
    "UpdatePatientCommand",
    "UpdatePatientResult",
    "consume_invite",
    "create_invite_for_patient",
    "create_patient_and_invite",
    "create_patient_and_invite_in_tx",
    "erase_patient_data_delete",
    "record_consents",
    "toggle_medication_names",
    "toggle_pause",
    "update_patient_profile",
    "withdraw_consent_stop",
]
