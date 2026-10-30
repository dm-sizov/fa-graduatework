from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["dev", "test", "demo", "prod"] = "dev"
    app_base_url: str = "http://localhost"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    retention_days: int = Field(default=30, ge=1)
    uploads_dir: Path = Path("/data/uploads")
    demo_clock_offset_seconds: int = 0

    database_url: str = "postgresql+asyncpg://adherence:@localhost:5432/adherence"
    redis_url: str = "redis://localhost:6379/0"

    session_cookie_name: str = "adh_session"
    session_ttl_hours: int = Field(default=24, ge=1)
    session_cookie_secure: bool = False
    trusted_proxy_ips: str = "127.0.0.1,::1,172.16.0.0/12,10.0.0.0/8"
    invite_ttl_hours: int = Field(default=72, ge=1)
    doctor_bind_ttl_seconds: int = Field(default=900, ge=60)

    telegram_bot_token: SecretStr = SecretStr("")
    telegram_bot_username: str = ""
    telegram_mode: Literal["polling", "webhook"] = "polling"
    telegram_webhook_url: str = ""
    telegram_webhook_secret: SecretStr = SecretStr("")

    llm_enabled: bool = False
    llm_provider: Literal["fake", "yandex_gpt"] = "fake"
    yandex_gpt_api_key: SecretStr = SecretStr("")
    yandex_gpt_folder_id: str = ""
    yandex_gpt_model_uri: str = ""
    llm_timeout_seconds: float = Field(default=15.0, gt=0)

    allow_demo_seed: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


__all__ = ["Settings", "get_settings"]
