"""Round 10 (2026-12-22): emails the app used to miss, and choosing companies on the list.
- No address on the first pages: the contact, legal, about and privacy pages of the same site are read too.
- An address on the company's other domain is kept; data-protection mailboxes never are.
- An address a site hides from programs is not decoded: the person is told which page to open.
- "Find missing emails" does this for companies already researched, without AI, and scores them again.
- Companies list: filter by country, "Select all", and companies marked not fit are written to only on request."""
import pytest

from app import drafting, leads, research
from app.leads import CompanyIn
from app.web import FetchError
from tests.test_amira_sends_everything import app  # noqa: F401 (fixture)
from tests.test_draft_from_companies import PROFILE, discovered
from tests.test_live_sending import second_company
from tests.test_platform import FakeJSON, company, s, team  # noqa: F401 (fixtures)
from tests.test_ui_smoke import app_env  # noqa: F401 (fixture)

SITE = "https://viajessol.es"
HOME = ('<html lang="es"><body><p>Somos un turoperador de Madrid con circuitos por Egipto y Marruecos para grupos.</p>'
        '<a href="/viajes">Viajes</a><a href="/contacto">Contacto</a><a href="/privacidad">Privacidad</a>'
        '<a href="/aviso-legal">Aviso legal</a><a href="https://otra-web.es/aviso-legal">Aviso legal</a></body></html>')
FORM = "<html><form>Nombre, mensaje</form></html>"
LEGAL = "<html><p>Titular: Viajes Sol S.L. Correo: hola@viajessol.es. Datos: dpo@viajessol.es</p></html>"
HIDDEN = ('<html><p>Correo: <a href="/cdn-cgi/l/email-protection" class="__cf_email__" data-cfemail="0011">'
          "[email&#160;protected]</a></p></html>")


class Site:
    """A website: pages by address, everything else is a 404. Remembers what was read."""
    def __init__(self, **pages):
        self.pages = {SITE: HOME, **{f"{SITE}/{k.replace('_', '-')}": v for k, v in pages.items()}}
        self.read = []

    def __call__(self, url):
        self.read.append(url.removeprefix(SITE) or "/")
        if url not in self.pages:
            raise FetchError(f"{url}: HTTP Error 404: Not Found", status=404)
        return self.pages[url]


def emails(conn, cid):
    return [(r["email"], r["source_url"]) for r in conn.execute("SELECT * FROM contacts WHERE company_id=?", (cid,))]


# ----------------------------------------------------------------- which addresses are theirs

def test_an_address_on_the_companys_other_domain_is_kept():
    keep = research.acceptable_email
    assert keep("ana@viajescometa.com", "safarisdelsur.com", "Viajes Cometa")      # the site has a brand's name
    assert keep("info@viajes-cometa.es", "safarisdelsur.com", "Viajes Cométa")     # hyphens and accents
    assert keep("grupos@btrips.com", "bthetripsbrand.com", "B the trips brand")    # the first words of the name
    assert keep("info@cometa.travel", "safarisdelsur.com", "Viajes Cometa")
    assert not keep("info@travel-partner.com", "soltravel.es", "Sol Travel")       # only a common word in common
    assert not keep("info@viajesluna.es", "viajessol.es", "Viajes Sol")
    assert not keep("hola@agenciaweb.com", "viajessol.es", "Agencia Viajes Sol")   # who made the website


@pytest.mark.parametrize("local", ["dpo", "privacidad", "privacy", "lopd", "gdpr", "proteccion.datos.sol",
                                   "protecciondedatos", "baja"])
def test_data_protection_mailboxes_are_never_contacts(local):
    assert not research.acceptable_email(f"{local}@viajessol.es", "viajessol.es", "Viajes Sol")


# ----------------------------------------------------------------- where they are found

def test_research_reads_the_legal_page_when_no_other_page_has_an_address(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner)
    site, model = Site(viajes=FORM, contacto=FORM, aviso_legal=LEGAL, privacidad=LEGAL), FakeJSON(PROFILE)
    report = research.research_company(conn, s, amira, site, model, cid)
    assert site.read == ["/", "/viajes", "/contacto", "/aviso-legal"]              # stops at the first address
    assert report["emails"] == 1 and emails(conn, cid) == [("hola@viajessol.es", f"{SITE}/aviso-legal")]
    assert "Titular" not in model.prompts[0][1]                                    # legal text is not sent to the AI


def test_no_extra_page_is_read_when_an_address_is_known(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner, email="info@viajessol.es")
    site = Site(viajes=FORM, contacto=FORM, aviso_legal=LEGAL)
    research.research_company(conn, s, amira, site, FakeJSON(PROFILE), cid)
    assert "/aviso-legal" not in site.read and [e for e, _ in emails(conn, cid)] == ["info@viajessol.es"]


def test_a_hidden_address_is_not_decoded_but_the_page_is_named(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner)
    research.research_company(conn, s, amira, Site(contacto=HIDDEN, aviso_legal=HIDDEN), FakeJSON(PROFILE), cid)
    assert emails(conn, cid) == []
    assert research.hidden_email_page(conn, cid) == f"{SITE}/aviso-legal"
    r = drafting.draft_many(conn, s, amira, None, [cid])
    assert not r["created"] and f"open {SITE}/aviso-legal in your browser" in r["skipped"][0]["reason"]


def test_find_missing_emails_without_ai_scores_the_company_again(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner)
    luna, _ = discovered(conn, s, owner, "Viajes Luna", "https://viajesluna.es")
    drafting.research_and_score(conn, s, amira, Site(contacto=FORM), FakeJSON(PROFILE), cid)
    conn.execute("UPDATE companies SET research_status='done' WHERE id=?", (luna,))
    new, _ = discovered(conn, s, owner, "Viajes Mar", "https://viajesmar.es")      # not researched yet
    status = lambda: conn.execute("SELECT status FROM companies WHERE id=?", (cid,)).fetchone()[0]
    assert status() == "not_fit"                                                   # nobody could reach them
    ids = drafting.without_email(conn, [new, luna, cid])
    assert ids == [luna, cid]
    r = drafting.find_missing_emails(conn, s, amira, Site(aviso_legal=LEGAL), ids)
    assert r["found"] == [{"company": "Viajes Sol", "emails": ["hola@viajessol.es"]}]
    assert [x["company"] for x in r["missing"]] == ["Viajes Luna"] and "could not be read" in r["missing"][0]["reason"]
    assert status() == "qualified" and drafting.without_email(conn, ids) == [luna]


def test_a_suppressed_company_is_neither_searched_nor_drafted(conn, s, team):
    owner, amira = team
    cid, _ = discovered(conn, s, owner)
    leads.suppress(conn, s, owner, kind="domain", value="viajessol.es", reason="manual")
    site = Site(aviso_legal=LEGAL)
    with pytest.raises(ValueError, match="do-not-contact"):
        research.find_emails(conn, s, amira, site, cid)
    assert not site.read
    assert drafting.draft_many(conn, s, amira, None, [cid])["skipped"][0]["reason"] == "on the do-not-contact list"


# ----------------------------------------------------------------- the list

def test_companies_by_country(conn, s, team):
    owner, amira = team
    es, _ = company(conn, s, owner)
    ae, _ = company(conn, s, owner, "Duna Tours", "https://dunatours.ae", "AE", "en", email=None)
    none, _ = leads.create_company(conn, s, owner, CompanyIn(name="Sin Pais", website="https://sinpais.com"))
    ids = lambda **kw: [r["id"] for r in leads.list_companies(conn, owner, **kw)]
    assert (ids(country="ES"), ids(country="AE"), ids(country="?")) == ([es], [ae], [none])
    assert len(ids()) == 3
    names = leads.company_countries(conn, owner)
    assert list(names) == ["ES", "AE", "?"] and names["ES"] == "Spain" and names["?"] == "Not known"
    assert list(leads.company_countries(conn, owner, "UAE")) == ["AE"]



def test_ui_select_all_ticks_every_listed_company_but_not_fit_ones_wait_for_a_choice(app):
    s, c, owner, _, _, open_page = app
    ids = [second_company(c, s, owner, n)[0] for n in (1, 2)]
    c.execute("UPDATE companies SET status='not_fit' WHERE id=?", (ids[0],))
    at = open_page("Companies")
    assert not [b for b in at.button if b.key == "bulk_draft"]
    at.button(key="select_all").click().run()
    assert not at.exception, at.exception
    assert at.button(key="bulk_draft").label == "Research and draft 2 companies"      # three listed, one not fit
    at.checkbox(key="bulk_not_fit").check().run()
    assert at.button(key="bulk_draft").label == "Research and draft 3 companies"
    assert not [b for b in at.button if b.key == "select_all"]                       # all are ticked already
    at.button(key="select_none").click().run()
    assert not [b for b in at.button if b.key in ("bulk_draft", "select_none")]


def test_ui_country_filter_limits_what_select_all_ticks(app):
    s, c, owner, _, _, open_page = app
    company(c, s, owner, "Duna Tours", "https://dunatours.ae", "AE", "en", email="info@dunatours.ae")
    company(c, s, owner, "Oasis Tours", "https://oasistours.ae", "AE", "en", email="info@oasistours.ae")
    at = open_page("Companies")
    country = next(b for b in at.selectbox if b.label == "Country")
    assert country.options == ["All", "Spain", "United Arab Emirates"]
    country.set_value("AE").run()
    at.button(key="select_all").click().run()
    assert not at.exception, at.exception
    assert at.button(key="bulk_draft").label == "Research and draft 2 companies"
