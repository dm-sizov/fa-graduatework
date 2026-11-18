from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import typer

__all__ = ["app"]


def __getattr__(name: str) -> typer.Typer:
    if name == "app":
        from cli.main import app

        return app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
