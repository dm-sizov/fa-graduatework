from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Annotated
from uuid import UUID

import typer
from sqlalchemy.exc import SQLAlchemyError

from domain.errors import DomainError
from domain.ids import DoctorId

if TYPE_CHECKING:
    from application.auth import DoctorProfile
    from application.plans import ImportProtocolsResult
    from application.uow import UnitOfWorkFactory
    from infrastructure.clock import Clock

_DEFAULT_PROTOCOLS_DIR: Path = Path("protocols")

app = typer.Typer(
    name="adherence",
    help="Administrative CLI for fa-graduatework.",
    pretty_exceptions_show_locals=False,
)


@app.callback(invoke_without_command=True)
def cli_callback(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())
        raise typer.Exit(code=0)


@asynccontextmanager
async def _open_runtime() -> AsyncIterator[tuple[UnitOfWorkFactory, Clock]]:
    from application.uow import UnitOfWorkFactory
    from infrastructure.clock import SystemClock
    from infrastructure.config import get_settings
    from infrastructure.db.session import create_engine, create_session_factory

    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        yield UnitOfWorkFactory(create_session_factory(engine)), SystemClock()
    finally:
        await engine.dispose()


async def _run_create_doctor(name: str, email: str, password: str) -> DoctorProfile:
    from application.auth import create_doctor as create_doctor_service

    async with _open_runtime() as (uow_factory, clock):
        return await create_doctor_service(
            uow_factory, clock, name=name, email=email, password=password
        )


async def _run_seed_protocols(protocols_dir: Path) -> ImportProtocolsResult:
    from application.plans import import_system_protocols

    async with _open_runtime() as (uow_factory, clock):
        return await import_system_protocols(uow_factory, clock, protocols_dir=protocols_dir)


def _write_csv_file(output: Path, csv_text: str) -> int:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(csv_text, encoding="utf-8")
    return max(0, len(csv_text.splitlines()) - 1)


async def _run_export_csv(output: Path, days: int, doctor_id: DoctorId | None) -> int:
    from application.metrics import export_anonymized_csv

    async with _open_runtime() as (uow_factory, clock):
        csv_text = await export_anonymized_csv(
            uow_factory,
            clock,
            doctor_id=doctor_id,
            days=days,
            actor_kind="admin_cli",
        )
    return await asyncio.to_thread(_write_csv_file, output, csv_text)


@app.command("create-doctor")
def create_doctor(
    name: Annotated[str, typer.Option("--name", help="Doctor display name.")],
    email: Annotated[str, typer.Option("--email", help="Doctor login email.")],
    password: Annotated[
        str | None,
        typer.Option("--password", help="Doctor password (prompted securely if omitted)."),
    ] = None,
) -> None:
    """Create a doctor account in PostgreSQL."""
    resolved_password = (
        password
        if password is not None
        else str(typer.prompt("Password", hide_input=True, confirmation_prompt=True))
    )
    try:
        profile = asyncio.run(_run_create_doctor(name, email, resolved_password))
    except DomainError as exc:
        typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(code=1) from None
    except (SQLAlchemyError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Created doctor {profile.id} ({profile.email})")


@app.command("seed-protocols")
def seed_protocols(
    protocols_dir: Annotated[
        Path,
        typer.Option("--protocols-dir", help="Directory containing YAML protocol templates."),
    ] = _DEFAULT_PROTOCOLS_DIR,
) -> None:
    """Import YAML protocol templates into PostgreSQL."""
    if not protocols_dir.is_dir():
        typer.echo(f"Error: protocols directory not found: {protocols_dir}", err=True)
        raise typer.Exit(code=1)
    try:
        res = asyncio.run(_run_seed_protocols(protocols_dir))
    except DomainError as exc:
        typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(code=1) from None
    except (SQLAlchemyError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Loaded {res.loaded} protocols: {res.inserted} inserted, {res.skipped} skipped.")


@app.command("export-csv")
def export_csv(
    output: Annotated[Path, typer.Option("--output", "-o", help="Destination CSV file path.")],
    days: Annotated[
        int,
        typer.Option("--days", min=1, max=365, help="Lookback window in days."),
    ] = 30,
    doctor_id: Annotated[
        UUID | None,
        typer.Option("--doctor-id", help="Optional doctor UUID filter."),
    ] = None,
) -> None:
    """Export pseudonymized adherence metrics to CSV."""
    resolved_doctor_id = DoctorId(doctor_id) if doctor_id is not None else None
    try:
        rows = asyncio.run(_run_export_csv(output, days, resolved_doctor_id))
    except DomainError as exc:
        typer.echo(f"Error [{exc.code}]: {exc.message}", err=True)
        raise typer.Exit(code=1) from None
    except (SQLAlchemyError, OSError) as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Exported CSV to {output} ({rows} rows).")


def main() -> None:
    app()


if __name__ == "__main__":
    main()


__all__ = ["app", "create_doctor", "export_csv", "main", "seed_protocols"]
