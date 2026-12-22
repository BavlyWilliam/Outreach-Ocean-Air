"""Company research: read a prospect's OWN website and build a verified profile.

Code does the facts: fetch up to 5 pages (robots.txt respected, 1.5 s apart,
social platforms never fetched), extract published emails, phones and social
links, detect the language. When those pages show no email address, up to 4 more
of the same site are read, only for the address: contact, legal notice, about,
privacy (`find_emails` does this alone, without AI). An address the site hides
from programs is never decoded; the person is told which page to open instead.
The AI only summarises: what they sell, to whom,
which destinations, which Ocean Air regions they already sell. Every evidence
quote the AI gives is checked against the page text; quotes that are not
really on the page are dropped. Page text is passed as untrusted data.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, model_validator

from . import audit, language as lang_mod, llm
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .leads import (ContactIn, add_contact, add_social, check_email_domains, get_company, is_suppressed,
                    normalise_domain, set_language, site_key, social_platform)
from .rbac import Perm
from .web import FetchError, Fetcher, html_lang, html_to_text, links

PAGE_HINTS = re.compile(r"(about|nosotros|quienes|quiénes|empresa|chi-siamo|chi_siamo|azienda|contact|"
                        r"contacto|contatti|destin|viajes|viaggi|tours|circuitos|incentive|eventos|eventi|"
                        r"grupos|gruppi|b2b|agencias|agenzie|mice|corporate|empresas|aziende)", re.I)
# Pages that publish a company's email address, most useful first (Spanish law asks for one in the legal notice).
EMAIL_PAGES = [re.compile(x, re.I) for x in (
    r"contact|contatt|contato|cont[aá]cta|fale[-_ ]?conosco",
    r"aviso[-_ ]?legal|avisolegal|legal[-_ ]?notice|note[-_ ]?legali|imprint|informaci[oó]n[-_ ]legal",
    r"about|nosotros|qui[eé]nes|chi[-_ ]?siamo|quem[-_ ]?somos|empresa\b|azienda",
    r"privac|datenschutz",
    r"legal|condicion|condizioni|condi[cç][oõ]es|conditions|terms|termini|termos")]
MAX_EMAIL_PAGES = 4
# How a page looks to a program when its owner hides the address from programs (Cloudflare and others).
HIDDEN_EMAIL = re.compile(r"\[email[\s\u00a0]*protected\]", re.I)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24}")
BAD_EMAIL_END = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".css", ".js")
REGIONS = Literal["uae", "egypt", "morocco", "croatia", "oman", "qatar", "saudi"]
REGION_CODES = ("uae", "egypt", "morocco", "croatia", "oman", "qatar", "saudi")
REGION_ALIASES = {"united arab emirates": "uae", "emirates": "uae", "dubai": "uae", "abu dhabi": "uae",
                  "saudi arabia": "saudi", "ksa": "saudi"}


class Evidence(BaseModel):
    claim: str = Field(max_length=200)
    quote: str = Field(max_length=300, description="Exact words copied from the page")
    url: str


class CompanyProfile(BaseModel):
    is_travel_business: bool = Field(description="Sells holidays, trips, tours, events or hospitality, to "
                                                 "consumers OR businesses (a consumer travel agency counts). "
                                                 "False for airlines, visa offices, real estate, software, etc.")
    sells_outbound_travel: bool = Field(default=False,
                                        description="Sells trips ABROAD to customers in its own country "
                                                    "(outbound). False if it only sells local tours to visitors.")
    business_type: Literal["travel_agency", "tour_operator", "dmc", "hotel_resort", "concierge",
                           "corporate_travel", "events_mice", "cruise_shore", "other"]
    summary: str = Field(default="", max_length=800, description="2-3 factual sentences, in English")
    target_customers: str = Field(default="", max_length=400)
    destinations_sold: list[str] = Field(default_factory=list, max_length=30)
    ocean_air_regions: list[REGIONS] = Field(default_factory=list,
                                             description="Of uae, egypt, morocco, croatia, oman, qatar, "
                                                         "saudi: the ones they already sell")
    languages: list[str] = Field(default_factory=list, max_length=6, description="ISO 639-1 codes")
    size_hint: Literal["small", "medium", "large", "unknown"] = "unknown"
    evidence: list[Evidence] = Field(default_factory=list, max_length=8)

    @model_validator(mode="before")
    @classmethod
    def _tidy(cls, data):
        """Gemini sometimes lists 69 destinations, 8 languages, "UAE" instead of "uae" or a
        null target_customers. Those answers used to be thrown away (research failed and the
        call was wasted, 8 of 77 calls on 2026-12-20). Trim and normalise instead; the
        fields' meaning does not change and evidence quotes are still checked."""
        if not isinstance(data, dict):
            return data
        d = dict(data)
        for key, limit in (("summary", 800), ("target_customers", 400)):
            d[key] = (d.get(key) or "")[:limit] if isinstance(d.get(key) or "", str) else ""
        if isinstance(d.get("evidence"), list):     # an item without a URL cannot be checked: drop it
            d["evidence"] = [dict(e, claim=str(e.get("claim") or "")[:200], quote=str(e.get("quote") or "")[:300])
                             for e in d["evidence"] if isinstance(e, dict) and e.get("url")]
        for key, limit in (("destinations_sold", 30), ("languages", 6), ("evidence", 8)):
            if isinstance(d.get(key), list):
                d[key] = d[key][:limit]
            elif d.get(key) is None:
                d[key] = []
        if isinstance(d.get("languages"), list):
            d["languages"] = [x for x in d["languages"] if isinstance(x, str)]
        if isinstance(d.get("ocean_air_regions"), list):
            regions = []
            for r in d["ocean_air_regions"]:
                code = REGION_ALIASES.get(str(r).strip().lower(), str(r).strip().lower())
                if code in REGION_CODES and code not in regions:
                    regions.append(code)
            d["ocean_air_regions"] = regions
        elif d.get("ocean_air_regions") is None:
            d["ocean_air_regions"] = []
        return d


TASK = ("This is text from a company's own website. Ocean Air (a Dubai-based operator of tours and "
        "experiences in the UAE, Egypt, Morocco, Croatia and Oman) wants to know if this company could "
        "resell its products. Describe the company factually. For each important claim add an evidence "
        "item with a short quote copied exactly from the page and the page URL.")


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def _same_site(url: str, domain: str) -> bool:
    host = normalise_domain(url) or ""
    return host == domain or host.endswith("." + domain)


def _pick_pages(home_html: str, home_url: str, domain: str, limit: int) -> list[str]:
    seen, picked = {home_url.rstrip("/")}, []
    for href, text in links(home_html, home_url):
        u = href.split("#")[0].rstrip("/")
        if not u.startswith("https://") or u in seen or not _same_site(u, domain):
            continue
        if u.lower().endswith((".pdf", ".jpg", ".png", ".zip")):
            continue
        if PAGE_HINTS.search(urlparse(u).path) or PAGE_HINTS.search(text):
            picked.append(u)
            seen.add(u)
        if len(picked) >= limit:
            break
    return picked


def _email_pages(home_html: str, home_url: str, domain: str, read: set[str]) -> list[str]:
    """The site's own contact, legal, about and privacy pages that were not read yet, best first."""
    found: dict[str, int] = {}
    for href, text in links(home_html, home_url):
        u = href.split("#")[0].rstrip("/").replace("http://", "https://", 1)
        if not u.startswith("https://") or u in read or not _same_site(u, domain):
            continue
        if u.lower().endswith((".pdf", ".jpg", ".png", ".zip")):
            continue
        parts = urlparse(u)
        where = f"{parts.path}?{parts.query} {text}"
        rank = next((n for n, hint in enumerate(EMAIL_PAGES) if hint.search(where)), None)
        if rank is not None:
            found[u] = min(rank, found.get(u, rank))
    return sorted(found, key=found.get)[:MAX_EMAIL_PAGES]


def _read_for_email(fetch: Fetcher, company: dict, home: str, home_html: str,
                    read: set[str]) -> list[tuple[str, str]]:
    """Read more of the site's own pages until one publishes an email address."""
    pages = []
    for url in _email_pages(home_html, home, company["domain"], read):
        try:
            html = fetch(url)
        except FetchError:
            continue
        pages.append((url, html))
        if extract_emails(html, company["domain"], company["name"]):
            break
    return pages


FREE_MAIL = {"gmail.com", "hotmail.com", "hotmail.es", "hotmail.it", "outlook.com", "outlook.es", "yahoo.com",
             "yahoo.es", "yahoo.it", "libero.it", "virgilio.it", "tiscali.it", "alice.it", "icloud.com"}
PLACEHOLDER_LOCAL = {"nome", "name", "tua", "tuo", "tu", "your", "youremail", "email", "mail", "user", "test",
                     "mrsmith", "mrssmith", "johndoe", "john.doe", "esempio", "ejemplo", "correo", "info.example"}
PLACEHOLDER_DOMAINS = ("example.", "email.it", "email.com", "azienda.it", "dominio.it", "domain.com",
                       "tuodominio", "sentry", "wixpress.com", "dynamicweb.com", "mysite.com")
# Italian certified mail (PEC) is a legal channel, never used for marketing.
PEC_MARKERS = ("pec.", "@pec", "legalmail.it", "arubapec.it", "registerpec.it", "postacert", "cert.", "pecimprese")
# Mailboxes for data-protection requests: published on legal pages, never for a sales email.
PRIVACY_LOCAL = re.compile(r"^(dpo|dpd|lopd|rgpd|gdpr|arco|privacy|privacidad(e)?|protecc?i[oó]n.*dat.*|datos.*|dataprotection|"
                           r"data\.protection|baja|bajas|unsubscribe)\b", re.I)
# Words any travel company may have in its name: sharing only these does not make two domains one company.
COMMON_WORDS = {"viajes", "viaje", "viaggi", "viaggio", "viagens", "viagem", "travel", "travels", "tours", "tourism",
                "turismo", "agencia", "agency", "agenzia", "group", "grupo", "gruppo", "holidays", "vacanze", "safari",
                "safaris", "hotel", "hotels", "events", "eventos", "eventi", "service", "services", "experience",
                "experiences", "desert", "dubai", "madrid", "milano", "italia", "espana", "world"}
MAX_EMAILS_PER_COMPANY = 4


def _plain(text: str | None) -> str:
    """Lower case without accents: 'Cométa' -> 'cometa'."""
    return "".join(ch for ch in unicodedata.normalize("NFKD", (text or "").lower()) if not unicodedata.combining(ch))


def _brand_tokens(*texts: str) -> set[str]:
    return {t for x in texts for t in re.split(r"[^a-z0-9]+", _plain(x)) if len(t) >= 5} - COMMON_WORDS


def _made_of_name(label: str, company_name: str) -> bool:
    """True when a domain is the company's name, or two or more of its words in order, written together:
    'viajescometa' for "Viajes Cométa", 'btrips' for "B the trips brand"."""
    label = re.sub(r"[^a-z0-9]", "", _plain(label))
    words = [w for w in re.split(r"[^a-z0-9]+", _plain(company_name)) if w]
    if len(label) < 6:
        return False

    def fits(rest: str, start: int, used: int) -> bool:
        if not rest:
            return used >= 2
        return any(rest.startswith(w) and fits(rest[len(w):], n + 1, used + 1)
                   for n, w in enumerate(words[start:], start))
    return fits(label, 0, 0)


def acceptable_email(email: str, domain: str, company_name: str = "") -> bool:
    """A published address worth keeping: on the company's own (or a sister) domain, or a
    free-mail address. Never form placeholders, PEC certified mail or data-protection mailboxes."""
    email = email.lower()
    local, _, host = email.partition("@")
    if not host or email.endswith(BAD_EMAIL_END) or local in PLACEHOLDER_LOCAL \
            or PRIVACY_LOCAL.match(local):
        return False
    if any(p in host for p in PLACEHOLDER_DOMAINS) or any(m in email for m in PEC_MARKERS):
        return False
    if host == domain or host.endswith("." + domain) or host in FREE_MAIL:
        return True
    label = (site_key(host) or host).split(".")[0]
    own = (site_key(domain) or domain).split(".")[0]
    return (label == own or _made_of_name(label, company_name)
            or bool(_brand_tokens(label) & _brand_tokens(own, company_name)))


def extract_emails(html: str, domain: str, company_name: str = "") -> list[str]:
    found = {e.lower().rstrip(".") for e in EMAIL_RE.findall(html.replace("%20", " "))}   # "mailto:%20info@..."
    found = {e for e in found if acceptable_email(e, domain, company_name)}
    # Own domain first, generic addresses (info@) before personal ones.
    from .leads import GENERIC_LOCALPARTS
    return sorted(found, key=lambda e: (not (e.endswith("@" + domain) or e.endswith("." + domain)),
                                        e.split("@")[0] not in GENERIC_LOCALPARTS, e))


def _has_email(conn: sqlite3.Connection, company_id: int) -> bool:
    return conn.execute("SELECT 1 FROM contacts WHERE company_id=? AND email IS NOT NULL AND email != ''",
                        (company_id,)).fetchone() is not None


def _store_page(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, company: dict,
                url: str, html: str) -> tuple[str, list[str]]:
    """Keep a page's text and the email addresses it publishes. Returns (text, new addresses). In a transaction."""
    text = html_to_text(html)[0][:20000]
    conn.execute("INSERT INTO research_pages (company_id, url, fetched_at, text_hash, text)"
                 " VALUES (?,?,?,?,?) ON CONFLICT(company_id, url) DO UPDATE SET"
                 " fetched_at=excluded.fetched_at, text_hash=excluded.text_hash, text=excluded.text",
                 (company["id"], url, utcnow(), hashlib.sha256(text.encode()).hexdigest(), text))
    have = conn.execute("SELECT COUNT(*) FROM contacts WHERE company_id=?", (company["id"],)).fetchone()[0]
    new = []
    for email in extract_emails(html, company["domain"], company["name"])[:max(0, MAX_EMAILS_PER_COMPANY - have)]:
        known = conn.execute("SELECT 1 FROM contacts WHERE email=?", (email,)).fetchone()
        if add_contact(conn, settings, actor, company["id"], ContactIn(email=email, source_url=url),
                       in_transaction=True) and not known:
            new.append(email)
    return text, new


def _open_home(fetch: Fetcher, website: str) -> tuple[str, str, str | None]:
    """(url, html, note) of the company's start page; the site's root when the listed page has moved."""
    home = website.replace("http://", "https://", 1)
    try:
        return home, fetch(home), None
    except FetchError as first:
        root = f"https://{urlparse(home).hostname}/"
        if home.rstrip("/") == root.rstrip("/"):
            raise
        return root, fetch(root), f"start page failed ({str(first)[-40:]}), used {root}"


def _check_researchable(conn: sqlite3.Connection, company: dict) -> None:
    if not company["website"] or not company["domain"]:
        raise ValueError("The company has no website to research.")
    if company["status"] == "do_not_contact" or is_suppressed(conn, domain=company["domain"]):
        raise ValueError("This company is on the do-not-contact list.")


def hidden_email_page(conn: sqlite3.Connection, company_id: int) -> str | None:
    """A page of theirs that shows an email address to people but hides it from programs, or None."""
    rows = conn.execute("SELECT url, text FROM research_pages WHERE company_id=? AND text LIKE '%[email%protected]%'"
                        " ORDER BY id", (company_id,)).fetchall()
    pages = [r["url"] for r in rows if HIDDEN_EMAIL.search(r["text"])]
    # The legal notice names the company's own address; other pages often show only the one for data requests.
    return next((u for u in pages if EMAIL_PAGES[1].search(u)), pages[0] if pages else None)


def find_emails(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, fetch: Fetcher,
                company_id: int) -> dict:
    """Look only for a published email address on the company's own website, without AI: its start page, then
    contact, legal notice, about and privacy pages until one has it. Returns {"found": [...], "hidden_at": url}."""
    actor.require(Perm.LEADS_EDIT)
    company = get_company(conn, actor, company_id)
    _check_researchable(conn, company)
    home, home_html, _ = _open_home(fetch, company["website"])
    pages = [(home, home_html)]
    if not extract_emails(home_html, company["domain"], company["name"]):
        pages += _read_for_email(fetch, company, home, home_html, {home.rstrip("/")})
    found: list[str] = []
    with transaction(conn):
        for url, html in pages:
            found += _store_page(conn, settings, actor, company, url, html)[1]
        audit.log(conn, "research.email_search", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="company", entity_id=company_id, details={"pages": len(pages), "found": len(found)})
    if found:
        check_email_domains(conn, company_id=company_id)
    return {"found": found, "hidden_at": None if found else hidden_email_page(conn, company_id)}


def research_company(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                     fetch: Fetcher, model: llm.JSONModel | None, company_id: int,
                     max_pages: int = 5) -> dict:
    """Research one company. Returns a short report dict."""
    actor.require(Perm.LEADS_EDIT)
    company = get_company(conn, actor, company_id)
    _check_researchable(conn, company)
    report = {"pages": 0, "emails": 0, "social": 0, "evidence_kept": 0, "evidence_dropped": 0,
              "language": None, "profile": False}
    with transaction(conn):
        conn.execute("UPDATE companies SET research_status='running', status=CASE WHEN status='new'"
                     " THEN 'researching' ELSE status END, updated_at=? WHERE id=?", (utcnow(), company_id))
    try:
        home, home_html, note = _open_home(fetch, company["website"])
        if note:
            report["note"] = note
    except FetchError as e:
        with transaction(conn):
            conn.execute("UPDATE companies SET research_status='failed', notes=trim(notes || char(10) ||"
                         " ?), status=CASE WHEN status='researching' THEN 'new' ELSE status END, updated_at=?"
                         " WHERE id=?", (f"Research failed: {e}", utcnow(), company_id))
            audit.log(conn, "research.failed", actor_user_id=actor.id, environment=settings.app_env,
                      entity_type="company", entity_id=company_id, details={"error": str(e)[:300]})
        raise

    pages = [(home, home_html)]
    for url in _pick_pages(home_html, home, company["domain"], max_pages - 1):
        try:
            pages.append((url, fetch(url)))
        except FetchError:
            continue

    # No address on those pages: read the contact, legal and about pages too. Only for the address:
    # the AI does not get them (long legal texts say nothing about what the company sells).
    more: list[tuple[str, str]] = []
    if not _has_email(conn, company_id) and not any(
            extract_emails(html, company["domain"], company["name"]) for _, html in pages):
        more = _read_for_email(fetch, company, home, home_html, {u.rstrip("/") for u, _ in pages})

    texts: dict[str, str] = {}
    with transaction(conn):
        for url, html in pages + more:
            text, new = _store_page(conn, settings, actor, company, url, html)
            report["emails"] += len(new)
            if len(texts) < len(pages):
                texts[url] = text
            for href, _t in links(html, url):
                if social_platform(href) and add_social(conn, company_id, href, "website"):
                    report["social"] += 1
            if not company["phone"]:
                tel = re.search(r"href=[\"']tel:([+\d][\d\s().-]{6,})[\"']", html)
                if tel:
                    conn.execute("UPDATE companies SET phone=? WHERE id=? AND phone IS NULL",
                                 (re.sub(r"[^\d+]", "", tel.group(1)), company_id))
        report["pages"] = len(pages) + len(more)

    code, conf = lang_mod.detect(texts[home], html_lang(home_html))
    if code and conf >= 0.5:
        set_language(conn, settings, None, company_id, code, source="detected")
        report["language"] = code

    profile = None
    if model is not None:
        source = "\n\n".join(f"=== PAGE {u} ===\n{t[:8000]}" for u, t in texts.items())
        try:
            profile = llm.extract(conn, settings, model, CompanyProfile, task=TASK, source_text=source,
                                  purpose="research.profile", source_ref=home, max_chars=40_000)
        except llm.LLMError as e:
            report["ai_error"] = str(e)[:200]

    with transaction(conn):
        if profile:
            kept, dropped = [], 0
            for ev in profile.evidence:
                page = texts.get(ev.url.rstrip("/")) or texts.get(ev.url) or " ".join(texts.values())
                if ev.quote.strip() and _norm(ev.quote) in _norm(page):
                    kept.append(ev.model_dump())
                else:
                    dropped += 1
            report.update(evidence_kept=len(kept), evidence_dropped=dropped, profile=True)
            conn.execute(
                "INSERT INTO company_research (company_id, created_at, model, business_type, summary,"
                " target_customers, destinations_sold_json, regions_json, languages_json, size_hint,"
                " evidence_json, dropped_evidence, is_travel_business, sells_outbound)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (company_id, utcnow(), settings.gemini_model, profile.business_type, profile.summary,
                 profile.target_customers, json.dumps(profile.destinations_sold, ensure_ascii=False),
                 json.dumps(profile.ocean_air_regions), json.dumps(profile.languages),
                 profile.size_hint, json.dumps(kept, ensure_ascii=False), dropped,
                 int(profile.is_travel_business), int(profile.sells_outbound_travel)))
            conn.execute(
                "UPDATE companies SET description=?, target_customers=?, size_hint=?,"
                " destinations_of_interest=?,"
                # A type from a discovery source is only a hint; the website reading is better.
                " company_type_code=CASE WHEN lead_source IN ('overture','openstreetmap','gemini_search',"
                "   'google_places')"
                "   OR company_type_code IS NULL THEN ? ELSE company_type_code END,"
                " status=CASE WHEN ? = 0 AND status IN ('new','researching') THEN 'not_fit' ELSE status END"
                " WHERE id=?",
                (profile.summary, profile.target_customers, profile.size_hint,
                 json.dumps(profile.ocean_air_regions), profile.business_type,
                 int(profile.is_travel_business), company_id))
        conn.execute("UPDATE companies SET research_status='done', researched_at=?, updated_at=? WHERE id=?",
                     (utcnow(), utcnow(), company_id))
        audit.log(conn, "research.done", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="company", entity_id=company_id, details=report)
    # Do the published addresses' domains accept email? DNS lookup only (no SMTP probing).
    report["email_domains"] = check_email_domains(conn, company_id=company_id)
    return report


def latest_research(conn: sqlite3.Connection, company_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM company_research WHERE company_id=? ORDER BY id DESC LIMIT 1",
                       (company_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("destinations_sold_json", "regions_json", "languages_json", "evidence_json"):
        d[k.removesuffix("_json")] = json.loads(d.pop(k))
    return d
