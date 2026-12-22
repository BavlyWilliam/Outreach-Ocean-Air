"""Quota and cost protection for lead discovery.

Every network search goes through this module before it reaches a provider:

  * Billed sources (Google Search grounding via Gemini, Google Places) are OFF
    until DISCOVERY_GEMINI_SEARCH_ENABLED / DISCOVERY_PLACES_ENABLED is true, and
    need their key. Overture Maps, OpenStreetMap and CSV need neither.
  * Daily request limits and monthly limits (monthly defaults sit below Google's
    free allowance; raising them above it is the decision to allow paid usage).
  * One search per source at a time (no concurrent Gemini searches), and a
    minimum pause between two requests to the same source.
  * A provider that says "quota used up" or "billing needed" pauses its source
    until the quota resets (08:00 UTC = midnight US Pacific, after Google's daily
    reset). Nothing retries an exhausted quota. The owner can clear a pause.
  * An identical billed search run in the last DISCOVERY_REPEAT_DAYS is refused
    unless forced: its candidates are already in the database.
  * OpenStreetMap and Overture Maps answers are cached (DISCOVERY_OSM_CACHE_DAYS,
    DISCOVERY_OVERTURE_CACHE_DAYS). Google results are not: Google's terms forbid it.

The provider clients stay small: they raise SourceRefused with what the provider
said; this module turns that into a pause and a clear message.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from . import audit
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .rbac import Perm

ISO = "%Y-%m-%dT%H:%M:%SZ"
# A run still marked 'running' after this long is treated as crashed, not active.
STALE_RUN_MINUTES = 10
# Google's daily quotas reset at midnight US Pacific: 07:00 or 08:00 UTC. 08:00 is never early.
RESET_HOUR_UTC = 8
# Google's free monthly allowances, as published on 2026-12-05 (shown in the app, used for warnings):
#   Gemini 3 models, paid tier: 5,000 grounded prompts a month, then $14 / 1,000 search queries.
#   (The app counts search queries, never fewer than prompts, so its limit errs on the safe side.)
#   Places API (New) Text Search Enterprise (websiteUri field): 1,000 requests a month, then $35 / 1,000.
FREE_MONTHLY = {"gemini_search": 5000, "google_places": 1000}


class DiscoveryError(RuntimeError):
    pass


class SourceRefused(DiscoveryError):
    """A provider refused (quota, rate limit, billing). `pause_seconds` or
    `until_reset` say how long the source should rest before anyone tries again."""

    def __init__(self, message: str, *, pause_seconds: int | None = None, until_reset: bool = False) -> None:
        super().__init__(message)
        self.pause_seconds = pause_seconds
        self.until_reset = until_reset


class SourceNotReady(DiscoveryError):
    """Refused by Ocean Air before any request: off, no key, limit reached, paused, busy, repeated."""


@dataclass(frozen=True)
class SourceInfo:
    code: str
    label: str
    needs: str            # what it needs, in plain words
    cost: str             # what it costs
    network: bool = True
    billed: bool = False


SOURCES: dict[str, SourceInfo] = {
    "overture": SourceInfo(
        "overture", "Overture Maps", "No key, no billing",
        "Free. Open data that may be stored and used commercially. The first search of a city downloads its part "
        "of the public files (15 to 60 MB, up to a minute); after that it answers at once."),
    "openstreetmap": SourceInfo(
        "openstreetmap", "OpenStreetMap", "No key, no billing",
        "Free. Public Overpass servers: keep volume modest. Data © OpenStreetMap contributors (ODbL)."),
    "gemini_search": SourceInfo(
        "gemini_search", "Google Search via Gemini",
        "GEMINI_API_KEY. Free tier: only Gemini 2.5 models can search. Billing: Gemini 3 models too",
        "Free tier: Gemini 2.5 Flash and Flash-Lite search free, up to 500 a day together. With billing: Gemini 3 "
        "models include 5,000 searched prompts a month, then $14 per 1,000 searches. The app tries "
        "GEMINI_SEARCH_MODELS in order and skips a model that has reached its limit. Google's terms forbid collecting "
        "leads this way: read docs/DISCOVERY.md before switching it on.", billed=True),
    "google_places": SourceInfo(
        "google_places", "Google Places API", "GOOGLE_PLACES_API_KEY and a Google Cloud billing account",
        "Billed. Each search is one Text Search request with the website field (Enterprise SKU): "
        "1,000 a month free, then $35 per 1,000. Google's terms forbid saving business names and addresses: read "
        "docs/DISCOVERY.md before switching it on.", billed=True),
    "csv": SourceInfo("csv", "CSV import", "Nothing", "Free. Lists you already have.", network=False),
    "manual": SourceInfo("manual", "Add manually", "Nothing", "Free.", network=False),
}


# --------------------------------------------------------------------------- time helpers

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.strftime(ISO)


def _parse(s: str) -> datetime:
    return datetime.strptime(s, ISO).replace(tzinfo=timezone.utc)


def next_reset(now: datetime | None = None) -> datetime:
    now = now or _now()
    reset = now.replace(hour=RESET_HOUR_UTC, minute=0, second=0, microsecond=0)
    return reset if reset > now else reset + timedelta(days=1)


def _today(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y-%m-%d")


def _month(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y-%m")


# --------------------------------------------------------------------------- configuration per source

def enabled(settings: Settings, source: str) -> bool:
    d = settings.discovery
    return {"gemini_search": d.gemini_search_enabled, "google_places": d.places_enabled}.get(source, True)


def has_key(settings: Settings, source: str) -> bool:
    if source == "gemini_search":
        return bool(settings.gemini_api_key)
    if source == "google_places":
        return bool(settings.google_places_api_key)
    return True


def daily_limit(settings: Settings, source: str) -> int | None:
    d = settings.discovery
    return {"overture": d.overture_daily_limit, "openstreetmap": d.osm_daily_limit, "gemini_search": d.gemini_daily_limit,
            "google_places": d.places_daily_limit}.get(source)


def monthly_limit(settings: Settings, source: str) -> int | None:
    d = settings.discovery
    return {"gemini_search": d.gemini_monthly_query_limit, "google_places": d.places_monthly_limit}.get(source)


def clamp_limit(settings: Settings, requested: int | None, default: int) -> int:
    """Small result sizes: never above DISCOVERY_MAX_RESULTS, never below 1."""
    n = default if requested is None else requested
    return max(1, min(int(n), settings.discovery.max_results))


# --------------------------------------------------------------------------- usage ledger

def usage(conn: sqlite3.Connection, source: str, now: datetime | None = None) -> dict:
    day = conn.execute("SELECT requests, units, last_request_at FROM discovery_usage WHERE source=? AND day=?",
                       (source, _today(now))).fetchone()
    month = conn.execute("SELECT coalesce(SUM(requests),0), coalesce(SUM(units),0) FROM discovery_usage"
                         " WHERE source=? AND substr(day,1,7)=?", (source, _month(now))).fetchone()
    last = conn.execute("SELECT max(last_request_at) FROM discovery_usage WHERE source=?", (source,)).fetchone()[0]
    return {"today_requests": day["requests"] if day else 0, "today_units": day["units"] if day else 0,
            "month_requests": month[0], "month_units": month[1], "last_request_at": last}


def pause_of(conn: sqlite3.Connection, source: str, now: datetime | None = None) -> sqlite3.Row | None:
    row = conn.execute("SELECT * FROM discovery_pauses WHERE source=?", (source,)).fetchone()
    if row and _parse(row["paused_until"]) > (now or _now()):
        return row
    return None


def _active_run(conn: sqlite3.Connection, source: str, now: datetime | None = None) -> sqlite3.Row | None:
    since = _iso((now or _now()) - timedelta(minutes=STALE_RUN_MINUTES))
    return conn.execute("SELECT id, started_at FROM discovery_runs WHERE source=? AND status='running'"
                        " AND started_at>=? ORDER BY id DESC LIMIT 1", (source, since)).fetchone()


def readiness(conn: sqlite3.Connection, settings: Settings, source: str,
              now: datetime | None = None) -> str | None:
    """Why this source cannot search right now, or None if it can."""
    info = SOURCES[source]
    if not info.network:
        return None
    if not enabled(settings, source):
        flag = "DISCOVERY_GEMINI_SEARCH_ENABLED" if source == "gemini_search" else "DISCOVERY_PLACES_ENABLED"
        return f"Off. Set {flag}=true in .env to allow {info.label}."
    if not has_key(settings, source):
        key = "GEMINI_API_KEY" if source == "gemini_search" else "GOOGLE_PLACES_API_KEY"
        return f"{key} is not set in .env (see docs/SETUP-GOOGLE.md)."
    p = pause_of(conn, source, now)
    if p:
        return f"Paused until {p['paused_until']} UTC: {p['reason']}"
    u = usage(conn, source, now)
    dl = daily_limit(settings, source)
    if dl is not None and u["today_requests"] >= dl:
        return f"Today's limit of {dl} searches is used (resets 00:00 UTC). Raise it in .env if needed."
    ml = monthly_limit(settings, source)
    if ml is not None and u["month_units"] >= ml:
        return (f"This month's limit of {ml} is used ({u['month_units']}). Raising it above Google's free "
                f"allowance ({FREE_MONTHLY.get(source)}) allows paid usage.")
    return None


def source_status(conn: sqlite3.Connection, settings: Settings, now: datetime | None = None) -> list[dict]:
    """One row per source for the UI and the CLI: what it needs, what it costs, whether it can run."""
    out = []
    for code, info in SOURCES.items():
        if code == "manual":
            continue
        u = usage(conn, code, now) if info.network else None
        reason = readiness(conn, settings, code, now)
        ml = monthly_limit(settings, code)
        row = {"source": info.label, "code": code, "needs": info.needs, "cost": info.cost,
               "key": ("not needed" if not info.billed else "set" if has_key(settings, code) else "missing"),
               "billing": ("optional (free tier: Gemini 2.5)" if code == "gemini_search"
                           else "required" if info.billed else "not needed"),
               "status": "Ready" if reason is None else reason}
        if code == "gemini_search":
            row["models"] = " → ".join(
                m + (f" (paused until {p['paused_until'][11:16]} UTC)" if (p := pause_of(conn, model_key(m), now))
                     else "") for m in settings.gemini_search_models)
        if u is not None:
            dl = daily_limit(settings, code)
            row["today"] = f"{u['today_requests']} / {dl}" if dl is not None else str(u["today_requests"])
            if ml is not None:
                row["this_month"] = f"{u['month_units']} / {ml}"
                if ml > FREE_MONTHLY.get(code, ml):
                    row["status"] += " (monthly limit is above Google's free allowance: paid usage possible)"
        out.append(row)
    return out


# --------------------------------------------------------------------------- before and after a request

def params_key(source: str, **params) -> str:
    norm = {k: (" ".join(str(v).split()).casefold() if v is not None else None) for k, v in sorted(params.items())}
    return hashlib.sha256(json.dumps([source, norm], ensure_ascii=False).encode()).hexdigest()[:32]


def check_before_run(conn: sqlite3.Connection, settings: Settings, source: str, *, key: str | None = None,
                     force: bool = False, now: datetime | None = None) -> None:
    """Call inside the transaction that creates the run row, so two people (or two
    browser tabs) cannot start the same source at once."""
    reason = readiness(conn, settings, source, now)
    if reason:
        raise SourceNotReady(f"{SOURCES[source].label}: {reason}")
    running = _active_run(conn, source, now)
    if running:
        raise SourceNotReady(f"{SOURCES[source].label}: another search started at {running['started_at']} "
                             "is still running. Wait for it to finish.")
    if key and not force and settings.discovery.repeat_days:
        since = _iso((now or _now()) - timedelta(days=settings.discovery.repeat_days))
        prev = conn.execute("SELECT id, started_at, created FROM discovery_runs WHERE params_key=? AND"
                            " status='done' AND started_at>=? ORDER BY id DESC LIMIT 1", (key, since)).fetchone()
        if prev:
            raise SourceNotReady(
                f"The same {SOURCES[source].label} search ran on {prev['started_at'][:10]} (run {prev['id']}, "
                f"{prev['created']} new). Its candidates are already saved: open that run below. Tick "
                "'Run again anyway' (CLI: --force) to spend another search.")


def pace_and_count(conn: sqlite3.Connection, settings: Settings, source: str,
                   sleep: Callable[[float], None] = time.sleep, now: Callable[[], datetime] = _now) -> None:
    """Wait out the minimum interval since this source's last request, then count the request
    (before sending it, so a crash cannot hide a request that may have been billed)."""
    last = usage(conn, source, now())["last_request_at"]
    if last:
        wait = settings.discovery.min_interval_seconds - (now() - _parse(last)).total_seconds()
        if wait > 0:
            sleep(min(wait, settings.discovery.min_interval_seconds))
    t = now()
    with transaction(conn):
        conn.execute("INSERT INTO discovery_usage (source, day, requests, units, last_request_at) VALUES (?,?,1,0,?)"
                     " ON CONFLICT(source, day) DO UPDATE SET requests=requests+1, last_request_at=excluded.last_request_at",
                     (source, _today(t), _iso(t)))


def add_units(conn: sqlite3.Connection, source: str, units: int, now: datetime | None = None) -> None:
    if units <= 0:
        return
    conn.execute("INSERT INTO discovery_usage (source, day, requests, units) VALUES (?,?,0,?)"
                 " ON CONFLICT(source, day) DO UPDATE SET units=units+excluded.units",
                 (source, _today(now), units))


def record_refusal(conn: sqlite3.Connection, settings: Settings, source: str, err: SourceRefused,
                   actor_id: int | None = None, now: datetime | None = None) -> str | None:
    """Pause the source as the provider asked. Returns the pause end (ISO) or None."""
    t = now or _now()
    if err.until_reset:
        until = next_reset(t)
    elif err.pause_seconds:
        until = t + timedelta(seconds=max(30, err.pause_seconds))
    else:
        return None
    conn.execute("INSERT INTO discovery_pauses (source, paused_until, reason, created_at) VALUES (?,?,?,?)"
                 " ON CONFLICT(source) DO UPDATE SET paused_until=excluded.paused_until, reason=excluded.reason,"
                 " created_at=excluded.created_at", (source, _iso(until), str(err)[:300], _iso(t)))
    audit.log(conn, "discovery.paused", actor_user_id=actor_id, environment=settings.app_env,
              entity_type="discovery_source", entity_id=source,
              details={"until": _iso(until), "reason": str(err)[:300]})
    return _iso(until)


def model_key(model: str) -> str:
    """Pause key of one Gemini search model: a model at its limit rests, the others go on."""
    return f"gemini_search:{model}"


def clear_pause(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, source: str) -> bool:
    """Owner only: e.g. after enabling billing, try the source again before the reset time.
    Clearing Gemini search also clears its models' pauses."""
    actor.require(Perm.SETTINGS_MANAGE)
    with transaction(conn):
        n = conn.execute("DELETE FROM discovery_pauses WHERE source=? OR source LIKE ?",
                         (source, source + ":%")).rowcount
        audit.log(conn, "discovery.pause_cleared", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="discovery_source", entity_id=source)
    return n > 0


# --------------------------------------------------------------------------- cache (OpenStreetMap, Overture Maps)

def cache_get(conn: sqlite3.Connection, cache_key: str, now: datetime | None = None):
    row = conn.execute("SELECT payload_json, expires_at FROM discovery_cache WHERE cache_key=?",
                       (cache_key,)).fetchone()
    if row and _parse(row["expires_at"]) > (now or _now()):
        return json.loads(row["payload_json"])
    return None


def cache_put(conn: sqlite3.Connection, source: str, cache_key: str, payload, days: int,
              now: datetime | None = None) -> None:
    if days <= 0:
        return
    t = now or _now()
    conn.execute("INSERT INTO discovery_cache (cache_key, source, created_at, expires_at, payload_json)"
                 " VALUES (?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET created_at=excluded.created_at,"
                 " expires_at=excluded.expires_at, payload_json=excluded.payload_json",
                 (cache_key, source, _iso(t), _iso(t + timedelta(days=days)),
                  json.dumps(payload, ensure_ascii=False)))


def purge_expired_cache(conn: sqlite3.Connection) -> int:
    return conn.execute("DELETE FROM discovery_cache WHERE expires_at < ?", (utcnow(),)).rowcount
