from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner

import cli.main as cli_module
from application.auth import DoctorProfile
from application.metrics.service import export_anonymized_csv
from application.plans import ImportProtocolsResult
from application.uow import UnitOfWorkFactory
from cli.main import app
from domain.errors import ConflictError, NotFoundError, ValidationError
from domain.ids import DoctorId
from infrastructure.clock import Clock, MutableClock
from infrastructure.db.models import DoctorAudit

runner = CliRunner()
_SRC_DIR = Path(__file__).resolve().parents[2] / "src"


def _cli_subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    existing_pythonpath = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = (
        f"{_SRC_DIR}{os.pathsep}{existing_pythonpath}" if existing_pythonpath else str(_SRC_DIR)
    )
    return env


def test_cli_help_lists_all_subcommands() -> None:
    result = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "create-doctor" in result.output
    assert "seed-protocols" in result.output
    assert "export-csv" in result.output


def test_cli_no_args_prints_help_and_exits_0() -> None:
    result = runner.invoke(app, [])

    assert result.exit_code == 0
    assert "create-doctor" in result.output
    assert "seed-protocols" in result.output
    assert "export-csv" in result.output


def test_cli_unknown_command_and_option_exit_2() -> None:
    unknown_cmd = runner.invoke(app, ["does-not-exist"])
    assert unknown_cmd.exit_code == 2

    unknown_opt = runner.invoke(app, ["--no-such-option"])
    assert unknown_opt.exit_code == 2


def test_cli_pretty_exceptions_hide_locals() -> None:
    assert app.pretty_exceptions_show_locals is False


def test_create_doctor_success_and_conflict_never_echoes_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    help_result = runner.invoke(app, ["create-doctor", "--help"])
    assert help_result.exit_code == 0

    doc_id = DoctorId(UUID("11111111-1111-1111-1111-111111111111"))
    captured: list[tuple[str, str, str]] = []

    async def _fake_create_ok(name: str, email: str, password: str) -> DoctorProfile:
        captured.append((name, email, password))
        return DoctorProfile(
            id=doc_id,
            name=name,
            email=email,
            telegram_bound=False,
            llm_enabled=False,
            is_active=True,
            created_at=datetime(2026, 12, 12, 10, 0, tzinfo=UTC),
        )

    monkeypatch.setattr(cli_module, "_run_create_doctor", _fake_create_ok)
    ok_result = runner.invoke(
        app,
        [
            "create-doctor",
            "--name",
            "Synthetic Doctor",
            "--email",
            "doc@example.test",
            "--password",
            "s3cr3t-pass",
        ],
    )
    assert ok_result.exit_code == 0
    assert str(doc_id) in ok_result.output
    assert "doc@example.test" in ok_result.output
    assert "s3cr3t-pass" not in ok_result.output
    assert captured == [("Synthetic Doctor", "doc@example.test", "s3cr3t-pass")]

    async def _fake_create_conflict(name: str, email: str, password: str) -> DoctorProfile:
        del name, email, password
        raise ConflictError("Doctor with this email already exists.")

    monkeypatch.setattr(cli_module, "_run_create_doctor", _fake_create_conflict)
    err_result = runner.invoke(
        app,
        [
            "create-doctor",
            "--name",
            "Synthetic Doctor",
            "--email",
            "doc@example.test",
            "--password",
            "s3cr3t-pass",
        ],
    )
    assert err_result.exit_code == 1
    assert "CONFLICT" in err_result.output
    assert "s3cr3t-pass" not in err_result.output


def test_seed_protocols_success_and_missing_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _fake_seed(protocols_dir: Path) -> ImportProtocolsResult:
        assert protocols_dir == tmp_path
        return ImportProtocolsResult(loaded=3, inserted=2, skipped=1, template_ids=())

    monkeypatch.setattr(cli_module, "_run_seed_protocols", _fake_seed)
    ok_result = runner.invoke(app, ["seed-protocols", "--protocols-dir", str(tmp_path)])
    assert ok_result.exit_code == 0
    assert "Loaded 3 protocols: 2 inserted, 1 skipped." in ok_result.output

    missing_dir = tmp_path / "does_not_exist"
    missing_result = runner.invoke(app, ["seed-protocols", "--protocols-dir", str(missing_dir)])
    assert missing_result.exit_code == 1
    assert "not found" in missing_result.output.lower()


def test_export_csv_success_errors_and_days_validation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    out_path = tmp_path / "metrics.csv"
    doc_uuid = UUID("22222222-2222-2222-2222-222222222222")
    calls: list[tuple[Path, int, DoctorId | None]] = []

    async def _fake_export(output: Path, days: int, doctor_id: DoctorId | None) -> int:
        calls.append((output, days, doctor_id))
        return 7

    monkeypatch.setattr(cli_module, "_run_export_csv", _fake_export)
    ok_result = runner.invoke(
        app,
        ["export-csv", "-o", str(out_path), "--days", "14", "--doctor-id", str(doc_uuid)],
    )
    assert ok_result.exit_code == 0
    assert str(out_path) in ok_result.output
    assert "7 rows" in ok_result.output
    assert calls == [(out_path, 14, DoctorId(doc_uuid))]

    async def _fake_export_domain_error(output: Path, days: int, doctor_id: DoctorId | None) -> int:
        del output, days, doctor_id
        raise ValidationError("Invalid days window.")

    monkeypatch.setattr(cli_module, "_run_export_csv", _fake_export_domain_error)
    err_result = runner.invoke(app, ["export-csv", "-o", str(out_path)])
    assert err_result.exit_code == 1
    assert "VALIDATION_ERROR" in err_result.output

    invalid_low = runner.invoke(app, ["export-csv", "-o", str(out_path), "--days", "0"])
    assert invalid_low.exit_code == 2

    invalid_high = runner.invoke(app, ["export-csv", "-o", str(out_path), "--days", "366"])
    assert invalid_high.exit_code == 2


def test_module_entrypoint_zero_warnings_and_import_not_shadowed() -> None:
    assert cli_module.app is app

    completed_help = subprocess.run(
        [sys.executable, "-W", "error", "-m", "cli.main", "--help"],
        capture_output=True,
        text=True,
        env=_cli_subprocess_env(),
        check=False,
    )
    assert completed_help.returncode == 0
    assert completed_help.stderr == ""
    assert "create-doctor" in completed_help.stdout

    completed_no_args = subprocess.run(
        [sys.executable, "-W", "error", "-m", "cli.main"],
        capture_output=True,
        text=True,
        env=_cli_subprocess_env(),
        check=False,
    )
    assert completed_no_args.returncode == 0
    assert completed_no_args.stderr == ""
    assert "create-doctor" in completed_no_args.stdout


def test_def088_cli_handles_db_and_os_errors(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:

    async def _raise_db_err(*_args: object, **_kwargs: object) -> object:
        raise OperationalError("SELECT 1", {}, RuntimeError("db unavailable"))

    monkeypatch.setattr(cli_module, "_run_create_doctor", _raise_db_err)
    r_doc = runner.invoke(
        app,
        [
            "create-doctor",
            "--name",
            "Doc",
            "--email",
            "d@example.test",
            "--password",
            "StrongPass123!",
        ],
    )
    assert r_doc.exit_code == 1
    assert "Error:" in r_doc.output

    monkeypatch.setattr(cli_module, "_run_seed_protocols", _raise_db_err)
    r_seed = runner.invoke(app, ["seed-protocols", "--protocols-dir", str(tmp_path)])
    assert r_seed.exit_code == 1
    assert "Error:" in r_seed.output

    monkeypatch.setattr(cli_module, "_run_export_csv", _raise_db_err)
    r_csv = runner.invoke(app, ["export-csv", "-o", str(tmp_path / "out.csv")])
    assert r_csv.exit_code == 1
    assert "Error:" in r_csv.output


def test_def030_export_csv_validates_doctor_and_audits_admin_cli(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:

    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    clock = MutableClock(now)
    doc_id = DoctorId(UUID("33333333-3333-3333-3333-333333333333"))

    class _CsvSession:
        def __init__(self, doc_found: object) -> None:
            self._doc_found = doc_found
            self.added: list[object] = []
            self.committed = False

        async def scalar(self, stmt: object) -> object:
            del stmt
            return self._doc_found

        async def execute(self, stmt: object) -> SimpleNamespace:
            del stmt
            return SimpleNamespace(all=lambda: [])

        def add(self, obj: object) -> None:
            self.added.append(obj)

        async def commit(self) -> None:
            self.committed = True

    class _CsvUoW:
        def __init__(self, session: _CsvSession) -> None:
            self.session = session

        async def __aenter__(self) -> _CsvUoW:
            return self

        async def __aexit__(self, *_: object) -> None:
            return None

        async def commit(self) -> None:
            await self.session.commit()

    missing_sess = _CsvSession(doc_found=None)
    with pytest.raises(NotFoundError):
        asyncio.run(
            export_anonymized_csv(
                cast(UnitOfWorkFactory, lambda: _CsvUoW(missing_sess)),
                clock,
                doctor_id=doc_id,
                days=30,
                actor_kind="admin_cli",
            )
        )
    assert missing_sess.committed is False
    assert missing_sess.added == []

    ok_sess = _CsvSession(doc_found=doc_id)

    @asynccontextmanager
    async def _fake_open_runtime() -> AsyncIterator[tuple[UnitOfWorkFactory, Clock]]:
        yield cast(UnitOfWorkFactory, lambda: _CsvUoW(ok_sess)), clock

    monkeypatch.setattr(cli_module, "_open_runtime", _fake_open_runtime)
    out_file = tmp_path / "admin_export.csv"
    rows = asyncio.run(cli_module._run_export_csv(out_file, 30, doc_id))
    assert rows == 0
    assert out_file.exists()
    assert len(ok_sess.added) == 1
    assert isinstance(ok_sess.added[0], DoctorAudit)
    assert ok_sess.added[0].actor_kind == "admin_cli"
    assert ok_sess.added[0].doctor_id == doc_id
