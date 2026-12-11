from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import ConfigError, Settings
from app.main import build_parser, run


def test_defaults_are_poland_and_warsaw() -> None:
    settings = Settings.from_env(env={}, load_file=False)
    assert settings.store_country == "PL"
    assert settings.store_locale == "pl-PL"
    assert settings.timezone == "Europe/Warsaw"
    assert settings.database_path.as_posix() == "data/freegame_radar.db"


def test_env_overrides() -> None:
    settings = Settings.from_env(
        env={
            "CHECK_INTERVAL_MINUTES": "15",
            "DATABASE_PATH": "data/other.db",
            "LOG_LEVEL": "debug",
        },
        load_file=False,
    )
    assert settings.database_path.as_posix() == "data/other.db"
    assert settings.log_level == "DEBUG"


def test_missing_webhook_is_a_configuration_error() -> None:
    settings = Settings.from_env(env={}, load_file=False)
    with pytest.raises(ConfigError) as error:
        settings.require_webhook()
    assert "DISCORD_WEBHOOK_URL" in str(error.value)


def test_invalid_timezone_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(timezone="Mars/Olympus_Mons")


def test_invalid_log_level_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(log_level="LOUD")


def test_check_without_webhook_returns_config_error() -> None:
    args = build_parser().parse_args(["--check"])
    settings = Settings.from_env(env={}, load_file=False)
    assert run(args, settings=settings) == 2


def test_init_db_creates_database(tmp_path) -> None:
    settings = Settings.from_env(
        env={"DATABASE_PATH": str(tmp_path / "radar.db")},
        load_file=False,
    )
    args = build_parser().parse_args(["--init-db"])
    assert run(args, settings=settings) == 0
    assert (tmp_path / "radar.db").exists()
