"""Application settings, loaded from environment variables (and .env).

Why environment variables: secrets (API keys, the token pepper) must never
live in code or Git. Each environment (dev, test, prod) gets its own
database file so test data can never leak into production.

Outbound safety: OUTBOUND_MODE=test sends every email to TEST_EMAIL_ADDRESS
only (the real recipient is shown in the subject). "live" is refused unless
APP_ENV=prod, so a development copy can never email a real partner.
The app sends by itself only when the System Owner presses "Approve and send"
(or "Approve all and send"); plain approval places a Gmail draft.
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


class DiscoverySettings(BaseModel):
    """Lead discovery: result sizes, pacing, caching and spending limits.

    Billed sources (Google Search grounding via Gemini, Google Places) are OFF
    until switched on here, and their monthly limits default to below Google's
    free monthly allowance. Raising a monthly limit above that allowance is the
    explicit decision to allow paid usage."""
    max_results: int = Field(default=20, ge=3, le=60)          # ceiling per search, any source
    repeat_days: int = Field(default=7, ge=0, le=90)           # identical billed search refused within N days
    osm_cache_days: int = Field(default=7, ge=0, le=30)        # identical OpenStreetMap query answered from cache
    overture_cache_days: int = Field(default=30, ge=0, le=60)   # same city and type answered from cache (monthly data)
    min_interval_seconds: int = Field(default=15, ge=0, le=600)  # pause between requests to the same source
    osm_daily_limit: int = Field(default=40, ge=0, le=1000)
    overture_daily_limit: int = Field(default=20, ge=0, le=200)
    gemini_search_enabled: bool = False
    gemini_daily_limit: int = Field(default=10, ge=0, le=500)            # grounded prompts per UTC day
    gemini_monthly_query_limit: int = Field(default=4000, ge=0, le=1_000_000)  # Google searches per month
    places_enabled: bool = False
    places_daily_limit: int = Field(default=20, ge=0, le=1000)           # Text Search requests per UTC day
    places_monthly_limit: int = Field(default=900, ge=0, le=1_000_000)   # Text Search requests per month


def _env_bool(name: str, default: bool = False) -> bool:
    v = os.getenv(name)
    return default if v is None or not v.strip() else v.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    v = os.getenv(name)
    return int(v) if v and v.strip() else default


def load_discovery_settings() -> DiscoverySettings:
    return DiscoverySettings(
        max_results=_env_int("DISCOVERY_MAX_RESULTS", 20),
        repeat_days=_env_int("DISCOVERY_REPEAT_DAYS", 7),
        osm_cache_days=_env_int("DISCOVERY_OSM_CACHE_DAYS", 7),
        overture_cache_days=_env_int("DISCOVERY_OVERTURE_CACHE_DAYS", 30),
        min_interval_seconds=_env_int("DISCOVERY_MIN_INTERVAL_SECONDS", 15),
        osm_daily_limit=_env_int("DISCOVERY_OSM_DAILY_LIMIT", 40),
        overture_daily_limit=_env_int("DISCOVERY_OVERTURE_DAILY_LIMIT", 20),
        gemini_search_enabled=_env_bool("DISCOVERY_GEMINI_SEARCH_ENABLED"),
        gemini_daily_limit=_env_int("DISCOVERY_GEMINI_DAILY_LIMIT", 10),
        gemini_monthly_query_limit=_env_int("DISCOVERY_GEMINI_MONTHLY_QUERY_LIMIT", 4000),
        places_enabled=_env_bool("DISCOVERY_PLACES_ENABLED"),
        places_daily_limit=_env_int("DISCOVERY_PLACES_DAILY_LIMIT", 20),
        places_monthly_limit=_env_int("DISCOVERY_PLACES_MONTHLY_LIMIT", 900),
    )


class Settings(BaseModel):
    app_env: Environment = "dev"
    database_path: Path
    token_pepper: str = Field(repr=False)
    gemini_api_key: str = Field(default="", repr=False)
    gemini_model: str = "gemini-3.5-flash"              # drafting outreach (quality matters)
    gemini_light_model: str = "gemini-3.5-flash-lite"   # extraction, research, classification
    gemini_fallback_models: tuple[str, ...] = ("gemini-3.1-flash-lite", "gemini-flash-lite-latest")
    gemini_search_model: str = "gemini-3.5-flash-lite"   # first of gemini_search_models (logs)
    # Lead search tries these in order; a model at its limit is skipped until it resets.
    gemini_search_models: tuple[str, ...] = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
    google_places_api_key: str = Field(default="", repr=False)
    gmail_client_secrets: Path = SECRETS_DIR / "gmail_client_secret.json"
    test_email_address: str = ""
    outbound_mode: Literal["test", "live"] = "test"
    daily_email_limit: int = Field(default=100, ge=1, le=500)   # emails per sending mailbox per day
    send_gap_seconds: float = Field(default=5, ge=0, le=300)    # "Approve all and send": pause between two emails
    # Reading catalogues (website product pages, restaurant menus) with Gemini costs one AI
    # request per page and used up the free quota. Off: catalogues are imported from a
    # reviewed JSON file (python -m app.cli import-file). CATALOGUE_AI_IMPORT=true turns it on.
    catalogue_ai_import: bool = False
    # The one follow-up: sent this many business days after the first email, if nobody replied. 0 = none.
    followup_business_days: int = Field(default=3, ge=0, le=30)
    # After an approval, place the email straight in the assigned seller's Gmail Drafts
    # (their own mailbox, never sent by the app). Off: the seller presses "Create Gmail draft".
    auto_gmail_draft_on_approve: bool = True
    company_website: str = ""        # COMPANY_WEBSITE: a link under the signature; empty = no link
    banner_company_name: bool = True  # BANNER_COMPANY_NAME: "Para <company>" on the banners (app/banners.py)
    session_ttl_minutes: int = Field(default=480, ge=5, le=24 * 60)
    discovery: DiscoverySettings = Field(default_factory=DiscoverySettings)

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
        return self


def _in_project(p: str | Path) -> Path:
    """Relative paths in .env are relative to the project folder, not the current directory."""
    p = Path(p)
    return p if p.is_absolute() else PROJECT_ROOT / p


# Gemini 2.5 Flash / Flash-Lite are closed to new API users (Google, 2026), so they are not
# defaults; a key that still has them can list them in GEMINI_SEARCH_MODELS.
DEFAULT_SEARCH_MODELS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")


def _search_models() -> dict:
    """GEMINI_SEARCH_MODELS (comma list) is the order lead search tries models in. A single
    GEMINI_SEARCH_MODEL from older .env files goes first. Google Search grounding on Gemini 3
    Flash-Lite needs a project with billing (the free tier's quota for it is 0), and Gemini 2.5
    is closed to new API users, so on a free key every model here is refused (2026-12-20)."""
    listed = [m.strip() for m in os.getenv("GEMINI_SEARCH_MODELS", "").split(",") if m.strip()]
    first = (os.getenv("GEMINI_SEARCH_MODEL") or "").strip()
    chain = tuple(dict.fromkeys([*([first] if first else []), *(listed or DEFAULT_SEARCH_MODELS)]))
    return {"gemini_search_models": chain, "gemini_search_model": chain[0]}


def load_settings(env_file: Path | None = None, **overrides) -> Settings:
    """Build Settings from .env + environment, with optional overrides (tests)."""
    load_dotenv(env_file or PROJECT_ROOT / ".env", override=False)
    app_env = overrides.pop("app_env", None) or os.getenv("APP_ENV", "dev")
    values = {
        "app_env": app_env,
        # DATABASE_PATH may be relative to the project folder (data/oceanair_dev.sqlite3),
        # so prod can keep using the database the team already works in.
        "database_path": _in_project(os.getenv("DATABASE_PATH")) if os.getenv("DATABASE_PATH")
        else DATA_DIR / f"oceanair_{app_env}.sqlite3",
        "token_pepper": os.getenv("TOKEN_PEPPER", ""),
        "gemini_api_key": os.getenv("GEMINI_API_KEY", ""),
        "gemini_model": os.getenv("GEMINI_MODEL", "gemini-3.5-flash"),
        "gemini_light_model": os.getenv("GEMINI_LIGHT_MODEL", "gemini-3.5-flash-lite"),
        "gemini_fallback_models": tuple(m.strip() for m in os.getenv(
            "GEMINI_FALLBACK_MODELS", "gemini-3.1-flash-lite,gemini-flash-lite-latest").split(",") if m.strip()),
        **_search_models(),
        "google_places_api_key": os.getenv("GOOGLE_PLACES_API_KEY", ""),
        "gmail_client_secrets": _in_project(os.getenv("GMAIL_CLIENT_SECRETS")
                                            or SECRETS_DIR / "gmail_client_secret.json"),
        "test_email_address": os.getenv("TEST_EMAIL_ADDRESS", ""),
        "outbound_mode": os.getenv("OUTBOUND_MODE", "test"),
        "daily_email_limit": int(os.getenv("DAILY_EMAIL_LIMIT", "100")),
        "send_gap_seconds": float(os.getenv("SEND_GAP_SECONDS", "5")),
        "catalogue_ai_import": _env_bool("CATALOGUE_AI_IMPORT"),
        "company_website": os.getenv("COMPANY_WEBSITE", "").strip(),
        "banner_company_name": _env_bool("BANNER_COMPANY_NAME", True),
        "followup_business_days": int(os.getenv("FOLLOWUP_BUSINESS_DAYS", "3")),
        "session_ttl_minutes": int(os.getenv("SESSION_TTL_MINUTES", "480")),
        "auto_gmail_draft_on_approve": _env_bool("AUTO_GMAIL_DRAFT_ON_APPROVE", True),
    }
    values.update(overrides)
    try:
        if "discovery" not in values:
            values["discovery"] = load_discovery_settings()
        return Settings(**values)
    except ValueError as exc:  # pydantic ValidationError is a ValueError
        raise ConfigError(str(exc)) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
