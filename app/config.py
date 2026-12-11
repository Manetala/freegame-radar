from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator


class ConfigError(RuntimeError):
    """Raised when the application configuration is invalid or incomplete."""


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")

    discord_webhook_url: str | None = None
    check_interval_minutes: int = Field(default=15, ge=5)
    store_country: str = "PL"
    store_locale: str = "pl-PL"
    timezone: str = "Europe/Warsaw"
    database_path: Path = Path("data/freegame_radar.db")
    log_level: str = "INFO"

    http_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    http_retries: int = Field(default=3, ge=0, le=10)
    http_backoff_seconds: float = Field(default=1.5, ge=0, le=60)
    request_pause_seconds: float = Field(default=0.4, ge=0, le=30)
    max_notifications_per_run: int = Field(default=10, ge=1, le=50)

    @field_validator("store_country")
    @classmethod
    def _country(cls, value: str) -> str:
        value = value.strip().upper()
        if len(value) != 2:
            raise ValueError("STORE_COUNTRY must be a two-letter country code")
        return value

    @field_validator("store_locale")
    @classmethod
    def _locale(cls, value: str) -> str:
        value = value.strip()
        if "-" not in value:
            raise ValueError("STORE_LOCALE must look like pl-PL")
        return value

    @field_validator("timezone")
    @classmethod
    def _timezone(cls, value: str) -> str:
        value = value.strip()
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @field_validator("log_level")
    @classmethod
    def _log_level(cls, value: str) -> str:
        value = value.strip().upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return value

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        *,
        load_file: bool = True,
    ) -> "Settings":
        if load_file:
            load_dotenv(dotenv_path=Path(".env"), override=False)

        source: Mapping[str, str] = env if env is not None else os.environ

        def text(name: str, default: str) -> str:
            return (source.get(name) or default).strip()

        raw_webhook = (source.get("DISCORD_WEBHOOK_URL") or "").strip()

        return cls(
            discord_webhook_url=raw_webhook or None,
            check_interval_minutes=int(text("CHECK_INTERVAL_MINUTES", "15")),
            store_country=text("STORE_COUNTRY", "PL"),
            store_locale=text("STORE_LOCALE", "pl-PL"),
            timezone=text("TIMEZONE", "Europe/Warsaw"),
            database_path=Path(text("DATABASE_PATH", "data/freegame_radar.db")),
            log_level=text("LOG_LEVEL", "INFO"),
            http_timeout_seconds=float(text("HTTP_TIMEOUT_SECONDS", "15")),
            http_retries=int(text("HTTP_RETRIES", "3")),
            http_backoff_seconds=float(text("HTTP_BACKOFF_SECONDS", "1.5")),
            request_pause_seconds=float(text("REQUEST_PAUSE_SECONDS", "0.4")),
            max_notifications_per_run=int(text("MAX_NOTIFICATIONS_PER_RUN", "10")),
        )

    @property
    def webhook_configured(self) -> bool:
        return bool(self.discord_webhook_url)

    def require_webhook(self) -> str:
        """Return the webhook URL or raise a configuration error.

        The URL is never included in the exception message so it cannot leak into
        logs or GitHub Actions output.
        """
        if not self.discord_webhook_url:
            raise ConfigError(
                "DISCORD_WEBHOOK_URL is not configured. "
                "Add it as a GitHub repository secret or to a local .env file."
            )
        return self.discord_webhook_url
