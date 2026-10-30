"""Initial schema: all 27 tables, constraints, and indexes from docs/data-model.md.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-09 00:00:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "doctor",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column("telegram_chat_id", sa.BigInteger(), nullable=True),
        sa.Column("llm_enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_doctor"),
        sa.UniqueConstraint("email", name="uq_doctor_email"),
        sa.UniqueConstraint("telegram_chat_id", name="uq_doctor_telegram_chat_id"),
    )

    op.create_table(
        "doctor_session",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("csrf_token", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_doctor_session_doctor_id_doctor"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_doctor_session"),
        sa.UniqueConstraint("token_hash", name="uq_doctor_session_token_hash"),
    )

    op.create_table(
        "patient",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("pseudo_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("display_name", sa.String(length=120), nullable=False),
        sa.Column("telegram_user_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "timezone",
            sa.String(length=64),
            server_default=sa.text("'Europe/Moscow'"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("quiet_hours", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("locale", sa.String(length=8), server_default=sa.text("'ru'"), nullable=False),
        sa.Column(
            "show_medication_names", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('invited', 'active', 'paused', 'unreachable', 'withdrawn')",
            name=op.f("ck_patient_status"),
        ),
        sa.ForeignKeyConstraint(["doctor_id"], ["doctor.id"], name="fk_patient_doctor_id_doctor"),
        sa.PrimaryKeyConstraint("id", name="pk_patient"),
        sa.UniqueConstraint("pseudo_id", name="uq_patient_pseudo_id"),
        sa.UniqueConstraint("telegram_user_id", name="uq_patient_telegram_user_id"),
    )
    op.create_index(
        "ix_patient_doctor_status",
        "patient",
        ["doctor_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "invite",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_invite_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_invite"),
        sa.UniqueConstraint("token_hash", name="uq_invite_token_hash"),
    )

    op.create_table(
        "consent",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("scope", sa.String(length=32), nullable=False),
        sa.Column("given_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "scope IN ('reminders', 'doctor_sharing')",
            name=op.f("ck_consent_scope"),
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_consent_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_consent"),
    )

    op.create_table(
        "protocol_template",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("specialty", sa.String(length=80), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("body", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("is_system", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_illustrative", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_protocol_template_doctor_id_doctor"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_protocol_template"),
        sa.UniqueConstraint("slug", "version", name="uq_protocol_template_slug_version"),
    )

    op.create_table(
        "plan",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("template_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("current_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'paused', 'completed')", name=op.f("ck_plan_status")
        ),
        sa.ForeignKeyConstraint(["patient_id"], ["patient.id"], name="fk_plan_patient_id_patient"),
        sa.ForeignKeyConstraint(
            ["template_id"], ["protocol_template.id"], name="fk_plan_template_id_protocol_template"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_plan"),
    )
    op.create_index(
        "uq_plan_one_active_per_patient",
        "plan",
        ["patient_id"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "plan_version",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("author_doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("change_note", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "faq_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "educational_cards_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "red_flag_keywords",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "triage_default_level",
            sa.String(length=24),
            server_default=sa.text("'ok'"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("number > 0", name=op.f("ck_plan_version_number_positive")),
        sa.CheckConstraint(
            "triage_default_level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name=op.f("ck_plan_version_triage_default_level"),
        ),
        sa.ForeignKeyConstraint(
            ["author_doctor_id"], ["doctor.id"], name="fk_plan_version_author_doctor_id_doctor"
        ),
        sa.ForeignKeyConstraint(["plan_id"], ["plan.id"], name="fk_plan_version_plan_id_plan"),
        sa.PrimaryKeyConstraint("id", name="pk_plan_version"),
        sa.UniqueConstraint("plan_id", "number", name="uq_plan_version_plan_id_number"),
    )

    op.create_foreign_key(
        "fk_plan_current_version_id_plan_version",
        "plan",
        "plan_version",
        ["current_version_id"],
        ["id"],
        deferrable=True,
        initially="DEFERRED",
    )

    op.create_table(
        "plan_item",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("schedule", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("window_minutes", sa.Integer(), nullable=False),
        sa.Column("remind_policy", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("escalation_policy", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint(
            "kind IN ('medication', 'procedure', 'measurement', 'activity')",
            name=op.f("ck_plan_item_kind"),
        ),
        sa.CheckConstraint("window_minutes > 0", name=op.f("ck_plan_item_window_minutes_positive")),
        sa.ForeignKeyConstraint(
            ["plan_version_id"],
            ["plan_version.id"],
            name="fk_plan_item_plan_version_id_plan_version",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_plan_item"),
    )

    op.create_table(
        "checkin_def",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=160), nullable=False),
        sa.Column("schedule", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["plan_version_id"],
            ["plan_version.id"],
            name="fk_checkin_def_plan_version_id_plan_version",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_checkin_def"),
    )

    op.create_table(
        "metric_def",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("unit", sa.String(length=32), nullable=False),
        sa.Column("min_value", postgresql.DOUBLE_PRECISION(), nullable=False),
        sa.Column("max_value", postgresql.DOUBLE_PRECISION(), nullable=False),
        sa.Column("schedule", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.CheckConstraint("min_value < max_value", name=op.f("ck_metric_def_min_lt_max")),
        sa.ForeignKeyConstraint(
            ["plan_version_id"],
            ["plan_version.id"],
            name="fk_metric_def_plan_version_id_plan_version",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_metric_def"),
        sa.UniqueConstraint("plan_version_id", "key", name="uq_metric_def_plan_version_id_key"),
    )

    op.create_table(
        "triage_rule",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("rule_code", sa.String(length=64), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("condition", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("level", sa.String(length=24), nullable=False),
        sa.Column("message_key", sa.String(length=64), nullable=False),
        sa.Column("is_red_flag", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint(
            "level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name=op.f("ck_triage_rule_level"),
        ),
        sa.CheckConstraint(
            "NOT is_red_flag OR level = 'urgent'", name=op.f("ck_triage_rule_red_flag_urgent")
        ),
        sa.ForeignKeyConstraint(
            ["plan_version_id"],
            ["plan_version.id"],
            name="fk_triage_rule_plan_version_id_plan_version",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_triage_rule"),
    )

    op.create_table(
        "reminder_occurrence",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_send_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("attempt", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("snooze_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("first_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('scheduled', 'sent', 'taken', 'skipped', 'snoozed', 'missed', 'cancelled')",
            name=op.f("ck_reminder_occurrence_status"),
        ),
        sa.CheckConstraint(
            "window_end > due_at", name=op.f("ck_reminder_occurrence_window_after_due")
        ),
        sa.CheckConstraint("attempt >= 0", name=op.f("ck_reminder_occurrence_attempt_nonneg")),
        sa.CheckConstraint(
            "snooze_count >= 0", name=op.f("ck_reminder_occurrence_snooze_count_nonneg")
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_reminder_occurrence_patient_id_patient"
        ),
        sa.ForeignKeyConstraint(
            ["plan_item_id"], ["plan_item.id"], name="fk_reminder_occurrence_plan_item_id_plan_item"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_reminder_occurrence"),
        sa.UniqueConstraint("plan_item_id", "due_at", name="uq_reminder_occurrence_plan_item_due"),
    )
    op.create_index(
        "ix_reminder_occurrence_sweeper",
        "reminder_occurrence",
        ["status", "next_send_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('scheduled', 'sent', 'snoozed')"),
    )
    op.create_index(
        "ix_reminder_occurrence_window",
        "reminder_occurrence",
        ["status", "window_end"],
        unique=False,
        postgresql_where=sa.text("status IN ('scheduled', 'sent', 'snoozed')"),
    )
    op.create_index(
        "ix_reminder_occurrence_patient_due",
        "reminder_occurrence",
        ["patient_id", sa.text("due_at DESC")],
        unique=False,
    )

    op.create_table(
        "adherence_event",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("occurrence_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=96), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "action IN ('taken', 'skipped', 'snoozed', 'missed')",
            name=op.f("ck_adherence_event_action"),
        ),
        sa.CheckConstraint(
            "source IN ('telegram_callback', 'system_window', 'simulator')",
            name=op.f("ck_adherence_event_source"),
        ),
        sa.ForeignKeyConstraint(
            ["occurrence_id"],
            ["reminder_occurrence.id"],
            name="fk_adherence_event_occurrence_id_reminder_occurrence",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_adherence_event_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_adherence_event"),
        sa.UniqueConstraint("idempotency_key", name="uq_adherence_event_idempotency_key"),
    )

    op.create_table(
        "checkin_response",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("checkin_def_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("answers", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["checkin_def_id"],
            ["checkin_def.id"],
            name="fk_checkin_response_checkin_def_id_checkin_def",
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_checkin_response_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_checkin_response"),
    )

    op.create_table(
        "metric_entry",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("metric_def_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("metric_key", sa.String(length=64), nullable=False),
        sa.Column("value", postgresql.DOUBLE_PRECISION(), nullable=False),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.CheckConstraint(
            "source IN ('telegram', 'checkin', 'simulator')",
            name=op.f("ck_metric_entry_source"),
        ),
        sa.ForeignKeyConstraint(
            ["metric_def_id"], ["metric_def.id"], name="fk_metric_entry_metric_def_id_metric_def"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_metric_entry_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_metric_entry"),
    )

    op.create_table(
        "triage_session",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("plan_version_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("trigger", sa.String(length=24), nullable=False),
        sa.Column("inputs", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("level", sa.String(length=24), nullable=False),
        sa.Column("rule_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.String(length=64), nullable=False),
        sa.Column("message_key", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "trigger IN ('checkin', 'button', 'metric', 'free_text')",
            name=op.f("ck_triage_session_trigger"),
        ),
        sa.CheckConstraint(
            "level IN ('ok', 'watch', 'contact_doctor', 'urgent')",
            name=op.f("ck_triage_session_level"),
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_triage_session_patient_id_patient"
        ),
        sa.ForeignKeyConstraint(
            ["plan_version_id"],
            ["plan_version.id"],
            name="fk_triage_session_plan_version_id_plan_version",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_triage_session"),
    )

    op.create_table(
        "escalation",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("reason", sa.String(length=24), nullable=False),
        sa.Column("level", sa.String(length=24), nullable=False),
        sa.Column("context", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=24), server_default=sa.text("'open'"), nullable=False),
        sa.Column("dedup_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "reason IN ('miss_streak', 'low_rate', 'red_flag', 'unreachable', 'sla', 'delivery_dead')",
            name=op.f("ck_escalation_reason"),
        ),
        sa.CheckConstraint(
            "status IN ('open', 'ack', 'closed')", name=op.f("ck_escalation_status")
        ),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_escalation_doctor_id_doctor"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_escalation_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_escalation"),
        sa.UniqueConstraint("dedup_key", name="uq_escalation_dedup_key"),
    )
    op.create_index(
        "ix_escalation_doctor_status",
        "escalation",
        ["doctor_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "consultation",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "status", sa.String(length=24), server_default=sa.text("'queued'"), nullable=False
        ),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("triage_session_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outcome", sa.String(length=24), nullable=True),
        sa.Column("first_response_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sla_deadline_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('queued', 'in_progress', 'answered', 'closed')",
            name=op.f("ck_consultation_status"),
        ),
        sa.CheckConstraint(
            "source IN ('triage', 'button', 'faq_fallback', 'dose_question')",
            name=op.f("ck_consultation_source"),
        ),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('remote_resolved', 'plan_changed', 'visit_required')",
            name=op.f("ck_consultation_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_consultation_doctor_id_doctor"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_consultation_patient_id_patient"
        ),
        sa.ForeignKeyConstraint(
            ["triage_session_id"],
            ["triage_session.id"],
            name="fk_consultation_triage_session_id_triage_session",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_consultation"),
    )
    op.create_index(
        "ix_consultation_doctor_status",
        "consultation",
        ["doctor_id", "status", sa.text("created_at DESC")],
        unique=False,
    )

    op.create_table(
        "consultation_message",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consultation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("author", sa.String(length=16), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "author IN ('patient', 'doctor', 'system')", name=op.f("ck_consultation_message_author")
        ),
        sa.ForeignKeyConstraint(
            ["consultation_id"],
            ["consultation.id"],
            name="fk_consultation_message_consultation_id_consultation",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_consultation_message"),
    )

    op.create_table(
        "consultation_attachment",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("message_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("storage_key", sa.String(length=128), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "mime_type IN ('image/jpeg', 'image/png', 'image/webp')",
            name=op.f("ck_consultation_attachment_mime_type"),
        ),
        sa.CheckConstraint(
            "size_bytes > 0 AND size_bytes <= 5242880",
            name=op.f("ck_consultation_attachment_size_bytes"),
        ),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["consultation_message.id"],
            name="fk_consultation_attachment_message_id_consultation_message",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_consultation_attachment"),
    )

    op.create_table(
        "llm_artifact",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("consultation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("content", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("validator_passed", sa.Boolean(), nullable=True),
        sa.Column("gate_replacements", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('L3_draft', 'L4_summary')", name=op.f("ck_llm_artifact_role")),
        sa.CheckConstraint(
            "status IN ('pending', 'ready', 'failed', 'blocked_by_gate', 'validator_fallback')",
            name=op.f("ck_llm_artifact_status"),
        ),
        sa.ForeignKeyConstraint(
            ["consultation_id"],
            ["consultation.id"],
            name="fk_llm_artifact_consultation_id_consultation",
        ),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_llm_artifact_doctor_id_doctor"
        ),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_llm_artifact_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_llm_artifact"),
    )

    op.create_table(
        "outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_type", sa.String(length=16), nullable=False),
        sa.Column("recipient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "channel", sa.String(length=16), server_default=sa.text("'telegram'"), nullable=False
        ),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status", sa.String(length=24), server_default=sa.text("'pending'"), nullable=False
        ),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default=sa.text("5"), nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("dedup_key", sa.String(length=128), nullable=False),
        sa.Column("last_error_code", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "recipient_type IN ('patient', 'doctor')", name=op.f("ck_outbox_recipient_type")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'failed', 'dead', 'cancelled')",
            name=op.f("ck_outbox_status"),
        ),
        sa.CheckConstraint("attempts >= 0 AND max_attempts > 0", name=op.f("ck_outbox_attempts")),
        sa.PrimaryKeyConstraint("id", name="pk_outbox"),
        sa.UniqueConstraint("dedup_key", name="uq_outbox_dedup_key"),
    )
    op.create_index(
        "ix_outbox_sweeper",
        "outbox",
        ["status", "next_attempt_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('pending', 'failed')"),
    )

    op.create_table(
        "dialog_state",
        sa.Column("patient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("flow", sa.String(length=32), nullable=False),
        sa.Column("step", sa.String(length=64), nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["patient_id"], ["patient.id"], name="fk_dialog_state_patient_id_patient"
        ),
        sa.PrimaryKeyConstraint("patient_id", name="pk_dialog_state"),
    )

    op.create_table(
        "inbound_dedup",
        sa.Column("update_id", sa.BigInteger(), autoincrement=False, nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("update_id", name="pk_inbound_dedup"),
    )

    op.create_table(
        "event_log",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_type", sa.String(length=24), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("patient_pseudo_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_event_log"),
    )
    op.create_index(
        "ix_event_log_pseudo_at",
        "event_log",
        ["patient_pseudo_id", sa.text("at DESC")],
        unique=False,
    )

    op.create_table(
        "doctor_audit",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("doctor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("actor_kind", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("entity", sa.String(length=48), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "actor_kind IN ('doctor', 'admin_cli')", name=op.f("ck_doctor_audit_actor_kind")
        ),
        sa.ForeignKeyConstraint(
            ["doctor_id"], ["doctor.id"], name="fk_doctor_audit_doctor_id_doctor"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_doctor_audit"),
    )


def downgrade() -> None:
    op.drop_table("doctor_audit")
    op.drop_index("ix_event_log_pseudo_at", table_name="event_log")
    op.drop_table("event_log")
    op.drop_table("inbound_dedup")
    op.drop_table("dialog_state")
    op.drop_index("ix_outbox_sweeper", table_name="outbox")
    op.drop_table("outbox")
    op.drop_table("llm_artifact")
    op.drop_table("consultation_attachment")
    op.drop_table("consultation_message")
    op.drop_index("ix_consultation_doctor_status", table_name="consultation")
    op.drop_table("consultation")
    op.drop_index("ix_escalation_doctor_status", table_name="escalation")
    op.drop_table("escalation")
    op.drop_table("triage_session")
    op.drop_table("metric_entry")
    op.drop_table("checkin_response")
    op.drop_table("adherence_event")
    op.drop_index("ix_reminder_occurrence_patient_due", table_name="reminder_occurrence")
    op.drop_index("ix_reminder_occurrence_window", table_name="reminder_occurrence")
    op.drop_index("ix_reminder_occurrence_sweeper", table_name="reminder_occurrence")
    op.drop_table("reminder_occurrence")
    op.drop_table("triage_rule")
    op.drop_table("metric_def")
    op.drop_table("checkin_def")
    op.drop_table("plan_item")
    op.drop_constraint("fk_plan_current_version_id_plan_version", "plan", type_="foreignkey")
    op.drop_table("plan_version")
    op.drop_index("uq_plan_one_active_per_patient", table_name="plan")
    op.drop_table("plan")
    op.drop_table("protocol_template")
    op.drop_table("consent")
    op.drop_table("invite")
    op.drop_index("ix_patient_doctor_status", table_name="patient")
    op.drop_table("patient")
    op.drop_table("doctor_session")
    op.drop_table("doctor")
