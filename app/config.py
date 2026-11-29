"""Application settings, loaded from environment variables (and .env).

Why environment variables: secrets (API keys, the token pepper) must never
live in code or Git. Each environment (dev, test, prod) gets its own
database file so test data can never leak into production.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"

Environment = Literal["dev", "test", "prod"]

# Pepper values that are obviously placeholders and must never run in prod.
_WEAK_PEPPERS = {"", "change-me", "changeme", "secret", "dev"}


class ConfigError(RuntimeError):
    """Raised when the configuration is unsafe or incomplete."""


class Settings(BaseModel):
    app_env: Environment = "dev"
    database_path: Path
    token_pepper: str = Field(repr=False)
    gemini_api_key: str = Field(default="", repr=False)
    test_email_address: str = ""
    session_ttl_minutes: int = Field(default=480, ge=5, le=24 * 60)
    token_default_ttl_days: int = Field(default=7, ge=1, le=30)

    @field_validator("token_pepper")
    @classmethod
    def _pepper_long_enough(cls, v: str) -> str:
        if len(v) < 32 or v.lower() in _WEAK_PEPPERS:
            raise ValueError(
                "TOKEN_PEPPER is missing or too short (min 32 chars). "
                "Run: python -m app.cli new-secret"
            )
        return v


def load_settings(env_file: Path | None = None, **overrides) -> Settings:
    """Build Settings from .env + environment, with optional overrides (tests)."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
    app_env = overrides.pop("app_env", None) or os.getenv("APP_ENV", "dev")
    values = {
        "app_env": app_env,
        "database_path": Path(
            os.getenv("DATABASE_PATH") or DATA_DIR / f"oceanair_{app_env}.sqlite3"
        ),
        "token_pepper": os.getenv("TOKEN_PEPPER", ""),
        "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
        "test_email_address": os.getenv("TEST_EMAIL_ADDRESS", ""),
        "session_ttl_minutes": int(os.getenv("SESSION_TTL_MINUTES", "480")),
        "token_default_ttl_days": min(int(os.getenv("TOKEN_DEFAULT_TTL_DAYS", "7")), 30),
    }
    values.update(overrides)
    try:
        return Settings(**values)
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        raise ConfigError(str(exc)) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
