"""The Overture Maps lead search: cities, reading the files, choosing and ordering, storing, limits.

Nothing here uses the internet: the client reads a small parquet file written by the test, and the
searches get a fake client.
"""
import json
import urllib.error
from dataclasses import replace
from datetime import timedelta

import pytest

from app import discovery, discovery_guard as guard, leads, overture
from app.db import transaction
from app.leads import CompanyIn
from app.rbac import PermissionDenied
from tests.test_discovery import cfg, team  # noqa: F401 (team is a fixture)

RELEASE = "2026-12-16.0"


def place(name, site, *, email=None, category="travel_agent", status="open", country="IT", locality="Roma",
          lon=12.49, lat=41.89, confidence=0.9, phone="+39 06 123 456", pid=None):
    return {"id": pid or "id-" + overture.fold(name), "confidence": confidence, "websites": [site] if site else None,
            "emails": [email] if email else None, "phones": [phone] if phone else None,
            "addresses": [{"locality": locality, "country": country}], "names": {"primary": name},
            "operating_status": status, "taxonomy": {"primary": category}, "bbox": {"xmin": lon, "ymin": lat}}


def fake(places, release=RELEASE):
    def query(box, categories):
        query.calls.append((box, categories))
        return release, list(places)
    query.calls = []
    return query


ROME = overture.find_city("Roma", "IT")


def short(places, city=ROME):
    return overture.shortlist(places, city, discovery.is_excluded_domain)


# ----------------------------------------------------------------- cities

@pytest.mark.parametrize("typed, country, spelled, near", [
    ("roma", "it", "Roma", (41.9, 12.5)), ("Rome", "IT", "Rome", (41.9, 12.5)), ("MILANO", "IT", "Milano", (45.5, 9.2)),
    ("sao paulo", "BR", "São Paulo", (-23.5, -46.6)), ("Ciudad de México", "MX", "Ciudad de México", (19.4, -99.1)),
    ("Bogota", "CO", "Bogotá", (4.6, -74.1)), ("Dubai", "AE", "Dubai", (25.1, 55.3)), ("دبي", "AE", "دبي", (25.1, 55.3))])
def test_cities_are_found_by_local_or_english_name(typed, country, spelled, near):
    city = overture.find_city(typed, country)
    assert city.name in (spelled, overture.find_city(spelled, country).name)
    assert (round(city.lat, 1), round(city.lon, 1)) == pytest.approx(near, abs=0.11)
    west, south, east, north = city.box
    assert west < city.lon < east and south < city.lat < north and north - south < 0.5


def test_same_name_in_two_countries_needs_the_country():
    assert overture.find_city("Córdoba", "ES").lat > 0 > overture.find_city("Córdoba", "AR").lat
    assert overture.find_city("Madrid", "IT") is None and overture.find_city("", "ES") is None
    assert overture.find_city("Atlantis", "ES") is None


# ----------------------------------------------------------------- choosing and ordering

def test_only_open_companies_with_their_own_website_are_kept():
    total, kept = short([
        place("Agenzia Buona", "http://www.buona.it/contatti.html?x=1"), place("Chiusa", "https://chiusa.it", status="permanently_closed"),
        place("Pausa", "https://pausa.it", status="temporarily_closed"), place("Social", "https://www.facebook.com/social"),
        place("Portale", "https://www.tripadvisor.it/x"), place("Senza sito", None), place("Estera", "https://estera.fr", country="FR"),
        place("OceanAir Travels", "https://oceanairtravels.com"), place("Emirates Check-in", "https://www.emirates.com")])
    assert total == 1 and [k["name"] for k in kept] == ["Agenzia Buona"]
    # Research opens https only; the page the record pointed at does not matter.
    assert kept[0]["website"] == "https://www.buona.it" and kept[0]["phone"] == "+3906123456"
    assert kept[0]["url"].startswith("https://explore.overturemaps.org/?feature=places.place.id-agenziabuona#17/41.89/12.49")


def test_likeliest_fits_come_first():
    _, kept = short([
        place("Rome Private Tours", "https://romeprivatetours.com"), place("Rossi Noleggio Auto", "https://rossinoleggio.it"),
        place("Bianchi", "https://bianchi.it"), place("Bianchi Viaggi", "https://bianchiviaggi.it"),
        place("Viaggi Egitto e Marocco", "https://nilo.it"), place("Il Mondo Viaggi", "https://ilmondoviaggi.it")])
    names = [k["name"] for k in kept]
    assert names[:4] == ["Viaggi Egitto e Marocco", "Il Mondo Viaggi", "Bianchi Viaggi", "Bianchi"]
    assert set(names[4:]) == {"Rome Private Tours", "Rossi Noleggio Auto"}
    assert kept[0]["regions"] == ["Egypt", "Morocco"]


def test_between_equals_the_secure_website_comes_first():
    _, kept = short([place("Aldo Viaggi", "http://aldoviaggi.it", email="info@aldoviaggi.it"), place("Zeta Viaggi", "https://zetaviaggi.it")])
    assert [k["name"] for k in kept] == ["Zeta Viaggi", "Aldo Viaggi"]


@pytest.mark.parametrize("name, domain", [("Tour Romano", "romano.it"), ("Agenzia Romana", "roman-viaggi.it"),
                                          ("Giromania", "giromania.it")])
def test_rome_is_not_oman(name, domain):
    assert overture.likely_fit(name, domain, ROME)[1] == []


def test_in_dubai_its_own_name_and_desert_safaris_are_no_advantage():
    dubai = overture.find_city("Dubai", "AE")
    plain, regions = overture.likely_fit("Dubai Star Travel", "dubaistar.ae", dubai)
    assert regions == [] and overture.likely_fit("Dubai Desert Safari Travel", "x.ae", dubai)[0] < plain
    assert overture.likely_fit("Egypt Holidays", "egyptholidays.ae", dubai)[1] == ["Egypt"]


def test_branches_are_one_company_with_the_name_closest_to_its_website():
    total, kept = short([place("Marocco Desert Raid con Beta 430", "https://www.viaggiavventure.it"),
                         place("Viaggi Avventure", "http://viaggiavventure.it/sede"),
                         place("Viaggi Avventure (Ostia branch)", "https://ostia.viaggiavventure.it")])
    assert total == 1 and kept[0]["name"] == "Viaggi Avventure" and kept[0]["regions"] == ["Morocco"]


def test_a_name_that_only_says_travel_agency_is_replaced():
    _, kept = short([place("Agenzia di Viaggi", "https://gattomondo.it"), place("Agenzia Viaggi", "https://www.lunaviaggi.it"),
                     place("Luna Viaggi & Vacanze", "https://lunaviaggi.it")])
    assert {k["domain"]: k["name"] for k in kept} == {"gattomondo.it": "gattomondo.it", "lunaviaggi.it": "Luna Viaggi & Vacanze"}


def test_only_an_address_on_the_companys_own_domain_is_kept():
    _, kept = short([place("Alfa Viaggi", "https://alfaviaggi.it", email="alfa@gmail.com"),
                     place("Beta Viaggi", "https://www.betaviaggi.it", email="Info@BetaViaggi.it"),
                     place("Gamma Viaggi", "https://gammaviaggi.it", email="mario@altro.it")])
    assert {k["name"]: k["email"] for k in kept} == {"Alfa Viaggi": None, "Beta Viaggi": "info@betaviaggi.it",
                                                     "Gamma Viaggi": None}


def test_a_neighbouring_town_is_named_as_itself():
    _, kept = short([place("Uno Viaggi", "https://uno.it", locality="ROME"), place("Due Viaggi", "https://due.it", locality="Guidonia Montecelio"),
                     place("Tre Viaggi", "https://tre.it", locality=None)])
    assert {k["name"]: k["city"] for k in kept} == {"Uno Viaggi": "Roma", "Due Viaggi": "Guidonia Montecelio", "Tre Viaggi": "Roma"}


# ----------------------------------------------------------------- storing

AGENCIES = [place("Viaggi Egitto", "https://viaggiegitto.it", email="info@viaggiegitto.it"),
            place("Mondo Viaggi", "https://mondoviaggi.it"), place("Verdi Viaggi", "https://verdiviaggi.it"),
            place("Neri", "https://neri.it")]


def search(conn, s, user, query, **kw):
    args = {"company_type": "travel_agency", "location": "Roma", "country_iso2": "IT", **kw}
    return conn.execute("SELECT * FROM discovery_runs WHERE id=?",
                        (discovery.run_overture_search(conn, s, user, query, **args),)).fetchone()


def test_each_search_gives_the_next_companies_and_downloads_once(conn, settings, team):
    _, amira = team
    s, query = cfg(settings), fake(AGENCIES)
    first = search(conn, s, amira, query, limit=2)
    assert (first["found"], first["created"], first["from_cache"], first["status"]) == (4, 2, 0, "done")
    assert first["query"] == "Overture Maps: travel_agency in Roma, IT"
    cands = discovery.run_candidates(conn, amira, first["id"])
    assert [c["company"] for c in cands] == ["Viaggi Egitto", "Mondo Viaggi"]               # best first on the screen
    assert "mentions Egypt" in cands[0]["why it may fit"] and RELEASE in cands[0]["why it may fit"]
    assert "Overture Maps Foundation" in cands[0]["why it may fit"]
    assert cands[0]["found on"].startswith("https://explore.overturemaps.org/?feature=places.place.")
    # Research takes the newest lead first: that is the best one.
    assert conn.execute("SELECT name FROM companies ORDER BY id DESC LIMIT 1").fetchone()[0] == "Viaggi Egitto"
    # Even with today's limit used up, and under the city's English name: the next two, from the cache.
    second = search(conn, cfg(settings, overture_daily_limit=0), amira, query, location="Rome", limit=5)
    assert (second["created"], second["duplicates"], second["from_cache"]) == (2, 2, 1) and len(query.calls) == 1
    assert {c["company"] for c in discovery.run_candidates(conn, amira, second["id"])} == {"Verdi Viaggi", "Neri"}
    third = search(conn, s, amira, query)
    assert (third["created"], third["duplicates"]) == (0, 4)
    with pytest.raises(discovery.SourceNotReady, match="Today's limit"):
        search(conn, cfg(settings, overture_daily_limit=0), amira, query, location="Milano")


def test_what_is_saved_about_a_company(conn, settings, team):
    _, amira = team
    search(conn, cfg(settings), amira, fake(AGENCIES), limit=1)
    c = conn.execute("SELECT * FROM companies").fetchone()
    assert (c["name"], c["website"], c["country_iso2"], c["market_code"], c["preferred_language"], c["language_source"],
            c["city"], c["lead_source"], c["research_status"]) == \
        ("Viaggi Egitto", "https://viaggiegitto.it", "IT", "IT", "it", "detected", "Roma", "overture", "pending")
    assert conn.execute("SELECT email FROM contacts").fetchone()[0] == "info@viaggiegitto.it"
    from app.messages import AUTO_DISCOVERY_SOURCES
    assert "overture" in AUTO_DISCOVERY_SOURCES             # no first email before research has run


def test_known_and_do_not_contact_companies_do_not_use_up_the_limit(conn, settings, team):
    owner, amira = team
    cid, _ = leads.create_company(conn, settings, owner, CompanyIn(name="Viaggi Egitto Srl", website="https://viaggiegitto.it"))
    leads.suppress(conn, settings, owner, kind="domain", value="mondoviaggi.it", reason="opt_out")
    run = search(conn, cfg(settings), amira, fake(AGENCIES), limit=2)
    assert (run["created"], run["duplicates"], run["skipped"]) == (2, 1, 1)
    names = {r[0] for r in conn.execute("SELECT name FROM companies")}
    assert names == {"Viaggi Egitto Srl", "Verdi Viaggi", "Neri"}
    # The company we already had keeps its own details and contacts.
    assert conn.execute("SELECT COUNT(*) FROM contacts WHERE company_id=?", (cid,)).fetchone()[0] == 0


def test_refusals_come_before_any_download(conn, settings, team):
    _, amira = team
    s, query = cfg(settings), fake(AGENCIES)
    for kw, message in (({"company_type": "hotel_resort"}, "no reliable category"), ({"location": "Atlantis"}, "not in the city list"),
                        ({"country_iso2": "FR"}, "country code"), ({"country_iso2": ""}, "country code")):
        with pytest.raises(discovery.DiscoveryError, match=message):
            search(conn, s, amira, query, **kw)
    with pytest.raises(PermissionDenied):
        search(conn, s, replace(amira, permissions=frozenset()), query)
    assert not query.calls and conn.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0] == 0


def test_a_failed_download_is_reported_and_can_be_repeated(conn, settings, team):
    _, amira = team

    def broken(box, categories):
        raise discovery.DiscoveryError("Could not read Overture Maps (timeout).")
    with pytest.raises(discovery.DiscoveryError, match="Could not read"):
        search(conn, cfg(settings), amira, broken)
    assert tuple(conn.execute("SELECT status, error FROM discovery_runs").fetchone()) == \
        ("failed", "Could not read Overture Maps (timeout).")
    assert guard.pause_of(conn, "overture") is None and conn.execute("SELECT COUNT(*) FROM discovery_cache").fetchone()[0] == 0
    assert search(conn, cfg(settings), amira, fake(AGENCIES))["created"] == 4


def test_the_kept_answer_expires(conn, settings, team):
    _, amira = team
    query = fake(AGENCIES)
    search(conn, cfg(settings), amira, query, limit=1)
    with transaction(conn):
        conn.execute("UPDATE discovery_cache SET expires_at=?", (guard._iso(guard._now() - timedelta(minutes=1)),))
    search(conn, cfg(settings), amira, query, limit=1)
    assert len(query.calls) == 2


# ----------------------------------------------------------------- the client, on a local file

@pytest.fixture
def release_files(tmp_path):
    """A tiny Overture release: one parquet file covering Italy, and its catalogue."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    from pyarrow import fs
    s = pa.string()
    schema = pa.schema([("id", s), ("confidence", pa.float64()), ("websites", pa.list_(s)), ("emails", pa.list_(s)),
                        ("phones", pa.list_(s)), ("addresses", pa.list_(pa.struct([("freeform", s), ("locality", s), ("country", s)]))),
                        ("names", pa.struct([("primary", s)])), ("operating_status", s), ("taxonomy", pa.struct([("primary", s)])),
                        ("bbox", pa.struct([("xmin", pa.float64()), ("ymin", pa.float64())]))])
    rows = [place("Mondo Viaggi", "https://mondoviaggi.it"), place("Pizzeria", "https://pizza.it", category="restaurant"),
            place("Senza Sito", None), place("Operatore", "https://operatore.it", category="tour_operator"),
            place("Milano Viaggi", "https://milanoviaggi.it", lon=9.19, lat=45.46),
            place("Bari Viaggi", "https://bariviaggi.it", lon=16.87, lat=41.12)]
    rel = f"{overture.BUCKET}/release/{RELEASE}/theme=places/type=place/part-00008-ab-c000.zstd.parquet"
    path = tmp_path / rel
    path.parent.mkdir(parents=True)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), path, row_group_size=4, compression="zstd")
    base = f"https://stac.overturemaps.org/{RELEASE}/places/place/"
    href = f"https://{overture.BUCKET}.s3.us-west-2.amazonaws.com/{rel.split('/', 1)[1]}"
    pages = {overture.CATALOG_URL: {"latest": RELEASE},
             base + "collection.json": {"links": [{"rel": "root", "href": "x"}, {"rel": "item", "href": base + "0.json"},
                                                  {"rel": "item", "href": base + "1.json"}],
                                        "extent": {"spatial": {"bbox": [[-180, -90, 180, 90], [4, 35, 36, 48], [-130, 0, -60, 50]]}}},
             base + "0.json": {"assets": {"aws": {"href": href}}}}
    return pages, fs.SubTreeFileSystem(str(tmp_path), fs.LocalFileSystem())


def test_the_client_reads_only_the_city_and_the_category(release_files):
    pages, files = release_files
    asked = []
    run = overture.overture_client(lambda url: asked.append(url) or pages[url], files)
    release, found = run(ROME.box, overture.CATEGORIES["travel_agency"])
    assert release == RELEASE and [p["names"]["primary"] for p in found] == ["Mondo Viaggi"]
    assert not any(url.endswith("1.json") for url in asked)             # the file for the Americas is left alone
    assert short(found)[1][0]["domain"] == "mondoviaggi.it"
    assert [p["names"]["primary"] for p in run(ROME.box, overture.CATEGORIES["tour_operator"])[1]] == ["Operatore"]


def test_the_client_explains_what_went_wrong(release_files):
    pages, files = release_files

    def offline(url):
        raise urllib.error.URLError("no network")
    with pytest.raises(discovery.DiscoveryError, match="Could not read Overture Maps.*try again"):
        overture.overture_client(offline, files)(ROME.box, ("travel_agent",))
    with pytest.raises(discovery.DiscoveryError, match="which release"):
        overture.overture_client(lambda url: {"latest": "../../x"}, files)(ROME.box, ("travel_agent",))
    moved = {**pages, f"https://stac.overturemaps.org/{RELEASE}/places/place/0.json":
             {"assets": {"aws": {"href": "https://elsewhere.example/part.parquet"}}}}
    with pytest.raises(discovery.DiscoveryError, match="needs an update"):
        overture.overture_client(moved.__getitem__, files)(ROME.box, ("travel_agent",))


def test_a_real_kept_answer_is_plain_json(conn, settings, team):
    _, amira = team
    search(conn, cfg(settings), amira, fake(AGENCIES), limit=1)
    kept = json.loads(conn.execute("SELECT payload_json FROM discovery_cache WHERE source='overture'").fetchone()[0])
    assert (kept["release"], kept["total"], len(kept["companies"])) == (RELEASE, 4, 4)
