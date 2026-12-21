"""Round 8 (2026-12-21): draft straight from the Companies page.
- Companies whose first email is already drafted, approved (in Gmail Drafts) or sent are hidden by default.
- "Research and draft": a lead found by automatic search is researched first, then drafted, in one click.
- One language for a whole batch (Dubai leads in English).
- The first email leads with flexibility: tours adapted to the partner's programmes and designed on request."""
import pytest

from app import drafting, leads, messages
from app.leads import CompanyIn, ContactIn
from app.web import FetchError
from tests.test_platform import (CONTACTO, HOME, FakeJSON, approved_product, company, s, spanish_draft,  # noqa: F401
                                 team)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)

PROFILE = {"is_travel_business": True, "business_type": "tour_operator",
           "summary": "Madrid tour operator selling Egypt and Morocco tours to groups.",
           "destinations_sold": ["Egipto", "Marruecos"], "ocean_air_regions": ["egypt", "morocco"],
           "languages": ["es"], "size_hint": "medium", "sells_outbound_travel": True,
           "evidence": [{"claim": "Sells Egypt", "quote": "circuitos por Egipto y Marruecos",
                         "url": "https://viajessol.es"}]}
PAGES = {"https://viajessol.es": HOME, "https://viajessol.es/contacto": CONTACTO}


def discovered(conn, s, actor, name="Viajes Sol", site="https://viajessol.es", email=None):
    """A company as OpenStreetMap search creates it: not researched yet."""
    cid, _ = leads.create_company(conn, s, actor, CompanyIn(name=name, website=site, country_iso2="ES",
                                                            preferred_language="es", lead_source="openstreetmap"))
    contact = leads.add_contact(conn, s, actor, cid, ContactIn(email=email, source_url=site)) if email else None
    return cid, contact


def researcher(conn, s, actor, profile=PROFILE, pages=PAGES):
    calls = []

    def run(cid):
        calls.append(cid)
        return drafting.research_and_score(conn, s, actor, pages.__getitem__, FakeJSON(profile), cid)
    run.calls = calls
    return run


# ----------------------------------------------------------------- the list

def test_companies_with_a_first_email_are_hidden_by_default(conn, s, team):
    owner, amira = team
    started, contact = company(conn, s, owner)
    fresh, _ = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    spanish_draft(conn, s, amira, started, contact)
    ids = lambda **kw: {r["id"] for r in leads.list_companies(conn, owner, **kw)}
    assert ids(first_email="none") == {fresh}
    assert ids(first_email="started") == {started}
    assert ids() == {started, fresh}


# ----------------------------------------------------------------- research and draft

def test_a_discovered_lead_is_researched_then_drafted_in_one_go(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner)                       # no email yet: the website has one
    run = researcher(conn, s, amira)
    r = drafting.draft_many(conn, s, amira, None, [cid], research=run)
    assert run.calls == [cid] and r["researched"] == [cid] and r["skipped"] == []
    m = messages.get(conn, r["created"][0]["message_id"])
    codes = {c["code"]: c["severity"] for c in messages.refresh_checks(conn, m["id"])}
    assert "not_researched" not in codes and not {k for k, v in codes.items() if v == "error"}
    c = conn.execute("SELECT research_status, status FROM companies WHERE id=?", (cid,)).fetchone()
    assert tuple(c) == ("done", "qualified")


def test_without_research_a_discovered_lead_is_still_blocked(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner, email="info@viajessol.es")
    r = drafting.draft_many(conn, s, amira, None, [cid])
    codes = {c["code"]: c["severity"] for c in messages.refresh_checks(conn, r["created"][0]["message_id"])}
    assert codes["not_researched"] == "error"


def test_research_that_finds_no_fit_skips_the_draft_with_the_reason(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner, email="info@viajessol.es")
    run = researcher(conn, s, amira, dict(PROFILE, is_travel_business=False, business_type="other"))
    r = drafting.draft_many(conn, s, amira, None, [cid], research=run)
    assert r["created"] == [] and "not a fit (failed: travel business)" in r["skipped"][0]["reason"]


def test_an_unreadable_website_still_gives_a_draft_with_a_warning(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner, email="info@viajessol.es")

    def blocked(url):
        raise FetchError("HTTP 403")
    r = drafting.draft_many(conn, s, amira, None, [cid], research=lambda c: drafting.research_and_score(
        conn, s, amira, blocked, FakeJSON(PROFILE), c))
    assert len(r["created"]) == 1 and r["researched"] == []
    codes = {c["code"]: c["severity"] for c in messages.refresh_checks(conn, r["created"][0]["message_id"])}
    assert codes["research_failed"] == "warning"


def test_researched_companies_are_not_researched_again(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner, email="info@viajessol.es")
    conn.execute("UPDATE companies SET research_status='done' WHERE id=?", (cid,))
    run = researcher(conn, s, amira)
    drafting.draft_many(conn, s, amira, None, [cid], research=run)
    assert run.calls == []


def test_one_language_for_the_whole_batch(conn, s, team):
    owner, amira = team
    a, _ = company(conn, s, owner)
    b, _ = company(conn, s, owner, "Viajes Luna", "https://viajesluna.es", email="info@viajesluna.es")
    r = drafting.draft_many(conn, s, amira, None, [a, b], language="en")
    langs = {messages.get(conn, x["message_id"])["language_code"] for x in r["created"]}
    assert langs == {"en"}
    body = messages.get(conn, r["created"][0]["message_id"])["body"]
    assert body.startswith("Dear Viajes") and "on request" in body


# ----------------------------------------------------------------- the message: flexibility first

@pytest.mark.parametrize("language, words", [
    ("es", "adaptamos nuestros circuitos"), ("it", "adattiamo i nostri tour"), ("en", "we adapt our tours"),
    ("pt", "adaptamos nossos roteiros"), ("ar", "نكيّف جولاتنا")])
def test_template_email_leads_with_flexibility_and_names_no_tour_without_approval(language, words):
    subject, body = drafting.fallback_text(language, "first_contact", company="Viajes Sol", sender="Amira")
    assert words in body and "—" not in body and "{" not in body
    assert "\n\n\n" not in body
    _, with_tours = drafting.fallback_text(language, "first_contact", company="Viajes Sol", sender="Amira",
                                           names="Dubai Desert Safari")
    assert "Dubai Desert Safari" in with_tours and "Dubai Desert Safari" not in body


def test_template_names_approved_tours_only_as_examples(conn, s, team):
    owner, amira = team
    approved_product(conn, s, owner, "Cairo Pyramids Tour", "cairo", "cultural")
    cid, contact = company(conn, s, owner)
    conn.execute("UPDATE companies SET destinations_of_interest='[\"egypt\"]' WHERE id=?", (cid,))
    mid = drafting.draft_outreach(conn, s, amira, None, company_id=cid, contact_id=contact)
    body = messages.get(conn, mid)["body"]
    assert "adaptamos nuestros circuitos" in body
    assert body.index("adaptamos") < body.index("Cairo Pyramids Tour")


def test_gemini_is_told_flexibility_is_the_main_point(conn, s, team):
    owner, amira = team
    cid, contact = company(conn, s, owner)
    model = FakeJSON({"subject": "Circuitos a medida", "body": "Hola, adaptamos circuitos a sus programas y "
                                                               "clientes. ¿Le envío el catálogo?"})
    drafting.draft_outreach(conn, s, amira, model, company_id=cid, contact_id=contact)
    prompt = model.prompts[0][1]
    assert "flexible partner" in prompt and "designs private, group and special-interest tours" in prompt
    assert "Make flexibility the main point" in prompt
    assert "do not name specific tours" in prompt


# ----------------------------------------------------------------- the page

def test_company_panel_offers_to_draft_the_first_email(app_env):
    s, c = app_env
    from streamlit.testing.v1 import AppTest
    from app import auth
    at = AppTest.from_file(str(__import__("pathlib").Path(__file__).resolve().parent.parent / "ui" /
                               "streamlit_app.py"), default_timeout=60)
    at.session_state["sid"] = auth.login(c, s, email="owner@example.com", password="OwnerPassw0rd!")
    at.run()
    at.sidebar.radio[0].set_value("Companies").run()
    assert not at.exception, at.exception
    labels = [b.label for b in at.button]
    assert any(label.endswith("draft the first email") or label == "Draft the first email" for label in labels), labels
    assert "First email" in [sb.label for sb in at.selectbox]
