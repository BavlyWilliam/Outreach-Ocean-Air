"""Company research: read a prospect's OWN website and build a verified profile.

Code does the facts: fetch up to 5 pages (robots.txt respected, 1.5 s apart,
social platforms never fetched), extract published emails, phones and social
links, detect the language. The AI only summarises: what they sell, to whom,
which destinations, which Ocean Air regions they already sell. Every evidence
quote the AI gives is checked against the page text; quotes that are not
really on the page are dropped. Page text is passed as untrusted data.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, model_validator

from . import audit, language as lang_mod, llm
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .leads import (ContactIn, add_contact, add_social, check_email_domains, get_company, is_suppressed,
                    normalise_domain, set_language, social_platform)
from .rbac import Perm
from .web import FetchError, Fetcher, html_lang, html_to_text, links

PAGE_HINTS = re.compile(r"(about|nosotros|quienes|quiénes|empresa|chi-siamo|chi_siamo|azienda|contact|"
                        r"contacto|contatti|destin|viajes|viaggi|tours|circuitos|incentive|eventos|eventi|"
                        r"grupos|gruppi|b2b|agencias|agenzie|mice|corporate|empresas|aziende)", re.I)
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


FREE_MAIL = {"gmail.com", "hotmail.com", "hotmail.es", "hotmail.it", "outlook.com", "outlook.es", "yahoo.com",
             "yahoo.es", "yahoo.it", "libero.it", "virgilio.it", "tiscali.it", "alice.it", "icloud.com"}
PLACEHOLDER_LOCAL = {"nome", "name", "tua", "tuo", "tu", "your", "youremail", "email", "mail", "user", "test",
                     "mrsmith", "mrssmith", "johndoe", "john.doe", "esempio", "ejemplo", "correo", "info.example"}
PLACEHOLDER_DOMAINS = ("example.", "email.it", "email.com", "azienda.it", "dominio.it", "domain.com",
                       "tuodominio", "sentry", "wixpress.com", "dynamicweb.com", "mysite.com")
# Italian certified mail (PEC) is a legal channel, never used for marketing.
PEC_MARKERS = ("pec.", "@pec", "legalmail.it", "arubapec.it", "registerpec.it", "postacert", "cert.", "pecimprese")
MAX_EMAILS_PER_COMPANY = 4


def _brand_tokens(*texts: str) -> set[str]:
    return {t for x in texts for t in re.split(r"[^a-z0-9]+", (x or "").lower()) if len(t) >= 5}


def acceptable_email(email: str, domain: str, company_name: str = "") -> bool:
    """A published address worth keeping: on the company's own (or a sister) domain, or a
    free-mail address. Never form placeholders or PEC certified-mail addresses."""
    email = email.lower()
    local, _, host = email.partition("@")
    if not host or email.endswith(BAD_EMAIL_END) or local in PLACEHOLDER_LOCAL:
        return False
    if any(p in host for p in PLACEHOLDER_DOMAINS) or any(m in email for m in PEC_MARKERS):
        return False
    if host == domain or host.endswith("." + domain) or host in FREE_MAIL:
        return True
    return bool(_brand_tokens(host.split(".")[0]) & _brand_tokens(domain.split(".")[0], company_name))


def extract_emails(html: str, domain: str, company_name: str = "") -> list[str]:
    found = {e.lower().rstrip(".") for e in EMAIL_RE.findall(html.replace("%20", " "))}   # "mailto:%20info@..."
    found = {e for e in found if acceptable_email(e, domain, company_name)}
    # Own domain first, generic addresses (info@) before personal ones.
    from .leads import GENERIC_LOCALPARTS
    return sorted(found, key=lambda e: (not (e.endswith("@" + domain) or e.endswith("." + domain)),
                                        e.split("@")[0] not in GENERIC_LOCALPARTS, e))


def research_company(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                     fetch: Fetcher, model: llm.JSONModel | None, company_id: int,
                     max_pages: int = 5) -> dict:
    """Research one company. Returns a short report dict."""
    actor.require(Perm.LEADS_EDIT)
    company = get_company(conn, actor, company_id)
    if not company["website"] or not company["domain"]:
        raise ValueError("The company has no website to research.")
    if company["status"] == "do_not_contact" or is_suppressed(conn, domain=company["domain"]):
        raise ValueError("This company is on the do-not-contact list.")
    home = company["website"].replace("http://", "https://", 1)
    report = {"pages": 0, "emails": 0, "social": 0, "evidence_kept": 0, "evidence_dropped": 0,
              "language": None, "profile": False}
    with transaction(conn):
        conn.execute("UPDATE companies SET research_status='running', status=CASE WHEN status='new'"
                     " THEN 'researching' ELSE status END, updated_at=? WHERE id=?", (utcnow(), company_id))
    try:
        try:
            home_html = fetch(home)
        except FetchError as first:
            root = f"https://{urlparse(home).hostname}/"
            if home.rstrip("/") == root.rstrip("/"):
                raise
            home, home_html = root, fetch(root)  # the listed page moved: try the homepage
            report["note"] = f"start page failed ({str(first)[-40:]}), used {root}"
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

    texts: dict[str, str] = {}
    with transaction(conn):
        for url, html in pages:
            text, _ = html_to_text(html)
            text = text[:20000]
            texts[url] = text
            conn.execute("INSERT INTO research_pages (company_id, url, fetched_at, text_hash, text)"
                         " VALUES (?,?,?,?,?) ON CONFLICT(company_id, url) DO UPDATE SET"
                         " fetched_at=excluded.fetched_at, text_hash=excluded.text_hash, text=excluded.text",
                         (company_id, url, utcnow(), hashlib.sha256(text.encode()).hexdigest(), text))
            have = conn.execute("SELECT COUNT(*) FROM contacts WHERE company_id=?", (company_id,)).fetchone()[0]
            for email in extract_emails(html, company["domain"], company["name"])[:max(0, MAX_EMAILS_PER_COMPANY - have)]:
                known = conn.execute("SELECT 1 FROM contacts WHERE email=?", (email,)).fetchone()
                if add_contact(conn, settings, actor, company_id, ContactIn(email=email, source_url=url),
                               in_transaction=True) and not known:
                    report["emails"] += 1
            for href, _t in links(html, url):
                if social_platform(href) and add_social(conn, company_id, href, "website"):
                    report["social"] += 1
            if not company["phone"]:
                tel = re.search(r"href=[\"']tel:([+\d][\d\s().-]{6,})[\"']", html)
                if tel:
                    conn.execute("UPDATE companies SET phone=? WHERE id=? AND phone IS NULL",
                                 (re.sub(r"[^\d+]", "", tel.group(1)), company_id))
        report["pages"] = len(pages)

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
