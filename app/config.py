"""Application settings, loaded from environment variables (and .env).

Why environment variables: secrets (API keys, the token pepper) must never
live in code or Git. Each environment (dev, test, prod) gets its own
database file so test data can never leak into production.

Outbound safety: OUTBOUND_MODE=test sends every email to TEST_EMAIL_ADDRESS
only (the real recipient is shown in the subject). "live" is refused unless
APP_ENV=prod, so a development copy can never email a real partner.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator, model_validator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
SECRETS_DIR = DATA_DIR / "secrets"       # OAuth tokens; ignored by Git
BACKUP_DIR = PROJECT_ROOT / "backups"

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
    gemini_model: str = "gemini-3.5-flash"              # drafting outreach (quality matters)
    gemini_light_model: str = "gemini-3.5-flash-lite"   # extraction, research, classification
    gemini_fallback_models: tuple[str, ...] = ("gemini-3.1-flash-lite", "gemini-flash-lite-latest")
    gemini_search_model: str = "gemini-3.5-flash"
    google_places_api_key: str = Field(default="", repr=False)
    gmail_client_secrets: Path = SECRETS_DIR / "gmail_client_secret.json"
    test_email_address: str = ""
    outbound_mode: Literal["test", "live"] = "test"
    daily_email_limit: int = Field(default=30, ge=1, le=500)
    followup_days: tuple[int, int] = (4, 10)
    company_website: str = "https://oceanairtravels.com"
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

    def model_chain(self, tier: str) -> list[str]:
        """Models to try in order. Each has its own free-tier daily allowance."""
        first = [self.gemini_model, self.gemini_light_model] if tier == "main" else [self.gemini_light_model]
        return list(dict.fromkeys(m for m in [*first, *self.gemini_fallback_models] if m))

    @model_validator(mode="after")
    def _live_only_in_prod(self) -> "Settings":
        if self.outbound_mode == "live" and self.app_env != "prod":
            raise ValueError("OUTBOUND_MODE=live is only allowed with APP_ENV=prod.")
        if self.followup_days[0] >= self.followup_days[1]:
            raise ValueError("FOLLOWUP_DAYS must be increasing, e.g. 4,10")
        return self


def _in_project(p: str | Path) -> Path:
    """Relative paths in .env are relative to the project folder, not the current directory."""
    p = Path(p)
    return p if p.is_absolute() else PROJECT_ROOT / p


def load_settings(env_file: Path | None = None, **overrides) -> Settings:
    """Build Settings from .env + environment, with optional overrides (tests)."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
    app_env = overrides.pop("app_env", None) or os.getenv("APP_ENV", "dev")
    days = os.getenv("FOLLOWUP_DAYS", "4,10").split(",")
    values = {
        "app_env": app_env,
        "database_path": Path(
            os.getenv("DATABASE_PATH") or DATA_DIR / f"oceanair_{app_env}.sqlite3"
        ),
        "token_pepper": os.getenv("TOKEN_PEPPER", ""),
        "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
        "gemini_light_model": os.getenv("GEMINI_LIGHT_MODEL", "gemini-3.5-flash-lite"),
        "gemini_fallback_models": tuple(m.strip() for m in os.getenv(
            "GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-flash-lite-latest").split(",") if m.strip()),
        "gemini_search_model": os.getenv("GEMINI_SEARCH_MODEL", "gemini-3.5-flash"),
        "google_places_api_key": os.getenv("GOOGLE_PLACES_API_KEY", ""),
        "gmail_client_secrets": _in_project(os.getenv("GMAIL_CLIENT_SECRETS")
                                            or SECRETS_DIR / "gmail_client_secret.json"),
        "test_email_address": os.getenv("TEST_EMAIL_ADDRESS", ""),
        "outbound_mode": os.getenv("OUTBOUND_MODE", "test"),
        "daily_email_limit": int(os.getenv("DAILY_EMAIL_LIMIT", "30")),
        "followup_days": (int(days[0]), int(days[1])),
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
