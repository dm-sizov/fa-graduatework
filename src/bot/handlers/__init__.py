from __future__ import annotations

from aiogram import Router

from bot.handlers import (
    checkin,
    consultation,
    doctor_alerts,
    menu,
    metrics,
    red_flag_guard,
    reminders,
    settings,
    settings_text,
    start,
)
from bot.handlers._common import PhotoDownloader, default_download_photo

ROUTER_ORDER: tuple[str, ...] = (
    "start",
    "doctor_alerts",
    "reminders",
    "settings",
    "red_flag_guard",
    "menu",
    "settings_text",
    "checkin",
    "metrics",
    "consultation",
)


def build_default_routers() -> tuple[Router, ...]:
    """Создаёт набор свежих роутеров бота в строгом порядке безопасности."""
    return (
        start.build_router(),
        doctor_alerts.build_router(),
        reminders.build_router(),
        settings.build_router(),
        red_flag_guard.build_router(),
        menu.build_router(),
        settings_text.build_router(),
        checkin.build_router(),
        metrics.build_router(),
        consultation.build_router(),
    )


__all__ = [
    "ROUTER_ORDER",
    "PhotoDownloader",
    "build_default_routers",
    "default_download_photo",
]
