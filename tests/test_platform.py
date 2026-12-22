"""Phases 3-7: discovery, research, scoring, outreach approvals, sending,
inbox, follow-ups, quotes and discounts, deals, reports, assets.
No network: every external service is a fake."""
import json
import sqlite3
from datetime import date, timedelta

import pytest

from app import (assets as assets_mod, auth, backup, catalogue, deals, discovery, drafting, inbox, leads,
                 matching, messages, pricing, reports, research, scoring)
from app.config import ConfigError, DiscoverySettings, load_settings
from app.language import classify_reply_by_rules, detect
from app.leads import CompanyIn, ContactIn
from app.mail import FakeMailProvider
from app.rbac import PermissionDenied
from app.web import FetchError, PoliteFetcher


# ----------------------------------------------------------------- fixtures

@pytest.fixture
def s(settings):
    return settings.model_copy(update={"test_email_address": "tester@example.com", "outbound_mode": "test"})


@pytest.fixture
def sd(s):
    """Billed discovery sources switched on, with fake keys (every provider in these tests is a fake)."""
    return s.model_copy(update={"gemini_api_key": "test-key", "google_places_api_key": "test-key",
                                "discovery": DiscoverySettings(gemini_search_enabled=True, places_enabled=True,
                                                               min_interval_seconds=0)})


@pytest.fixture
def team(conn, s, owner, amira):
    """Spanish is Amira's; Italian belongs to another seller. Nothing goes out as the System Owner."""
    italian = auth.create_user(conn, s, owner, email="giulia@example.com", full_name="Giulia",
                               role_code="sales_agent", password="GiuliaPassw0rd!")
    leads.set_language_owner(conn, s, owner, "es", amira.id)
    leads.set_language_owner(conn, s, owner, "it", italian)
    return owner, amira


@pytest.fixture
def vp(conn, s, owner):
    auth.create_user(conn, s, owner, email="vp@example.com", full_name="Vice President", role_code="vp",
                     password="VicePresid3nt!")
    sid = auth.login(conn, s, email="vp@example.com", password="VicePresid3nt!")
    return auth.current_user(conn, s, sid)


def company(conn, s, actor, name="Viajes Sol", site="https://viajessol.es", country="ES", lang="es",
            ctype="tour_operator", email="info@viajessol.es"):
    cid, _ = leads.create_company(conn, s, actor, CompanyIn(name=name, website=site, country_iso2=country,
                                                            preferred_language=lang, company_type_code=ctype))
    contact = leads.add_contact(conn, s, actor, cid, ContactIn(email=email, source_url=site)) if email else None
    return cid, contact


def approved_product(conn, s, owner, title="Dubai Desert Safari", dest="dubai", category="desert"):
    pid = catalogue.create_product(conn, s, owner, catalogue.ProductIn(
        kind="experience", title=title, destination_slug=dest, category_code=category,
        summary="Dunes and dinner.", source_type="manual", source_ref="test"))
    catalogue.set_product_status(conn, s, owner, pid, "approved")
    return pid


class FakeJSON:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.prompts = []

    def __call__(self, system, prompt):
        self.prompts.append((system, prompt))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        return (a if isinstance(a, str) else json.dumps(a)), {"promptTokenCount": 5}


def spanish_draft(conn, s, actor, cid, contact):
    return drafting.draft_outreach(conn, s, actor, None, company_id=cid, contact_id=contact)


# ----------------------------------------------------------------- leads, languages, assignment

def test_language_decides_owner_not_country(conn, s, team):
    owner, amira = team
    mx, _ = company(conn, s, owner, "Viajes MX", "https://viajesmx.com.mx", "MX", "es")
    it, _ = company(conn, s, owner, "Viaggi Roma", "https://viaggiroma.it", "IT", "it", email="info@viaggiroma.it")
    # A Dubai company that wants Italian: language, not country, picks the owner.
    ae_it, _ = company(conn, s, owner, "Dubai Italia DMC", "https://dubaiitalia.ae", "AE", "it", email=None)
    ae_en, _ = company(conn, s, owner, "Gulf Events", "https://gulfevents.ae", "AE", "en", email=None)
    row = lambda i: conn.execute("SELECT * FROM companies WHERE id=?", (i,)).fetchone()
    italian = conn.execute("SELECT user_id FROM language_owners WHERE language_code='it'").fetchone()[0]
    assert row(mx)["assigned_user_id"] == amira.id and row(mx)["market_code"] == "ES_LATAM"
    assert row(it)["assigned_user_id"] == italian and row(it)["market_code"] == "IT"
    assert row(ae_it)["assigned_user_id"] == italian and row(ae_it)["market_code"] == "UAE"
    assert row(ae_en)["assigned_user_id"] in (italian, amira.id)   # shared pool, by workload, never the owner
    assert row(ae_en)["country_iso2"] == "AE" and row(ae_en)["preferred_language"] == "en"


def test_duplicates_and_suppressed_domains(conn, s, team):
    owner, _ = team
    a, _ = company(conn, s, owner)
    b, created = leads.create_company(conn, s, owner, CompanyIn(name="Sol", website="http://www.ViajesSol.es/x"))
    assert a == b and not created
    leads.suppress(conn, s, owner, kind="domain", value="blocked.es", reason="manual")
    with pytest.raises(leads.LeadError):
        leads.create_company(conn, s, owner, CompanyIn(name="Blocked", website="https://blocked.es"))
    with pytest.raises(ValueError):
        CompanyIn(name="Insta", website="https://instagram.com/agency")


def test_detection_never_overrides_manual_language(conn, s, team):
    owner, amira = team
    cid, _ = company(conn, s, owner, lang="it", country="ES")   # set by hand
    assert not leads.set_language(conn, s, None, cid, "es", source="detected")
    assert conn.execute("SELECT preferred_language FROM companies WHERE id=?", (cid,)).fetchone()[0] == "it"
    assert detect("Somos una agencia de viajes con circuitos por Egipto para nuestros clientes")[0] == "es"
    assert detect("Siamo un tour operator con viaggi in Egitto per i nostri clienti")[0] == "it"


def test_sales_agent_sees_only_own_leads(conn, s, team):
    owner, _ = team
    auth.create_user(conn, s, owner, email="agent@example.com", full_name="Agent", role_code="sales_agent",
                     password="AgentPassw0rd!")
    sid = auth.login(conn, s, email="agent@example.com", password="AgentPassw0rd!")
    agent = auth.current_user(conn, s, sid)
    company(conn, s, owner)
    assert leads.list_companies(conn, agent) == []


# ----------------------------------------------------------------- discovery

GROUNDED = {"companies": [
    {"name": "Viajes Atlas", "website": "https://viajesatlas.es", "city": "Madrid", "country_iso2": "es",
     "company_type": "tour_operator", "why_relevant": "Circuitos por Egipto y Marruecos",
     "source_urls": ["https://viajesatlas.es/egipto"],
     "social_urls": ["https://www.instagram.com/viajesatlas/", "https://es.linkedin.com/company/viajes-atlas"]},
    {"name": "Booking", "website": "https://www.booking.com", "company_type": "other"},
    {"name": "Insta only", "website": "https://instagram.com/x", "company_type": "travel_agency"},
]}


def test_gemini_discovery_stores_verified_candidates_only(conn, sd, team):
    s = sd
    owner, amira = team
    model = lambda system, prompt: ("```json\n" + json.dumps(GROUNDED) + "\n```", {},
                                    {"searchEntryPoint": {"renderedContent": "<div>suggestions</div>"}})
    run_id = discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator",
                                         location="Madrid", language="es", market_code="ES_LATAM")
    run = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
    assert (run["found"], run["created"], run["skipped"]) == (3, 1, 2)
    assert run["search_entry_point"] == "<div>suggestions</div>"
    assert "turoperador Madrid" in run["query"]
    c = conn.execute("SELECT * FROM companies WHERE domain='viajesatlas.es'").fetchone()
    assert c["assigned_user_id"] == amira.id and c["language_source"] == "detected"
    social = {r["platform"]: r for r in conn.execute("SELECT * FROM social_profiles")}
    assert set(social) == {"instagram", "linkedin"} and not social["instagram"]["verified"]
    # the same billed search again is refused (its candidates are saved); forced, it adds nothing new
    with pytest.raises(discovery.SourceNotReady, match="same Google Search via Gemini search ran"):
        discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator", location="Madrid",
                                    language="es")
    discovery.run_gemini_search(conn, s, amira, model, company_type="tour_operator", location="Madrid",
                                language="es", force=True)
    assert conn.execute("SELECT COUNT(*) FROM companies").fetchone()[0] == 1


def test_places_discovery_keeps_place_id_and_expires_other_fields(conn, sd, team):
    s = sd
    owner, _ = team
    places = [{"id": "ChIJ1", "displayName": {"text": "Viaggi Milano"}, "websiteUri": "https://viaggimilano.it",
               "internationalPhoneNumber": "+39 02 1234 5678", "formattedAddress": "Via Roma 1, Milano",
               "addressComponents": [{"types": ["locality"], "longText": "Milano"},
                                     {"types": ["country"], "shortText": "IT"}]},
              {"id": "ChIJ2", "displayName": {"text": "No site"}}]
    run_id = discovery.run_places_search(conn, s, owner, lambda q, l, r, n: places, company_type="travel_agency",
                                         location="Milano", language="it", region_code="IT")
    c = conn.execute("SELECT * FROM companies").fetchone()
    assert (c["google_place_id"], c["country_iso2"], c["city"], c["phone"]) == ("ChIJ1", "IT", "Milano", "+390212345678")
    src = conn.execute("SELECT * FROM company_sources WHERE run_id=?", (run_id,)).fetchone()
    assert src["expires_at"] and src["place_id"] == "ChIJ1"


OSM = [
    {"type": "node", "id": 1, "tags": {"shop": "travel_agency", "name": "Viajes Arenas",
                                       "website": "https://www.viajesarenas.es/", "email": "info@viajesarenas.es",
                                       "phone": "+34 91 000 00 00", "addr:city": "Madrid", "addr:country": "ES",
                                       "contact:instagram": "https://instagram.com/viajesarenas"}},
    {"type": "way", "id": 2, "tags": {"office": "travel_agent", "name": "Viajes Luna",
                                      "website": "https://viajesluna.es"}},          # duplicate below
    {"type": "node", "id": 3, "tags": {"office": "travel_agent", "name": "Viajes Luna 2",
                                       "website": "https://www.viajesluna.es/"}},
    {"type": "node", "id": 4, "tags": {"shop": "travel_agency", "name": "Madrid NM", "addr:country": "US",
                                       "website": "https://madrid-nm.example"}},   # another Madrid
    {"type": "node", "id": 5, "tags": {"shop": "travel_agency", "name": "No website"}},
]


def test_openstreetmap_discovery_is_free_and_filtered(conn, sd, team):
    s = sd
    owner, amira = team
    queries = []
    run_id = discovery.run_osm_search(conn, s, amira, lambda q: queries.append(q) or OSM,
                                      company_type="tour_operator", location="Madrid", language="es",
                                      country_iso2="es")
    assert 'area["name"="Madrid"]' in queries[0] and '"website"' in queries[0]
    run = conn.execute("SELECT * FROM discovery_runs WHERE id=?", (run_id,)).fetchone()
    assert (run["source"], run["found"], run["created"], run["duplicates"], run["skipped"]) == \
        ("openstreetmap", 4, 2, 1, 1)
    c = conn.execute("SELECT * FROM companies WHERE domain='viajesarenas.es'").fetchone()
    assert (c["assigned_user_id"], c["company_type_code"], c["phone"]) == (amira.id, "travel_agency", "+34910000000")
    assert conn.execute("SELECT source_url FROM contacts WHERE company_id=?", (c["id"],)).fetchone()[0] \
        == "https://www.openstreetmap.org/node/1"
    assert conn.execute("SELECT platform FROM social_profiles WHERE company_id=?", (c["id"],)).fetchone()[0] == "instagram"
    with pytest.raises(discovery.DiscoveryError, match="no reliable tag"):
        discovery.run_osm_search(conn, s, amira, lambda q: [], company_type="events_mice", location="Roma",
                                 language="it")


def test_overpass_retries_then_uses_a_mirror(monkeypatch):
    import io
    import urllib.error
    import urllib.request
    hits = []

    def fake_urlopen(req, timeout):
        hits.append(req.full_url)
        if "main" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, 502, "x", {}, io.BytesIO(b""))

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"elements": [{"id": 1}]}'
        return R()
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    run = discovery.overpass_client(endpoints=["https://main.example/api", "https://mirror.example/api"],
                                    sleep=lambda s: None)
    assert run("q") == [{"id": 1}]
    assert hits == ["https://main.example/api"] * 2 + ["https://mirror.example/api"]   # one retry, then mirror
    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout: (_ for _ in ()).throw(
        urllib.error.HTTPError(req.full_url, 504, "x", {}, io.BytesIO(b""))))
    with pytest.raises(discovery.DiscoveryError, match="busy"):
        run("q")


def test_model_chain_falls_back_when_quota_is_used_up(s, monkeypatch):
    import io
    import urllib.error
    import urllib.request
    from app import llm
    s = s.model_copy(update={"gemini_api_key": "k", "gemini_model": "big", "gemini_light_model": "lite",
                             "gemini_fallback_models": ("lite2",)})
    assert s.model_chain("main") == ["big", "lite", "lite2"] and s.model_chain("light") == ["lite", "lite2"]
    tried = []

    def fake_urlopen(req, timeout):
        model = req.full_url.split("/models/")[1].split(":")[0]
        tried.append(model)
        if model != "lite2":
            raise urllib.error.HTTPError(req.full_url, 429, "x", {}, io.BytesIO(
                b'{"error": {"message": "You exceeded your current quota", "details": "PerDay"}}'))

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}'
        return R()
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text, usage = llm.gemini_transport(s, sleep=lambda x: None)("sys", "prompt")
    assert tried == ["big", "lite", "lite2"] and usage["model"] == "lite2"
    tried.clear()
    monkeypatch.setattr(s, "gemini_fallback_models", ())
    with pytest.raises(llm.QuotaError, match="All Gemini models"):
        llm.gemini_transport(s.model_copy(update={"gemini_fallback_models": ()}), tier="light",
                             sleep=lambda x: None)("sys", "prompt")


def test_an_overloaded_model_is_passed_over_at_once_and_asked_last_for_a_while(s, monkeypatch):
    import io
    import urllib.error
    import urllib.request
    from app import llm
    s = s.model_copy(update={"gemini_api_key": "k", "gemini_model": "big", "gemini_light_model": "lite",
                             "gemini_fallback_models": ()})
    tried, waits, down = [], [], {"big": "503"}

    def fake_urlopen(req, timeout):
        model = req.full_url.split("/models/")[1].split(":")[0]
        tried.append(model)
        if down.get(model) == "503":
            raise urllib.error.HTTPError(req.full_url, 503, "x", {}, io.BytesIO(b'{"error": {"message": "high demand"}}'))
        if down.get(model) == "silent":
            raise TimeoutError("timed out")

        class R:
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self): return b'{"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}'
        return R()
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    call = llm.gemini_transport(s, sleep=waits.append)
    assert call("sys", "prompt")[1]["model"] == "lite" and tried == ["big", "lite"] and not waits
    call("sys", "the next draft in the batch")
    assert tried == ["big", "lite", "lite"]                    # the overloaded one is not asked first again
    llm._busy.clear()
    down["big"] = "silent"                                     # connected, but never answers
    assert call("sys", "prompt")[1]["model"] == "lite" and not waits
    # All of them overloaded: the whole chain again after a pause, and whichever recovers answers.
    down["lite"] = "503"
    tried.clear()
    wait = llm.gemini_transport(s, sleep=lambda x: waits.append(x) or down.pop("big", None))
    assert wait("sys", "prompt")[1]["model"] == "big" and waits == [5]
    down["big"], waits[:] = "503", []
    with pytest.raises(llm.LLMError, match="overloaded right now.*HTTP 503"):
        call("sys", "prompt")
    assert waits == [5, 15]                                    # and then it gives up, with a clear message


def test_csv_import_reports_bad_rows(conn, s, team, tmp_path):
    owner, _ = team
    f = tmp_path / "fitur.csv"
    f.write_text("name,website,country_iso2,company_type,email,language\n"
                 "Mundo Tours,mundotours.mx,MX,tour_operator,ventas@mundotours.mx,es\n"
                 "X,,,,,\n", encoding="utf-8")
    r = discovery.import_csv(conn, s, owner, f, source_label="FITUR 2027 exhibitors")
    assert r["created"] == 1 and r["skipped"] == 1 and r["errors"]
    assert conn.execute("SELECT is_generic_address FROM contacts").fetchone()[0] == 1


def test_fetcher_never_touches_social_platforms():
    with pytest.raises(FetchError):
        PoliteFetcher(delay_seconds=0)("https://www.linkedin.com/company/x")


# ----------------------------------------------------------------- research, scoring, matching

HOME = ('<html lang="es"><body><h1>Viajes Sol</h1><p>Somos un turoperador de Madrid con circuitos por '
        'Egipto y Marruecos para grupos.</p><a href="/contacto">Contacto</a>'
        '<a href="https://www.instagram.com/viajessol">IG</a><a href="tel:+34 910 000 000">tel</a></body></html>')
CONTACTO = '<html><p>Escríbanos: <a href="mailto:grupos@viajessol.es">grupos@viajessol.es</a></p></html>'


def test_research_extracts_facts_and_drops_invented_quotes(conn, s, team):
    owner, amira = team
    cid, _ = company(conn, s, owner, email=None)
    pages = {"https://viajessol.es": HOME, "https://viajessol.es/contacto": CONTACTO}
    model = FakeJSON({"is_travel_business": True, "business_type": "tour_operator",
                      "summary": "Madrid tour operator selling Egypt and Morocco tours to groups.",
                      "destinations_sold": ["Egipto", "Marruecos"], "ocean_air_regions": ["egypt", "morocco"],
                      "languages": ["es"], "size_hint": "medium",
                      "evidence": [{"claim": "Sells Egypt", "quote": "circuitos por Egipto y Marruecos",
                                    "url": "https://viajessol.es"},
                                   {"claim": "Invented", "quote": "líderes en Dubái desde 1990",
                                    "url": "https://viajessol.es"}]})
    rep = research.research_company(conn, s, amira, pages.__getitem__, model, cid)
    assert rep["pages"] == 2 and rep["emails"] == 1 and rep["social"] == 1
    assert (rep["evidence_kept"], rep["evidence_dropped"]) == (1, 1)
    c = conn.execute("SELECT * FROM companies WHERE id=?", (cid,)).fetchone()
    assert json.loads(c["destinations_of_interest"]) == ["egypt", "morocco"] and c["phone"] == "+34910000000"
    assert "<untrusted_source" in model.prompts[0][1]
    pid = approved_product(conn, s, owner, "Cairo Pyramids Tour", "cairo", "cultural")
    approved_product(conn, s, owner, "Draft-only tour", "luxor", "cultural")
    conn.execute("UPDATE products SET status='draft', reviewed_by=NULL, reviewed_at=NULL WHERE title='Draft-only tour'")
    result = scoring.score_company(conn, s, owner, cid)
    assert result["qualified"] and result["score"] >= 50
    assert [m["product_id"] for m in matching.match_company(conn, cid)] == [pid]


def test_email_extraction_keeps_real_business_addresses_only():
    keep = research.acceptable_email
    assert keep("info@viajessol.es", "viajessol.es")
    assert keep("ventas@madrid.viajessol.es", "viajessol.es")
    assert keep("info@nautaliaviajes.es", "nautaliaviajes.com", "Nautalia")       # sister domain
    assert keep("luxviaggi@libero.it", "luxviaggi.eu")                               # small agency, free mail
    assert not keep("nome@azienda.it", "rondoviaggi.com")                            # form placeholder
    assert not keep("mrsmith@dynamicweb.com", "explora-accion.com")                  # web agency demo text
    assert not keep("taverviaggi@pec.it", "taverviaggi.it")                          # PEC: legal channel
    assert not keep("agency@arubapec.it", "agency.it")
    assert not keep("someone@unrelated-company.com", "viajessol.es")
    html = "".join(f"<a href='mailto:{e}'>x</a>" for e in
                   ["ana@viajessol.es", "info@viajessol.es", "tua@email.it", "b@viajessol.es"])
    assert research.extract_emails(html, "viajessol.es")[0] == "info@viajessol.es"   # generic first


def test_visible_words_beat_a_wrong_lang_attribute():
    spanish = "Somos una agencia de viajes en Madrid con circuitos por Egipto y Marruecos para nuestros clientes"
    assert detect(spanish, html_lang="en")[0] == "es"
    assert detect("Dubai desert safari", html_lang="es")[0] == "es"   # too little text: trust the page


def _research_with(conn, s, owner, cid, **profile):
    base = {"is_travel_business": True, "business_type": "tour_operator", "summary": "x",
            "ocean_air_regions": [], "sells_outbound_travel": False}
    base.update(profile)
    research.research_company(conn, s, owner, lambda url: HOME, FakeJSON(base), cid)
    return scoring.score_company(conn, s, owner, cid)


def test_fit_gates_from_research(conn, s, team):
    owner, _ = team
    airline, _ = company(conn, s, owner, "Some Airline", "https://airline.example", ctype=None, email="info@airline.example")
    r = _research_with(conn, s, owner, airline, is_travel_business=False, business_type="other")
    assert not r["qualified"] and r["gates"]["travel_business"] is False
    inbound, _ = company(conn, s, owner, "Madrid Bikes", "https://madridbikes.example", email="info@madridbikes.example")
    r = _research_with(conn, s, owner, inbound, sells_outbound_travel=False)
    assert not r["qualified"] and r["gates"]["sells_abroad_or_our_regions"] is False
    outbound, _ = company(conn, s, owner, "Viajes Lejos", "https://viajeslejos.example", email="info@viajeslejos.example")
    r = _research_with(conn, s, owner, outbound, sells_outbound_travel=True, ocean_air_regions=["egypt"])
    assert r["qualified"] and r["breakdown"]["outbound_travel"] == 10
    hotel, _ = company(conn, s, owner, "Dubai Hotel", "https://dubaihotel.example", "AE", "en",
                       ctype="hotel_resort", email="info@dubaihotel.example")
    r = _research_with(conn, s, owner, hotel, business_type="hotel_resort", ocean_air_regions=["uae"])
    assert "sells_abroad_or_our_regions" not in r["gates"]          # UAE partners sell to visitors


def test_research_replaces_a_discovery_type_hint(conn, s, team):
    owner, _ = team
    cid, _ = leads.create_company(conn, s, owner, CompanyIn(name="Egypt Airline", website="https://egair.example",
                                                            company_type_code="travel_agency",
                                                            lead_source="openstreetmap"))
    _research_with(conn, s, owner, cid, is_travel_business=False, business_type="other")
    assert conn.execute("SELECT company_type_code FROM companies WHERE id=?", (cid,)).fetchone()[0] == "other"
    manual, _ = company(conn, s, owner, "Kept Type", "https://kept.example", ctype="dmc", email=None)
    _research_with(conn, s, owner, manual, business_type="tour_operator")
    assert conn.execute("SELECT company_type_code FROM companies WHERE id=?", (manual,)).fetchone()[0] == "dmc"


def test_scoring_gate_needs_contact(conn, s, team):
    owner, _ = team
    cid, _ = company(conn, s, owner, email=None)
    r = scoring.score_company(conn, s, owner, cid)
    assert not r["qualified"] and r["gates"]["reachable"] is False
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "not_fit"


# ----------------------------------------------------------------- drafting and approvals

def test_ai_draft_is_checked_and_prices_block_it(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    model = FakeJSON({"subject": "Safaris en Dubái para sus clientes",
                      "body": "Estimado equipo: nuestros safaris por el desierto cuestan AED 300 por persona y "
                              "tenemos excelentes reseñas en Tripadvisor. ¿Hablamos esta semana?"})
    mid = drafting.draft_outreach(conn, s, amira, model, company_id=cid, contact_id=contact)
    m = messages.get(conn, mid)
    codes = {c["code"] for c in json.loads(m["checks_json"])}
    assert {"ai_prices", "claims"} <= codes and m["ai_generated"] == 1 and m["status"] == "draft"
    with pytest.raises(messages.MessageError):
        messages.submit(conn, s, amira, mid)
    assert "untrusted_prospect" in model.prompts[0][1]



def test_draft_fit_line_only_claims_what_the_partner_lists():
    assert drafting.listed_regions(["EAU (Dubai)", "Africa", "Kenya", "Maldive"]) == ["uae"]
    assert drafting.listed_regions(["Egipto", "Marruecos", "Japón"]) == ["egypt", "morocco"]
    assert drafting.listed_regions(["Splitsville", "Omaha", "Dohanese"]) == []
    assert "already sell Egypt, Morocco" in drafting.fit_line(["Egipto", "Marruecos"])
    assert "none of our destinations" in drafting.fit_line(["Japan", "Peru"])
    assert "unknown" in drafting.fit_line([])


def test_ai_draft_prompt_carries_the_fit_line(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    model = FakeJSON({"subject": "Egipto y Marruecos para sus clientes",
                      "body": "Estimado equipo: somos OceanAir Travels, operador con base en Dubái. "
                              "¿Les envío nuestro catálogo para agencias?"})
    drafting.draft_outreach(conn, s, amira, model, company_id=cid, contact_id=contact)
    assert "FIT" in model.prompts[0][1] and "never \"our\" availability" in model.prompts[0][0]


def test_style_warnings_hype_and_spanish_question_marks(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    checks = messages.check_message(
        conn, company_id=cid, contact_id=contact, channel="email", kind="first_contact", language="es",
        subject="Colaboración", body="Estimado equipo: garantizamos la máxima calidad. Les gustaría recibir "
                                     "el catálogo? ¿O prefieren una llamada?", ai_generated=True)
    by_code = {c["code"]: c["severity"] for c in checks}
    assert by_code["hype"] == "warning" and by_code["punctuation"] == "warning"
    ok = messages.check_message(
        conn, company_id=cid, contact_id=contact, channel="email", kind="first_contact", language="es",
        subject="Colaboración", body="Estimado equipo: ¿les envío nuestro catálogo para agencias?",
        ai_generated=True)
    assert not {"hype", "punctuation"} & {c["code"] for c in ok}


def test_submit_reruns_checks(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    email = conn.execute("SELECT email FROM contacts WHERE id=?", (contact,)).fetchone()[0]
    leads.suppress(conn, s, owner, kind="email", value=email, reason="manual")
    with pytest.raises(messages.MessageError):
        messages.submit(conn, s, amira, mid)
    m = messages.get(conn, mid)
    assert m["status"] == "draft" and "suppressed" in m["checks_json"]

def test_amira_approves_her_spanish_first_contact_email(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    m = messages.get(conn, mid)
    assert m["status"] == "approved" and m["approved_by"] == amira.id and m["approved_hash"]


def test_amira_limits(conn, s, team):
    owner, amira = team
    it_c, it_contact = company(conn, s, owner, "Viaggi Roma", "https://viaggiroma.it", "IT", "it",
                               email="info@viaggiroma.it")
    it_mid = drafting.draft_outreach(conn, s, owner, None, company_id=it_c, contact_id=it_contact)
    messages.submit(conn, s, owner, it_mid)
    with pytest.raises(PermissionDenied, match="own languages"):
        messages.approve(conn, s, amira, it_mid)
    es_c, es_contact = company(conn, s, owner)
    priced = messages.create(conn, s, amira, company_id=es_c, contact_id=es_contact, channel="email",
                             kind="first_contact", language="es", subject="Tarifas netas para su agencia",
                             body="Estimado equipo: nuestras tarifas netas para grupos empiezan en EUR 90 por "
                                  "persona. ¿Le envío el detalle de los circuitos por Egipto?")
    messages.submit(conn, s, amira, priced)
    with pytest.raises(PermissionDenied, match="System Owner"):
        messages.approve(conn, s, amira, priced)
    messages.approve(conn, s, owner, priced)  # the owner can


def test_edit_after_approval_withdraws_it(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, owner, mid)
    m = messages.get(conn, mid)
    messages.edit(conn, s, amira, mid, subject=m["subject"], body=m["body"] + "\n\nSaludos cordiales.")
    m = messages.get(conn, mid)
    assert (m["status"], m["version"], m["approved_hash"]) == ("draft", 2, None)
    actions = [r[0] for r in conn.execute("SELECT action FROM approval_events WHERE entity_id=? ORDER BY id", (mid,))]
    assert actions == ["submitted", "approved", "invalidated"]
    with pytest.raises(messages.MessageError):
        messages.execute_email(conn, s, owner, mid, FakeMailProvider())


def test_send_in_test_mode_records_everything(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    with pytest.raises(messages.MessageError):           # not approved yet
        messages.execute_email(conn, s, amira, mid, FakeMailProvider())
    messages.approve(conn, s, amira, mid)
    box = FakeMailProvider("amira@example.com")
    messages.execute_email(conn, s, amira, mid, box)
    assert box.sent[0].to == "tester@example.com" and "info@viajessol.es" in box.sent[0].subject
    assert "responda «baja»" in box.sent[0].text  # opt-out line in the prospect's language
    m = messages.get(conn, mid)
    assert m["status"] == "sent" and m["sent_to"] == "tester@example.com"
    i = conn.execute("SELECT * FROM interactions WHERE message_id=?", (mid,)).fetchone()
    assert (i["direction"], i["channel"], i["language_code"]) == ("outbound", "email", "es")
    assert conn.execute("SELECT COUNT(*) FROM follow_ups WHERE message_id=?", (mid,)).fetchone()[0] == 1
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "contacted"
    # a second first contact to the same company is refused
    with pytest.raises(messages.MessageError):
        messages.submit(conn, s, amira, spanish_draft(conn, s, amira, cid, contact))


def test_suppression_after_approval_blocks_sending(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    leads.suppress(conn, s, owner, kind="email", value="info@viajessol.es", reason="manual")
    with pytest.raises(messages.MessageError, match="suppressed|do-not-contact"):
        messages.execute_email(conn, s, owner, mid, FakeMailProvider())


def test_daily_limit_and_send_failure(conn, s, team):
    owner, amira = team
    s1 = s.model_copy(update={"daily_email_limit": 1})
    ids = []
    for i in range(2):
        cid, contact = company(conn, s, owner, f"Agencia {i}", f"https://agencia{i}.es", email=f"info@agencia{i}.es")
        mid = spanish_draft(conn, s, amira, cid, contact)
        messages.submit(conn, s, amira, mid)
        messages.approve(conn, s, amira, mid)
        ids.append(mid)
    box = FakeMailProvider()
    box.fail_next = True
    with pytest.raises(messages.MessageError, match="failed"):
        messages.execute_email(conn, s1, amira, ids[0], box)
    assert messages.get(conn, ids[0])["status"] == "failed"
    messages.execute_email(conn, s1, amira, ids[0], box)   # retry works
    with pytest.raises(messages.MessageError, match="Daily limit"):
        messages.execute_email(conn, s1, amira, ids[1], box)


def test_live_mode_only_in_production(tmp_path):
    with pytest.raises(ConfigError):
        load_settings(app_env="dev", database_path=tmp_path / "x.db", token_pepper="x" * 48, outbound_mode="live")


def test_whatsapp_needs_opt_in_and_is_sent_by_a_person(conn, s, team):
    owner, amira = team
    cid, _ = company(conn, s, owner, email=None)
    no_opt = leads.add_contact(conn, s, owner, cid, ContactIn(full_name="Ana", phone_e164="+34600000001"))
    mid = messages.create(conn, s, amira, company_id=cid, contact_id=no_opt, channel="whatsapp",
                          kind="first_contact", language="es",
                          subject=None, body="Hola Ana, soy Amira de OceanAir Travels. ¿Le envío nuestro catálogo para agencias?")
    assert "whatsapp_opt_in" in {c["code"] for c in json.loads(messages.get(conn, mid)["checks_json"])}
    opted = leads.add_contact(conn, s, owner, cid, ContactIn(full_name="Luis", phone_e164="+34600000002",
                                                             whatsapp_opt_in=True))
    mid = messages.create(conn, s, amira, company_id=cid, contact_id=opted, channel="whatsapp",
                          kind="first_contact", language="es", subject=None,
                          body="Hola Luis, soy Amira de OceanAir Travels. ¿Le envío nuestro catálogo para agencias?")
    messages.submit(conn, s, amira, mid)
    with pytest.raises(PermissionDenied):          # WhatsApp needs the owner
        messages.approve(conn, s, amira, mid)
    messages.approve(conn, s, owner, mid)
    assert messages.whatsapp_link(conn, mid).startswith("https://wa.me/34600000002?text=")
    messages.mark_sent_manually(conn, s, amira, mid, "sent from the WhatsApp Business app")
    assert conn.execute("SELECT channel FROM interactions WHERE message_id=?", (mid,)).fetchone()[0] == "whatsapp"


# ----------------------------------------------------------------- inbox and follow-ups

def _sent_first_contact(conn, s, owner, amira, box):
    cid, contact = company(conn, s, owner)
    mid = spanish_draft(conn, s, amira, cid, contact)
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    messages.execute_email(conn, s, amira, mid, box)
    return cid, mid, messages.get(conn, mid)["thread_id"]


def test_opt_out_reply_suppresses_and_stops_follow_ups(conn, s, team):
    owner, amira = team
    box = FakeMailProvider("amira@example.com")
    cid, mid, thread = _sent_first_contact(conn, s, owner, amira, box)
    box.add_reply(thread, from_address="info@viajessol.es", body="Baja, gracias.")
    r = inbox.sync_replies(conn, s, box)
    assert r["new"] == 1 and r["unsubscribe"] == 1
    assert leads.is_suppressed(conn, email="info@viajessol.es")
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "do_not_contact"
    assert {r[0] for r in conn.execute("SELECT status FROM follow_ups")} == {"cancelled"}
    assert inbox.sync_replies(conn, s, box)["new"] == 0   # recorded once only


def test_business_reply_mentioning_low_season_is_not_an_opt_out(conn, s, team):
    owner, amira = team
    box = FakeMailProvider("amira@example.com")
    cid, mid, thread = _sent_first_contact(conn, s, owner, amira, box)
    box.add_reply(thread, from_address="info@viajessol.es",
                  body="Hola Amira, nos interesa para la temporada baja de 2027. ¿Pueden enviarnos el catálogo "
                       "de Egipto y las condiciones para grupos de 20 personas?")
    inbox.sync_replies(conn, s, box)
    assert not leads.is_suppressed(conn, email="info@viajessol.es")
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "replied"


def test_reply_rules():
    assert classify_reply_by_rules("Undeliverable: hola", "", "mailer-daemon@googlemail.com") == "bounce"
    assert classify_reply_by_rules("Re: x", "Por favor, darme de baja de su lista.", "a@b.es") == "unsubscribe"
    assert classify_reply_by_rules("Re: x", "cancellami", "a@b.it") == "unsubscribe"
    assert classify_reply_by_rules("Re: x", "Grazie, non siamo interessati.", "a@b.it") == "not_interested"
    assert classify_reply_by_rules("Fuori ufficio", "Rientro il 5.", "a@b.it") == "out_of_office"
    assert classify_reply_by_rules("Re: x", "Sí, envíenos el catálogo.\n> Si prefiere ... responda «baja»",
                                   "a@b.es") is None


# ----------------------------------------------------------------- quotes and discounts

def priced_product(conn, s, owner, reference="100", public="150"):
    pid = approved_product(conn, s, owner)
    catalogue.add_price(conn, s, owner, pid, catalogue.PriceIn(price_type="public", amount=public, currency="AED",
                                                               source_ref="website"))
    if reference:
        catalogue.add_price(conn, s, owner, pid, catalogue.PriceIn(price_type="reference", amount=reference,
                                                                   currency="AED", source_ref="rate sheet"))
    return pid


def quote_in(cid, contact, pid, price, reason="Volume: 40 groups a year"):
    return pricing.QuoteIn(company_id=cid, contact_id=contact, language_code="es", currency="AED",
                           valid_until=date.today() + timedelta(days=30),
                           lines=[pricing.QuoteLineIn(product_id=pid, description="Safari", quantity=20,
                                                      unit_price=price, discount_reason=reason)])


def test_discount_authority(conn, s, team, vp):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    pid = priced_product(conn, s, owner)
    q15 = pricing.create_quote(conn, s, owner, quote_in(cid, contact, pid, "85"))   # exactly 15 %
    r15 = conn.execute("SELECT * FROM discount_requests WHERE quote_id=?", (q15,)).fetchone()
    assert (r15["discount_bp"], r15["required_level"], r15["reference_price_minor"]) == (1500, "standard", 10000)
    with pytest.raises(PermissionDenied):
        pricing.decide_discount(conn, s, owner, r15["id"], approve=True)      # owner: no discount authority
    pricing.decide_discount(conn, s, amira, r15["id"], approve=True)          # Operational Manager
    q20 = pricing.create_quote(conn, s, amira, quote_in(cid, contact, pid, "80"))  # 20 %, requested by Amira
    r20 = conn.execute("SELECT * FROM discount_requests WHERE quote_id=?", (q20,)).fetchone()
    assert r20["required_level"] == "high"
    with pytest.raises(PermissionDenied):
        pricing.decide_discount(conn, s, amira, r20["id"], approve=True)      # her own, and above 15 %
    pricing.decide_discount(conn, s, vp, r20["id"], approve=True)
    q10 = pricing.create_quote(conn, s, amira, quote_in(cid, contact, pid, "90"))
    r10 = conn.execute("SELECT id FROM discount_requests WHERE quote_id=?", (q10,)).fetchone()[0]
    with pytest.raises(PermissionDenied, match="own"):
        pricing.decide_discount(conn, s, amira, r10, approve=True)
    with pytest.raises(sqlite3.IntegrityError):  # the database refuses self-approval too
        conn.execute("UPDATE discount_requests SET status='approved', approver_id=requested_by,"
                     " approved_at='x' WHERE id=?", (r10,))


def test_quotes_use_reference_price_never_public(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    no_ref = priced_product(conn, s, owner, reference=None)
    with pytest.raises(pricing.PricingError, match="reference price"):
        pricing.create_quote(conn, s, owner, quote_in(cid, contact, no_ref, "140"))
    with pytest.raises(ValueError):
        pricing.create_quote(conn, s, owner, quote_in(cid, contact, no_ref, "90", reason=""))


def test_quote_flow_to_sending(conn, s, team, vp):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    pid = priced_product(conn, s, owner)
    qid = pricing.create_quote(conn, s, owner, quote_in(cid, contact, pid, "90"))
    with pytest.raises(pricing.PricingError, match="pending"):
        pricing.submit_quote(conn, s, owner, qid)
    rid = conn.execute("SELECT id FROM discount_requests WHERE quote_id=?", (qid,)).fetchone()[0]
    pricing.decide_discount(conn, s, amira, rid, approve=True)
    pricing.submit_quote(conn, s, owner, qid)
    with pytest.raises(PermissionDenied):
        pricing.approve_quote(conn, s, amira, qid)
    pricing.approve_quote(conn, s, owner, qid)
    mid = pricing.create_quote_message(conn, s, amira, qid)
    m = messages.get(conn, mid)
    assert m["has_commercial_terms"] == 1 and "OA-Q" in m["subject"] and "1,800.00" in m["body"]
    messages.submit(conn, s, amira, mid)
    with pytest.raises(PermissionDenied):
        messages.approve(conn, s, amira, mid)          # prices: owner only
    messages.approve(conn, s, owner, mid)
    # editing the quote after approval makes the message unsendable
    pricing.update_quote(conn, s, owner, qid, quote_in(cid, contact, pid, "95"))
    with pytest.raises(messages.MessageError, match="not approved|changed"):
        messages.execute_email(conn, s, owner, mid, FakeMailProvider())
    new_rid = conn.execute("SELECT id FROM discount_requests WHERE quote_id=? AND status='pending'", (qid,)).fetchone()[0]
    pricing.decide_discount(conn, s, amira, new_rid, approve=True)
    pricing.submit_quote(conn, s, owner, qid)
    pricing.approve_quote(conn, s, owner, qid)
    mid2 = pricing.create_quote_message(conn, s, owner, qid)
    messages.submit(conn, s, owner, mid2)
    messages.approve(conn, s, owner, mid2)
    messages.execute_email(conn, s, owner, mid2, FakeMailProvider())
    assert conn.execute("SELECT status FROM quotes WHERE id=?", (qid,)).fetchone()[0] == "sent"
    assert conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0] == "negotiating"


# ----------------------------------------------------------------- deals, reports, assets, backup

def test_deals_and_reports(conn, s, team):
    owner, amira = team
    box = FakeMailProvider("amira@example.com")
    cid, mid, thread = _sent_first_contact(conn, s, owner, amira, box)
    box.add_reply(thread, from_address="info@viajessol.es", body="Nos interesa, ¿hablamos el martes?")
    inbox.sync_replies(conn, s, box)
    oid = deals.create_opportunity(conn, s, amira, deals.OpportunityIn(
        company_id=cid, title="Egypt groups 2027", estimated_value=250000, currency="AED",
        expected_volume="10 groups"))
    with pytest.raises(deals.DealError):
        deals.set_stage(conn, s, amira, oid, "lost")
    deals.set_stage(conn, s, amira, oid, "won")
    deals.record_booking(conn, s, amira, deals.BookingIn(company_id=cid, opportunity_id=oid, amount=18000,
                                                         currency="AED", pax=20, status="confirmed"))
    m = {r["grp"]: r for r in reports.funnel(conn, owner, "market")}["ES_LATAM"]
    assert (m["contacted"], m["replied"], m["converted"], m["bookings"]) == (1, 1, 1, 1)
    assert m["reply_rate"] == "100% (1/1)"
    lang = {r["grp"]: r for r in reports.funnel(conn, owner, "language")}
    assert lang["es"]["leads"] == 1
    assert reports.revenue(conn, owner, "assigned_user")[0]["revenue"] == "18000.00"
    assert reports.by_channel(conn, owner)[0]["reply_rate"] == "100% (1/1)"
    kinds = [r["channel"] for r in leads.timeline(conn, owner, cid)]
    assert {"email", "note"} <= set(kinds)


def test_assets_need_owner_approval_before_use(conn, s, team):
    owner, amira = team
    r = assets_mod.register_from_manifest(conn, s, owner)
    assert r["created"] == 22
    es_header = conn.execute("SELECT id FROM creative_assets WHERE slug='01-es-header-agencias'").fetchone()[0]
    cid, contact = company(conn, s, owner)
    with pytest.raises(messages.MessageError, match="not approved"):
        messages.create(conn, s, amira, company_id=cid, contact_id=contact, channel="email", kind="first_contact",
                        language="es", subject="Hola", body="Estimado equipo, ¿le envío nuestro catálogo?",
                        asset_ids=[es_header])
    with pytest.raises(PermissionDenied):
        assets_mod.set_status(conn, s, amira, es_header, "approved")
    assets_mod.set_status(conn, s, owner, es_header, "approved")
    mid = spanish_draft(conn, s, amira, cid, contact)       # suggested automatically for Spanish
    assert [r[0] for r in conn.execute("SELECT asset_id FROM message_assets WHERE message_id=?", (mid,))] == [es_header]
    messages.submit(conn, s, amira, mid)
    messages.approve(conn, s, amira, mid)
    box = FakeMailProvider()
    messages.execute_email(conn, s, amira, mid, box)
    assert box.sent[0].inline_images and "cid:asset" in box.sent[0].html


def test_backup(conn, s, owner, tmp_path):
    path = backup.backup(s, conn, folder=tmp_path)
    assert sqlite3.connect(path).execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1
