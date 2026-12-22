"""Overture Maps places: a free, open dataset of businesses, read for one city at a time.

https://overturemaps.org publishes the whole dataset every month as public files (no key,
no account, no billing). A search downloads only the parts of those files that cover the
city and only the columns used here: about 15 to 60 MB, 10 to 60 seconds. app/discovery.py
keeps the answer (DISCOVERY_OVERTURE_CACHE_DAYS), so the next companies of the same city
and type come at once.

Licences of the place records: CDLA Permissive 2.0, Apache 2.0 or CC0, depending on who gave
the record to Overture. They allow storing the data and using it commercially.

Nothing here reads a company's website or writes to the database.
"""
from __future__ import annotations

import json
import math
import re
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .config import PROJECT_ROOT
from .discovery_guard import DiscoveryError
from .leads import GENERIC_LOCALPARTS, canonical_domain, site_key, social_platform

ATTRIBUTION = "Overture Maps Foundation (overturemaps.org)"
CATALOG_URL = "https://stac.overturemaps.org/catalog.json"
BUCKET, REGION = "overturemaps-us-west-2", "us-west-2"
CITIES_PATH = PROJECT_ROOT / "config" / "cities.tsv"
# Our company type -> Overture's categories (taxonomy.primary). Only types Overture tells apart:
# its hotels carry no stars and its event planners are mostly parties, so neither is offered.
CATEGORIES: dict[str, tuple[str, ...]] = {
    "travel_agency": ("travel_agent", "travel_service"),
    "tour_operator": ("tour_operator",),
}
MAX_KEPT = 400              # companies kept per city and type, best first

Box = tuple[float, float, float, float]                             # west, south, east, north
OvertureQuery = Callable[[Box, tuple[str, ...]], tuple[str, list[dict]]]    # -> (release, places)


# --------------------------------------------------------------------------- cities

def fold(text: str | None) -> str:
    """'São Paulo' -> 'saopaulo': accents, case, spaces and punctuation do not matter."""
    plain = unicodedata.normalize("NFKD", (text or "").casefold())
    return "".join(ch for ch in plain if ch.isalnum())


@dataclass(frozen=True)
class City:
    name: str               # as the person typed it, spelled properly: Roma, Milano, São Paulo
    country_iso2: str
    population: int
    lat: float
    lon: float
    names: tuple[str, ...]

    @property
    def box(self) -> Box:
        """A square around the centre: 8 km each way for a town, 25 km for the largest cities."""
        km = next(k for size, k in ((5_000_000, 25), (1_000_000, 18), (300_000, 12), (0, 8)) if self.population >= size)
        dy = km / 111.0
        dx = dy / math.cos(math.radians(self.lat))
        return (round(self.lon - dx, 4), round(self.lat - dy, 4), round(self.lon + dx, 4), round(self.lat + dy, 4))


@lru_cache(maxsize=2)
def _cities(path: Path = CITIES_PATH) -> dict[tuple[str, str], tuple]:
    """(country, folded name) -> (population, lat, lon, names, this name). The larger city wins a shared name."""
    out: dict[tuple[str, str], tuple] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        country, population, lat, lon, names = line.split("\t")
        spelled = tuple(names.split("|"))
        for rank, n in enumerate(spelled):
            key, row = (country, fold(n)), (int(population), float(lat), float(lon), spelled, n, rank)
            if key[1] and (key not in out or out[key][0] < row[0]):
                out[key] = row
    return out


def find_city(name: str, country_iso2: str) -> City | None:
    row = _cities().get(((country_iso2 or "").upper(), fold(name)))
    return City(name=row[4], country_iso2=country_iso2.upper(), population=row[0], lat=row[1], lon=row[2],
                names=row[3]) if row else None


def countries() -> list[str]:
    return sorted({c for c, _ in _cities()})


# --------------------------------------------------------------------------- reading the files

# Only these columns are downloaded. The files hold about twice as much.
COLUMNS = ["id", "confidence", "websites.list.element", "emails.list.element", "phones.list.element",
           "addresses.list.element.locality", "addresses.list.element.country", "names.primary",
           "operating_status", "taxonomy.primary", "bbox.xmin", "bbox.ymin"]


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "lead-discovery/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def _overlaps(a: Box, b: Box) -> bool:
    return a[0] <= b[2] and a[2] >= b[0] and a[1] <= b[3] and a[3] >= b[1]


def _files_for(box: Box, get_json: Callable[[str], dict]) -> tuple[str, list[str]]:
    """The newest release and its files that cover the box, from Overture's public catalogue."""
    release = str(get_json(CATALOG_URL).get("latest") or "")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", release):
        raise DiscoveryError("Overture Maps did not say which release is the newest. Try again later.")
    base = f"https://stac.overturemaps.org/{release}/places/place/"
    collection = get_json(base + "collection.json")
    items = [link["href"] for link in collection["links"] if link.get("rel") == "item"]
    boxes = collection["extent"]["spatial"]["bbox"][1:]            # the first box covers everything
    if len(boxes) != len(items):
        boxes = [(-180, -90, 180, 90)] * len(items)                 # not one box per file: look in all of them
    paths = []
    for href, covered in zip(items, boxes):
        if not _overlaps(box, tuple(covered)):
            continue
        if not href.startswith(base):
            raise DiscoveryError("Overture Maps changed how it publishes its files; this search needs an update.")
        asset = json.dumps(get_json(href).get("assets", {}))
        m = re.search(rf"{BUCKET}[^\"]*?/(release/{re.escape(release)}/[\w=./-]+\.parquet)", asset)
        if not m:
            raise DiscoveryError("Overture Maps changed how it publishes its files; this search needs an update.")
        paths.append(f"{BUCKET}/{m.group(1)}")
    return release, paths


def _read_file(filesystem, path: str, box: Box, categories: tuple[str, ...]) -> list[dict]:
    """The places of these categories inside the box, with a website, from one file."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    with filesystem.open_input_file(path) as f:
        meta = pq.read_metadata(f)
    if not meta.num_row_groups:
        return []
    index = {meta.row_group(0).column(i).path_in_schema: i for i in range(meta.num_columns)}
    missing = [c for c in COLUMNS if c not in index]
    if missing:
        raise DiscoveryError(f"Overture Maps changed its columns ({', '.join(missing)} missing); "
                             "this search needs an update.")

    def covers(group: int) -> bool:
        x, y = (meta.row_group(group).column(index[c]).statistics for c in ("bbox.xmin", "bbox.ymin"))
        if not (x and y and x.has_min_max and y.has_min_max):
            return True
        return _overlaps(box, (x.min, y.min, x.max, y.max))

    def read(group: int) -> list[dict]:
        with filesystem.open_input_file(path) as f:
            t = pq.ParquetFile(f, metadata=meta, pre_buffer=True).read_row_group(group, columns=COLUMNS)
        x, y = (pc.struct_field(t["bbox"], n) for n in ("xmin", "ymin"))
        keep = pc.is_in(pc.struct_field(t["taxonomy"], "primary"), value_set=pa.array(categories))
        for cond in (pc.greater_equal(x, box[0]), pc.less_equal(x, box[2]), pc.greater_equal(y, box[1]),
                     pc.less_equal(y, box[3]), pc.is_valid(t["websites"])):
            keep = pc.and_kleene(keep, cond)
        return t.filter(keep).to_pylist()

    with ThreadPoolExecutor(max_workers=8) as pool:
        return [row for rows in pool.map(read, filter(covers, range(meta.num_row_groups))) for row in rows]


def overture_client(get_json: Callable[[str], dict] = _get_json, filesystem=None) -> OvertureQuery:
    """Free, keyless. Reads Overture's public files on Amazon S3 without an account."""

    def run(box: Box, categories: tuple[str, ...]) -> tuple[str, list[dict]]:
        try:
            from pyarrow import fs
        except ImportError:
            raise DiscoveryError("The pyarrow package is missing: python -m pip install -r requirements.txt") from None
        try:
            release, paths = _files_for(box, get_json)
            source = filesystem or fs.S3FileSystem(anonymous=True, region=REGION, connect_timeout=15,
                                                   request_timeout=60)
            return release, [row for path in paths for row in _read_file(source, path, box, categories)]
        except (OSError, ValueError, KeyError, TypeError) as e:     # URLError and timeouts are OSErrors
            raise DiscoveryError(f"Could not read Overture Maps ({type(e).__name__}: {str(e)[:120]}). "
                                 "Check the internet connection and try again in a few minutes.") from None

    return run


# --------------------------------------------------------------------------- choosing and ordering

# What a name or web address can tell before anyone reads the website. It only decides who is
# researched first: research and scoring decide who fits.
_REGIONS = {
    "Egypt": r"egipt|egitt|egypt|egito|\bcairo\b|nil[oe]\b", "Morocco": r"marruec|marocc|marroc|morocc|marrak",
    "the UAE": r"dubai|emirat|abu ?dhabi|\buae\b", "Oman": r"\boman\b", "Croatia": r"croa[ctz]i?|dalma[ct]",
}
_HOME_REGION = {"AE": "the UAE"}
_AGENCY = re.compile(r"viagg|vacanz|crocier|viaje|vacacion|crucero|viagen|viagem|cruzeiro|turismo|tourism|travel|"
                     r"tour ?operat|turoperador|operadora|mayorista|holiday")
_WORLD = re.compile(r"mondo|mundo|world|global|orient|africa|asia|avventur|aventur|explor|nomad")
_LOCAL = re.compile(r"\btours?\b|tours?\.|guid[ae]|guided|walking|sightsee|excursi|escursi|experience|private|receptivo")
_NOT_AGENCY = re.compile(r"\brent|noleggi|alquiler|alugue|locadora|\bcar\b|\bcars\b|limo|chauffeur|\bbus|autobus|"
                         r"transfer|transport|trasport|taxi|luggage|bagagl|consigna|\bvisas?\b|passport|pasaport|"
                         r"parking|parchegg|typing|movers|cargo|apartament|appartament|hostel|holiday homes?\b|vacation homes?\b|"
                         r"cas[ae] vacanz|affittacamere|\byacht|\bboat|"
                         r"airlines?\b|airways|egyptair|aerol[ií]nea|linee aeree|linhas a[eé]reas|"
                         r"oficina de turismo|tourist (?:office|info)|uffici\w* turistic|informa\w+ tur[ií]stic")
_UAE_LOCAL = re.compile(r"desert|safari|dhow|dune|sightsee|city tour")
# 'Agenzia Viaggi' alone says what a company does, not who it is.
_NO_NAME = re.compile(r"(?:agenzia|agencia|agência|agency|agente|agent|di|de|del|viaggi|viaggio|viajes|viaje|viagens|"
                      r"viagem|turismo|tourism|travels?|tours?|operator|operador|operadora|and|e|y|&|\W)+")
_COUNTRY_WORDS = {"IT": r"ital[iy]", "ES": r"espa[nñ]|spain", "BR": r"brasil|brazil", "MX": r"mexic",
                  "AR": r"argentin", "CO": r"colombia", "CL": r"\bchile", "PE": r"\bperu"}


def likely_fit(name: str, domain: str, city: City) -> tuple[int, list[str]]:
    """(points, our regions named). More points: sells trips to our regions, or looks like an
    agency that sends people abroad. Fewer: local tours, transfers, car rental, visas."""
    # The domain without its ending, so that 'oman' in 'romano.it' or '.travel' does not count.
    text = f"{name} {domain.rsplit('.', 1)[0].replace('-', ' ')}".casefold()
    regions = [r for r, words in _REGIONS.items() if r != _HOME_REGION.get(city.country_iso2) and re.search(words, text)]
    agency = bool(_AGENCY.search(text))
    points = 4 * bool(regions) + 2 * agency + bool(_WORLD.search(text))
    if _NOT_AGENCY.search(text):
        points -= 5
    if city.country_iso2 == "AE":
        points -= 2 * bool(_UAE_LOCAL.search(text))                 # sells what Ocean Air itself runs
    elif not regions and _LOCAL.search(text):
        # 'Rome Private Tours' shows visitors around; 'Viaggi Roma Nord' is an agency there.
        home = [fold(n) for n in city.names if len(fold(n)) >= 4]
        named = any(h in fold(text) for h in home) or re.search(_COUNTRY_WORDS.get(city.country_iso2, r"$^"), text)
        points -= 4 if named else 2
    return points, regions


def _own_email(emails: list[str] | None, domain: str) -> str | None:
    """An address on the company's own domain, info@ and similar first. Others are often an old
    or a private address, so research looks for one on the website instead."""
    own = [e.strip().lower() for e in emails or [] if e and "@" in e
           and site_key(e.rsplit("@", 1)[1].strip()) == site_key(domain)]
    return next((e for e in own if e.split("@")[0] in GENERIC_LOCALPARTS), own[0] if own else None)


def _city_of(locality: str | None, city: City) -> str:
    """Where the record says it is: the searched city, or the neighbouring one it names."""
    if not locality or fold(locality) in {fold(n) for n in city.names}:
        return city.name
    other = find_city(locality, city.country_iso2)
    if other:
        return other.names[0]
    return locality.strip().title() if locality.isascii() else city.name


def shortlist(places: list[dict], city: City, is_excluded: Callable[[str], bool]) -> tuple[int, list[dict]]:
    """(how many companies in total, the best MAX_KEPT): open businesses with their own website,
    one per website, the likeliest fits first."""
    best: dict[str, tuple] = {}
    names: dict[str, tuple[float, str]] = {}
    for p in places:
        name = ((p.get("names") or {}).get("primary") or "").strip()
        sites = [w.strip() for w in p.get("websites") or [] if w and w.strip()]
        address = (p.get("addresses") or [{}])[0] or {}
        country = (address.get("country") or city.country_iso2).upper()
        if len(name) < 2 or not sites or country != city.country_iso2 or \
                (p.get("operating_status") or "open") != "open":
            continue
        site = next((s for s in sites if not social_platform(s)), None)
        domain = canonical_domain(site) if site else None
        if not domain or is_excluded(domain):
            continue
        points, regions = likely_fit(name, domain, city)
        email = _own_email(p.get("emails"), domain)
        # On 143 of these websites (2026-12-22) research could read 81% of those recorded with
        # https and 66% of the others.
        rank = (points, site.lower().startswith("https"), bool(email), round(p.get("confidence") or 0, 2))
        key = site_key(domain) or domain                            # branches of one agency are one company
        # Its name is the one closest to its web address, not 'Agency X (Airport branch)'.
        close = SequenceMatcher(None, fold(name), fold(key.split(".")[0])).ratio()
        if _NO_NAME.fullmatch(name.casefold()):
            close, name = -1.0, key                                 # its web address says more
        names[key] = max(names.get(key, (-2.0, "")), (close, name[:200]))
        if key in best and best[key][0] >= rank:
            continue
        parts = urlsplit(site if "://" in site else "https://" + site)
        phone = next((re.sub(r"[^\d+]", "", n) for n in p.get("phones") or [] if n), "")
        lat, lon = round(p["bbox"]["ymin"], 5), round(p["bbox"]["xmin"], 5)
        best[key] = (rank, {
            # Many records still carry an old http address; research opens https only.
            "website": f"https://{parts.netloc.lower()}", "domain": domain,
            "email": email, "phone": phone[:20] or None, "city": _city_of(address.get("locality"), city),
            "regions": regions,
            "url": f"https://explore.overturemaps.org/?feature=places.place.{p['id']}#17/{lat}/{lon}"})
    ordered = sorted(best.values(), key=lambda v: (*(-float(x) for x in v[0]), v[1]["domain"]))
    return len(ordered), [{"name": names[site_key(v[1]["domain"]) or v[1]["domain"]][1], **v[1]}
                          for v in ordered[:MAX_KEPT]]
