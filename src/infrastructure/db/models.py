from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import DOUBLE_PRECISION, JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from infrastructure.db.base import Base


class Doctor(Base):
    __tablename__ = "doctor"
    __table_args__ = (
        UniqueConstraint("email", name="uq_doctor_email"),
        UniqueConstraint("telegram_chat_id", name="uq_doctor_telegram_chat_id"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    llm_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DoctorSession(Base):
    __tablename__ = "doctor_session"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_doctor_session_token_hash"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Patient(Base):
    __tablename__ = "patient"
    __table_args__ = (
        UniqueConstraint("pseudo_id", name="uq_patient_pseudo_id"),
        UniqueConstraint("telegram_user_id", name="uq_patient_telegram_user_id"),
        CheckConstraint(
            "status IN ('invited', 'active', 'paused', 'unreachable', 'withdrawn')",
            name="status",
        ),
        Index(
            "ix_patient_doctor_status",
            "doctor_id",
            "status",
            text("created_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    pseudo_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    telegram_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    timezone: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default=text("'Europe/Moscow'")
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    quiet_hours: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    locale: Mapped[str] = mapped_column(String(8), nullable=False, server_default=text("'ru'"))
    show_medication_names: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Invite(Base):
    __tablename__ = "invite"
    __table_args__ = (UniqueConstraint("token_hash", name="uq_invite_token_hash"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Consent(Base):
    __tablename__ = "consent"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('reminders', 'doctor_sharing')",
            name="scope",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    scope: Mapped[str] = mapped_column(String(32), nullable=False)
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ProtocolTemplate(Base):
    __tablename__ = "protocol_template"
    __table_args__ = (
        UniqueConstraint("slug", "version", name="uq_protocol_template_slug_version"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    doctor_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=True
    )
    slug: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    specialty: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    is_illustrative: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Plan(Base):
    __tablename__ = "plan"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed')",
            name="status",
        ),
        Index(
            "uq_plan_one_active_per_patient",
            "patient_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    template_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("protocol_template.id"), nullable=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    current_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "plan_version.id",
            name="fk_plan_current_version_id_plan_version",
            deferrable=True,
            initially="DEFERRED",
            use_alter=True,
        ),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PlanVersion(Base):
    __tablename__ = "plan_version"
    __table_args__ = (
        UniqueConstraint("plan_id", "number", name="uq_plan_version_plan_id_number"),
        CheckConstraint("number > 0", name="number_positive"),
        CheckConstraint(
            "triage_default_level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name="triage_default_level",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan.id"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    author_doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    change_note: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    faq_json: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    educational_cards_json: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    red_flag_keywords: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    triage_default_level: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'ok'")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PlanItem(Base):
    __tablename__ = "plan_item"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('medication', 'procedure', 'measurement', 'activity')",
            name="kind",
        ),
        CheckConstraint("window_minutes > 0", name="window_minutes_positive"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_version.id"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    schedule: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    window_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    remind_policy: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    escalation_policy: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class CheckinDef(Base):
    __tablename__ = "checkin_def"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_version.id"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False)
    schedule: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    questions: Mapped[list[dict[str, object]]] = mapped_column(JSONB, nullable=False)


class MetricDef(Base):
    __tablename__ = "metric_def"
    __table_args__ = (
        UniqueConstraint("plan_version_id", "key", name="uq_metric_def_plan_version_id_key"),
        CheckConstraint("min_value < max_value", name="min_lt_max"),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_version.id"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    min_value: Mapped[float] = mapped_column(DOUBLE_PRECISION, nullable=False)
    max_value: Mapped[float] = mapped_column(DOUBLE_PRECISION, nullable=False)
    schedule: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)


class TriageRule(Base):
    __tablename__ = "triage_rule"
    __table_args__ = (
        CheckConstraint(
            "level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name="level",
        ),
        CheckConstraint(
            "NOT is_red_flag OR level = 'urgent'",
            name="red_flag_urgent",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_version_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_version.id"), nullable=False
    )
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False)
    condition: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    level: Mapped[str] = mapped_column(String(24), nullable=False)
    message_key: Mapped[str] = mapped_column(String(64), nullable=False)
    is_red_flag: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))


class ReminderOccurrence(Base):
    __tablename__ = "reminder_occurrence"
    __table_args__ = (
        UniqueConstraint(
            "plan_item_id",
            "due_at",
            name="uq_reminder_occurrence_plan_item_due",
        ),
        CheckConstraint(
            "status IN ('scheduled', 'sent', 'taken', 'skipped', 'snoozed', 'missed', 'cancelled')",
            name="status",
        ),
        CheckConstraint("window_end > due_at", name="window_after_due"),
        CheckConstraint("attempt >= 0", name="attempt_nonneg"),
        CheckConstraint("snooze_count >= 0", name="snooze_count_nonneg"),
        Index(
            "ix_reminder_occurrence_sweeper",
            "status",
            "next_send_at",
            postgresql_where=text("status IN ('scheduled', 'sent', 'snoozed')"),
        ),
        Index(
            "ix_reminder_occurrence_window",
            "status",
            "window_end",
            postgresql_where=text("status IN ('scheduled', 'sent', 'snoozed')"),
        ),
        Index(
            "ix_reminder_occurrence_patient_due",
            "patient_id",
            text("due_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    plan_item_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_item.id"), nullable=False
    )
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    snooze_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    first_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AdherenceEvent(Base):
    __tablename__ = "adherence_event"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_adherence_event_idempotency_key"),
        CheckConstraint(
            "action IN ('taken', 'skipped', 'snoozed', 'missed')",
            name="action",
        ),
        CheckConstraint(
            "source IN ('telegram_callback', 'system_window', 'simulator')",
            name="source",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    occurrence_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("reminder_occurrence.id"), nullable=False
    )
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(96), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CheckinResponse(Base):
    __tablename__ = "checkin_response"

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    checkin_def_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("checkin_def.id"), nullable=False
    )
    answers: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    submitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MetricEntry(Base):
    __tablename__ = "metric_entry"
    __table_args__ = (
        CheckConstraint(
            "source IN ('telegram', 'checkin', 'simulator')",
            name="source",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    metric_def_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("metric_def.id"), nullable=False
    )
    metric_key: Mapped[str] = mapped_column(String(64), nullable=False)
    value: Mapped[float] = mapped_column(DOUBLE_PRECISION, nullable=False)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)


class TriageSession(Base):
    __tablename__ = "triage_session"
    __table_args__ = (
        CheckConstraint(
            "trigger IN ('checkin', 'button', 'metric', 'free_text')",
            name="trigger",
        ),
        CheckConstraint(
            "level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name="level",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    plan_version_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("plan_version.id"), nullable=True
    )
    trigger: Mapped[str] = mapped_column(String(24), nullable=False)
    inputs: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    level: Mapped[str] = mapped_column(String(24), nullable=False)
    rule_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    message_key: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Escalation(Base):
    __tablename__ = "escalation"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_escalation_dedup_key"),
        CheckConstraint(
            "reason IN "
            "('miss_streak', 'low_rate', 'red_flag', 'unreachable', 'sla', 'delivery_dead')",
            name="reason",
        ),
        CheckConstraint(
            "status IN ('open', 'ack', 'closed')",
            name="status",
        ),
        Index(
            "ix_escalation_doctor_status",
            "doctor_id",
            "status",
            text("created_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(24), nullable=False)
    level: Mapped[str] = mapped_column(String(24), nullable=False)
    context: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'open'"))
    dedup_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    acked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Consultation(Base):
    __tablename__ = "consultation"
    __table_args__ = (
        CheckConstraint(
            "status IN ('queued', 'in_progress', 'answered', 'closed')",
            name="status",
        ),
        CheckConstraint(
            "source IN ('triage', 'button', 'faq_fallback', 'dose_question')",
            name="source",
        ),
        CheckConstraint(
            "outcome IS NULL OR outcome IN ('remote_resolved', 'plan_changed', 'visit_required')",
            name="outcome",
        ),
        Index(
            "ix_consultation_doctor_status",
            "doctor_id",
            "status",
            text("created_at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default=text("'queued'"))
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    triage_session_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("triage_session.id"), nullable=True
    )
    outcome: Mapped[str | None] = mapped_column(String(24), nullable=True)
    first_response_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    sla_deadline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConsultationMessage(Base):
    __tablename__ = "consultation_message"
    __table_args__ = (
        CheckConstraint(
            "author IN ('patient', 'doctor', 'system')",
            name="author",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    consultation_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("consultation.id"), nullable=False
    )
    author: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ConsultationAttachment(Base):
    __tablename__ = "consultation_attachment"
    __table_args__ = (
        CheckConstraint(
            "mime_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name="mime_type",
        ),
        CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 5242880",
            name="size_bytes",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    message_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("consultation_message.id", ondelete="CASCADE"),
        nullable=False,
    )
    storage_key: Mapped[str] = mapped_column(String(128), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class LlmArtifact(Base):
    __tablename__ = "llm_artifact"
    __table_args__ = (
        CheckConstraint("role IN ('L3_draft', 'L4_summary')", name="role"),
        CheckConstraint(
            "status IN ('pending', 'ready', 'failed', 'blocked_by_gate', 'validator_fallback')",
            name="status",
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), nullable=False
    )
    doctor_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=False
    )
    consultation_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("consultation.id"), nullable=True
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str | None] = mapped_column(Text, nullable=True)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    validator_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    gate_replacements: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("0")
    )
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Outbox(Base):
    __tablename__ = "outbox"
    __table_args__ = (
        UniqueConstraint("dedup_key", name="uq_outbox_dedup_key"),
        CheckConstraint("recipient_type IN ('patient', 'doctor')", name="recipient_type"),
        CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'dead', 'cancelled')",
            name="status",
        ),
        CheckConstraint("attempts >= 0 AND max_attempts > 0", name="attempts"),
        Index(
            "ix_outbox_sweeper",
            "status",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'failed')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    recipient_type: Mapped[str] = mapped_column(String(16), nullable=False)
    recipient_id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    channel: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'telegram'")
    )
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default=text("'pending'")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("5"))
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dedup_key: Mapped[str] = mapped_column(String(128), nullable=False)
    last_error_code: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class DialogState(Base):
    __tablename__ = "dialog_state"

    patient_id: Mapped[UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("patient.id"), primary_key=True
    )
    flow: Mapped[str] = mapped_column(String(32), nullable=False)
    step: Mapped[str] = mapped_column(String(64), nullable=False)
    data: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class InboundDedup(Base):
    __tablename__ = "inbound_dedup"

    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EventLog(Base):
    __tablename__ = "event_log"
    __table_args__ = (
        Index(
            "ix_event_log_pseudo_at",
            "patient_pseudo_id",
            text("at DESC"),
        ),
    )

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    patient_pseudo_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, object]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class DoctorAudit(Base):
    __tablename__ = "doctor_audit"
    __table_args__ = (CheckConstraint("actor_kind IN ('doctor', 'admin_cli')", name="actor_kind"),)

    id: Mapped[UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    doctor_id: Mapped[UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("doctor.id"), nullable=True
    )
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


__all__ = [
    "AdherenceEvent",
    "CheckinDef",
    "CheckinResponse",
    "Consent",
    "Consultation",
    "ConsultationAttachment",
    "ConsultationMessage",
    "DialogState",
    "Doctor",
    "DoctorAudit",
    "DoctorSession",
    "Escalation",
    "EventLog",
    "InboundDedup",
    "Invite",
    "LlmArtifact",
    "MetricDef",
    "MetricEntry",
    "Outbox",
    "Patient",
    "Plan",
    "PlanItem",
    "PlanVersion",
    "ProtocolTemplate",
    "ReminderOccurrence",
    "TriageRule",
    "TriageSession",
]
