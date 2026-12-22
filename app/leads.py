"""Companies (leads), contacts, social profile links, suppression, assignment
and the interaction log.

Rules enforced here:
  * One company per website domain (normalised), so discovery never duplicates.
  * A suppressed domain or email is never added, drafted to or sent to.
  * Country and preferred language are separate; detection never overrides a
    language a person set by hand.
  * Default owner by language (language_owners, set in Settings): each
    language's seller account (e.g. Spanish -> Amira, Italian -> the Italian
    seller); empty -> shared pool, given to the active seller with the fewest
    open leads. leads.reassign moves one lead; set_language_owner can move a
    language's not-yet-contacted leads and unsubmitted drafts to the new owner.
  * Outreach goes out in a seller's name, from that seller's mailbox, never the
    System Owner's (owner decision 2026-12-22: everything is sent as Amira).
    seller_for() is the one place that decides who that is.
  * Two records of one company (branch subdomains such as madrid.agency.com and
    oficina.agency.com, or the same name in the same country) count as one company
    for "a company gets one first contact": same_company_ids().
  * A contact's email domain is checked with a DNS lookup of its mail servers
    (MX) only: no SMTP probing, no test emails (check_email_domains).
  * Every interaction (email in/out, WhatsApp, LinkedIn, call, meeting, note)
    is a row in `interactions`.
"""
from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

from . import audit
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .rbac import Perm, PermissionDenied, role_permissions

SOCIAL_DOMAINS = {
    "linkedin.com": "linkedin", "instagram.com": "instagram", "facebook.com": "facebook",
    "fb.com": "facebook", "tiktok.com": "tiktok", "youtube.com": "youtube", "x.com": "x",
    "twitter.com": "x",
}
GENERIC_LOCALPARTS = {"info", "hello", "hola", "ciao", "contact", "contacto", "contacta", "contatti", "sales",
                      "ventas", "vendite", "booking", "bookings", "reservas", "prenotazioni",
                      "admin", "office", "mail", "enquiries", "inquiries", "groups", "grupos",
                      "gruppi", "mice", "events", "eventos", "eventi", "b2b", "incoming"}
# Department addresses that sell or answer for the whole company: as good as info@.
COMMERCIAL_LOCALPARTS = {"holidays", "tours", "travel", "travels", "viajes", "viaggi", "agency", "agencia", "agenzia",
                         "commerciale", "comercial", "commercial", "partners", "partnerships", "trade", "contracting",
                         "product", "producto", "prodotto", "reservations", "contato", "vendas"}
# People there cannot answer a partnership email: used only when nothing else is known.
BACK_OFFICE = re.compile(r"^(accounts?|accounting|amministrazione|administracion|administration|admin|contabilita|"
                         r"contabilidad|finance|billing|invoices?|fatture|facturacion|payments?.*|hr|rrhh|careers?|jobs?|"
                         r"empleo|lavoro|.*support|soporte|webmaster|privacy|legal|dpo|it|postmaster|no-?reply)$")
OPEN_STATUSES = ("new", "researching", "qualified", "contacted", "replied", "negotiating")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class LeadError(ValueError):
    pass


def normalise_domain(url_or_domain: str | None) -> str | None:
    """'https://www.Viajes-Sol.es/contacto' -> 'viajes-sol.es'."""
    if not url_or_domain:
        return None
    v = url_or_domain.strip().lower()
    if "://" not in v:
        v = "https://" + v
    host = urlparse(v).hostname or ""
    host = host.removeprefix("www.").strip(".")
    return host if "." in host else None


# Subdomains that are only a language or device version of the same company site:
# 'es.viajessol.es', 'm.viajessol.es' and 'viajessol.es' are one company.
SITE_VARIANT_LABELS = ("www", "www1", "www2", "www3", "m", "mobile", "web",
                       "en", "es", "it", "ar", "fr", "de", "pt", "nl", "ru", "zh")
# Second-level labels of country domains ('com.mx', 'co.uk'): never stripped down to.
_SECOND_LEVEL = {"com", "co", "org", "net", "gov", "gob", "edu", "ac", "or", "ne"}


def canonical_domain(url_or_domain: str | None) -> str | None:
    """The company's domain for de-duplication: normalise_domain() minus language and
    device subdomains. 'https://es.Viajes-Sol.es/x' -> 'viajes-sol.es';
    'm.viajes.com.mx' -> 'viajes.com.mx'; 'es.com.mx' stays as it is."""
    host = normalise_domain(url_or_domain)
    if not host:
        return None
    labels = host.split(".")
    while len(labels) > 2 and labels[0] in SITE_VARIANT_LABELS:
        rest = labels[1:]
        if len(rest) == 2 and rest[0] in _SECOND_LEVEL:
            break
        labels = rest
    return ".".join(labels)


def domain_variants(domain: str) -> list[str]:
    """Stored domains that mean the same company (older rows may keep a 'es.' or 'm.' prefix)."""
    c = canonical_domain(domain) or domain
    return list(dict.fromkeys([c, *(f"{p}.{c}" for p in SITE_VARIANT_LABELS)]))


# Website builders and free hosts: each subdomain is a different company.
SHARED_HOSTS = ("wixsite.com", "wordpress.com", "blogspot.com", "business.site", "negocio.site", "weebly.com",
                "jimdofree.com", "jimdosite.com", "squarespace.com", "godaddysites.com", "webnode.com", "webnode.es",
                "webnode.it", "altervista.org", "web.app", "github.io", "myshopify.com", "eatbu.com", "site123.me",
                "ueniweb.com")
# Place names used like 'com' under .it: agenzia.roma.it and viaggi.roma.it are two companies.
_IT_PLACES = {"roma", "milano", "torino", "napoli", "firenze", "bologna", "venezia", "genova", "palermo", "bari"}


def site_key(url_or_domain: str | None) -> str | None:
    """The website a domain belongs to, without branch subdomains: 'madrid-centro.viajesprisma.com' and
    'oficina.viajesprisma.com' -> 'viajesprisma.com'; 'sol.tur.br' and 'sol.com.mx' stay whole, and so do sites
    on a shared host ('sol.wixsite.com')."""
    host = canonical_domain(url_or_domain)
    if not host:
        return None
    if any(host == h or host.endswith("." + h) for h in SHARED_HOSTS):
        return host
    labels = host.split(".")
    if len(labels) <= 2:
        return host
    second, top = labels[-2], labels[-1]
    suffix = (second in _SECOND_LEVEL or (len(top) == 2 and len(second) <= 3)
              or (top == "it" and second in _IT_PLACES))
    return ".".join(labels[-3:] if suffix else labels[-2:])


def _name_key(name: str | None) -> str:
    """'Viajés  Prisma' -> 'viajesprisma': accents, case, spaces and punctuation do not matter."""
    plain = unicodedata.normalize("NFKD", (name or "").casefold())
    return "".join(ch for ch in plain if ch.isalnum())


def same_company_ids(conn: sqlite3.Connection, company_id: int) -> list[int]:
    """Every record of this company, itself first: same website (branch subdomains included),
    or the same name in the same country (an unknown country matches any)."""
    me = conn.execute("SELECT id, name, domain, country_iso2 FROM companies WHERE id=?", (company_id,)).fetchone()
    if not me:
        return [company_id]
    site, name = site_key(me["domain"]), _name_key(me["name"])
    out = [company_id]
    for r in conn.execute("SELECT id, name, domain, country_iso2 FROM companies WHERE id != ? ORDER BY id",
                          (company_id,)):
        same_site = site is not None and site_key(r["domain"]) == site
        same_name = (len(name) >= 3 and _name_key(r["name"]) == name
                     and (not r["country_iso2"] or not me["country_iso2"] or r["country_iso2"] == me["country_iso2"]))
        if same_site or same_name:
            out.append(r["id"])
    return out


def social_platform(url: str) -> str | None:
    host = normalise_domain(url) or ""
    for dom, platform in SOCIAL_DOMAINS.items():
        if host == dom or host.endswith("." + dom):
            return platform
    return None


def is_suppressed(conn: sqlite3.Connection, *, email: str | None = None,
                  domain: str | None = None, phone: str | None = None) -> bool:
    values: dict[str, set[str]] = {"email": set(), "domain": set(), "phone": set()}
    hosts = [h for h in (email.split("@")[-1] if email else None, domain) if h]
    if email:
        values["email"].add(email.strip().lower())
    for host in hosts:
        values["domain"].add(normalise_domain(host) or host)
        if canonical_domain(host):  # 'es.agency.com', 'm.agency.com' and 'agency.com' are one company
            values["domain"].update(domain_variants(host))
    if phone:
        values["phone"].add(re.sub(r"[^\d+]", "", phone))
    for kind, vals in values.items():
        vals = sorted(v for v in vals if v)
        if vals and conn.execute(f"SELECT 1 FROM suppression WHERE kind=? AND value IN ({','.join('?' * len(vals))})"
                                 " LIMIT 1", (kind, *vals)).fetchone():
            return True
    return False


def suppress(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None, *,
             kind: Literal["email", "domain", "phone"], value: str,
             reason: Literal["opt_out", "bounce", "complaint", "manual"],
             in_transaction: bool = False) -> None:
    """Add to the permanent do-not-contact list. Opt-outs and bounces come from
    the inbox sync (actor None = system); manual entries need suppression.manage."""
    if actor is not None and reason == "manual":
        actor.require(Perm.SUPPRESSION_MANAGE)
    value = value.strip().lower()
    if kind == "domain":
        # Suppressing 'es.agency.com' suppresses the whole company site (the safe direction).
        value = canonical_domain(value) or value

    def _do() -> None:
        conn.execute("INSERT OR IGNORE INTO suppression (kind, value, reason, created_by, created_at)"
                     " VALUES (?,?,?,?,?)", (kind, value, reason, actor.id if actor else None, utcnow()))
        if kind == "email":
            rows = conn.execute("SELECT DISTINCT company_id FROM contacts WHERE email=?", (value,))
        elif kind == "domain":
            variants = domain_variants(value)
            rows = conn.execute("SELECT id AS company_id FROM companies WHERE domain IN"
                                f" ({','.join('?' * len(variants))})", variants)
        else:
            rows = []
        for r in rows:
            if kind == "domain" or reason in ("opt_out", "complaint"):
                conn.execute("UPDATE companies SET status='do_not_contact', updated_at=? WHERE id=?",
                             (utcnow(), r["company_id"]))
            conn.execute("UPDATE follow_ups SET status='cancelled', cancel_reason=? WHERE status="
                         "'scheduled' AND message_id IN (SELECT id FROM messages WHERE company_id=?)",
                         (f"suppressed: {reason}", r["company_id"]))
        audit.log(conn, "suppression.added", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="suppression", entity_id=value,
                  details={"kind": kind, "reason": reason})

    if in_transaction:
        _do()
    else:
        with transaction(conn):
            _do()


# --------------------------------------------------------------------------- companies

class CompanyIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    website: str | None = None
    company_type_code: str | None = None
    country_iso2: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    city: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=40)
    preferred_language: str | None = None
    lead_source: str = "manual"
    source_url: str | None = None
    notes: str = Field(default="", max_length=4000)

    @field_validator("website")
    @classmethod
    def _site(cls, v: str | None) -> str | None:
        if not v:
            return None
        v = v.strip()
        if not v.startswith(("http://", "https://")):
            v = "https://" + v
        if not normalise_domain(v):
            raise ValueError(f"Not a website: {v}")
        if social_platform(v):
            raise ValueError("A social profile is not a company website; add it as a social link.")
        return v


def _market_for(conn: sqlite3.Connection, country: str | None, language: str | None) -> str | None:
    if country:
        row = conn.execute("SELECT market_code FROM countries WHERE iso2=?", (country,)).fetchone()
        if row and row["market_code"]:
            return row["market_code"]
    if language:  # no market from country: fall back to the language's market
        row = conn.execute("SELECT code FROM markets WHERE default_language_code=? AND code != 'UAE'",
                           (language,)).fetchone()
        return row["code"] if row else None
    return None


def can_send_outreach(conn: sqlite3.Connection, user_id: int | None) -> bool:
    """May outreach go out in this user's name, from their mailbox? Active sellers only: the
    System Owner approves and oversees, but nothing is ever sent as them."""
    row = conn.execute("SELECT role_code, is_active FROM users WHERE id=?", (user_id,)).fetchone() if user_id else None
    return bool(row and row["is_active"] and row["role_code"] != "owner"
                and Perm.MESSAGES_SEND in role_permissions(row["role_code"]))


def _language_owner(conn: sqlite3.Connection, language: str | None) -> int | None:
    row = conn.execute("SELECT user_id FROM language_owners WHERE language_code=?", (language,)).fetchone() \
        if language else None
    return row["user_id"] if row else None


def seller_for(conn: sqlite3.Connection, company_id: int, language: str | None = None) -> int | None:
    """Who writes to this company: the name in the email, its signature and the mailbox it
    leaves from. The assigned seller; when that is nobody, the System Owner or someone who
    cannot send (deactivated, wrong role), the seller who owns the email's language, then the
    company's language. None: no seller can write to them yet."""
    c = conn.execute("SELECT assigned_user_id, preferred_language FROM companies WHERE id=?", (company_id,)).fetchone()
    if not c:
        return None
    for uid in (c["assigned_user_id"], _language_owner(conn, language), _language_owner(conn, c["preferred_language"])):
        if can_send_outreach(conn, uid):
            return uid
    return None


def default_assignee(conn: sqlite3.Connection, language: str | None) -> int | None:
    if language:
        row = conn.execute("SELECT lo.user_id FROM language_owners lo JOIN users u ON u.id = lo.user_id"
                           " WHERE lo.language_code=? AND u.is_active=1", (language,)).fetchone()
        if row:
            return row["user_id"]
    # One seller owns every language (Amira): a lead in any other language, or in none yet, is theirs too.
    owners = {r["user_id"] for r in conn.execute("SELECT user_id FROM language_owners WHERE user_id IS NOT NULL")}
    if len(owners) == 1 and can_send_outreach(conn, next(iter(owners))):
        return next(iter(owners))
    # Shared pool: the active seller with the fewest open leads (never the System Owner).
    row = conn.execute(
        "SELECT u.id, (SELECT COUNT(*) FROM companies c WHERE c.assigned_user_id = u.id AND c.status IN"
        f" ({','.join('?' * len(OPEN_STATUSES))})) AS n FROM users u"
        " WHERE u.is_active=1 AND u.role_code IN ('sales_manager','sales_agent')"
        " ORDER BY n, u.id LIMIT 1", OPEN_STATUSES).fetchone()
    return row["id"] if row else None


def create_company(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                   data: CompanyIn, *, in_transaction: bool = False,
                   language_source: Literal["manual", "detected"] = "manual") -> tuple[int, bool]:
    """Create a company, or return the existing one with the same domain.
    Returns (company_id, created). Refuses suppressed domains."""
    actor.require(Perm.LEADS_EDIT)
    domain = canonical_domain(data.website)
    if domain and is_suppressed(conn, domain=domain):
        raise LeadError(f"{domain} is on the do-not-contact list.")

    def _do() -> tuple[int, bool]:
        if domain:
            variants = domain_variants(domain)
            row = conn.execute("SELECT id FROM companies WHERE domain IN"
                               f" ({','.join('?' * len(variants))}) ORDER BY id LIMIT 1", variants).fetchone()
            if row:
                return row["id"], False
        else:
            row = conn.execute("SELECT id FROM companies WHERE lower(name)=lower(?) AND"
                               " coalesce(country_iso2,'')=coalesce(?, '')",
                               (data.name.strip(), data.country_iso2)).fetchone()
            if row:
                return row["id"], False
        now = utcnow()
        lang = data.preferred_language
        cid = conn.execute(
            "INSERT INTO companies (name, website, domain, company_type_code, country_iso2, city, phone,"
            " market_code, preferred_language, language_source, assigned_user_id, lead_source, source_url,"
            " notes, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (data.name.strip(), data.website, domain, data.company_type_code, data.country_iso2,
             data.city, data.phone, _market_for(conn, data.country_iso2, lang), lang,
             language_source if lang else "unknown", default_assignee(conn, lang), data.lead_source,
             data.source_url, data.notes, actor.id, now, now)).lastrowid
        audit.log(conn, "company.created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="company", entity_id=cid,
                  details={"name": data.name, "domain": domain, "source": data.lead_source})
        return cid, True

    if in_transaction:
        return _do()
    with transaction(conn):
        return _do()


def set_language(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None,
                 company_id: int, language: str, *, source: Literal["detected", "manual"]) -> bool:
    """Set the preferred language. Detection never overrides a manual choice.
    Reassigns by language only while the lead is unassigned, still with the previous
    language's default owner, or was given to someone only because its language was not
    known yet (nobody reassigned it by hand). Returns True if changed."""
    if actor is not None:
        actor.require(Perm.LEADS_EDIT)
    if not conn.execute("SELECT 1 FROM languages WHERE code=? AND is_active=1", (language,)).fetchone():
        raise LeadError(f"Unsupported language: {language}")
    with transaction(conn):
        c = conn.execute("SELECT * FROM companies WHERE id=?", (company_id,)).fetchone()
        if source == "detected" and c["language_source"] == "manual":
            return False
        if c["preferred_language"] == language and c["language_source"] == source:
            return False
        old_default = default_assignee(conn, c["preferred_language"]) if c["preferred_language"] else None
        assignee = c["assigned_user_id"]
        given_by_default = not c["preferred_language"] and not conn.execute(
            "SELECT 1 FROM audit_log WHERE action='company.reassigned' AND entity_type='company' AND entity_id=?",
            (str(company_id),)).fetchone()
        if assignee is None or assignee == old_default or given_by_default:
            assignee = default_assignee(conn, language)
        market = c["market_code"] or _market_for(conn, c["country_iso2"], language)
        conn.execute("UPDATE companies SET preferred_language=?, language_source=?, assigned_user_id=?,"
                     " market_code=?, updated_at=? WHERE id=?",
                     (language, source, assignee, market, utcnow(), company_id))
        audit.log(conn, "company.language_set", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="company", entity_id=company_id,
                  details={"language": language, "source": source, "assigned_to": assignee})
    return True


def reassign(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
             company_id: int, user_id: int) -> None:
    actor.require(Perm.LEADS_REASSIGN)
    with transaction(conn):
        if not conn.execute("SELECT 1 FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone():
            raise LeadError("No such active user.")
        conn.execute("UPDATE companies SET assigned_user_id=?, updated_at=? WHERE id=?",
                     (user_id, utcnow(), company_id))
        audit.log(conn, "company.reassigned", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="company", entity_id=company_id, details={"to": user_id})


# Leads that may change hands with their language: nobody has written to them yet,
# so no email thread lives in the previous owner's mailbox.
MOVABLE_STATUSES = ("new", "researching", "qualified")
MOVABLE_DRAFT_STATUSES = ("draft", "changes_requested", "rejected")


def set_language_owner(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       language: str, user_id: int | None, *, move_open_work: bool = False) -> dict:
    """Default seller for new leads in `language`. With move_open_work, that
    language's leads nobody has contacted yet, and their drafts not yet submitted,
    move to the new owner too (contacted leads stay: their email thread lives in
    the previous seller's mailbox). Returns {"companies": n, "drafts": n}."""
    actor.require(Perm.SETTINGS_MANAGE)
    moved = {"companies": 0, "drafts": 0}
    with transaction(conn):
        if user_id is not None and not conn.execute(
                "SELECT 1 FROM users WHERE id=? AND is_active=1", (user_id,)).fetchone():
            raise LeadError("No such active user.")
        conn.execute("INSERT INTO language_owners (language_code, user_id) VALUES (?,?)"
                     " ON CONFLICT(language_code) DO UPDATE SET user_id=excluded.user_id",
                     (language, user_id))
        if move_open_work and user_id is not None:
            now = utcnow()
            ph = ",".join("?" * len(MOVABLE_STATUSES))
            moved["drafts"] = conn.execute(
                f"UPDATE messages SET created_by=?, updated_at=? WHERE language_code=?"
                f" AND status IN ({','.join('?' * len(MOVABLE_DRAFT_STATUSES))}) AND gmail_draft_id IS NULL"
                f" AND company_id IN (SELECT id FROM companies WHERE preferred_language=? AND status IN ({ph}))"
                " AND coalesce(created_by, -1) != ?",
                (user_id, now, language, *MOVABLE_DRAFT_STATUSES, language, *MOVABLE_STATUSES, user_id)).rowcount
            moved["companies"] = conn.execute(
                f"UPDATE companies SET assigned_user_id=?, updated_at=? WHERE preferred_language=?"
                f" AND status IN ({ph}) AND coalesce(assigned_user_id, -1) != ?",
                (user_id, now, language, *MOVABLE_STATUSES, user_id)).rowcount
        audit.log(conn, "settings.language_owner", actor_user_id=actor.id,
                  environment=settings.app_env,
                  details={"language": language, "user_id": user_id, "moved": moved})
    return moved


def save_terminology(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, language: str,
                     term_en: str, approved_term: str) -> None:
    actor.require(Perm.SETTINGS_MANAGE)
    if not term_en.strip() or not approved_term.strip():
        raise LeadError("Both terms are required.")
    with transaction(conn):
        conn.execute("INSERT INTO terminology (language_code, term_en, approved_term) VALUES (?,?,?)"
                     " ON CONFLICT(language_code, term_en) DO UPDATE SET approved_term=excluded.approved_term",
                     (language, term_en.strip(), approved_term.strip()))
        audit.log(conn, "settings.terminology", actor_user_id=actor.id, environment=settings.app_env,
                  details={"language": language, "term": term_en, "approved": approved_term})


def verify_social(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, profile_id: int) -> None:
    """A person opened the profile and confirmed it belongs to the company."""
    actor.require(Perm.LEADS_EDIT)
    with transaction(conn):
        row = conn.execute("SELECT company_id, url FROM social_profiles WHERE id=?", (profile_id,)).fetchone()
        conn.execute("UPDATE social_profiles SET verified=1 WHERE id=?", (profile_id,))
        audit.log(conn, "social.verified", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="company", entity_id=row["company_id"], details={"url": row["url"]})


def set_status(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None,
               company_id: int, status: str, *, in_transaction: bool = False) -> None:
    if actor is not None:
        actor.require(Perm.LEADS_EDIT)

    def _do() -> None:
        cur = conn.execute("SELECT status FROM companies WHERE id=?", (company_id,)).fetchone()
        if cur and cur["status"] == "do_not_contact" and status != "do_not_contact":
            raise LeadError("This company opted out. Remove it from suppression first (owner only).")
        conn.execute("UPDATE companies SET status=?, updated_at=? WHERE id=?",
                     (status, utcnow(), company_id))
        audit.log(conn, "company.status", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="company", entity_id=company_id,
                  details={"status": status})

    if in_transaction:
        _do()
    else:
        with transaction(conn):
            _do()


def visible_companies_sql(actor: CurrentUser) -> tuple[str, list]:
    """Sales agents see only their own leads; everyone else with leads.view sees all."""
    actor.require(Perm.LEADS_VIEW)
    if actor.role_code == "sales_agent":
        return " AND c.assigned_user_id = ?", [actor.id]
    return "", []


COMPANY_SORTS = {
    "score": "coalesce(c.score,-1) DESC, c.id DESC",      # compatibility score, best first
    "newest": "c.id DESC",
    "name": "c.name COLLATE NOCASE, c.id",
}


def list_companies(conn: sqlite3.Connection, actor: CurrentUser, *, market: str | None = None,
                   status: str | None = None, assigned: int | None = None, country: str | None = None,
                   search: str | None = None, sort: str = "score", limit: int = 500,
                   first_email: str | None = None) -> list[sqlite3.Row]:
    """first_contact: the status of the company's current first-contact message (draft,
    submitted, approved, sent ...), or None when it has none yet. first_email="none" keeps
    only companies without one (the Companies page default), "started" only those with one.
    country: an ISO code, or "?" for the companies whose country is not known."""
    extra, args = visible_companies_sql(actor)
    sql = ("SELECT c.id, c.name, c.domain, c.company_type_code AS type, c.country_iso2 AS country,"
           " c.city, c.market_code AS market, c.preferred_language AS language, c.status, c.score,"
           " (SELECT m.status FROM messages m WHERE m.company_id=c.id AND m.kind='first_contact'"
           "  AND m.status NOT IN ('cancelled','rejected') ORDER BY m.id DESC LIMIT 1) AS first_contact,"
           " u.full_name AS assigned_to, c.lead_source, c.updated_at FROM companies c"
           " LEFT JOIN users u ON u.id = c.assigned_user_id WHERE 1=1" + extra)
    for col, val in (("c.market_code", market), ("c.status", status), ("c.assigned_user_id", assigned),
                     ("coalesce(c.country_iso2,'?')", country)):
        if val:
            sql += f" AND {col}=?"
            args.append(val)
    if search:
        sql += " AND (c.name LIKE ? OR c.domain LIKE ?)"
        args += [f"%{search}%", f"%{search}%"]
    if first_email in ("none", "started"):
        sql += (" AND " + ("NOT " if first_email == "none" else "") + "EXISTS (SELECT 1 FROM messages m WHERE"
                " m.company_id=c.id AND m.kind='first_contact' AND m.status NOT IN ('cancelled','rejected'))")
    return conn.execute(sql + f" ORDER BY {COMPANY_SORTS.get(sort, COMPANY_SORTS['score'])} LIMIT ?",
                        (*args, limit)).fetchall()


# OpenStreetMap often gives a city in the local script; the list and the emails use one name per city.
CITY_NAMES = {"دبي": "Dubai", "أبوظبي": "Abu Dhabi", "أبو ظبي": "Abu Dhabi", "الشارقة": "Sharjah", "عجمان": "Ajman",
              "رأس الخيمة": "Ras Al Khaimah", "الفجيرة": "Fujairah", "العين": "Al Ain", "أم القيوين": "Umm Al Quwain",
              "القاهرة": "Cairo", "الدوحة": "Doha", "مسقط": "Muscat"}


def city_name(city: str | None) -> str | None:
    return CITY_NAMES.get((city or "").strip(), city)


def company_countries(conn: sqlite3.Connection, actor: CurrentUser, market: str | None = None) -> dict[str, str]:
    """{ISO code: country name} of the companies this person sees (in `market`), A to Z; "?" = not known, last."""
    extra, args = visible_companies_sql(actor)
    rows = conn.execute("SELECT DISTINCT coalesce(c.country_iso2,'?') AS code, coalesce(k.name, c.country_iso2) AS name"
                        " FROM companies c LEFT JOIN countries k ON k.iso2=c.country_iso2 WHERE 1=1" + extra
                        + (" AND c.market_code=?" if market else ""), (*args, *([market] if market else ())))
    return dict(sorted(((r["code"], r["name"] or "Not known") for r in rows), key=lambda x: (x[0] == "?", x[1])))


def get_company(conn: sqlite3.Connection, actor: CurrentUser, company_id: int) -> dict:
    extra, args = visible_companies_sql(actor)
    row = conn.execute("SELECT c.* FROM companies c WHERE c.id=?" + extra,
                       (company_id, *args)).fetchone()
    if not row:
        raise LeadError("No such company (or not yours).")
    out = dict(row)
    out["destinations_of_interest"] = json.loads(out["destinations_of_interest"])
    out["score_json"] = json.loads(out["score_json"])
    return out


# --------------------------------------------------------------------------- contacts and social

def is_back_office(email: str | None) -> bool:
    return bool(BACK_OFFICE.match((email or "").split("@")[0].lower()))


def contact_rank(contact: sqlite3.Row | dict) -> tuple:
    """How good a contact is for a first email, best first: a named person, then the company's general or
    sales address, then other addresses (a branch, one department), then the back office. An address
    whose domain accepts no mail, or that was read wrongly from the page, comes last."""
    local = (contact["email"] or "").split("@")[0].lower()
    broken = "%" in local or contact["mx_status"] in ("no_domain", "no_mail")
    kind = (3 if is_back_office(contact["email"]) else 1 if local in GENERIC_LOCALPARTS | COMMERCIAL_LOCALPARTS else 2)
    return broken, 0 if contact["full_name"] else kind, contact["id"]


def best_email(conn: sqlite3.Connection, company_id: int) -> sqlite3.Row | None:
    """The contact a first email goes to (contact_rank), or None without an email address."""
    rows = conn.execute("SELECT * FROM contacts WHERE company_id=? AND email IS NOT NULL AND email != ''",
                        (company_id,)).fetchall()
    return min(rows, key=contact_rank, default=None)


class ContactIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=160)
    job_title: str | None = Field(default=None, max_length=160)
    email: str | None = None
    phone_e164: str | None = Field(default=None, pattern=r"^\+\d{7,15}$")
    linkedin_url: str | None = None
    preferred_language: str | None = None
    source_url: str | None = None
    whatsapp_opt_in: bool = False

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        v = v.strip().lower()
        if not EMAIL_RE.match(v):
            raise ValueError(f"Not an email address: {v}")
        return v


def add_contact(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None,
                company_id: int, data: ContactIn, *, in_transaction: bool = False) -> int | None:
    """Add a contact. Returns None (and adds nothing) for suppressed addresses.
    An email already known is returned as is."""
    if actor is not None:
        actor.require(Perm.LEADS_EDIT)
    if data.email and is_suppressed(conn, email=data.email):
        return None

    def _do() -> int:
        if data.email:
            row = conn.execute("SELECT id FROM contacts WHERE email=?", (data.email,)).fetchone()
            if row:
                return row["id"]
        generic = bool(data.email and data.email.split("@")[0] in GENERIC_LOCALPARTS)
        now = utcnow()
        cid = conn.execute(
            "INSERT INTO contacts (company_id, full_name, job_title, email, phone_e164, linkedin_url,"
            " preferred_language, is_generic_address, source_url, whatsapp_opt_in, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (company_id, data.full_name, data.job_title, data.email, data.phone_e164, data.linkedin_url,
             data.preferred_language, int(generic), data.source_url, int(data.whatsapp_opt_in), now, now)
        ).lastrowid
        audit.log(conn, "contact.created", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="contact", entity_id=cid,
                  details={"company_id": company_id, "generic": generic, "source": data.source_url})
        return cid

    if in_transaction:
        return _do()
    with transaction(conn):
        return _do()


def add_social(conn: sqlite3.Connection, company_id: int, url: str,
               found_via: Literal["website", "search", "manual"]) -> bool:
    platform = social_platform(url)
    if not platform:
        return False
    cur = conn.execute("INSERT OR IGNORE INTO social_profiles (company_id, platform, url, found_via,"
                       " verified, created_at) VALUES (?,?,?,?,?,?)",
                       (company_id, platform, url.split("?")[0].rstrip("/"), found_via,
                        int(found_via == "manual"), utcnow()))
    return cur.rowcount > 0


# --------------------------------------------------------------------------- interactions

Channel = Literal["email", "whatsapp", "linkedin", "phone", "meeting", "note", "system"]


def log_interaction(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser | None, *,
                    company_id: int, channel: Channel,
                    direction: Literal["outbound", "inbound", "internal"], body: str = "",
                    subject: str | None = None, contact_id: int | None = None,
                    message_id: int | None = None, language: str | None = None,
                    occurred_at: str | None = None, external_id: str | None = None,
                    thread_id: str | None = None, from_address: str | None = None,
                    classification: str | None = None, classified_by: str | None = None,
                    confidence: float | None = None, meta: dict | None = None,
                    in_transaction: bool = False) -> int | None:
    """Record any interaction. Returns None if `external_id` was already recorded."""
    if actor is not None and channel in ("phone", "meeting", "note", "whatsapp", "linkedin") \
            and direction != "internal" and message_id is None:
        actor.require(Perm.INTERACTIONS_LOG)

    def _do() -> int | None:
        if external_id and conn.execute("SELECT 1 FROM interactions WHERE external_id=?",
                                        (external_id,)).fetchone():
            return None
        iid = conn.execute(
            "INSERT INTO interactions (company_id, contact_id, message_id, channel, direction,"
            " language_code, subject, body, occurred_at, recorded_by, external_id, thread_id,"
            " from_address, classification, classified_by, confidence, meta_json)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (company_id, contact_id, message_id, channel, direction, language, subject, body,
             occurred_at or utcnow(), actor.id if actor else None, external_id, thread_id,
             from_address, classification, classified_by, confidence,
             json.dumps(meta or {}, ensure_ascii=False))).lastrowid
        audit.log(conn, f"interaction.{direction}", actor_user_id=actor.id if actor else None,
                  environment=settings.app_env, entity_type="company", entity_id=company_id,
                  details={"interaction_id": iid, "channel": channel, "message_id": message_id,
                           "classification": classification})
        return iid

    if in_transaction:
        return _do()
    with transaction(conn):
        return _do()


def timeline(conn: sqlite3.Connection, actor: CurrentUser, company_id: int) -> list[sqlite3.Row]:
    get_company(conn, actor, company_id)  # visibility check
    return conn.execute(
        "SELECT i.occurred_at, i.channel, i.direction, i.subject, i.body, i.classification,"
        " i.language_code, u.full_name AS by_user, i.message_id FROM interactions i"
        " LEFT JOIN users u ON u.id = i.recorded_by WHERE i.company_id=? ORDER BY i.occurred_at DESC,"
        " i.id DESC", (company_id,)).fetchall()


def require_not_contactable_reason(conn: sqlite3.Connection, company_id: int,
                                   email: str | None = None) -> str | None:
    """Why this company/contact must not be contacted, or None."""
    c = conn.execute("SELECT status, domain FROM companies WHERE id=?", (company_id,)).fetchone()
    if not c:
        return "No such company."
    if c["status"] == "do_not_contact":
        return "The company is marked do-not-contact."
    if c["domain"] and is_suppressed(conn, domain=c["domain"]):
        return "The company's domain is suppressed."
    if email and is_suppressed(conn, email=email):
        return f"{email} is suppressed."
    return None


__all__ = ["LeadError", "PermissionDenied"]


# --------------------------------------------------------------------------- email domain check

MX_RECHECK_DAYS = 30


def lookup_mx(domain: str) -> str:
    """Does `domain` accept email? DNS only: its mail servers (MX), falling back to
    its address record as the mail standard says (RFC 5321 5.1). Never connects to
    a mail server and never sends anything. 'ok' | 'no_mail' | 'no_domain' | 'unknown'."""
    try:
        import dns.exception
        import dns.resolver
    except ImportError:  # dnspython not installed yet: pip install -r requirements.txt
        return "unknown"
    resolver = dns.resolver.Resolver()
    resolver.lifetime = 6.0
    try:
        answers = resolver.resolve(domain, "MX")
    except dns.resolver.NXDOMAIN:
        return "no_domain"
    except dns.resolver.NoAnswer:
        for rtype in ("A", "AAAA"):
            try:
                resolver.resolve(domain, rtype)
                return "ok"
            except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN):
                continue
            except Exception:
                return "unknown"
        return "no_mail"
    except Exception:  # timeout, no nameservers, offline
        return "unknown"
    hosts = [str(a.exchange).rstrip(".") for a in answers]
    return "ok" if any(hosts) else "no_mail"  # a single "." is a null MX (RFC 7505): no email


def check_email_domains(conn: sqlite3.Connection, *, company_id: int | None = None,
                        force: bool = False, lookup=None, limit: int = 300) -> dict[str, int]:
    """Check the email domains of contacts never checked (or checked more than
    MX_RECHECK_DAYS ago, or 'unknown' since yesterday). One lookup per domain."""
    lookup = lookup or lookup_mx
    sql = ("SELECT id, email FROM contacts WHERE email IS NOT NULL")
    args: list = []
    if company_id is not None:
        sql += " AND company_id=?"
        args.append(company_id)
    if not force:
        sql += (" AND (mx_status IS NULL OR mx_checked_at < strftime('%Y-%m-%dT%H:%M:%SZ','now',?)"
                " OR (mx_status='unknown' AND mx_checked_at < strftime('%Y-%m-%dT%H:%M:%SZ','now','-1 day')))")
        args.append(f"-{MX_RECHECK_DAYS} days")
    rows = conn.execute(sql + " ORDER BY id LIMIT ?", (*args, limit)).fetchall()
    seen: dict[str, str] = {}
    counts = {"ok": 0, "no_mail": 0, "no_domain": 0, "unknown": 0}
    for r in rows:
        domain = r["email"].rsplit("@", 1)[-1].lower()
        if domain not in seen:
            seen[domain] = lookup(domain)
        status = seen[domain]
        counts[status] += 1
        with transaction(conn):
            conn.execute("UPDATE contacts SET mx_status=?, mx_checked_at=? WHERE id=?",
                         (status, utcnow(), r["id"]))
    return counts


# --------------------------------------------------------------------------- export

def _why_it_fits(score_json: str | None) -> str:
    """The rule-based reasons behind the score, in words, for review and prioritising."""
    try:
        data = json.loads(score_json or "{}")
    except ValueError:
        return ""
    if not data:
        return "Not scored yet (run research)."
    parts = [f"{k.replace('_', ' ')} +{v}" for k, v in sorted(
        (data.get("breakdown") or {}).items(), key=lambda kv: -kv[1]) if v > 0]
    failed = [k.replace("_", " ") for k, ok in (data.get("gates") or {}).items() if not ok]
    head = f"Score {data.get('score')}/100 (qualifies at {data.get('threshold')})"
    return head + (": " + ", ".join(parts) if parts else "") + \
        (f". Failed: {', '.join(failed)}" if failed else "")


EXPORT_COLUMNS = ("id", "company", "website", "country", "city", "language", "market", "type", "status",
                  "score", "why_it_fits", "what_they_sell", "destinations_they_sell", "matched_products",
                  "found_via", "evidence_urls", "email", "email_domain_check", "assigned_to",
                  "lead_source", "first_contact_sent_at")


def export_rows(conn: sqlite3.Connection, actor: CurrentUser) -> list[dict]:
    """Every visible company with the reason it fits, for review outside the app.
    Internal use only: OpenStreetMap-derived lists must not be published (ODbL)."""
    extra, args = visible_companies_sql(actor)
    companies = conn.execute(
        "SELECT c.*, u.full_name AS assigned_to FROM companies c LEFT JOIN users u ON u.id=c.assigned_user_id"
        " WHERE 1=1" + extra + " ORDER BY coalesce(c.score,-1) DESC, c.id", args).fetchall()
    out = []
    for c in companies:
        research = conn.execute("SELECT summary, destinations_sold_json FROM company_research WHERE company_id=?"
                                " ORDER BY id DESC LIMIT 1", (c["id"],)).fetchone()
        sources = conn.execute("SELECT source, source_url, snippet, evidence_json FROM company_sources"
                               " WHERE company_id=? ORDER BY id", (c["id"],)).fetchall()
        urls: list[str] = []
        for s in sources:
            for u in [s["source_url"], *json.loads(s["evidence_json"] or "[]")]:
                if u and u not in urls:
                    urls.append(u)
        products = conn.execute("SELECT p.title FROM product_matches m JOIN products p ON p.id=m.product_id"
                                " WHERE m.company_id=? AND p.status='approved' ORDER BY m.score DESC LIMIT 3",
                                (c["id"],)).fetchall()
        contact = best_email(conn, c["id"])
        sent = conn.execute("SELECT min(sent_at) FROM messages WHERE company_id=? AND kind='first_contact'"
                            " AND status='sent'", (c["id"],)).fetchone()[0]
        out.append({
            "id": c["id"], "company": c["name"], "website": c["website"], "country": c["country_iso2"],
            "city": c["city"], "language": c["preferred_language"], "market": c["market_code"],
            "type": c["company_type_code"], "status": c["status"], "score": c["score"],
            "why_it_fits": _why_it_fits(c["score_json"]),
            "what_they_sell": research["summary"] if research else "",
            "destinations_they_sell": ", ".join(json.loads(research["destinations_sold_json"] or "[]")[:12])
            if research else "",
            "matched_products": "; ".join(p["title"] for p in products),
            "found_via": " | ".join(dict.fromkeys(s["snippet"] for s in sources if s["snippet"])),
            "evidence_urls": " ".join(urls[:8]),
            "email": contact["email"] if contact else "",
            "email_domain_check": (contact["mx_status"] or "not checked") if contact else "",
            "assigned_to": c["assigned_to"] or "shared pool", "lead_source": c["lead_source"],
            "first_contact_sent_at": sent or "",
        })
    return out


def export_csv(rows: list[dict]) -> str:
    import csv
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(EXPORT_COLUMNS), extrasaction="ignore")
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue()
