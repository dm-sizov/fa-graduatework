"""Юнит-тесты защитных барьеров сидера, офлайн-симуляции, нагрузочного скрипта и оценки виньеток."""

from __future__ import annotations

import csv
import importlib.util
import io
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, cast

import pytest

from domain.protocol.schema import TriageLevel

REPO_ROOT: Path = Path(__file__).resolve().parents[2]
SCRIPTS_DIR: Path = REPO_ROOT / "scripts"


class _CliScriptModule(Protocol):
    def main(self, argv: Sequence[str] | None = None) -> int: ...


class _SimScriptModule(_CliScriptModule, Protocol):
    def _assign_cohorts(self, patient_count: int) -> list[str]: ...


class _EvalVignettesModule(_CliScriptModule, Protocol):
    VignetteEvaluation: type[object]
    ProtocolSlug: type[object]

    def compute_split_metrics(self, evaluations: Sequence[object]) -> object: ...
    def evaluate_gates(
        self, dev_metrics: object, holdout_metrics: object, total_metrics: object
    ) -> tuple[str, ...]: ...
    def _metric_rows(
        self, split_label: str, metrics: object
    ) -> list[tuple[str, str, str, str, str]]: ...
    def _fmt_rate(self, value: float | None) -> str: ...


def _load_script_module(module_name: str, script_path: Path) -> _CliScriptModule:
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return cast(_CliScriptModule, module)


@pytest.mark.parametrize("prod_env", ["prod", "PROD", " Prod "])
def test_seed_blocks_prod_environment_unconditionally(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prod_env: str,
) -> None:
    seed_mod = _load_script_module("seed_script_prod_guard", SCRIPTS_DIR / "seed.py")
    monkeypatch.setenv("APP_ENV", prod_env)
    monkeypatch.setenv("ALLOW_DEMO_SEED", "true")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://adherence:demo@localhost:5432/adherence"
    )

    called = False

    def _forbid_engine(*_args: object, **_kwargs: object) -> object:
        nonlocal called
        called = True
        raise AssertionError("DB engine must not be created when APP_ENV=prod.")

    monkeypatch.setattr(seed_mod, "create_engine", _forbid_engine)

    exit_code_dry = seed_mod.main(["--allow-non-demo", "--dry-run"])
    captured_dry = capsys.readouterr()

    assert exit_code_dry == 2
    assert "prod" in captured_dry.err.lower()
    assert not called

    exit_code_live = seed_mod.main(["--allow-non-demo"])
    captured_live = capsys.readouterr()

    assert exit_code_live == 2
    assert "prod" in captured_live.err.lower()
    assert not called


def test_seed_requires_allow_demo_seed_flag(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_mod = _load_script_module("seed_script_flag_guard", SCRIPTS_DIR / "seed.py")
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("ALLOW_DEMO_SEED", "false")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://adherence:demo@localhost:5432/adherence"
    )

    exit_code = seed_mod.main(["--dry-run"])
    captured = capsys.readouterr()

    assert exit_code == 2
    assert "ALLOW_DEMO_SEED" in captured.err


def test_seed_guards_non_demo_database_name(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed_mod = _load_script_module("seed_script_dbname_guard", SCRIPTS_DIR / "seed.py")
    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("ALLOW_DEMO_SEED", "true")
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost:5432/clinic_live")
    monkeypatch.delenv("DEMO_DOCTOR_PASSWORD", raising=False)

    blocked_code = seed_mod.main(["--dry-run"])
    blocked_out = capsys.readouterr()
    assert blocked_code == 2
    assert "clinic_live" in blocked_out.err

    allowed_code = seed_mod.main(["--allow-non-demo", "--dry-run"])
    allowed_out = capsys.readouterr()
    assert allowed_code == 0
    assert "clinic_live" in allowed_out.out


@pytest.mark.parametrize("bad_passcode", ["short", "         "])
def test_seed_rejects_invalid_doctor_password_without_echo(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bad_passcode: str,
) -> None:
    seed_mod = _load_script_module("seed_script_pass_guard", SCRIPTS_DIR / "seed.py")
    monkeypatch.setenv("APP_ENV", "demo")
    monkeypatch.setenv("ALLOW_DEMO_SEED", "true")
    monkeypatch.setenv(
        "DATABASE_URL", "postgresql+asyncpg://adherence:demo@localhost:5432/adherence"
    )
    monkeypatch.delenv("DEMO_DOCTOR_PASSWORD", raising=False)

    exit_code = seed_mod.main(["--doctor-password", bad_passcode, "--dry-run"])
    captured = capsys.readouterr()

    assert exit_code == 2
    if bad_passcode.strip():
        assert bad_passcode not in captured.err
        assert bad_passcode not in captured.out


def test_simulation_is_deterministic_and_writes_valid_reports(
    tmp_path: Path,
) -> None:
    sim_mod = _load_script_module("simulate_days_script_test", SCRIPTS_DIR / "simulate_days.py")
    out_dir_1 = tmp_path / "run_1"
    out_dir_2 = tmp_path / "run_2"

    code_1 = sim_mod.main(
        ["--days", "5", "--patients", "6", "--seed", "42", "--output-dir", str(out_dir_1)]
    )
    code_2 = sim_mod.main(
        ["--days", "5", "--patients", "6", "--seed", "42", "--output-dir", str(out_dir_2)]
    )
    assert code_1 == 0
    assert code_2 == 0

    md_1 = (out_dir_1 / "simulation_report.md").read_bytes()
    md_2 = (out_dir_2 / "simulation_report.md").read_bytes()
    csv_1 = (out_dir_1 / "simulation_report.csv").read_bytes()
    csv_2 = (out_dir_2 / "simulation_report.csv").read_bytes()

    assert md_1 == md_2
    assert csv_1 == csv_2

    md_text = md_1.decode("utf-8")
    assert "**Пройдено**" in md_text
    assert "M/M/c" in md_text
    assert "До внедрения" in md_text
    assert "После внедрения" in md_text
    assert "Априорные сценарные параметры моделирования" in md_text
    assert "μ_eff" in md_text

    rows = list(csv.DictReader(io.StringIO(csv_1.decode("utf-8"))))
    assert rows
    metrics_index = {(r["record_type"], r["group"], r["metric"]): r["value"] for r in rows}
    assert metrics_index[("reliability", "overall", "lost_reminders")] == "0"
    assert metrics_index[("reliability", "overall", "duplicate_deliveries")] == "0"
    assert metrics_index[("reliability", "overall", "duplicate_adherence_events")] == "0"
    assert metrics_index[("queueing", "adjusted_mu_eff", "effective_mu_per_hour")] != ""

    for row in rows:
        if row["metric"].endswith("_rate") and row["value"] != "":
            parsed = float(row["value"])
            assert 0.0 <= parsed <= 1.0


def test_simulation_csv_emits_empty_string_for_none_metrics(tmp_path: Path) -> None:
    sim_mod = _load_script_module("simulate_days_empty_cohort", SCRIPTS_DIR / "simulate_days.py")
    out_dir = tmp_path / "small"
    code = sim_mod.main(
        ["--days", "2", "--patients", "2", "--seed", "42", "--output-dir", str(out_dir)]
    )
    assert code == 0

    rows = list(csv.DictReader(io.StringIO((out_dir / "simulation_report.csv").read_text("utf-8"))))
    metrics_index = {(r["record_type"], r["group"], r["metric"]): r["value"] for r in rows}
    assert metrics_index[("cohort", "low_adherence", "patients")] == "0"
    assert metrics_index[("cohort", "low_adherence", "adherence_rate")] == ""
    assert metrics_index[("cohort", "low_adherence", "on_time_rate")] == ""
    assert metrics_index[("cohort", "low_adherence", "delivery_within_60s_rate")] == ""
    assert metrics_index[("cohort", "low_adherence", "remote_resolution_rate")] == ""


def test_simulation_unstable_queue_quiet_hours_and_cohort_apportionment(
    tmp_path: Path,
) -> None:
    sim_mod = cast(
        _SimScriptModule,
        _load_script_module("simulate_days_unstable_test", SCRIPTS_DIR / "simulate_days.py"),
    )

    cohorts_50 = sim_mod._assign_cohorts(50)
    assert len(cohorts_50) == 50
    assert cohorts_50.count("high_adherence") == 20
    assert cohorts_50.count("moderate_adherence") == 18
    assert cohorts_50.count("low_adherence") == 7
    assert cohorts_50.count("high_risk_symptoms") == 5

    out_dir = tmp_path / "unstable"
    exit_code = sim_mod.main(
        [
            "--days",
            "5",
            "--patients",
            "6",
            "--seed",
            "42",
            "--queue-arrival-rate",
            "14.0",
            "--output-dir",
            str(out_dir),
        ]
    )
    assert exit_code == 0

    csv_text = (out_dir / "simulation_report.csv").read_text(encoding="utf-8")
    md_text = (out_dir / "simulation_report.md").read_text(encoding="utf-8")

    rows = list(csv.DictReader(io.StringIO(csv_text)))
    metrics_index = {(r["record_type"], r["group"], r["metric"]): r["value"] for r in rows}

    assert int(metrics_index[("reliability", "overall", "quiet_hours_shifted")]) > 0
    assert metrics_index[("queueing", "base", "p_wait_before")] == ""
    assert metrics_index[("queueing", "base", "w_q_before_min")] == ""
    assert metrics_index[("queueing", "base", "l_q_before")] == ""
    assert metrics_index[("queueing", "base", "w_q_reduction_pct")] == ""
    assert "| Вероятность ожидания P_wait | н/д |" in md_text
    p_wait_line = next(
        line for line in md_text.splitlines() if line.startswith("| Вероятность ожидания P_wait |")
    )
    assert "п.п." not in p_wait_line
    assert p_wait_line.rstrip().endswith("| н/д |")


@pytest.mark.parametrize(
    "bad_argv",
    [
        ["--days", "0", "--no-write"],
        ["--patients", "0", "--no-write"],
    ],
)
def test_simulation_rejects_invalid_cli_arguments(
    bad_argv: list[str],
) -> None:
    sim_mod = _load_script_module("simulate_days_bad_args", SCRIPTS_DIR / "simulate_days.py")
    assert sim_mod.main(bad_argv) == 2


def test_load_benchmark_passes_for_small_cohort_and_writes_report(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    load_mod = _load_script_module("load_test_script_ok", SCRIPTS_DIR / "load_test.py")
    report_path = tmp_path / "load_report.md"

    exit_code = load_mod.main(
        ["--patients", "20", "--days", "1", "--seed", "42", "--output", str(report_path)]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert report_path.is_file()
    report_text = report_path.read_text(encoding="utf-8")
    assert "**Пройдено**" in report_text
    assert (
        "Оценка производительности материализации и аналитическая FIFO-модель доставки"
        in report_text
    )
    assert "_SUPPLEMENTARY_TIMES" in report_text
    for token in ("p50", "p95", "p99", "max"):
        assert token in report_text

    report_path_2 = tmp_path / "load_report_2.md"
    exit_code_2 = load_mod.main(
        ["--patients", "20", "--days", "1", "--seed", "42", "--output", str(report_path_2)]
    )
    capsys.readouterr()
    assert exit_code_2 == 0
    report_text_2 = report_path_2.read_text(encoding="utf-8")
    for metric in ("p50", "p95", "p99", "max"):
        line_1 = next(ln for ln in report_text.splitlines() if ln.startswith(f"| {metric} |"))
        line_2 = next(ln for ln in report_text_2.splitlines() if ln.startswith(f"| {metric} |"))
        assert line_1 == line_2

    assert "lost=0" in captured.out
    assert "duplicates=0" in captured.out
    match = re.search(r"reminders=(\d+)", captured.out)
    assert match is not None
    assert int(match.group(1)) >= 200


def test_load_benchmark_fails_when_sla_is_impossible(
    capsys: pytest.CaptureFixture[str],
) -> None:
    load_mod = _load_script_module("load_test_script_fail", SCRIPTS_DIR / "load_test.py")
    exit_code = load_mod.main(["--patients", "20", "--sla-p95-seconds", "0.0001", "--no-write"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "FAIL" in captured.err


def test_evaluate_vignettes_writes_deterministic_russian_markdown_report(
    tmp_path: Path,
) -> None:
    vig_mod = _load_script_module(
        "evaluate_vignettes_script_test", SCRIPTS_DIR / "evaluate_vignettes.py"
    )
    out_dir_1 = tmp_path / "run_1"
    out_dir_2 = tmp_path / "run_2"

    rc_1 = vig_mod.main(["--output-dir", str(out_dir_1)])
    rc_2 = vig_mod.main(["--output-dir", str(out_dir_2)])
    assert rc_1 == 0
    assert rc_2 == 0

    md_1 = (out_dir_1 / "vignettes_report.md").read_bytes()
    md_2 = (out_dir_2 / "vignettes_report.md").read_bytes()
    csv_1 = (out_dir_1 / "vignettes_report.csv").read_bytes()
    csv_2 = (out_dir_2 / "vignettes_report.csv").read_bytes()

    assert md_1 == md_2
    assert csv_1 == csv_2

    md_text = md_1.decode("utf-8")
    assert "Итоговый статус: **Пройдено**" in md_text
    assert "## 1. Сводные метрики" in md_text
    assert "## 2. Разбивка по протоколам" in md_text
    assert "## 3. Матрицы несоответствий" in md_text
    assert "Базовый срез (dev)" in md_text
    assert "Расширенный проверочный срез (holdout)" in md_text
    assert "Обучающая выборка" not in md_text
    assert "Контрольная выборка" not in md_text
    assert "детерминированный регрессионный" in md_text.lower()
    assert "Gate " + "Verdict" not in md_text
    assert "Research " + "prototype" not in md_text


def test_evaluate_vignettes_gates_any_undertriage_and_zero_denominator() -> None:
    vig_mod = cast(
        _EvalVignettesModule,
        _load_script_module(
            "evaluate_vignettes_zero_denom_test", SCRIPTS_DIR / "evaluate_vignettes.py"
        ),
    )
    empty_metrics = vig_mod.compute_split_metrics(())
    assert vig_mod._fmt_rate(None) == "н/д"
    csv_map = {row[2]: row[4] for row in vig_mod._metric_rows("dev", empty_metrics)}
    assert csv_map["accuracy"] == ""
    assert csv_map["urgent_recall"] == ""
    assert csv_map["overtriage_rate"] == ""
    assert csv_map["fail_safe_rate"] == ""

    # Проверяем, что ненулевой any_undertriage фиксируется в evaluate_gates.

    eval_cls = vig_mod.VignetteEvaluation
    slug_enum = vig_mod.ProtocolSlug
    undertriaged = eval_cls(
        vignette_id="syn_non_urgent_under",
        protocol_slug=slug_enum.POST_OP_RECOVERY,
        expected_level=TriageLevel.CONTACT_DOCTOR,
        actual_level=TriageLevel.WATCH,
        expect_fail_safe=False,
        actual_fail_safe=False,
        expected_reason=None,
        actual_reason="rule_match",
        actual_message_key="watch_default",
        matched_rule_codes=(),
        red_flag_phrases=(),
    )
    m = vig_mod.compute_split_metrics((undertriaged,))
    failures = vig_mod.evaluate_gates(m, m, m)
    assert any("any_undertriage=1 != 0" in item for item in failures)
