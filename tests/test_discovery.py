"""Lead discovery: sources, quota and cost protection, evidence, de-duplication.

Every provider here is a fake (functions passed in, or urllib.request.urlopen
replaced). The network is switched off for the whole test run in conftest.py,
so a test that tried to reach Google or OpenStreetMap would fail.
"""
import ast
import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import discovery, discovery_guard as guard, drafting, leads, messages
from app.config import ConfigError, DiscoverySettings, load_settings
from app.db import transaction
from app.leads import CompanyIn, canonical_domain
from app.rbac import PermissionDenied
from app.web import FetchError, PoliteFetcher

ROOT = Path(__file__).resolve().parent.parent


# ----------------------------------------------------------------- helpers

@pytest.fixture
def team(conn, settings, owner, amira):
    leads.set_language_owner(conn, settings, owner, "es", amira.id)
    leads.set_language_owner(conn, settings, owner, "it", owner.id)
    return owner, amira


def cfg(settings, *, keys=True, **disc):
    """Settings with explicit discovery limits (never from the developer's .env)."""
    base = {"gemini_search_enabled": True, "places_enabled": True, "min_interval_seconds": 0}
    base.update(disc)
    return settings.model_copy(update={"gemini_api_key": "test-key" if keys else "",
                                       "google_places_api_key": "test-key" if keys else "",
                                       "discovery": DiscoverySettings(**base)})


def grounded(*companies, queries=("tour operador Madrid",), entry="<div>chips</div>"):
    """A fake Gemini grounded model; .calls counts how often it was asked."""
    def model(system, prompt):
        model.calls += 1
        return (json.dumps({"companies": list(companies)}), {"promptTokenCount": 10},
                {"webSearchQueries": list(queries), "searchEntryPoint": {"renderedContent": entry}})
    model.calls = 0
    return model


ATLAS = {"name": "Viajes Atlas", "website": "https://viajesatlas.es", "city": "Madrid", "country_iso2": "ES",
         "company_type": "tour_operator", "why_relevant": "Sells Egypt and Morocco circuits",
         "source_urls": ["https://viajesatlas.es/egipto", "https://viajesatlas.es/marruecos"]}


def http_error(code, body):
    return urllib.error.HTTPError("https://example.test", code, "err", {}, io.BytesIO(json.dumps(body).encode()))


class FakeURLOpen:
    """Replaces urllib.request.urlopen: each call takes the next answer (an exception or a dict)."""
    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(a):
            a = a()
        if isinstance(a, Exception):
            raise a

        class R:
            def __enter__(self): return self
            def __exit__(self, *x): return False
            def read(self): return json.dumps(a).encode()
        return R()


DAILY_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                       "message": "Quota exceeded for metric: generate_requests_per_model_per_day, limit: 20",
                       "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                    "violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel",
                                                    "quotaValue": "20"}]},
                                   {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "40s"}]}}
FREE_TIER_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED",
                           "message": "Quota exceeded for metric: search_grounding_request, limit: 0",
                           "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                        "violations": [{"quotaId": "SearchGroundingRequestsPerDay-FreeTier",
                                                        "quotaValue": "0"}]}]}}
MINUTE_429 = {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Resource exhausted.",
                        "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure",
                                     "violations": [{"quotaId": "GenerateRequestsPerMinutePerProjectPerModel"}]},
                                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}]}}


# ----------------------------------------------------------------- opt-in, keys, status

def test_billed_sources_are_off_until_enabled_and_need_a_key(conn, settings, team):
    _, amira = team
    off = settings.model_copy(update={"gemini_api_key": "k", "google_places_api_key": "k",
                                      "discovery": DiscoverySettings(min_interval_seconds=0)})
    assert "DISCOVERY_GEMINI_SEARCH_ENABLED=true" in guard.readiness(conn, off, "gemini_search")
    assert "DISCOVERY_PLACES_ENABLED=true" in guard.readiness(conn, off, "google_places")
    assert guard.readiness(conn, off, "openstreetmap") is None          # free: always on
    model = grounded(ATLAS)
    with pytest.raises(discovery.SourceNotReady, match="Off"):
        discovery.run_gemini_search(conn, off, amira, model, company_type="tour_operator", location="Madrid",
                                    language="es")
    with pytest.raises(discovery.SourceNotReady, match="GOOGLE_PLACES_API_KEY"):
        discovery.run_places_search(conn, cfg(settings, keys=False), amira, lambda *a: [],
                                    company_type="travel_agency", location="Milano", language="it")
    # Refused before anything happened: no request, no run row, nothing counted.
    assert model.calls == 0
    assert conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM discovery_usage").fetchone()[0] == 0


def test_source_status_says_what_each_source_needs_and_costs(conn, settings):
    rows = {r["code"]: r for r in guard.source_status(conn, cfg(settings, places_monthly_limit=5000))}
    assert set(rows) == {"overture", "openstreetmap", "gemini_search", "google_places", "csv"}
    assert (rows["overture"]["key"], rows["overture"]["billing"]) == ("not needed", "not needed")
    assert (rows["openstreetmap"]["key"], rows["openstreetmap"]["billing"]) == ("not needed", "not needed")
    assert (rows["gemini_search"]["key"], rows["gemini_search"]["billing"]) == ("set", "optional (free tier: Gemini 2.5)")
    assert rows["gemini_search"]["models"].startswith("gemini-3.5-flash-lite → gemini-3.1-flash-lite")
    assert rows["gemini_search"]["status"] == "Ready" and rows["gemini_search"]["this_month"] == "0 / 4000"
    assert "paid usage possible" in rows["google_places"]["status"]     # 5,000 > 1,000 free a month
    assert rows["csv"]["status"] == "Ready"


def test_settings_come_from_env_and_are_validated(monkeypatch, tmp_path):
    for k, v in {"DISCOVERY_PLACES_ENABLED": "true", "DISCOVERY_MAX_RESULTS": "5",
                 "DISCOVERY_GEMINI_DAILY_LIMIT": "3", "DISCOVERY_GEMINI_SEARCH_ENABLED": "false"}.items():
        monkeypatch.setenv(k, v)
    s = load_settings(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="x" * 48)
    assert s.discovery.places_enabled and s.discovery.max_results == 5 and s.discovery.gemini_daily_limit == 3
    assert not s.discovery.gemini_search_enabled
    monkeypatch.setenv("DISCOVERY_MAX_RESULTS", "500")
    with pytest.raises(ConfigError):
        load_settings(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="x" * 48)


# ----------------------------------------------------------------- limits and pacing

def test_daily_limit_stops_a_source_without_calling_it(conn, settings, team):
    _, amira = team
    s = cfg(settings, gemini_daily_limit=1)
    model = grounded(ATLAS)
    discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator", location="Madrid",
                                language="es")
    with pytest.raises(discovery.SourceNotReady, match="Today's limit of 1"):
        discovery.run_gemini_search(conn, s, amira, model, company_type="dmc", location="Sevilla", language="es")
    assert model.calls == 1


def test_monthly_limit_counts_the_google_searches_each_prompt_ran(conn, settings, team):
    _, amira = team
    s = cfg(settings, gemini_monthly_query_limit=3)
    model = grounded(ATLAS, queries=("a", "b", "c"))
    run_id = discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator",
                                         location="Madrid", language="es")
    assert conn.execute("SELECT units FROM discovery_runs WHERE id=?", (run_id,)).fetchone()[0] == 3
    assert guard.usage(conn, "gemini_search")["month_units"] == 3
    with pytest.raises(discovery.SourceNotReady, match="month's limit of 3"):
        discovery.run_gemini_search(conn, s, amira, model, company_type="dmc", location="Sevilla", language="es")
    assert model.calls == 1


def test_result_size_is_small_and_capped(conn, settings, team):
    _, amira = team
    s = cfg(settings, max_results=3)
    many = [{**ATLAS, "name": f"Agencia {i}", "website": f"https://agencia{i}.es", "source_urls": []}
            for i in range(10)]
    run_id = discovery.run_gemini_search(conn, s, amira, grounded(*many), company_type="tour_operator",
                                         location="Madrid", language="es", limit=50)
    run = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
    assert (run["found"], run["created"], run["skipped"]) == (10, 3, 7)
    assert guard.clamp_limit(s, None, 5) == 3 and guard.clamp_limit(s, 0, 5) == 1


def test_requests_to_one_source_are_paced(conn, settings):
    s = cfg(settings, min_interval_seconds=15)
    t0 = datetime(2026, 12, 5, 10, 0, 0, tzinfo=timezone.utc)
    waits = []
    guard.pace_and_count(conn, s, "openstreetmap", sleep=waits.append, now=lambda: t0)
    guard.pace_and_count(conn, s, "openstreetmap", sleep=waits.append, now=lambda: t0 + timedelta(seconds=5))
    assert waits == [10.0]                       # 15 s apart: waited the 10 s still missing
    assert guard.usage(conn, "openstreetmap", t0)["today_requests"] == 2


def test_one_search_per_source_at_a_time(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    now = datetime.now(timezone.utc)
    conn.execute("INSERT INTO discovery_runs (source, query, started_by, started_at) VALUES"
                 " ('gemini_search', 'busy', ?, ?)", (amira.id, now.strftime(guard.ISO)))
    with pytest.raises(discovery.SourceNotReady, match="still running"):
        discovery.run_gemini_search(conn, s, amira, grounded(ATLAS), company_type="tour_operator",
                                    location="Madrid", language="es")
    # A run left 'running' by a crash does not block the source for ever.
    conn.execute("UPDATE discovery_runs SET started_at=?",
                 ((now - timedelta(minutes=guard.STALE_RUN_MINUTES + 1)).strftime(guard.ISO),))
    discovery.run_gemini_search(conn, s, amira, grounded(ATLAS), company_type="tour_operator",
                                location="Madrid", language="es")


def test_identical_billed_search_is_refused_unless_forced(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    model = grounded(ATLAS)
    first = discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator",
                                        location="Madrid", language="es")
    with pytest.raises(discovery.SourceNotReady, match=f"run {first}"):
        discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator",
                                    location="  madrid ", language="es")   # same search, different spacing/case
    discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator", location="Madrid",
                                language="es", force=True)
    discovery.run_gemini_search(conn, cfg(settings, repeat_days=0), amira, model, company_type="tour_operator",
                                location="Madrid", language="es")              # guard off
    assert model.calls == 3


# ----------------------------------------------------------------- quota errors: pause, never retry

def test_exhausted_daily_quota_pauses_until_reset_and_is_not_retried(conn, settings, team, monkeypatch):
    _, amira = team
    s = cfg(settings)
    fake = FakeURLOpen(lambda: http_error(429, DAILY_429))
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    transport = discovery.gemini_grounded_transport(s, sleep=lambda x: pytest.fail("must not wait to retry"))
    with pytest.raises(discovery.SourceRefused, match="today's quota is used up"):
        discovery.run_gemini_search(conn, s, amira, transport, company_type="tour_operator",
                                    location="Madrid", language="es")
    assert len(fake.requests) == 1
    pause = conn.execute("SELECT * FROM discovery_pauses WHERE source='gemini_search'").fetchone()
    assert pause["paused_until"].endswith("T08:00:00Z")                   # after Google's daily reset
    assert conn.execute("SELECT status FROM discovery_runs").fetchone()[0] == "failed"
    # Trying again does not reach Google at all.
    with pytest.raises(discovery.SourceNotReady, match="Paused until"):
        discovery.run_gemini_search(conn, s, amira, transport, company_type="dmc", location="Sevilla",
                                    language="es")
    assert len(fake.requests) == 1


def test_free_tier_grounding_says_billing_is_needed(conn, settings, team, monkeypatch):
    _, amira = team
    s = cfg(settings)
    monkeypatch.setattr(urllib.request, "urlopen", FakeURLOpen(lambda: http_error(429, FREE_TIER_429)))
    with pytest.raises(discovery.SourceRefused, match="billing enabled"):
        discovery.run_gemini_search(conn, s, amira, discovery.gemini_grounded_transport(s),
                                    company_type="tour_operator", location="Madrid", language="es")
    assert guard.pause_of(conn, "gemini_search")["paused_until"].endswith("T08:00:00Z")


# ----------------------------------------------------------------- several search models, in order

def refusing(err):
    """A fake grounded model that always refuses with `err`; .calls counts the attempts."""
    def model(system, prompt):
        model.calls += 1
        raise err
    model.calls = 0
    return model


def test_a_model_at_its_limit_is_skipped_and_the_next_one_searches(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    first = refusing(discovery.SourceRefused("quota is 0", until_reset=True))
    second = grounded(ATLAS)
    chain = discovery.SearchChain([("gemini-3.5-flash-lite", first), ("gemini-2.5-flash-lite", second)])
    run_id = discovery.run_gemini_search(conn, s, amira, chain, company_type="tour_operator",
                                         location="Madrid", language="es")
    assert (first.calls, second.calls) == (1, 1)
    assert conn.execute("SELECT status, created FROM discovery_runs WHERE id=?", (run_id,)).fetchone()[:] == ("done", 1)
    assert guard.pause_of(conn, guard.model_key("gemini-3.5-flash-lite"))["paused_until"].endswith("T08:00:00Z")
    assert guard.pause_of(conn, "gemini_search") is None              # the source itself keeps working
    assert conn.execute("SELECT model FROM llm_calls ORDER BY id DESC").fetchone()[0] == "gemini-2.5-flash-lite"
    # Next search: the paused model is not asked again.
    discovery.run_gemini_search(conn, s, amira, chain, company_type="dmc", location="Sevilla", language="es")
    assert (first.calls, second.calls) == (1, 2)
    status = {r["code"]: r for r in guard.source_status(
        conn, s.model_copy(update={"gemini_search_models": ("gemini-3.5-flash-lite", "gemini-2.5-flash-lite")}))}
    assert "gemini-3.5-flash-lite (paused until 08:00 UTC)" in status["gemini_search"]["models"]


def test_a_retired_model_is_skipped_too(conn, settings, team):
    _, amira = team
    gone = refusing(discovery.DiscoveryError("Google Search grounding (Gemini) HTTP 404: model not found"))
    chain = discovery.SearchChain([("gemini-old", gone), ("gemini-2.5-flash", grounded(ATLAS))])
    discovery.run_gemini_search(conn, cfg(settings), amira, chain, company_type="tour_operator",
                                location="Madrid", language="es")
    assert guard.pause_of(conn, guard.model_key("gemini-old")) is not None


def test_a_model_google_closed_to_new_users_rests_for_30_days(conn, settings, team):
    """The 2026-12-20 laptop run: Gemini 2.5 answered HTTP 404 'no longer available to new users'."""
    _, amira = team
    closed = refusing(discovery.DiscoveryError(
        "Google Search grounding (Gemini) HTTP 404: This model models/gemini-2.5-flash-lite is no longer "
        "available to new users. Please update your code to use a newer model."))
    chain = discovery.SearchChain([("gemini-2.5-flash-lite", closed), ("gemini-3.5-flash-lite", grounded(ATLAS))])
    discovery.run_gemini_search(conn, cfg(settings), amira, chain, company_type="tour_operator",
                                location="Madrid", language="es")
    until = guard._parse(guard.pause_of(conn, guard.model_key("gemini-2.5-flash-lite"))["paused_until"])
    assert (until - datetime.now(timezone.utc)).days >= 29


def test_quota_zero_is_recognised_even_late_in_googles_message():
    """Google puts 'limit: 0' after a long preamble; it used to be cut off at 300 characters."""
    long_msg = ("You exceeded your current quota, please check your plan and billing details. For more "
                "information on this error, head to: https://ai.google.dev/gemini-api/docs/rate-limits. To monitor "
                "your current usage, head to: https://ai.dev/rate-limit. " + "x" * 200 +
                "\n* Quota exceeded for metric: generativelanguage.googleapis.com/generate_content_free_tier_requests,"
                " limit: 0, model: gemini-3.5-flash-lite")
    err = discovery.google_api_error("Google Search grounding (Gemini)", 429,
                                     json.dumps({"error": {"code": 429, "message": long_msg}}))
    assert isinstance(err, discovery.SourceRefused) and "quota is 0" in str(err)


def test_when_every_model_is_at_its_limit_the_source_rests_until_the_first_is_free(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    a = refusing(discovery.SourceRefused("per minute", pause_seconds=120))
    b = refusing(discovery.SourceRefused("quota is 0", until_reset=True))
    chain = discovery.SearchChain([("m-a", a), ("m-b", b)])
    with pytest.raises(discovery.SourceRefused, match="No Gemini search model is available"):
        discovery.run_gemini_search(conn, s, amira, chain, company_type="tour_operator", location="Madrid",
                                    language="es")
    pause = guard._parse(guard.pause_of(conn, "gemini_search")["paused_until"])
    free_a = guard._parse(guard.pause_of(conn, guard.model_key("m-a"))["paused_until"])     # in 2 minutes
    free_b = guard._parse(guard.pause_of(conn, guard.model_key("m-b"))["paused_until"])     # at 08:00 UTC
    assert abs((pause - free_a).total_seconds()) <= 2 and pause < free_b    # rests until m-a is free again
    assert conn.execute("SELECT status FROM discovery_runs").fetchone()[0] == "failed"
    # An error that is not about the model (bad answer, network) stops the search at once.
    with transaction(conn):
        conn.execute("DELETE FROM discovery_pauses")
    broken = refusing(discovery.DiscoveryError("Could not reach Google: offline"))
    nxt = grounded(ATLAS)
    with pytest.raises(discovery.DiscoveryError, match="offline"):
        discovery.run_gemini_search(conn, s, amira, discovery.SearchChain([("m-a", broken), ("m-b", nxt)]),
                                    company_type="dmc", location="Sevilla", language="es")
    assert nxt.calls == 0


def test_search_models_come_from_env(monkeypatch, tmp_path):
    s = load_settings(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="x" * 48)
    assert s.gemini_search_models == ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")
    monkeypatch.setenv("GEMINI_SEARCH_MODELS", "gemini-2.5-flash-lite, gemini-2.5-flash")
    monkeypatch.setenv("GEMINI_SEARCH_MODEL", "gemini-3.5-flash")        # an older .env line goes first
    s = load_settings(app_env="test", database_path=tmp_path / "x.sqlite3", token_pepper="x" * 48)
    assert s.gemini_search_models == ("gemini-3.5-flash", "gemini-2.5-flash-lite", "gemini-2.5-flash")
    assert s.gemini_search_model == "gemini-3.5-flash"


def test_per_minute_rate_limit_pauses_briefly(conn, settings, team, monkeypatch):
    _, amira = team
    s = cfg(settings)
    monkeypatch.setattr(urllib.request, "urlopen", FakeURLOpen(lambda: http_error(429, MINUTE_429)))
    before = datetime.now(timezone.utc)
    with pytest.raises(discovery.SourceRefused, match="try again in 38 s"):
        discovery.run_gemini_search(conn, s, amira, discovery.gemini_grounded_transport(s),
                                    company_type="tour_operator", location="Madrid", language="es")
    until = datetime.strptime(guard.pause_of(conn, "gemini_search")["paused_until"], guard.ISO
                              ).replace(tzinfo=timezone.utc)
    assert timedelta(seconds=30) <= until - before <= timedelta(seconds=45)


def test_temporary_server_error_is_retried_once_then_reported(conn, settings, team, monkeypatch):
    _, amira = team
    s = cfg(settings)
    fake = FakeURLOpen(lambda: http_error(503, {"error": {"message": "overloaded"}}))
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    waits = []
    with pytest.raises(discovery.DiscoveryError, match="HTTP 503") as e:
        discovery.run_gemini_search(conn, s, amira, discovery.gemini_grounded_transport(s, sleep=waits.append),
                                    company_type="tour_operator", location="Madrid", language="es")
    assert not isinstance(e.value, discovery.SourceRefused)
    assert len(fake.requests) == 2 and waits == [10]
    assert guard.pause_of(conn, "gemini_search") is None


def test_places_asks_one_page_and_403_pauses(conn, settings, team, monkeypatch):
    owner, _ = team
    s = cfg(settings)
    ok = FakeURLOpen({"places": [{"id": "P1", "displayName": {"text": "Viaggi Sole"},
                                  "websiteUri": "https://www.viaggisole.it/", "formattedAddress": "Milano"}]})
    monkeypatch.setattr(urllib.request, "urlopen", ok)
    discovery.run_places_search(conn, s, owner, discovery.places_client(s), company_type="travel_agency",
                                location="Milano", language="it", region_code="it", limit=7)
    body = json.loads(ok.requests[0].data)
    assert len(ok.requests) == 1 and body["pageSize"] == 7 and body["regionCode"] == "IT"
    assert "places.websiteUri" in ok.requests[0].get_header("X-goog-fieldmask")
    assert guard.usage(conn, "google_places")["month_units"] == 1
    monkeypatch.setattr(urllib.request, "urlopen", FakeURLOpen(lambda: http_error(
        403, {"error": {"code": 403, "message": "This API project is not authorized: billing is disabled."}})))
    with pytest.raises(discovery.SourceRefused, match="HTTP 403"):
        discovery.run_places_search(conn, s, owner, discovery.places_client(s), company_type="dmc",
                                    location="Roma", language="it")
    assert guard.pause_of(conn, "google_places") is not None


def test_only_the_owner_can_clear_a_pause(conn, settings, team):
    owner, amira = team
    s = cfg(settings)
    with transaction(conn):
        guard.record_refusal(conn, s, "gemini_search", guard.SourceRefused("quota", until_reset=True))
    with pytest.raises(PermissionDenied):
        guard.clear_pause(conn, s, amira, "gemini_search")
    assert guard.clear_pause(conn, s, owner, "gemini_search")
    assert guard.readiness(conn, s, "gemini_search") is None


# ----------------------------------------------------------------- OpenStreetMap: cache, busy servers

OSM_ELEMENTS = [
    {"type": "node", "id": 1, "tags": {"shop": "travel_agency", "name": "Viajes Arenas",
                                       "website": "https://www.viajesarenas.es/", "addr:country": "ES"}},
    {"type": "node", "id": 2, "tags": {"shop": "travel_agency", "name": "Viajes Brisa",
                                       "website": "https://viajesbrisa.es", "addr:country": "ES"}},
]


def test_openstreetmap_repeat_is_answered_from_the_cache(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    calls = []
    overpass = lambda q: calls.append(q) or OSM_ELEMENTS
    discovery.run_osm_search(conn, s, amira, overpass, company_type="travel_agency", location="Madrid",
                             language="es", country_iso2="ES", limit=1)
    # Bigger search, same city and type, even with today's limit used up: from the cache.
    s0 = cfg(settings, osm_daily_limit=0)
    run_id = discovery.run_osm_search(conn, s0, amira, overpass, company_type="travel_agency",
                                      location="Madrid", language="es", country_iso2="ES", limit=5)
    assert len(calls) == 1
    run = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
    assert run["from_cache"] == 1 and run["created"] == 1 and run["duplicates"] == 1
    # A different city is a new query, and today's limit applies to it.
    with pytest.raises(discovery.SourceNotReady, match="Today's limit"):
        discovery.run_osm_search(conn, s0, amira, overpass, company_type="travel_agency", location="Sevilla",
                                 language="es")


def test_busy_openstreetmap_servers_pause_the_source(conn, settings, team, monkeypatch):
    _, amira = team
    s = cfg(settings)
    fake = FakeURLOpen(lambda: urllib.error.HTTPError("u", 429, "busy", {}, io.BytesIO(b"")))
    monkeypatch.setattr(urllib.request, "urlopen", fake)
    client = discovery.overpass_client(endpoints=["https://a.example/api", "https://b.example/api"],
                                       sleep=lambda x: None)
    with pytest.raises(discovery.SourceRefused, match="busy"):
        discovery.run_osm_search(conn, s, amira, client, company_type="travel_agency", location="Madrid",
                                 language="es")
    assert len(fake.requests) == 4                          # one retry per server, no more
    assert guard.pause_of(conn, "openstreetmap") is not None


# ----------------------------------------------------------------- candidates: own website, evidence, dedup

def test_candidates_keep_own_website_evidence_and_reason(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    answer = [
        ATLAS,
        {**ATLAS, "name": "Viajes Atlas ES", "website": "https://es.viajesatlas.es/inicio",
         "source_urls": ["https://www.guiaviajes.example/atlas"], "why_relevant": "Listed in a Spain guide"},
        {"name": "Tripadvisor ES", "website": "https://www.tripadvisor.es/x", "company_type": "other"},
        {"name": "Yellow pages", "website": "https://www.paginasamarillas.es/agencias", "company_type": "other"},
        {"name": "Link page", "website": "https://linktr.ee/agency", "company_type": "travel_agency"},
        {"name": "Facebook page", "website": "https://facebook.com/agency", "company_type": "travel_agency"},
    ]
    run_id = discovery.run_gemini_search(conn, s, amira, grounded(*answer), company_type="tour_operator",
                                         location="Madrid", language="es")
    run = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
    assert (run["found"], run["created"], run["duplicates"], run["skipped"]) == (6, 1, 1, 4)
    company = conn.execute("SELECT * FROM companies").fetchone()
    assert company["domain"] == "viajesatlas.es" and company["website"] == "https://viajesatlas.es"
    cands = discovery.run_candidates(conn, amira, run_id)
    assert [c["new"] for c in cands] == ["new", "already known"]
    assert cands[0]["found on"] == "https://viajesatlas.es/egipto · https://viajesatlas.es/marruecos"
    assert cands[0]["why it may fit"] == "Sells Egypt and Morocco circuits"
    assert cands[1]["found on"] == "https://www.guiaviajes.example/atlas"
    assert cands[0]["research"] == "pending"          # discovery never researches


@pytest.mark.parametrize("given, expected", [
    ("https://www.Viajes-Sol.es/contacto", "viajes-sol.es"),
    ("https://es.viajessol.es", "viajessol.es"),
    ("m.viajes.com.mx", "viajes.com.mx"),
    ("https://en.dubai-dmc.ae/about", "dubai-dmc.ae"),
    ("es.com.mx", "es.com.mx"),                       # never strip down to a country suffix
    ("https://agencia1.wixsite.com/viajes", "agencia1.wixsite.com"),
    ("https://it.example.co.uk", "example.co.uk"),
    ("not a site", None),
])
def test_canonical_domain(given, expected):
    assert canonical_domain(given) == expected


def test_language_subdomains_are_one_company_and_suppression_covers_them(conn, settings, team):
    owner, _ = team
    a, _ = leads.create_company(conn, settings, owner, CompanyIn(name="Sol", website="https://viajessol.es"))
    b, created = leads.create_company(conn, settings, owner, CompanyIn(name="Sol IT", website="https://it.viajessol.es"))
    assert a == b and not created
    leads.suppress(conn, settings, owner, kind="domain", value="es.bloqueada.es", reason="manual")
    with pytest.raises(leads.LeadError):
        leads.create_company(conn, settings, owner, CompanyIn(name="Bloqueada", website="https://bloqueada.es"))
    assert leads.is_suppressed(conn, email="ventas@m.bloqueada.es")
    # An older suppression stored as a language subdomain still blocks the whole company.
    conn.execute("INSERT INTO suppression (kind, value, reason, created_at) VALUES"
                 " ('domain', 'it.vecchia.it', 'manual', '2026-01-01T00:00:00Z')")
    assert leads.is_suppressed(conn, domain="https://www.vecchia.it")
    assert not leads.is_suppressed(conn, domain="https://vecchiatours.it")


def test_suppressed_domain_is_skipped_by_discovery(conn, settings, team):
    owner, amira = team
    s = cfg(settings)
    leads.suppress(conn, s, owner, kind="domain", value="viajesatlas.es", reason="opt_out")
    run_id = discovery.run_gemini_search(conn, s, amira, grounded(ATLAS), company_type="tour_operator",
                                         location="Madrid", language="es")
    assert tuple(conn.execute("SELECT skipped, created FROM discovery_runs WHERE id=?", (run_id,)).fetchone()) == (1, 0)


# ----------------------------------------------------------------- separation from research and outreach

def test_discovery_code_cannot_send_or_draft():
    """Discovery and its guard import nothing that sends mail, drafts or messages."""
    for name in ("discovery.py", "discovery_guard.py", "overture.py"):
        tree = ast.parse((ROOT / "app" / name).read_text(encoding="utf-8"))
        imported = {(n.module or "") for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        imported |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        assert not imported & {"mail", "messages", "drafting", "inbox", "app.mail", "app.messages"}, name
    src = (ROOT / "app" / "discovery.py").read_text(encoding="utf-8")
    for platform in ("linkedin.com/", "instagram.com/", "maps.google", "google.com/search"):
        assert platform not in src.replace("www.openstreetmap.org/", "")


def test_discovered_company_must_be_researched_before_first_contact(conn, settings, team):
    _, amira = team
    s = cfg(settings)
    elements = [{"type": "node", "id": 9, "tags": {"shop": "travel_agency", "name": "Viajes Cielo",
                                                   "website": "https://viajescielo.es", "email": "info@viajescielo.es"}}]
    discovery.run_osm_search(conn, s, amira, lambda q: elements, company_type="travel_agency", location="Madrid",
                             language="es")
    cid = conn.execute("SELECT id FROM companies WHERE domain='viajescielo.es'").fetchone()[0]
    contact = conn.execute("SELECT id FROM contacts WHERE company_id=?", (cid,)).fetchone()[0]
    mid = drafting.draft_outreach(conn, s, amira, None, company_id=cid, contact_id=contact)
    codes = {c["code"]: c["severity"] for c in messages.refresh_checks(conn, mid)}
    assert codes["not_researched"] == "error"
    with pytest.raises(messages.MessageError, match="failing checks"):
        messages.submit(conn, s, amira, mid)
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE status != 'draft'").fetchone()[0] == 0
    conn.execute("UPDATE companies SET research_status='failed' WHERE id=?", (cid,))
    assert {c["code"]: c["severity"] for c in messages.refresh_checks(conn, mid)}["research_failed"] == "warning"
    conn.execute("UPDATE companies SET research_status='done' WHERE id=?", (cid,))
    assert not {"not_researched", "research_failed"} & {c["code"] for c in messages.refresh_checks(conn, mid)}


def test_research_treats_unreachable_robots_txt_as_disallowed(monkeypatch):
    def fetcher(robots_status):
        f = PoliteFetcher(delay_seconds=0)
        pages = []

        def fake_get(url):
            if url.endswith("/robots.txt"):
                if robots_status == 200:
                    return "User-agent: *\nDisallow: /private"
                raise FetchError(url, status=robots_status)
            pages.append(url)
            return "<html>ok</html>"
        monkeypatch.setattr(f, "_get", fake_get)
        return f, pages

    f, pages = fetcher(404)                               # no robots.txt: allowed
    assert f("https://site.example/about") == "<html>ok</html>"
    f, pages = fetcher(503)                               # robots.txt unreachable: not allowed
    with pytest.raises(FetchError, match="robots.txt"):
        f("https://site.example/about")
    assert pages == []
    f, pages = fetcher(200)
    with pytest.raises(FetchError, match="robots.txt"):
        f("https://site.example/private/x")
    assert f("https://site.example/contact") == "<html>ok</html>"
    with pytest.raises(FetchError, match="never fetched"):
        f("https://www.linkedin.com/company/agency")


def test_exclusion_list_loads_and_is_extendable(tmp_path):
    extra = tmp_path / "d.yaml"
    extra.write_text("excluded_domains: [mydirectory.example]\nexcluded_brands: [megaota]\n", encoding="utf-8")
    domains, brands = discovery.load_exclusions(extra)
    assert "mydirectory.example" in domains and "booking.com" in domains and "megaota" in brands
    assert discovery.is_excluded_domain("tripadvisor.com.mx")
    assert discovery.is_excluded_domain("secure.booking.com")
    assert not discovery.is_excluded_domain("viajesbooking-sol.es")       # brand must be the whole label
