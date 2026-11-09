from __future__ import annotations

import asyncio
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from application.audit import append_event_log
from application.llm.deidentification import (
    DeidentificationGate,
    GateBlockedError,
    RelativeDayContext,
    build_relative_day_context,
    compute_plan_day,
    extract_context_allowed_numbers,
    render_deterministic_summary,
    render_relative_day_context,
)
from application.llm.prompts import L2_FAQ_PROMPT_VERSION, load_prompt
from application.ports.llm import LlmError, LlmPort
from application.uow import UnitOfWorkFactory
from domain import ids
from domain.errors import ValidationError
from domain.llm.validator import validate_llm_output
from domain.metrics.calculator import compute_adherence_rate
from infrastructure.clock import Clock
from infrastructure.config import Settings
from infrastructure.db import models as m
from infrastructure.logging import get_logger

logger = get_logger(__name__)

L3_AI_DISCLAIMER: str = "Подготовлено ИИ (черновик)."
L4_AI_DISCLAIMER: str = "Подготовлено ИИ."
L4_SUMMARY_PERIOD_DAYS: int = 30
L2_MAX_OUTPUT_LEN: int = 1000
L4_MIN_OUTPUT_LEN: int = 40
L4_MAX_OUTPUT_LEN: int = 1000
L3_SAFE_FALLBACK_TEXT: str = (
    "Спасибо за обращение. Подробный ответ по вашему плану лечения направлю дополнительно. "
    "При резком ухудшении самочувствия немедленно вызовите скорую помощь по номеру 103 или 112."
)

_AUTHOR_LABELS: dict[str, str] = {"patient": "Пациент", "doctor": "Врач", "system": "Система"}
_CONSULTATION_TAG_RE: re.Pattern[str] = re.compile(
    r"</?\s*consultation_messages\b[^>]*>", re.IGNORECASE
)


def _sanitize_consultation_body(body: str) -> str:
    cleaned = body.strip()
    while True:
        updated = _CONSULTATION_TAG_RE.sub("", cleaned)
        if updated == cleaned:
            return updated
        cleaned = updated


def _strip_gate_placeholder_indices(text: str, placeholders: Collection[str]) -> str:
    """Убирает числовые индексы только из сгенерированных шлюзом тегов перед валидацией."""
    cleaned = text
    for token in sorted(placeholders, key=len, reverse=True):
        if "_" in token and token.endswith("]"):
            cleaned = cleaned.replace(token, f"{token.rsplit('_', 1)[0]}]")
    return cleaned


@dataclass(frozen=True, slots=True)
class LlmArtifactProcessResult:
    artifact_id: ids.LlmArtifactId
    status: Literal["ready", "blocked_by_gate", "validator_fallback", "failed", "skipped"]
    validator_passed: bool | None
    gate_replacements: int
    latency_ms: int | None
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class L2FaqRephraseResult:
    text: str
    used_fallback: bool
    prompt_version: str
    provider: str
    validator_passed: bool | None
    gate_replacements: int
    latency_ms: int | None
    fallback_reason: str | None = None


@dataclass(frozen=True, slots=True)
class _LoadedArtifactContext:
    artifact_id: ids.LlmArtifactId
    role: Literal["L3_draft", "L4_summary"]
    prompt_version: str
    patient_pseudo_id: ids.PatientPseudoId
    known_names: tuple[str, ...]
    plan_item_titles: tuple[str, ...] = ()
    l3_user_text: str | None = None
    l3_trusted_source: str = ""
    l4_context: RelativeDayContext | None = None


@dataclass(frozen=True, slots=True)
class _ArtifactOutcome:
    status: Literal["ready", "blocked_by_gate", "validator_fallback", "failed"]
    provider: str
    event_type: str
    content: str | None = None
    validator_passed: bool | None = None
    gate_replacements: int = 0
    latency_ms: int | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    error_code: str | None = None
    violations: tuple[str, ...] = ()


def _skip(artifact_id: ids.LlmArtifactId, code: str | None = None) -> LlmArtifactProcessResult:
    return LlmArtifactProcessResult(artifact_id, "skipped", None, 0, None, code)


async def _load_l3_text(
    s: AsyncSession, cons_id: UUID | None, now: datetime, start: datetime, titles: tuple[str, ...]
) -> tuple[str, str]:
    lines: list[str] = []
    trusted_lines: list[str] = []
    items = ", ".join(titles) if titles else "не указаны"
    if titles:
        trusted_lines.append(f"Пункты плана: {items}")
    if cons_id is not None:
        cm = m.ConsultationMessage
        q = select(cm).where(cm.consultation_id == cons_id).order_by(cm.created_at.desc()).limit(10)
        rows = list((await s.scalars(q)).all())
        rows.reverse()
        for r in rows:
            clean_body = _sanitize_consultation_body(r.body)
            lines.append(f"- {_AUTHOR_LABELS.get(r.author, 'Участник')}: {clean_body}")
            if r.author == "doctor":
                trusted_lines.append(f"- Врач: {clean_body}")
    body = "\n".join(lines) if lines else "- Сообщений нет."
    user_text = (
        f"День плана: {compute_plan_day(now, start)}\n"
        f"Пункты плана: {items}\n"
        f"Переписка консультации:\n<consultation_messages>\n{body}\n</consultation_messages>"
    )
    return user_text, "\n".join(trusted_lines)


async def _load_l4_context(
    s: AsyncSession,
    doc_id: UUID,
    pat_id: UUID,
    now: datetime,
    start: datetime,
    titles: tuple[str, ...],
) -> RelativeDayContext:
    since = now - timedelta(days=L4_SUMMARY_PERIOD_DAYS)
    ro, ts, me, md = m.ReminderOccurrence, m.TriageSession, m.MetricEntry, m.MetricDef
    esc, cons, cr = m.Escalation, m.Consultation, m.CheckinResponse
    occ_q = select(ro.status, func.count(ro.id)).where(ro.patient_id == pat_id, ro.due_at >= since)
    oc = {st: int(cnt) for st, cnt in (await s.execute(occ_q.group_by(ro.status))).all()}
    taken, skipped, missed = oc.get("taken", 0), oc.get("skipped", 0), oc.get("missed", 0)
    esc_q = select(func.count(esc.id)).where(
        esc.doctor_id == doc_id, esc.patient_id == pat_id, esc.status.in_(("open", "ack"))
    )
    cons_q = select(func.count(cons.id)).where(
        cons.doctor_id == doc_id, cons.patient_id == pat_id, cons.status != "closed"
    )
    t_q = (
        select(ts)
        .where(ts.patient_id == pat_id, ts.created_at >= since)
        .order_by(ts.created_at.desc())
        .limit(10)
    )
    m_q = (
        select(me.measured_at, me.metric_key, me.value, md.unit, md.title)
        .join(md, me.metric_def_id == md.id)
        .where(me.patient_id == pat_id, me.measured_at >= since)
        .order_by(me.measured_at.desc())
        .limit(20)
    )
    c_q = select(func.count(cr.id)).where(cr.patient_id == pat_id, cr.submitted_at >= since)
    open_esc = int(await s.scalar(esc_q) or 0)
    open_cons = int(await s.scalar(cons_q) or 0)
    t_rows = (await s.scalars(t_q)).all()
    m_rows = (await s.execute(m_q)).all()
    checkins = int(await s.scalar(c_q) or 0)
    return build_relative_day_context(
        now=now,
        plan_started_at=start,
        period_days=L4_SUMMARY_PERIOD_DAYS,
        plan_item_titles=titles,
        taken=taken,
        skipped=skipped,
        missed=missed,
        adherence_rate=compute_adherence_rate(taken=taken, skipped=skipped, missed=missed),
        open_escalations=open_esc,
        open_consultations=open_cons,
        metrics=[
            (
                r[0],
                str(r[1]),
                float(r[2]),
                str(r[3]),
                str(r[4]) if len(r) > 4 and r[4] is not None else "",
            )
            for r in m_rows
        ],
        triage_events=[(r.created_at, r.trigger, r.level, r.reason) for r in t_rows],
        recent_checkins_count=checkins,
    )


async def _load_tx1(
    uow_factory: UnitOfWorkFactory,
    *,
    artifact_id: ids.LlmArtifactId,
    now: datetime,
    settings: Settings,
) -> _LoadedArtifactContext | LlmArtifactProcessResult:
    async with uow_factory() as uow:
        s, la = uow.session, m.LlmArtifact
        art = await s.scalar(select(la).where(la.id == artifact_id))
        if art is None:
            logger.warning("llm_artifact_not_found", artifact_id=str(artifact_id))
            return _skip(artifact_id, "NOT_FOUND")
        if art.status != "pending":
            logger.info("llm_artifact_skipped", artifact_id=str(artifact_id), status=art.status)
            return LlmArtifactProcessResult(
                artifact_id, "skipped", art.validator_passed, art.gate_replacements, art.latency_ms
            )

        doc = await s.scalar(select(m.Doctor).where(m.Doctor.id == art.doctor_id))
        pat = await s.scalar(select(m.Patient).where(m.Patient.id == art.patient_id))
        pseudo = ids.PatientPseudoId(pat.pseudo_id) if pat is not None else None

        async def _guard_fail(code: str) -> LlmArtifactProcessResult:
            upd = (
                update(la)
                .where(la.id == artifact_id, la.status == "pending")
                .values(status="failed", content=None, completed_at=now)
                .returning(la.id)
            )
            if await s.scalar(upd) is None:
                return _skip(artifact_id)
            ev: dict[str, object] = {
                "artifact_id": str(artifact_id),
                "role": art.role,
                "status": "failed",
                "prompt_version": art.prompt_version,
                "provider": settings.llm_provider,
                "error_code": code,
            }
            append_event_log(
                s,
                now=now,
                actor_type="system",
                patient_pseudo_id=pseudo,
                event_type="llm_artifact_failed",
                payload=ev,
            )
            await uow.commit()
            logger.info(
                "llm_artifact_failed", artifact_id=str(artifact_id), role=art.role, error_code=code
            )
            return LlmArtifactProcessResult(artifact_id, "failed", None, 0, None, code)

        if not settings.llm_enabled or doc is None or not doc.is_active or not doc.llm_enabled:
            return await _guard_fail("FEATURE_DISABLED")
        if (
            pat is None
            or pseudo is None
            or pat.status in ("invited", "withdrawn")
            or pat.deleted_at is not None
        ):
            return await _guard_fail("CONSENT_REQUIRED")
        if art.role == "L3_draft":
            role: Literal["L3_draft", "L4_summary"] = "L3_draft"
        elif art.role == "L4_summary":
            role = "L4_summary"
        else:
            return await _guard_fail("UNSUPPORTED_ROLE")

        plan = await s.scalar(
            select(m.Plan)
            .where(m.Plan.patient_id == pat.id, m.Plan.status.in_(("active", "paused")))
            .order_by(m.Plan.created_at.desc())
            .limit(1)
        )
        titles: tuple[str, ...] = ()
        if plan is not None and plan.current_version_id is not None:
            pi = m.PlanItem
            titles = tuple(
                (
                    await s.scalars(
                        select(pi.title).where(pi.plan_version_id == plan.current_version_id)
                    )
                ).all()
            )
        start = plan.created_at if plan is not None else pat.created_at
        known = tuple(v.strip() for v in (pat.display_name, doc.name) if v.strip())
        if role == "L3_draft":
            l3, l3_trusted = await _load_l3_text(s, art.consultation_id, now, start, titles)
            return _LoadedArtifactContext(
                artifact_id,
                role,
                art.prompt_version,
                pseudo,
                known,
                plan_item_titles=titles,
                l3_user_text=l3,
                l3_trusted_source=l3_trusted,
            )
        l4 = await _load_l4_context(s, doc.id, pat.id, now, start, titles)
        return _LoadedArtifactContext(
            artifact_id,
            role,
            art.prompt_version,
            pseudo,
            known,
            plan_item_titles=titles,
            l4_context=l4,
        )


async def _run_artifact_llm(
    ctx: _LoadedArtifactContext,
    *,
    active_gate: DeidentificationGate,
    llm_port: LlmPort,
    settings: Settings,
    prompts_dir: Path | None,
    llm_timeout_seconds: float | None = None,
) -> _ArtifactOutcome:
    user_text = (
        ctx.l3_user_text
        if ctx.role == "L3_draft" and ctx.l3_user_text is not None
        else render_relative_day_context(ctx.l4_context)
        if ctx.l4_context is not None
        else ""
    )
    timeout = (
        llm_timeout_seconds if llm_timeout_seconds is not None else settings.llm_timeout_seconds
    )
    try:
        tpl = load_prompt(ctx.prompt_version, prompts_dir=prompts_dir)
        if tpl.role != ctx.role:
            raise ValidationError("Prompt template role mismatch.", code="PROMPT_ROLE_MISMATCH")
        inv = await active_gate.invoke(
            llm_port,
            role=ctx.role,
            prompt_version=tpl.version,
            system_prompt=tpl.system_prompt,
            user_text=user_text,
            known_names=ctx.known_names,
            timeout_seconds=timeout,
        )
    except GateBlockedError as exc:
        return _ArtifactOutcome(
            "blocked_by_gate", settings.llm_provider, "llm_gate_blocked", error_code=exc.code
        )
    except (LlmError, ValidationError) as exc:
        return _ArtifactOutcome(
            "failed", settings.llm_provider, "llm_artifact_failed", error_code=exc.code
        )
    except Exception:
        return _ArtifactOutcome(
            "failed",
            settings.llm_provider,
            "llm_artifact_failed",
            error_code="LLM_UNEXPECTED_ERROR",
        )

    r, repl = inv.response, inv.payload.replacement_count
    redacted_source = _strip_gate_placeholder_indices(
        inv.payload.sanitized_text, inv.payload.placeholder_map.keys()
    )
    if ctx.role == "L4_summary" and ctx.l4_context is not None:
        val = validate_llm_output(
            _strip_gate_placeholder_indices(r.text, inv.payload.placeholder_map.keys()),
            allowed_numbers=extract_context_allowed_numbers(ctx.l4_context),
            allowed_drug_names=ctx.l4_context.plan_item_titles,
            source_text=redacted_source,
            min_len=L4_MIN_OUTPUT_LEN,
            max_len=L4_MAX_OUTPUT_LEN,
        )
        if val.ok:
            return _ArtifactOutcome(
                "ready",
                r.provider,
                "llm_artifact_ready",
                content=f"{L4_AI_DISCLAIMER}\n\n{r.text.strip()}",
                validator_passed=True,
                gate_replacements=repl,
                latency_ms=r.latency_ms,
                prompt_tokens=r.prompt_tokens,
                completion_tokens=r.completion_tokens,
            )
        return _ArtifactOutcome(
            "validator_fallback",
            r.provider,
            "llm_validator_fallback",
            content=render_deterministic_summary(ctx.l4_context),
            validator_passed=False,
            gate_replacements=repl,
            latency_ms=r.latency_ms,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            error_code="VALIDATOR_REJECTED",
            violations=val.violations,
        )

    cleaned = r.text.strip()
    if not cleaned:
        return _ArtifactOutcome(
            "failed",
            r.provider,
            "llm_artifact_failed",
            gate_replacements=repl,
            latency_ms=r.latency_ms,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            error_code="LLM_EMPTY_OUTPUT",
        )
    trusted_source = ""
    if ctx.l3_trusted_source:
        trusted_payload = active_gate.sanitize(ctx.l3_trusted_source, known_names=ctx.known_names)
        trusted_source = _strip_gate_placeholder_indices(
            trusted_payload.sanitized_text, trusted_payload.placeholder_map.keys()
        )
    val_l3 = validate_llm_output(
        _strip_gate_placeholder_indices(cleaned, inv.payload.placeholder_map.keys()),
        allowed_numbers=(103, 112),
        allowed_drug_names=ctx.plan_item_titles,
        source_text=trusted_source,
    )
    if not val_l3.ok:
        return _ArtifactOutcome(
            "validator_fallback",
            r.provider,
            "llm_validator_fallback",
            content=L3_SAFE_FALLBACK_TEXT,
            validator_passed=False,
            gate_replacements=repl,
            latency_ms=r.latency_ms,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            error_code="VALIDATOR_REJECTED",
            violations=val_l3.violations,
        )
    body = active_gate.reassemble(cleaned, inv.payload.placeholder_map)
    return _ArtifactOutcome(
        "ready",
        r.provider,
        "llm_artifact_ready",
        content=f"{L3_AI_DISCLAIMER}\n\n{body}",
        validator_passed=True,
        gate_replacements=repl,
        latency_ms=r.latency_ms,
        prompt_tokens=r.prompt_tokens,
        completion_tokens=r.completion_tokens,
    )


async def process_llm_artifact(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    artifact_id: ids.LlmArtifactId,
    llm_port: LlmPort,
    settings: Settings,
    gate: DeidentificationGate | None = None,
    prompts_dir: Path | None = None,
    llm_timeout_seconds: float | None = None,
) -> LlmArtifactProcessResult:
    """Обрабатывает pending LLM-артефакт (L3/L4) через две короткие транзакции UoW."""
    active_gate = gate if gate is not None else DeidentificationGate()
    loaded = await _load_tx1(
        uow_factory, artifact_id=artifact_id, now=clock.now(), settings=settings
    )
    if isinstance(loaded, LlmArtifactProcessResult):
        return loaded

    out = await _run_artifact_llm(
        loaded,
        active_gate=active_gate,
        llm_port=llm_port,
        settings=settings,
        prompts_dir=prompts_dir,
        llm_timeout_seconds=llm_timeout_seconds,
    )
    completed_at = clock.now()
    log_meta: dict[str, object] = {
        "artifact_id": str(artifact_id),
        "role": loaded.role,
        "status": out.status,
        "prompt_version": loaded.prompt_version,
        "provider": out.provider,
        "validator_passed": out.validator_passed,
        "gate_replacements": out.gate_replacements,
        "latency_ms": out.latency_ms,
    }
    if out.error_code is not None:
        log_meta["error_code"] = out.error_code
    if out.violations:
        log_meta["violations"] = list(out.violations)

    ev_payload = dict(log_meta)
    if out.prompt_tokens is not None:
        ev_payload["prompt_tokens"] = out.prompt_tokens
    if out.completion_tokens is not None:
        ev_payload["completion_tokens"] = out.completion_tokens

    async with uow_factory() as uow:
        la = m.LlmArtifact
        upd = (
            update(la)
            .where(la.id == artifact_id, la.status == "pending")
            .values(
                status=out.status,
                content=out.content,
                provider=out.provider,
                validator_passed=out.validator_passed,
                gate_replacements=out.gate_replacements,
                latency_ms=out.latency_ms,
                completed_at=completed_at,
            )
            .returning(la.id)
        )
        if await uow.session.scalar(upd) is None:
            logger.info("llm_artifact_skipped", artifact_id=str(artifact_id))
            return _skip(artifact_id)
        append_event_log(
            uow.session,
            now=completed_at,
            actor_type="system",
            patient_pseudo_id=loaded.patient_pseudo_id,
            event_type=out.event_type,
            payload=ev_payload,
        )
        await uow.commit()

    (logger.info if out.status == "ready" else logger.warning)(out.event_type, **log_meta)
    return LlmArtifactProcessResult(
        artifact_id,
        out.status,
        out.validator_passed,
        out.gate_replacements,
        out.latency_ms,
        out.error_code,
    )


async def _mark_artifact_timed_out_tx(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    artifact_id: ids.LlmArtifactId,
    provider: str,
) -> str | None:
    now = clock.now()
    async with uow_factory() as uow:
        s, la = uow.session, m.LlmArtifact
        art = await s.scalar(select(la).where(la.id == artifact_id))
        if art is None or art.status != "pending":
            return None
        role, prompt_version = art.role, art.prompt_version
        pat = await s.scalar(select(m.Patient).where(m.Patient.id == art.patient_id))
        pseudo = ids.PatientPseudoId(pat.pseudo_id) if pat is not None else None
        upd = (
            update(la)
            .where(la.id == artifact_id, la.status == "pending")
            .values(status="failed", content=None, provider=provider, completed_at=now)
            .returning(la.id)
        )
        if await s.scalar(upd) is None:
            return None
        append_event_log(
            s,
            now=now,
            actor_type="system",
            patient_pseudo_id=pseudo,
            event_type="llm_artifact_failed",
            payload={
                "artifact_id": str(artifact_id),
                "role": role,
                "status": "failed",
                "prompt_version": prompt_version,
                "provider": provider,
                "error_code": "LLM_TIMEOUT",
            },
        )
        await uow.commit()
    return role


async def mark_artifact_timed_out(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    artifact_id: ids.LlmArtifactId,
    provider: str,
    timeout_seconds: float = 2.0,
) -> bool:
    """Атомарно переводит зависший pending-артефакт в failed в пределах лимита времени."""
    try:
        role = await asyncio.wait_for(
            _mark_artifact_timed_out_tx(
                uow_factory, clock, artifact_id=artifact_id, provider=provider
            ),
            timeout=timeout_seconds,
        )
    except Exception as exc:
        logger.warning(
            "llm_artifact_timeout_mark_failed",
            artifact_id=str(artifact_id),
            error_type=type(exc).__name__,
        )
        return False
    if role is None:
        return False
    logger.warning(
        "llm_artifact_failed",
        artifact_id=str(artifact_id),
        role=role,
        provider=provider,
        error_code="LLM_TIMEOUT",
    )
    return True


async def _finish_l2(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    pseudo_id: ids.PatientPseudoId | None,
    event_type: str,
    result: L2FaqRephraseResult,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    violations: tuple[str, ...] = (),
) -> L2FaqRephraseResult:
    log_meta: dict[str, object] = {
        "role": "L2_faq",
        "prompt_version": result.prompt_version,
        "provider": result.provider,
        "validator_passed": result.validator_passed,
        "gate_replacements": result.gate_replacements,
        "latency_ms": result.latency_ms,
    }
    if result.fallback_reason is not None:
        log_meta["fallback_reason"] = result.fallback_reason
    if violations:
        log_meta["violations"] = list(violations)
    ev_payload = dict(log_meta)
    if prompt_tokens is not None:
        ev_payload["prompt_tokens"] = prompt_tokens
    if completion_tokens is not None:
        ev_payload["completion_tokens"] = completion_tokens
    async with uow_factory() as uow:
        append_event_log(
            uow.session,
            now=clock.now(),
            actor_type="system",
            patient_pseudo_id=pseudo_id,
            event_type=event_type,
            payload=ev_payload,
        )
        await uow.commit()
    (logger.warning if result.used_fallback else logger.info)(event_type, **log_meta)
    return result


async def rephrase_faq_l2(
    uow_factory: UnitOfWorkFactory,
    clock: Clock,
    *,
    faq_text: str,
    allowed_numbers: Collection[str | int | float],
    allowed_drug_names: Collection[str],
    llm_port: LlmPort,
    settings: Settings,
    doctor_llm_enabled: bool,
    patient_pseudo_id: ids.PatientPseudoId | None = None,
    gate: DeidentificationGate | None = None,
    prompts_dir: Path | None = None,
    llm_timeout_seconds: float | None = None,
) -> L2FaqRephraseResult:
    """Переформулирует ответ FAQ (L2) при валидации выхода и безопасном возврате исходника."""
    if not settings.llm_enabled or not doctor_llm_enabled:
        return L2FaqRephraseResult(
            faq_text,
            True,
            L2_FAQ_PROMPT_VERSION,
            settings.llm_provider,
            None,
            0,
            None,
            "feature_disabled",
        )
    active_gate = gate if gate is not None else DeidentificationGate()
    timeout = (
        llm_timeout_seconds if llm_timeout_seconds is not None else settings.llm_timeout_seconds
    )
    try:
        tpl = load_prompt(L2_FAQ_PROMPT_VERSION, prompts_dir=prompts_dir)
        if tpl.role != "L2_faq":
            raise ValidationError("Prompt template role mismatch.", code="PROMPT_ROLE_MISMATCH")
        inv = await active_gate.invoke(
            llm_port,
            role="L2_faq",
            prompt_version=tpl.version,
            system_prompt=tpl.system_prompt,
            user_text=faq_text,
            timeout_seconds=timeout,
        )
    except (GateBlockedError, LlmError, ValidationError) as exc:
        res = L2FaqRephraseResult(
            faq_text, True, L2_FAQ_PROMPT_VERSION, settings.llm_provider, None, 0, None, exc.code
        )
        return await _finish_l2(
            uow_factory,
            clock,
            pseudo_id=patient_pseudo_id,
            event_type="llm_l2_fallback",
            result=res,
        )
    except Exception:
        res = L2FaqRephraseResult(
            faq_text,
            True,
            L2_FAQ_PROMPT_VERSION,
            settings.llm_provider,
            None,
            0,
            None,
            "LLM_UNEXPECTED_ERROR",
        )
        return await _finish_l2(
            uow_factory,
            clock,
            pseudo_id=patient_pseudo_id,
            event_type="llm_l2_fallback",
            result=res,
        )

    r, repl = inv.response, inv.payload.replacement_count
    val = validate_llm_output(
        _strip_gate_placeholder_indices(r.text, inv.payload.placeholder_map.keys()),
        allowed_numbers=allowed_numbers,
        allowed_drug_names=allowed_drug_names,
        source_text=faq_text,
        max_len=L2_MAX_OUTPUT_LEN,
    )
    if not val.ok:
        res = L2FaqRephraseResult(
            faq_text,
            True,
            L2_FAQ_PROMPT_VERSION,
            r.provider,
            False,
            repl,
            r.latency_ms,
            "validator_rejected",
        )
        return await _finish_l2(
            uow_factory,
            clock,
            pseudo_id=patient_pseudo_id,
            event_type="llm_l2_fallback",
            result=res,
            prompt_tokens=r.prompt_tokens,
            completion_tokens=r.completion_tokens,
            violations=val.violations,
        )
    reassembled = active_gate.reassemble(r.text.strip(), inv.payload.placeholder_map)
    res = L2FaqRephraseResult(
        reassembled, False, L2_FAQ_PROMPT_VERSION, r.provider, True, repl, r.latency_ms
    )
    return await _finish_l2(
        uow_factory,
        clock,
        pseudo_id=patient_pseudo_id,
        event_type="llm_l2_rephrased",
        result=res,
        prompt_tokens=r.prompt_tokens,
        completion_tokens=r.completion_tokens,
    )


class LlmHelperService:
    """Фасад вспомогательных LLM-сценариев (L2 FAQ, L3 черновик, L4 сводка)."""

    def __init__(
        self,
        uow_factory: UnitOfWorkFactory,
        clock: Clock,
        llm_port: LlmPort,
        settings: Settings,
        *,
        gate: DeidentificationGate | None = None,
        prompts_dir: Path | None = None,
    ) -> None:
        self._uow_factory = uow_factory
        self._clock = clock
        self._llm_port = llm_port
        self._settings = settings
        self._gate = gate
        self._prompts_dir = prompts_dir

    async def process_artifact(
        self,
        artifact_id: ids.LlmArtifactId,
        *,
        llm_timeout_seconds: float | None = None,
    ) -> LlmArtifactProcessResult:
        return await process_llm_artifact(
            self._uow_factory,
            self._clock,
            artifact_id=artifact_id,
            llm_port=self._llm_port,
            settings=self._settings,
            gate=self._gate,
            prompts_dir=self._prompts_dir,
            llm_timeout_seconds=llm_timeout_seconds,
        )

    async def rephrase_faq(
        self,
        *,
        faq_text: str,
        allowed_numbers: Collection[str | int | float],
        allowed_drug_names: Collection[str],
        doctor_llm_enabled: bool,
        patient_pseudo_id: ids.PatientPseudoId | None = None,
        llm_timeout_seconds: float | None = None,
    ) -> L2FaqRephraseResult:
        return await rephrase_faq_l2(
            self._uow_factory,
            self._clock,
            faq_text=faq_text,
            allowed_numbers=allowed_numbers,
            allowed_drug_names=allowed_drug_names,
            llm_port=self._llm_port,
            settings=self._settings,
            doctor_llm_enabled=doctor_llm_enabled,
            patient_pseudo_id=patient_pseudo_id,
            gate=self._gate,
            prompts_dir=self._prompts_dir,
            llm_timeout_seconds=llm_timeout_seconds,
        )


__all__ = [
    "L3_AI_DISCLAIMER",
    "L4_AI_DISCLAIMER",
    "L4_SUMMARY_PERIOD_DAYS",
    "L2FaqRephraseResult",
    "LlmArtifactProcessResult",
    "LlmHelperService",
    "mark_artifact_timed_out",
    "process_llm_artifact",
    "rephrase_faq_l2",
]
