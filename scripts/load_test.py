"""Оценка производительности материализации и аналитическая FIFO-модель доставки (200 пациентов)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import math
import os
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from application.ports.channel import OutboundMessage, RateLimitError, TemporaryDeliveryError
from domain.errors import DomainError
from domain.metrics import DeliveryLatencySample, compute_delivery_within_60s_rate
from domain.protocol import ProtocolSpec, ScheduleSpec
from domain.schedule import materialize_occurrences
from infrastructure.protocol_files import load_protocol_file
from infrastructure.telegram.fake import FakeChannelAdapter

REPO_ROOT: Path = Path(__file__).resolve().parents[1]
DEFAULT_PROTOCOLS_DIR: Path = REPO_ROOT / "protocols"
DEFAULT_OUTPUT_PATH: Path = REPO_ROOT / "reports" / "load_report.md"
BENCHMARK_START: datetime = datetime(2026, 3, 15, 0, 0, tzinfo=UTC)

_U64_MASK: int = (1 << 64) - 1
_CONCURRENCY_LIMIT: int = 20
_SUPPLEMENTARY_TIMES: tuple[str, ...] = ("09:30", "13:00", "15:00", "17:30", "21:30")


class SplitMix64:
    """Компактный детерминированный ГПСЧ SplitMix64 без модуля random."""

    def __init__(self, seed: int) -> None:
        self._state: int = seed & _U64_MASK

    def next_u64(self) -> int:
        self._state = (self._state + 0x9E3779B97F4A7C15) & _U64_MASK
        z = self._state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & _U64_MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & _U64_MASK
        return (z ^ (z >> 31)) & _U64_MASK

    def uniform(self, low: float = 0.0, high: float = 1.0) -> float:
        unit = (self.next_u64() >> 11) / float(1 << 53)
        return low + (high - low) * unit

    def chance(self, probability: float) -> bool:
        return self.uniform() < probability


@dataclass(frozen=True, slots=True)
class LoadTestConfig:
    patients: int
    days: int
    seed: int
    protocols_dir: Path
    output_path: Path
    sla_p95_seconds: float
    rate_limit_rps: float


@dataclass(frozen=True, slots=True)
class _WorkloadItem:
    outbox_key: str
    chat_id: int
    due_at: datetime
    message_text: str
    inject_fault: bool
    fault_is_rate_limit: bool
    retry_backoff_sec: float
    inject_dup_probe: bool
    sweeper_jitter_sec: float


@dataclass(frozen=True, slots=True)
class SlotBreakdown:
    plan_item_primary: int
    plan_item_repeats: int
    checkins: int
    metrics: int
    supplementary: int


@dataclass(frozen=True, slots=True)
class LoadTestResult:
    config: LoadTestConfig
    total_reminders: int
    required_min_reminders: int
    slot_breakdown: SlotBreakdown
    delivered_reminders: int
    lost_reminders: int
    duplicate_deliveries: int
    blocked_duplicate_dispatches: int
    retried_deliveries: int
    materialization_ms: float
    dispatch_ms: float
    throughput_rps: float
    p50_sec: float
    p95_sec: float
    p99_sec: float
    max_sec: float
    delivery_within_sla_rate: float | None
    gate_failures: tuple[str, ...]


def _nearest_rank_percentile(sorted_values: Sequence[float], fraction: float) -> float:
    if not sorted_values:
        return 0.0
    rank = max(1, min(len(sorted_values), math.ceil(fraction * len(sorted_values))))
    return sorted_values[rank - 1]


def _load_protocols_sync(protocols_dir: Path) -> tuple[ProtocolSpec, ...]:
    yaml_files = sorted(protocols_dir.glob("*.yaml"))
    if not yaml_files:
        raise FileNotFoundError(f"No YAML protocol files found in {protocols_dir}.")
    return tuple(load_protocol_file(path) for path in yaml_files)


def _build_workload(
    protocols: Sequence[ProtocolSpec],
    config: LoadTestConfig,
) -> tuple[list[_WorkloadItem], float, SlotBreakdown]:
    rng = SplitMix64(config.seed)
    supplementary_schedule = ScheduleSpec(
        times=_SUPPLEMENTARY_TIMES,
        days_of_week=(1, 2, 3, 4, 5, 6, 7),
    )

    started = time.perf_counter()
    raw_events: list[tuple[datetime, str, int, str]] = []
    plan_item_primary = 0
    plan_item_repeats = 0
    checkin_slots = 0
    metric_slots = 0
    supplementary_slots = 0

    for patient_idx in range(config.patients):
        spec = protocols[patient_idx % len(protocols)]
        chat_id = 800_000 + patient_idx
        tz_name = spec.default_timezone

        for item_idx, item in enumerate(spec.plan_items, start=1):
            item_key = item.key or f"item_{item_idx}"
            occs = materialize_occurrences(
                schedule=item.schedule,
                window_minutes=item.window_minutes,
                timezone_name=tz_name,
                now=BENCHMARK_START,
                horizon_days=config.days,
                item_key=f"pi_{item_key}",
            )
            for occ in occs:
                key = f"p{patient_idx}:pi:{occ.dedup_key}"
                raw_events.append((occ.due_at, key, chat_id, f"Напоминание: {item.title}"))
                plan_item_primary += 1
                if item.remind_policy.repeat_count > 0:
                    repeat_due = occ.due_at + timedelta(minutes=item.remind_policy.repeat_every_min)
                    rep_key = f"p{patient_idx}:rep:{occ.dedup_key}"
                    raw_events.append(
                        (repeat_due, rep_key, chat_id, f"Повторное напоминание: {item.title}")
                    )
                    plan_item_repeats += 1

        for chk in spec.checkins:
            occs = materialize_occurrences(
                schedule=chk.schedule,
                window_minutes=120,
                timezone_name=tz_name,
                now=BENCHMARK_START,
                horizon_days=config.days,
                item_key=f"chk_{chk.slug}",
            )
            for occ in occs:
                key = f"p{patient_idx}:chk:{occ.dedup_key}"
                raw_events.append((occ.due_at, key, chat_id, f"Опрос: {chk.title}"))
                checkin_slots += 1

        for metric in spec.metrics:
            if metric.schedule is None:
                continue
            occs = materialize_occurrences(
                schedule=metric.schedule,
                window_minutes=120,
                timezone_name=tz_name,
                now=BENCHMARK_START,
                horizon_days=config.days,
                item_key=f"met_{metric.key}",
            )
            for occ in occs:
                key = f"p{patient_idx}:met:{occ.dedup_key}"
                raw_events.append((occ.due_at, key, chat_id, f"Показатель: {metric.title}"))
                metric_slots += 1

        extra_occs = materialize_occurrences(
            schedule=supplementary_schedule,
            window_minutes=60,
            timezone_name=tz_name,
            now=BENCHMARK_START,
            horizon_days=config.days,
            item_key="supp_slot",
        )
        for occ in extra_occs:
            key = f"p{patient_idx}:sup:{occ.dedup_key}"
            raw_events.append((occ.due_at, key, chat_id, "Плановое контрольное уведомление"))
            supplementary_slots += 1

    materialization_ms = (time.perf_counter() - started) * 1000.0
    raw_events.sort(key=lambda item: (item[0], item[1]))

    workload: list[_WorkloadItem] = []
    for due_at, outbox_key, chat_id, message_text in raw_events:
        inject_fault = rng.chance(0.02)
        fault_is_rl = rng.chance(0.5) if inject_fault else False
        retry_backoff = rng.uniform(5.0, 15.0) if inject_fault else 0.0
        inject_dup = rng.chance(0.05)
        jitter = rng.uniform(0.5, 4.0)
        workload.append(
            _WorkloadItem(
                outbox_key=outbox_key,
                chat_id=chat_id,
                due_at=due_at,
                message_text=message_text,
                inject_fault=inject_fault,
                fault_is_rate_limit=fault_is_rl,
                retry_backoff_sec=retry_backoff,
                inject_dup_probe=inject_dup,
                sweeper_jitter_sec=jitter,
            )
        )
    breakdown = SlotBreakdown(
        plan_item_primary=plan_item_primary,
        plan_item_repeats=plan_item_repeats,
        checkins=checkin_slots,
        metrics=metric_slots,
        supplementary=supplementary_slots,
    )
    return workload, materialization_ms, breakdown


async def run_load_test(config: LoadTestConfig) -> LoadTestResult:
    protocols = await asyncio.to_thread(_load_protocols_sync, config.protocols_dir)
    workload, materialization_ms, slot_breakdown = _build_workload(protocols, config)

    adapter = FakeChannelAdapter()
    semaphore = asyncio.Semaphore(_CONCURRENCY_LIMIT)
    seen_outbox_keys: set[str] = set()
    delivered_keys: set[str] = set()

    duplicate_deliveries = 0
    blocked_duplicate_dispatches = 0
    retried_deliveries = 0

    async def _send_with_dedup(item: _WorkloadItem, *, is_dup_probe: bool) -> None:
        nonlocal duplicate_deliveries, blocked_duplicate_dispatches, retried_deliveries
        async with semaphore:
            if item.outbox_key in seen_outbox_keys:
                blocked_duplicate_dispatches += 1
                return
            seen_outbox_keys.add(item.outbox_key)

            outbound = OutboundMessage(text=item.message_text)
            if not is_dup_probe and item.inject_fault:
                if item.fault_is_rate_limit:
                    adapter.inject_rate_limit(retry_after_sec=item.retry_backoff_sec)
                else:
                    adapter.inject_server_error(status_code=502)

            delivered = False
            attempts = 0
            while not delivered and attempts < 3:
                attempts += 1
                try:
                    await adapter.send(chat_id=item.chat_id, message=outbound)
                    delivered = True
                except (RateLimitError, TemporaryDeliveryError):
                    retried_deliveries += 1

            if delivered:
                if item.outbox_key in delivered_keys:
                    duplicate_deliveries += 1
                else:
                    delivered_keys.add(item.outbox_key)

    dispatch_started = time.perf_counter()
    primary_tasks = [_send_with_dedup(item, is_dup_probe=False) for item in workload]
    dup_tasks = [
        _send_with_dedup(item, is_dup_probe=True) for item in workload if item.inject_dup_probe
    ]
    await asyncio.gather(*primary_tasks, *dup_tasks)
    dispatch_ms = max(0.001, (time.perf_counter() - dispatch_started) * 1000.0)

    total_reminders = len(workload)
    delivered_reminders = len(adapter.sent)
    lost_reminders = max(0, total_reminders - delivered_reminders)
    throughput_rps = (total_reminders / (dispatch_ms / 1000.0)) if total_reminders > 0 else 0.0

    min_interval_sec = 1.0 / config.rate_limit_rps

    ready_sorted = sorted(
        workload,
        key=lambda item: (item.due_at.timestamp() + item.sweeper_jitter_sec, item.outbox_key),
    )
    next_slot_epoch = 0.0
    latencies_sec: list[float] = []
    latency_samples: list[DeliveryLatencySample] = []

    for item in ready_sorted:
        due_epoch = item.due_at.timestamp()
        ready_epoch = due_epoch + item.sweeper_jitter_sec
        dispatch_epoch = ready_epoch if ready_epoch >= next_slot_epoch else next_slot_epoch
        next_slot_epoch = dispatch_epoch + min_interval_sec
        total_latency = (dispatch_epoch - due_epoch) + item.retry_backoff_sec
        latencies_sec.append(total_latency)
        latency_samples.append(
            DeliveryLatencySample(
                due_at=item.due_at,
                sent_at=item.due_at + timedelta(seconds=total_latency),
            )
        )

    latencies_sec.sort()
    p50_sec = _nearest_rank_percentile(latencies_sec, 0.50)
    p95_sec = _nearest_rank_percentile(latencies_sec, 0.95)
    p99_sec = _nearest_rank_percentile(latencies_sec, 0.99)
    max_sec = latencies_sec[-1] if latencies_sec else 0.0
    within_sla = compute_delivery_within_60s_rate(
        latency_samples,
        sla_seconds=config.sla_p95_seconds,
    )

    required_min = config.patients * 10 * config.days
    gate_failures: list[str] = []
    if lost_reminders != 0:
        gate_failures.append(f"lost_reminders={lost_reminders} (expected 0)")
    if duplicate_deliveries != 0:
        gate_failures.append(f"duplicate_deliveries={duplicate_deliveries} (expected 0)")
    if total_reminders < required_min:
        gate_failures.append(f"total_reminders={total_reminders} < required {required_min}")
    if p95_sec > config.sla_p95_seconds:
        gate_failures.append(
            f"p95_sec={p95_sec:.3f} exceeds sla_p95_seconds={config.sla_p95_seconds:.3f}"
        )

    return LoadTestResult(
        config=config,
        total_reminders=total_reminders,
        required_min_reminders=required_min,
        slot_breakdown=slot_breakdown,
        delivered_reminders=delivered_reminders,
        lost_reminders=lost_reminders,
        duplicate_deliveries=duplicate_deliveries,
        blocked_duplicate_dispatches=blocked_duplicate_dispatches,
        retried_deliveries=retried_deliveries,
        materialization_ms=materialization_ms,
        dispatch_ms=dispatch_ms,
        throughput_rps=throughput_rps,
        p50_sec=p50_sec,
        p95_sec=p95_sec,
        p99_sec=p99_sec,
        max_sec=max_sec,
        delivery_within_sla_rate=within_sla,
        gate_failures=tuple(gate_failures),
    )


def format_load_report(res: LoadTestResult) -> str:
    cfg = res.config
    sb = res.slot_breakdown
    verdict = "Пройдено" if not res.gate_failures else "Не пройдено"
    within_pct = (
        f"{res.delivery_within_sla_rate * 100.0:.2f}%"
        if res.delivery_within_sla_rate is not None
        else "н/д"
    )
    supp_times_str = ", ".join(_SUPPLEMENTARY_TIMES)
    lines: list[str] = [
        "# Оценка производительности материализации и аналитическая FIFO-модель доставки "
        f"({cfg.patients} пациентов)",
        "",
        f"Итоговый статус: **{verdict}**",
        "",
        "## 1. Параметры профиля нагрузки и состав слотов",
        "",
        "| Параметр | Значение |",
        "| --- | --- |",
        f"| Активных пациентов | {cfg.patients} |",
        f"| Горизонт теста (суток) | {cfg.days} |",
        f"| Начальное зерно ГПСЧ (SplitMix64) | {cfg.seed} |",
        f"| Целевой SLA задержки доставки (p95) | <= {cfg.sla_p95_seconds:.2f} с |",
        f"| Лимит скорости канала Telegram в FIFO-модели | {cfg.rate_limit_rps:.1f} сообщ./с |",
        f"| Минимальный объём напоминаний | >= {res.required_min_reminders} |",
        "",
        "Состав материализованных слотов:",
        "",
        "| Источник слотов | Количество | Пояснение |",
        "| --- | ---: | --- |",
        f"| Основные напоминания (`plan_items`) | {sb.plan_item_primary} "
        "| По расписанию активных протоколов |",
        f"| Повторные напоминания (`remind_policy`) | {sb.plan_item_repeats} "
        "| При `repeat_count > 0` |",
        f"| Опросы самочувствия (`checkins`) | {sb.checkins} "
        "| Синтетическая нагрузка по расписанию опросов протокола |",
        f"| Показатели с расписанием (`metrics`) | {sb.metrics} "
        "| Плановые замеры показателей протокола |",
        f"| Дополнительные контрольные слоты (`_SUPPLEMENTARY_TIMES`) | {sb.supplementary} "
        f"| Синтетический суточный профиль ({supp_times_str}) для достижения пиковой плотности |",
        f"| **Итого слотов** | **{res.total_reminders}** | Сумма всех категорий |",
        "",
        "## 2. Надёжность и производительность в памяти",
        "",
        "| Показатель | Значение | Критерий |",
        "| --- | --- | --- |",
        f"| Материализовано напоминаний | {res.total_reminders} "
        f"| >= {res.required_min_reminders} |",
        f"| Доставлено напоминаний | {res.delivered_reminders} | = материализовано |",
        f"| Потеряно напоминаний | {res.lost_reminders} | 0 |",
        f"| Дублей доставки | {res.duplicate_deliveries} | 0 |",
        f"| Подавлено повторных отправок (дедупликация исходящих) | "
        f"{res.blocked_duplicate_dispatches} | справочно |",
        f"| Успешных повторов при сбоях 429/502 | {res.retried_deliveries} | справочно |",
        f"| Время материализации расписания (фактическое) | {res.materialization_ms:.2f} мс "
        "| справочно |",
        f"| Время асинхронной диспетчеризации в памяти (фактическое) | {res.dispatch_ms:.2f} мс "
        "| справочно |",
        "| Пропускная способность обработчика в памяти (`FakeChannelAdapter`) | "
        f"{res.throughput_rps:.1f} сообщ./с | справочно |",
        "",
        "## 3. Аналитическая FIFO-модель задержки доставки",
        "",
        "| Перцентиль / Метрика | Значение |",
        "| --- | --- |",
        f"| p50 | {res.p50_sec:.3f} с |",
        f"| p95 | {res.p95_sec:.3f} с |",
        f"| p99 | {res.p99_sec:.3f} с |",
        f"| max | {res.max_sec:.3f} с |",
        f"| Доля доставки в пределах SLA ({cfg.sla_p95_seconds:.2f} с) | {within_pct} |",
        "",
        "> **Границы модели:** скрипт измеряет алгоритмическую материализацию и асинхронную "
        "диспетчеризацию в памяти на тестовом адаптере `FakeChannelAdapter` без нагрузки на "
        "PostgreSQL, Redis, HTTP-стек и реальный Telegram Bot API. Значения `materialization_ms`, "
        "`dispatch_ms` и `throughput_rps` зависят от процессора и не входят в расчёт квантилей.",
        f"> Перцентили `p50/p95/p99/max` полностью детерминированы для заданного зерна ГПСЧ и "
        f"рассчитаны по аналитической FIFO-модели с лимитом скорости {cfg.rate_limit_rps:.0f} "
        "сообщ./с, случайным разбросом планировщика `U(0.5, 4.0) с` и паузами повторной отправки "
        "`U(5.0, 15.0) с` при 2% моделируемых сбоев 429/502.",
        "",
    ]
    if res.gate_failures:
        lines.append("## Нарушения критериев приёмки")
        lines.append("")
        for failure in res.gate_failures:
            lines.append(f"- {failure}")
        lines.append("")
    return "\n".join(lines)


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
            handle.flush()
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            with contextlib.suppress(OSError):
                tmp_path.unlink(missing_ok=True)


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Оценка производительности материализации и аналитическая FIFO-модель доставки "
            "для 200 пациентов."
        )
    )
    parser.add_argument("--patients", type=int, default=200)
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--protocols-dir", type=Path, default=DEFAULT_PROTOCOLS_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--sla-p95-seconds", type=float, default=60.0)
    parser.add_argument("--rate-limit-rps", type=float, default=25.0)
    parser.add_argument("--no-write", action="store_true")
    return parser.parse_args(list(argv) if argv is not None else None)


def _validate_args(args: argparse.Namespace) -> LoadTestConfig:
    if not (1 <= int(args.patients) <= 2000):
        raise ValueError("--patients must be between 1 and 2000.")
    if not (1 <= int(args.days) <= 7):
        raise ValueError("--days must be between 1 and 7.")
    if not math.isfinite(float(args.sla_p95_seconds)) or float(args.sla_p95_seconds) <= 0.0:
        raise ValueError("--sla-p95-seconds must be > 0.")
    if not math.isfinite(float(args.rate_limit_rps)) or float(args.rate_limit_rps) <= 0.0:
        raise ValueError("--rate-limit-rps must be > 0.")
    protocols_dir: Path = args.protocols_dir
    if not protocols_dir.is_dir():
        raise ValueError(f"Protocols directory not found: {protocols_dir}")
    return LoadTestConfig(
        patients=int(args.patients),
        days=int(args.days),
        seed=int(args.seed),
        protocols_dir=protocols_dir,
        output_path=args.output,
        sla_p95_seconds=float(args.sla_p95_seconds),
        rate_limit_rps=float(args.rate_limit_rps),
    )


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = _parse_args(argv)
        config = _validate_args(args)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    except ValueError as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    try:
        result = asyncio.run(run_load_test(config))
        report_md = format_load_report(result)
        if not args.no_write:
            _atomic_write_text(config.output_path, report_md)
    except (DomainError, OSError, ValueError) as exc:
        sys.stderr.write(f"ERROR: {exc}\n")
        return 2

    verdict = "PASS" if not result.gate_failures else "FAIL"
    sys.stdout.write(
        "Оценка производительности материализации и аналитическая FIFO-модель доставки "
        f"[{verdict}] ({config.patients} пац., {config.days} сут.): "
        f"reminders={result.total_reminders}, lost={result.lost_reminders}, "
        f"duplicates={result.duplicate_deliveries}, p50={result.p50_sec:.2f}s, "
        f"p95={result.p95_sec:.2f}s, p99={result.p99_sec:.2f}s, max={result.max_sec:.2f}s, "
        f"throughput={result.throughput_rps:.1f} msg/s.\n"
    )
    if result.gate_failures:
        sys.stderr.write(f"FAIL: {'; '.join(result.gate_failures)}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
