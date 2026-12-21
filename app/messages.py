"""Outbound messages: draft -> submit -> approve / reject / request changes ->
create Gmail draft -> human sends in Gmail -> reconcile result.
WhatsApp and LinkedIn are sent manually.

Rules enforced here (not in the UI, not in AI prompts):
  * Every draft is checked by code: language, length, suppression, contact
    channel, forbidden claims, template leftovers ([NAME], {{first_name}}),
    links to outside websites, an email domain that accepts no mail, and (for
    AI drafts) no prices or unapproved products. Failing checks block
    submission and approval.
  * The "stop all outreach" switch (app/outreach_control.py) blocks every
    path that puts a message in front of a prospect.
  * A Gmail draft is created by the seller the company is assigned to, in
    their own mailbox, so each language goes out from its own address. With
    AUTO_GMAIL_DRAFT_ON_APPROVE (default on) this happens right after approval,
    whoever approves; if it cannot (no Gmail connected, a role that cannot
    send), the approval stands and the seller can still press the button.
  * A company gets one first contact. Another one blocks submission while the
    first is waiting for approval, approved, in Gmail Drafts or sent; approval
    and Gmail draft creation check it again (first_contact_clash).
  * Approval is tied to a hash of the exact content. Editing an approved or
    submitted message creates a new version and invalidates the approval.
  * Gmail draft creation re-checks the approval hash and suppression. In test
    mode the draft is addressed to TEST_EMAIL_ADDRESS. The person sends it in Gmail.
  * Sending from the app (owner only, 2026-12-20): "Approve and send" sends the
    email at once from the assigned seller's mailbox (Amira's Ocean Air Gmail),
    built exactly like the Gmail draft. Same checks as a draft, plus the stop
    switch, the mailbox's own address and a daily limit per mailbox
    (DAILY_EMAIL_LIMIT). A failed send keeps the approval. "Approve all" does the
    same for the whole queue, with SEND_GAP_SECONDS between two sends.
  * WhatsApp and LinkedIn are sent by a person from their own app; the system
    gives the approved text (and a wa.me link) and records "sent" when told.
    WhatsApp first contact needs the contact's opt-in (WhatsApp Business policy).
  * Every send, failure and manual send is written to `interactions`.
"""
from __future__ import annotations

import json
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from email.utils import make_msgid
from typing import Literal
from urllib.parse import quote as urlquote

from . import audit, banners, language as lang, outreach_control
from .approvals import message_approval_refusal, message_hash
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .leads import get_company, log_interaction, require_not_contactable_reason
from .mail import (FakeMailProvider, MailError, MailItem, MailProvider, OutgoingEmail,
                   render_email)
from .rbac import Perm, PermissionDenied, role_permissions

Channel = Literal["email", "whatsapp", "linkedin"]
Kind = Literal["first_contact", "follow_up", "reply", "quote", "booking_confirmation", "other"]
MAX_WORDS = {"email": 260, "whatsapp": 110, "linkedin": 140}
# Leads found by search, not by a person: research must verify them before a first contact.
AUTO_DISCOVERY_SOURCES = ("openstreetmap", "gemini_search", "google_places")
# Links a message may carry without a warning: Ocean Air's own sites (plus the prospect's own).
OWN_LINK_DOMAINS = ("oceanairtravels.com", "alkhayma.com")
EDITABLE = ("draft", "submitted", "approved", "changes_requested", "rejected", "failed")
# Qatar is a desert-safari option only (owner decision 2026-12-20): flag every mention for a check.
QATAR_RE = re.compile(r"\b(qatar|catar|doha|قطر|الدوحة)\b", re.IGNORECASE)


class MessageError(ValueError):
    pass


def _event(conn, entity_id: int, action: str, actor: CurrentUser | None, version: int | None = None,
           chash: str | None = None, comment: str = "", entity_type: str = "message") -> None:
    conn.execute("INSERT INTO approval_events (entity_type, entity_id, entity_version, content_hash,"
                 " action, actor_user_id, comment, occurred_at) VALUES (?,?,?,?,?,?,?,?)",
                 (entity_type, entity_id, version, chash, action, actor.id if actor else None,
                  comment, utcnow()))


def get(conn: sqlite3.Connection, message_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM messages WHERE id=?", (message_id,)).fetchone()
    if not row:
        raise MessageError("No such message.")
    return row


# --------------------------------------------------------------------------- checks

def check_message(conn: sqlite3.Connection, *, company_id: int, contact_id: int | None,
                  channel: str, kind: str, language: str, subject: str | None, body: str,
                  ai_generated: bool, product_ids: list[int] | None = None,
                  message_id: int | None = None) -> list[dict]:
    """Code checks on a message. severity: error (blocks) | warning | info."""
    out: list[dict] = []

    def add(code: str, severity: str, message: str) -> None:
        out.append({"code": code, "severity": severity, "message": message})

    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone() \
        if contact_id else None
    if not body.strip():
        add("empty", "error", "The message is empty.")
    # A two-language email (Brazil: Portuguese, then English): language and length are
    # judged on the original above the "— English version —" line.
    second = lang.translation_language(language)
    original, translation = lang.split_translation(body) if second else (body, None)
    words = len(original.split())
    if words > MAX_WORDS[channel]:
        add("too_long", "error", f"{words} words; keep {channel} messages under {MAX_WORDS[channel]}.")
    if channel == "email" and not (subject or "").strip():
        add("no_subject", "error", "An email needs a subject.")
    detected, conf = lang.detect(f"{subject or ''}\n{original}")
    if detected and conf >= 0.5 and detected != language:
        add("language", "error", f"The text looks like '{detected}', but the message language is "
                                 f"'{language}'. Keep the prospect's language.")
    if second and channel == "email":
        heading = lang.TRANSLATION_HEADING[second]
        if not translation:
            add("translation", "error", f"Emails in this language carry a full translation underneath: add a "
                                        f"line '{heading}' after the text, then the translation.")
        else:
            got, sure = lang.detect(translation)
            if got and sure >= 0.5 and got != second:
                add("translation", "warning", f"The part under '{heading}' looks like '{got}', not '{second}'.")
    if lang.FORBIDDEN_CLAIMS_RE.search(f"{subject or ''} {body}"):
        add("claims", "error", "Mentions reviews, awards, availability, confirmations or partnerships. "
                               "These must never be claimed in outreach drafts.")
    leftovers = lang.placeholders(f"{subject or ''}\n{body}")
    if leftovers:
        add("placeholder", "error", "Template text left in the message: " + ", ".join(leftovers[:5])
            + ". Replace it with the real words.")
    own = conn.execute("SELECT domain FROM companies WHERE id=?", (company_id,)).fetchone()
    allowed = [*OWN_LINK_DOMAINS, *([own["domain"]] if own and own["domain"] else [])]
    outside = [h for h in lang.link_hosts(f"{subject or ''}\n{body}")
               if not any(h == d or h.endswith("." + d) for d in allowed)]
    if outside:
        if ai_generated:
            add("outside_link", "error", "Links to other websites: " + ", ".join(outside[:5]) + ". AI drafts may "
                                         "link only to Ocean Air's own sites. Remove the link.")
        else:
            add("outside_link", "warning", "Links to other websites: " + ", ".join(outside[:5]) + ". Check that "
                                           "each one is right and needed.")
    if QATAR_RE.search(f"{subject or ''} {body}"):
        add("qatar", "warning", "Mentions Qatar. OceanAir offers only desert safaris in Qatar (near Doha): "
                                "check the email offers nothing more there (no city tours, no itineraries).")
    if lang.HYPE_RE.search(f"{subject or ''} {body}"):
        add("hype", "warning", "Promotional claim (guarantee, exclusive, the best ...): keep to plain facts.")
    if language == "es" and lang.spanish_question_without_opening_mark(f"{subject or ''}\n{body}"):
        add("punctuation", "warning", "A Spanish question is missing its opening '¿'.")
    commercial = lang.is_commercial(subject, body)
    if commercial and ai_generated:
        add("ai_prices", "error", "The AI draft mentions prices, rates or discounts. The AI may not "
                                  "write commercial terms; a person must add them via a quotation.")
    elif commercial:
        add("commercial", "info", "Mentions prices or commercial terms: the System Owner must approve.")
    if product_ids:
        approved = {r[0] for r in conn.execute("SELECT id FROM products WHERE status='approved'")}
        bad = [p for p in product_ids if p not in approved]
        if bad:
            add("unapproved_products", "error", f"Products {bad} are not approved for outreach.")
    reason = require_not_contactable_reason(conn, company_id, contact["email"] if contact else None)
    if reason:
        add("suppressed", "error", reason)
    if kind == "first_contact":
        # Discovery only finds candidates; research verifies them on their own website first.
        comp = conn.execute("SELECT lead_source, research_status FROM companies WHERE id=?",
                            (company_id,)).fetchone()
        if comp and comp["lead_source"] in AUTO_DISCOVERY_SOURCES:
            if comp["research_status"] == "failed":
                add("research_failed", "warning", "Research could not read this company's website. "
                                                  "Open it yourself and confirm it is a real, fitting business.")
            elif comp["research_status"] != "done":
                add("not_researched", "error", "This company was found by automatic discovery and has not "
                                               "been researched yet. Run research (Companies page) first.")
    if channel == "email":
        if not contact or not contact["email"]:
            add("no_email", "error", "Choose a contact with an email address.")
        else:
            domain = contact["email"].rsplit("@", 1)[-1]
            if contact["mx_status"] == "no_domain":
                add("email_domain", "error", f"The domain {domain} does not exist, so this address cannot "
                                             "receive email. Find another address.")
            elif contact["mx_status"] == "no_mail":
                add("email_domain", "error", f"The domain {domain} accepts no email (it has no mail server). "
                                             "Find another address.")
            if contact["is_generic_address"]:
                add("generic", "info", "Generic address (info@, ventas@ ...): fine for a first contact.")
    if channel == "whatsapp":
        if not contact or not contact["phone_e164"]:
            add("no_phone", "error", "Choose a contact with a WhatsApp number (+country code).")
        elif kind == "first_contact" and not contact["whatsapp_opt_in"]:
            add("whatsapp_opt_in", "error", "WhatsApp Business policy: a first message needs the "
                                            "contact's opt-in. Record it on the contact first.")
    if channel == "linkedin" and kind == "first_contact" and len(body) > 300:
        add("linkedin_note", "warning", "LinkedIn connection notes are limited to about 300 characters.")
    if kind == "first_contact":
        clash = first_contact_clash(conn, company_id, message_id)
        if clash:
            add(*clash)
    return out


# A company gets one first contact. These are the other first contacts that block a new one:
# already sent, or already on its way (waiting for approval, approved, in someone's Gmail Drafts).
FIRST_CONTACT_SENT = ("sent", "sending")
FIRST_CONTACT_UNDER_WAY = ("submitted", "approved", "failed")


def first_contact_clash(conn: sqlite3.Connection, company_id: int, message_id: int | None = None,
                        under_way: tuple[str, ...] = FIRST_CONTACT_UNDER_WAY) -> tuple[str, str, str] | None:
    """(code, severity, message) if another first contact to this company is already sent
    or under way (statuses in `under_way`), so this one would be a duplicate; else None."""
    rows = conn.execute(
        f"SELECT id, status, channel FROM messages WHERE company_id=? AND kind='first_contact'"
        f" AND id != coalesce(?, -1) AND status IN ({','.join('?' * len(FIRST_CONTACT_SENT + under_way))})"
        f" ORDER BY id", (company_id, message_id, *FIRST_CONTACT_SENT, *under_way)).fetchall()
    sent = [r for r in rows if r["status"] in FIRST_CONTACT_SENT]
    if sent:
        return ("already_contacted", "error", f"This company already received a first contact (message "
                                              f"#{sent[0]['id']}). Write a follow-up or a reply instead.")
    if rows:
        r = rows[0]
        where = {"submitted": "is waiting for approval", "approved": "is approved (it may already be in "
                 "Gmail Drafts)", "failed": "is approved but its sending failed"}.get(r["status"], r["status"])
        return ("first_contact_under_way", "error",
                f"Another first contact to this company (message #{r['id']}, {r['channel']}) {where}. "
                "A company gets one first contact: cancel one of the two.")
    return None


def _has_errors(checks: list[dict]) -> bool:
    return any(c["severity"] == "error" for c in checks)


# --------------------------------------------------------------------------- lifecycle

def create(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, *, company_id: int,
           contact_id: int | None, channel: Channel, kind: Kind, language: str,
           subject: str | None, body: str, ai_generated: bool = False,
           product_ids: list[int] | None = None, asset_ids: list[int] | None = None,
           quote_id: int | None = None, follow_up_of: int | None = None,
           follow_up_step: int | None = None, thread_id: str | None = None,
           in_transaction: bool = False) -> int:
    actor.require(Perm.DRAFTS_CREATE)
    get_company(conn, actor, company_id)  # visibility
    if contact_id and not conn.execute("SELECT 1 FROM contacts WHERE id=? AND company_id=?",
                                       (contact_id, company_id)).fetchone():
        raise MessageError("That contact does not belong to this company.")
    checks = check_message(conn, company_id=company_id, contact_id=contact_id, channel=channel,
                           kind=kind, language=language, subject=subject, body=body,
                           ai_generated=ai_generated, product_ids=product_ids)

    def _do() -> int:
        now = utcnow()
        mid = conn.execute(
            "INSERT INTO messages (company_id, contact_id, channel, kind, language_code, subject, body,"
            " has_commercial_terms, quote_id, follow_up_of, follow_up_step, ai_generated, checks_json,"
            " created_by, created_at, updated_at, thread_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (company_id, contact_id, channel, kind, language, subject, body,
             int(lang.is_commercial(subject, body) or quote_id is not None), quote_id, follow_up_of,
             follow_up_step, int(ai_generated), json.dumps(checks, ensure_ascii=False), actor.id,
             now, now, thread_id)).lastrowid
        conn.execute("INSERT INTO message_versions (message_id, version, subject, body, edited_by,"
                     " edited_at) VALUES (?,?,?,?,?,?)", (mid, 1, subject, body, actor.id, now))
        for pid in product_ids or []:
            conn.execute("INSERT OR IGNORE INTO message_products VALUES (?,?)", (mid, pid))
        _set_assets(conn, mid, asset_ids or [])
        audit.log(conn, "message.drafted", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=mid,
                  details={"company_id": company_id, "channel": channel, "kind": kind,
                           "language": language, "ai": ai_generated})
        return mid

    if in_transaction:
        return _do()
    with transaction(conn):
        return _do()


def _set_assets(conn, message_id: int, asset_ids: list[int]) -> None:
    for aid in asset_ids:
        if not conn.execute("SELECT 1 FROM creative_assets WHERE id=? AND status='approved'",
                            (aid,)).fetchone():
            raise MessageError(f"Creative asset {aid} is not approved.")
    conn.execute("DELETE FROM message_assets WHERE message_id=?", (message_id,))
    for aid in asset_ids:
        conn.execute("INSERT INTO message_assets VALUES (?,?)", (message_id, aid))


def edit(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, message_id: int, *,
         subject: str | None, body: str, asset_ids: list[int] | None = None,
         contact_id: int | None = None) -> None:
    """Any edit creates a new version and withdraws any approval or submission."""
    actor.require(Perm.DRAFTS_CREATE)
    with transaction(conn):
        m = get(conn, message_id)
        get_company(conn, actor, m["company_id"])
        if m["status"] not in EDITABLE:
            raise MessageError(f"A {m['status']} message cannot be edited.")
        contact = contact_id if contact_id is not None else m["contact_id"]
        assets_before = [r[0] for r in conn.execute(
            "SELECT asset_id FROM message_assets WHERE message_id=? ORDER BY asset_id", (message_id,))]
        new_assets = sorted(asset_ids) if asset_ids is not None else assets_before
        if (subject, body, contact, new_assets) == (m["subject"], m["body"], m["contact_id"], assets_before):
            return
        products = [r[0] for r in conn.execute("SELECT product_id FROM message_products WHERE message_id=?",
                                               (message_id,))]
        checks = check_message(conn, company_id=m["company_id"], contact_id=contact,
                               channel=m["channel"], kind=m["kind"], language=m["language_code"],
                               subject=subject, body=body, ai_generated=False,
                               product_ids=products, message_id=message_id)
        version = m["version"] + 1
        was = m["status"]
        conn.execute(
            "UPDATE messages SET subject=?, body=?, contact_id=?, version=?, status='draft',"
            " has_commercial_terms=?, checks_json=?, approved_version=NULL, approved_hash=NULL,"
            " approved_by=NULL, approved_at=NULL, submitted_by=NULL, submitted_at=NULL, updated_at=?"
            " WHERE id=?",
            (subject, body, contact, version,
             int(lang.is_commercial(subject, body) or m["quote_id"] is not None),
             json.dumps(checks, ensure_ascii=False), utcnow(), message_id))
        conn.execute("INSERT INTO message_versions (message_id, version, subject, body, edited_by,"
                     " edited_at) VALUES (?,?,?,?,?,?)",
                     (message_id, version, subject, body, actor.id, utcnow()))
        if asset_ids is not None:
            _set_assets(conn, message_id, new_assets)
        if was in ("approved", "submitted"):
            _event(conn, message_id, "invalidated", actor, version,
                   comment=f"edited while {was}; approval withdrawn")
        audit.log(conn, "message.edited", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id,
                  details={"version": version, "approval_withdrawn": was in ("approved", "submitted")})


def refresh_checks(conn: sqlite3.Connection, message_id: int) -> list[dict]:
    """Re-run the checks on the current text (suppressions and earlier sends may have changed)."""
    m = get(conn, message_id)
    products = [r[0] for r in conn.execute("SELECT product_id FROM message_products WHERE message_id=?",
                                           (message_id,))]
    checks = check_message(conn, company_id=m["company_id"], contact_id=m["contact_id"],
                           channel=m["channel"], kind=m["kind"], language=m["language_code"],
                           subject=m["subject"], body=m["body"],
                           ai_generated=bool(m["ai_generated"]) and m["version"] == 1,
                           product_ids=products, message_id=message_id)
    with transaction(conn):
        conn.execute("UPDATE messages SET checks_json=? WHERE id=?",
                     (json.dumps(checks, ensure_ascii=False), message_id))
    return checks


def submit(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, message_id: int) -> None:
    actor.require(Perm.DRAFTS_CREATE)
    get_company(conn, actor, get(conn, message_id)["company_id"])
    refresh_checks(conn, message_id)
    with transaction(conn):
        m = get(conn, message_id)
        get_company(conn, actor, m["company_id"])
        if m["status"] not in ("draft", "changes_requested"):
            raise MessageError(f"A {m['status']} message cannot be submitted.")
        if _has_errors(json.loads(m["checks_json"])):
            raise MessageError("Fix the failing checks before submitting.")
        now = utcnow()
        conn.execute("UPDATE messages SET status='submitted', submitted_by=?, submitted_at=?, updated_at=?"
                     " WHERE id=?", (actor.id, now, now, message_id))
        _event(conn, message_id, "submitted", actor, m["version"], message_hash(conn, m))
        audit.log(conn, "message.submitted", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id)


def approve(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, message_id: int,
            comment: str = "") -> None:
    with transaction(conn):
        m = get(conn, message_id)
        refusal = message_approval_refusal(conn, actor, m)
        if refusal:
            raise PermissionDenied(refusal)
        if m["kind"] == "first_contact":
            # Two first contacts submitted at once: the first one approved wins.
            clash = first_contact_clash(conn, m["company_id"], message_id, under_way=("approved", "failed"))
            if clash:
                raise MessageError(clash[2])
        h = message_hash(conn, m)
        now = utcnow()
        conn.execute("UPDATE messages SET status='approved', approved_version=?, approved_hash=?,"
                     " approved_by=?, approved_at=?, updated_at=? WHERE id=?",
                     (m["version"], h, actor.id, now, now, message_id))
        _event(conn, message_id, "approved", actor, m["version"], h, comment)
        audit.log(conn, "message.approved", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id,
                  details={"version": m["version"], "self_approved": m["created_by"] == actor.id})


def _decide(conn, settings, actor, message_id: int, status: str, comment: str) -> None:
    if len(comment.strip()) < 3:
        raise MessageError("Please say why.")
    with transaction(conn):
        m = get(conn, message_id)
        if m["status"] != "submitted":
            raise MessageError("Only a submitted message can be rejected or sent back.")
        # Whoever could approve it may also reject it or ask for changes.
        allowed = actor.can(Perm.MESSAGES_APPROVE) or message_approval_refusal(
            conn, actor, m) is None
        if not allowed:
            raise PermissionDenied("You cannot review this message.")
        conn.execute("UPDATE messages SET status=?, updated_at=? WHERE id=?", (status, utcnow(), message_id))
        _event(conn, message_id, "rejected" if status == "rejected" else "changes_requested", actor,
               m["version"], comment=comment)
        audit.log(conn, f"message.{status}", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id, details={"comment": comment})


def reject(conn, settings, actor, message_id: int, comment: str) -> None:
    _decide(conn, settings, actor, message_id, "rejected", comment)


def request_changes(conn, settings, actor, message_id: int, comment: str) -> None:
    _decide(conn, settings, actor, message_id, "changes_requested", comment)


def cancel(conn, settings, actor: CurrentUser, message_id: int) -> None:
    actor.require(Perm.DRAFTS_CREATE)
    with transaction(conn):
        m = get(conn, message_id)
        if m["status"] in ("sent", "sending"):
            raise MessageError("A sent message cannot be cancelled.")
        conn.execute("UPDATE messages SET status='cancelled', updated_at=? WHERE id=?", (utcnow(), message_id))
        conn.execute("UPDATE follow_ups SET status='cancelled', cancel_reason='draft cancelled'"
                     " WHERE draft_message_id=?", (message_id,))
        audit.log(conn, "message.cancelled", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id)


# --------------------------------------------------------------------------- execution

def _ready_to_execute(conn, settings, actor: CurrentUser, m) -> str | None:
    if m["status"] not in ("approved", "failed"):
        return "Only an approved message can be sent."
    if not m["approved_hash"] or message_hash(conn, m) != m["approved_hash"]:
        return "The content changed after approval. It must be approved again."
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() \
        if m["contact_id"] else None
    reason = require_not_contactable_reason(conn, m["company_id"], contact["email"] if contact else None)
    if reason:
        return reason
    if m["kind"] == "first_contact":
        # Last line of defence (e.g. two approved before this rule existed): never a second
        # first contact in a Gmail mailbox or out of the door.
        clash = first_contact_clash(conn, m["company_id"], m["id"], under_way=())
        if clash:
            return clash[2]
        if conn.execute("SELECT 1 FROM messages WHERE company_id=? AND kind='first_contact' AND id != ?"
                        " AND gmail_draft_id IS NOT NULL AND status IN ('approved','failed')",
                        (m["company_id"], m["id"])).fetchone():
            return ("Another first contact to this company is already in Gmail Drafts. "
                    "A company gets one first contact: cancel one of the two.")
    if m["quote_id"]:
        from .pricing import quote_is_issuable
        return quote_is_issuable(conn, m["quote_id"])
    return None


def _after_send(conn, m) -> None:
    if m["quote_id"]:
        conn.execute("UPDATE quotes SET status='sent', updated_at=? WHERE id=? AND status='approved'",
                     (utcnow(), m["quote_id"]))
        conn.execute("UPDATE companies SET status='negotiating', updated_at=? WHERE id=? AND status IN"
                     " ('new','researching','qualified','contacted','replied')", (utcnow(), m["company_id"]))


def sent_today(conn: sqlite3.Connection, user_id: int) -> int:
    start = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
    return conn.execute("SELECT COUNT(*) FROM messages WHERE channel='email' AND sent_by=? AND sent_at>=?",
                        (user_id, start)).fetchone()[0]


def schedule_follow_ups(conn: sqlite3.Connection, settings: Settings, message_id: int,
                        sent_at: str) -> None:
    base = datetime.strptime(sent_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    for step, days in enumerate(settings.followup_days, start=1):
        conn.execute("INSERT OR IGNORE INTO follow_ups (message_id, step, due_at, created_at)"
                     " VALUES (?,?,?,?)", (message_id, step,
                                            (base + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                            utcnow()))


def _signature(conn, actor: CurrentUser) -> list[str]:
    row = conn.execute("SELECT full_name, job_title FROM users WHERE id=?", (actor.id,)).fetchone()
    return [row["full_name"], f"{row['job_title']} · OceanAir Travels", "Dubai, UAE"]


def sender_refusal(conn: sqlite3.Connection, actor: CurrentUser, m) -> str | None:
    """A prospect hears from the seller their company is assigned to, from that
    seller's own mailbox (Italian from the Italian seller, Spanish from Amira).
    None if `actor` may place this message in their Gmail."""
    row = conn.execute("SELECT u.id, u.full_name, u.role_code, u.is_active FROM companies c"
                       " JOIN users u ON u.id=c.assigned_user_id WHERE c.id=?", (m["company_id"],)).fetchone()
    if not row or row["id"] == actor.id or not row["is_active"] \
            or Perm.MESSAGES_SEND not in role_permissions(row["role_code"]):
        return None
    return (f"This company is assigned to {row['full_name']}, so the email goes out from their mailbox: "
            f"{row['full_name']} creates the Gmail draft. To send it yourself, reassign the company first.")


def _addressing(settings: Settings, m, contact) -> tuple[str, str]:
    """(to, subject). Test mode addresses everything to TEST_EMAIL_ADDRESS and names
    the real recipient in the subject."""
    if not contact or not contact["email"]:
        raise MessageError("This email has no recipient address.")
    real_to = contact["email"]
    if settings.outbound_mode == "test":
        if not settings.test_email_address:
            raise MessageError("Test mode: set TEST_EMAIL_ADDRESS in .env first.")
        return settings.test_email_address, f"[TEST → {real_to}] {m['subject']}"
    return real_to, m["subject"]


def _compose(conn: sqlite3.Connection, settings: Settings, sender: CurrentUser, m) -> OutgoingEmail:
    """The email exactly as the prospect gets it: banners, body, the sender's name and
    signature, the opt-out line. Used for Gmail drafts and for live sending alike."""
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() \
        if m["contact_id"] else None
    to, subject = _addressing(settings, m, contact)
    assets = conn.execute("SELECT a.* FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
                          " WHERE ma.message_id=? ORDER BY a.id", (m["id"],)).fetchall()
    if any(a["status"] != "approved" for a in assets):
        raise MessageError("An attached creative asset is no longer approved.")
    thread = m["thread_id"]
    if not thread and m["follow_up_of"]:
        thread = get(conn, m["follow_up_of"])["thread_id"]
    cids = [(f"asset{a['id']}@oceanair", a["alt_text"] or a["title"]) for a in assets]
    text, html_doc = render_email(body=m["body"], signature_lines=_signature(conn, sender),
                                  opt_out=lang.opt_out_line(m["language_code"]), asset_cids=cids,
                                  website=settings.company_website)
    return OutgoingEmail(to=to, subject=subject, text=text, html=html_doc,
                         from_name=f"{sender.full_name} · OceanAir Travels",
                         inline_images=[(cid, banners.for_message(conn, m, a, enabled=settings.banner_company_name))
                                        for (cid, _), a in zip(cids, assets)],
                         thread_id=thread, rfc822_message_id=make_msgid(domain="oceanairtravels.com"),
                         headers={"X-OceanAir-Local-Message-ID": str(m["id"])})


def create_gmail_draft(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       message_id: int, provider: MailProvider) -> str:
    """Create an approved email as a Gmail draft; never sends it from the app."""
    actor.require(Perm.MESSAGES_SEND)
    outreach_control.require_running(conn)
    with transaction(conn):
        m = get(conn, message_id)
        if m["channel"] != "email":
            raise MessageError("Only email messages can be placed in Gmail Drafts.")
        refusal = sender_refusal(conn, actor, m) or _ready_to_execute(conn, settings, actor, m)
        if refusal:
            raise MessageError(refusal)
        if m["gmail_draft_id"]:
            raise MessageError("A Gmail draft is already linked. Open that draft in Gmail.")
        email = _compose(conn, settings, actor, m)
    to, rfc822_id = email.to, email.rfc822_message_id
    try:
        draft_id, thread_id = provider.create_draft(email)
    except (MailError, OSError) as e:
        with transaction(conn):
            conn.execute("UPDATE messages SET send_error=?, updated_at=? WHERE id=?",
                         (str(e)[:500], utcnow(), message_id))
            log_interaction(conn, settings, actor, company_id=m["company_id"], channel="system",
                            direction="internal", body=f"Gmail draft creation failed: {e}", message_id=message_id,
                            in_transaction=True)
            audit.log(conn, "message.gmail_draft_failed", actor_user_id=actor.id, environment=settings.app_env,
                      entity_type="message", entity_id=message_id, details={"error": str(e)[:300]})
        raise MessageError(f"Could not create Gmail draft: {e}") from None

    now = utcnow()
    with transaction(conn):
        conn.execute("UPDATE messages SET gmail_draft_id=?, gmail_owner_user_id=?, rfc822_message_id=?,"
                     " thread_id=?, send_error=NULL, updated_at=? WHERE id=?",
                     (draft_id, actor.id, rfc822_id, thread_id, now, message_id))
        audit.log(conn, "message.gmail_draft_created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id,
                  details={"draft_id": draft_id, "to": to, "mode": settings.outbound_mode})
    return draft_id


# --------------------------------------------------------------------------- Gmail draft on approval

def mailbox_problem(conn: sqlite3.Connection, user_id: int | None, *,
                    check_token: bool = True) -> str | None:
    """Why approved emails cannot be placed in this user's Gmail Drafts, or None
    if they can. Used after an approval and on Settings → Language owners."""
    if user_id is None:
        return "Nobody is assigned, so there is no seller mailbox to put the email in."
    row = conn.execute("SELECT full_name, email, role_code, is_active FROM users WHERE id=?",
                       (user_id,)).fetchone()
    if not row:
        return "That user no longer exists."
    if not row["is_active"]:
        return f"{row['full_name']} is deactivated."
    if Perm.MESSAGES_SEND not in role_permissions(row["role_code"]):
        return (f"{row['full_name']} has the role '{row['role_code']}', which cannot hold Gmail drafts. "
                "Give them the sales manager or sales agent role (Users page), or pick another owner.")
    if check_token:
        from .mail import gmail_token_path
        if not gmail_token_path(user_id).exists():
            return (f"{row['full_name']} has not connected Gmail on this computer. In the terminal: "
                    f"python -m app.cli gmail-connect (sign in as {row['email']}).")
    return None


def auto_gmail_draft(conn: sqlite3.Connection, settings: Settings, approver: CurrentUser,
                     message_id: int, provider_for) -> dict:
    """Right after an approval: place the email in the Gmail Drafts of the seller the
    company is assigned to, exactly as if that seller had pressed "Create Gmail draft"
    (their mailbox, their name and signature, banners, test-mode address).

    Never raises and never undoes the approval. `provider_for(user_id)` returns that
    seller's MailProvider. Returns {"status": created|skipped|failed|not_needed,
    "message": str, "draft_id": str | None}."""
    from .auth import _load_user
    m = get(conn, message_id)
    if m["channel"] != "email" or m["status"] != "approved":
        return {"status": "not_needed", "message": "", "draft_id": None}
    if m["gmail_draft_id"]:
        return {"status": "not_needed", "message": "A Gmail draft already exists.",
                "draft_id": m["gmail_draft_id"]}
    seller_id = conn.execute("SELECT assigned_user_id FROM companies WHERE id=?",
                             (m["company_id"],)).fetchone()["assigned_user_id"]
    seller_row = conn.execute("SELECT full_name FROM users WHERE id=?", (seller_id,)).fetchone() \
        if seller_id else None
    seller_name = seller_row["full_name"] if seller_row else "the seller"

    def _not_created(status: str, reason: str) -> dict:
        text = f"Gmail draft not created: {reason}"
        with transaction(conn):
            conn.execute("UPDATE messages SET send_error=?, updated_at=? WHERE id=?",
                         (text[:500], utcnow(), message_id))
            audit.log(conn, "message.gmail_draft_auto_skipped", actor_user_id=approver.id,
                      environment=settings.app_env, entity_type="message", entity_id=message_id,
                      details={"seller_user_id": seller_id, "status": status, "reason": reason[:300]})
        return {"status": status, "message": text, "draft_id": None}

    problem = mailbox_problem(conn, seller_id, check_token=False)
    if problem:
        return _not_created("skipped", problem)
    try:
        provider = provider_for(seller_id)
    except Exception as e:  # MailError (not connected, expired) or a network/auth error: approval stands
        return _not_created("skipped", f"{seller_name}'s Gmail is not ready: {e}")
    seller = _load_user(conn, seller_id)
    try:
        draft_id = create_gmail_draft(conn, settings, seller, message_id, provider)
    except Exception as e:  # stop switch, changed content, Gmail refused ...: approval stands
        # create_gmail_draft has already recorded a Gmail failure on the message.
        return _not_created("failed", str(e))
    with transaction(conn):
        audit.log(conn, "message.gmail_draft_auto", actor_user_id=approver.id,
                  environment=settings.app_env, entity_type="message", entity_id=message_id,
                  details={"seller_user_id": seller_id, "draft_id": draft_id})
    return {"status": "created", "draft_id": draft_id,
            "message": f"Placed in {seller_name}'s Gmail Drafts"
                       + (" (addressed to the test address)." if settings.outbound_mode == "test" else ".")}


def approve_and_place_draft(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                            message_id: int, comment: str = "", *, provider_for) -> dict:
    """Approve (raises if not allowed), then, if AUTO_GMAIL_DRAFT_ON_APPROVE is on,
    place the email in the assigned seller's Gmail Drafts. The approval stands
    even when the draft cannot be created; the result says why."""
    approve(conn, settings, actor, message_id, comment)
    if not settings.auto_gmail_draft_on_approve:
        return {"status": "not_needed", "message": "", "draft_id": None}
    return auto_gmail_draft(conn, settings, actor, message_id, provider_for)


# --------------------------------------------------------------------------- live sending

def _seller_id(conn: sqlite3.Connection, m) -> int | None:
    row = conn.execute("SELECT assigned_user_id FROM companies WHERE id=?", (m["company_id"],)).fetchone()
    return row["assigned_user_id"] if row else None


def _sending_refusal(conn: sqlite3.Connection, settings: Settings, m) -> str | None:
    """Why the app may not send this email from its seller's mailbox right now (None = it may).
    Everything except the approval itself, so "Approve and send" can refuse before approving."""
    if m["channel"] != "email":
        return "Only emails can be sent from the app."
    if m["gmail_draft_id"]:
        return ("This email is already in Gmail Drafts. Send it from Gmail, so it cannot go out twice.")
    seller_id = _seller_id(conn, m)
    problem = mailbox_problem(conn, seller_id, check_token=False)
    if problem:
        return problem
    if sent_today(conn, seller_id) >= settings.daily_email_limit:
        name = conn.execute("SELECT full_name FROM users WHERE id=?", (seller_id,)).fetchone()["full_name"]
        return (f"{name}'s mailbox has reached today's limit of {settings.daily_email_limit} emails "
                "(DAILY_EMAIL_LIMIT). Approve it to Gmail Drafts instead, or send it tomorrow.")
    return None


def delivery_preview(conn: sqlite3.Connection, settings: Settings, message_id: int) -> dict:
    """Who an email would go to and from which mailbox, for the confirm box before sending.
    {"to", "seller", "mailbox", "problem"}; problem is None when it can be sent now."""
    m = get(conn, message_id)
    seller_id = _seller_id(conn, m)
    row = conn.execute("SELECT full_name, email FROM users WHERE id=?", (seller_id,)).fetchone() \
        if seller_id else None
    contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone() \
        if m["contact_id"] else None
    try:
        to = _addressing(settings, m, contact)[0]
    except MessageError as e:
        return {"to": None, "seller": row["full_name"] if row else None,
                "mailbox": row["email"] if row else None, "problem": str(e)}
    return {"to": to, "seller": row["full_name"] if row else None, "mailbox": row["email"] if row else None,
            "problem": _sending_refusal(conn, settings, m)}


def send_from_app(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, message_id: int,
                  provider_for) -> dict:
    """Send an approved email now, from the mailbox of the seller the company is
    assigned to (Amira's Ocean Air Gmail), exactly as its Gmail draft would have
    looked. Owner only, never while outreach is stopped, at most DAILY_EMAIL_LIMIT
    a day per mailbox.

    Raises (MessageError, PermissionDenied, OutreachPaused) when it
    refuses before anything reaches Gmail. If Gmail refuses, the message becomes
    'failed' (the approval stands, it can be retried) and MessageError is raised.
    Returns {"status": "sent", "message", "external_id"}."""
    from .auth import _load_user
    actor.require(Perm.MESSAGES_SEND_DIRECT)
    outreach_control.require_running(conn)
    m = get(conn, message_id)
    refusal = _sending_refusal(conn, settings, m)
    if refusal:
        raise MessageError(refusal)
    seller = _load_user(conn, _seller_id(conn, m))
    try:
        provider = provider_for(seller.id)
    except Exception as e:  # not connected, expired, network: nothing was sent
        raise MessageError(f"{seller.full_name}'s Gmail is not ready: {e}") from None
    if (getattr(provider, "address", "") or "").lower() != seller.email.lower():
        raise MessageError(f"The Gmail connected for {seller.full_name} is {provider.address}, not "
                           f"{seller.email}. Reconnect it: python -m app.cli gmail-connect")
    with transaction(conn):
        m = get(conn, message_id)
        refusal = _sending_refusal(conn, settings, m) or _ready_to_execute(conn, settings, seller, m)
        if refusal:
            raise MessageError(refusal)
        email = _compose(conn, settings, seller, m)
        before = m["status"]
        conn.execute("UPDATE messages SET status='sending', updated_at=? WHERE id=?", (utcnow(), message_id))
    try:
        external_id, thread_id = provider.send(email)
    except (MailError, OSError) as e:
        with transaction(conn):
            conn.execute("UPDATE messages SET status='failed', send_error=?, updated_at=? WHERE id=?",
                         (f"Sending failed: {e}"[:500], utcnow(), message_id))
            log_interaction(conn, settings, actor, company_id=m["company_id"], channel="system",
                            direction="internal", body=f"Sending from {provider.address} failed: {e}",
                            message_id=message_id, in_transaction=True)
            audit.log(conn, "message.send_failed", actor_user_id=actor.id, environment=settings.app_env,
                      entity_type="message", entity_id=message_id,
                      details={"from": provider.address, "error": str(e)[:300], "was": before})
        raise MessageError(f"Sending failed, nothing was sent: {e}") from None
    except Exception:
        # Anything unexpected: put the message back as it was, so it can be retried.
        with transaction(conn):
            conn.execute("UPDATE messages SET status=?, updated_at=? WHERE id=? AND status='sending'",
                         (before, utcnow(), message_id))
        raise

    now = utcnow()
    with transaction(conn):
        conn.execute("UPDATE messages SET status='sent', sent_by=?, sent_at=?, sent_to=?, sent_from=?,"
                     " external_id=?, thread_id=?, rfc822_message_id=?, send_error=NULL, updated_at=?"
                     " WHERE id=?",
                     (seller.id, now, email.to, provider.address, external_id, thread_id,
                      email.rfc822_message_id, now, message_id))
        _event(conn, message_id, "executed", actor, m["version"], m["approved_hash"],
               comment=f"Sent by the app from {provider.address} to {email.to}.")
        log_interaction(conn, settings, actor, company_id=m["company_id"], channel="email",
                        direction="outbound", subject=email.subject, body=m["body"],
                        contact_id=m["contact_id"], message_id=message_id, language=m["language_code"],
                        external_id=external_id, thread_id=thread_id, from_address=provider.address,
                        meta={"to": email.to, "mode": settings.outbound_mode, "sent_by_app": True},
                        in_transaction=True)
        if m["kind"] == "first_contact":
            schedule_follow_ups(conn, settings, message_id, now)
        if m["follow_up_of"]:
            conn.execute("UPDATE follow_ups SET status='done' WHERE draft_message_id=?", (message_id,))
        conn.execute("UPDATE companies SET status='contacted', updated_at=? WHERE id=? AND status IN"
                     " ('new','researching','qualified')", (now, m["company_id"]))
        _after_send(conn, m)
        audit.log(conn, "message.sent_from_app", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id,
                  details={"to": email.to, "from": provider.address, "seller_user_id": seller.id,
                           "mode": settings.outbound_mode, "gmail_message_id": external_id})
    return {"status": "sent", "external_id": external_id,
            "message": f"Sent to {email.to} from {provider.address}."}


def approve_and_send(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, message_id: int,
                     comment: str = "", *, provider_for) -> dict:
    """The owner's "Approve and send". Refuses, without approving, when the email could not
    be sent anyway (outreach stopped, no seller mailbox, daily limit).
    Otherwise approves, then sends from the seller's mailbox. If Gmail then refuses, the approval
    stands: {"status": "failed", ...}; retry from the Outbox or put it in Gmail Drafts."""
    actor.require(Perm.MESSAGES_SEND_DIRECT)
    outreach_control.require_running(conn)
    m = get(conn, message_id)
    refusal = _sending_refusal(conn, settings, m)
    if refusal:
        raise MessageError(refusal)
    approve(conn, settings, actor, message_id, comment)
    try:
        return send_from_app(conn, settings, actor, message_id, provider_for)
    except (MessageError, PermissionDenied, ValueError) as e:
        return {"status": "failed", "external_id": None, "message": f"Approved, but not sent: {e}"}


def approve_all(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, *, send: bool,
                provider_for, comment: str = "", sleep=time.sleep, progress=None) -> dict:
    """Every message in the Approval centre that this user may approve, oldest first.

    send=False ("Approve all → Gmail Drafts"): approve each one; emails then go to their
    seller's Gmail Drafts, exactly as with "Approve". WhatsApp and LinkedIn are approved.
    send=True ("Approve all and send", owner only): approve and send each email at once
    from its seller's mailbox, waiting SEND_GAP_SECONDS between two sends. Anything that
    cannot be sent (not an email, daily limit reached, ...) is left waiting, unapproved.

    Never stops on one bad message. Returns {"approved", "drafted", "sent": [ids],
    "skipped": [{"id", "company", "reason"}]}; progress(done, total, text) is called as it goes."""
    if send:
        actor.require(Perm.MESSAGES_SEND_DIRECT)
    queue = [q for q in approval_queue(conn, actor) if q["can_approve"]]
    out: dict = {"approved": [], "drafted": [], "sent": [], "skipped": []}
    limit_hit = None
    for i, q in enumerate(queue, start=1):
        if progress:
            progress(i - 1, len(queue), f"#{q['id']} {q['company']}")
        skip = (lambda reason: out["skipped"].append({"id": q["id"], "company": q["company"], "reason": reason}))
        if send and q["channel"] != "email":
            skip("not an email: approve it on its own and send it by hand")
            continue
        if limit_hit:
            skip(limit_hit)
            continue
        try:
            if send:
                refusal = _sending_refusal(conn, settings, get(conn, q["id"]))
                if refusal:              # checked before waiting: no pause for an email that cannot go
                    raise MessageError(refusal)
                if out["sent"]:
                    sleep(settings.send_gap_seconds)
                r = approve_and_send(conn, settings, actor, q["id"], comment, provider_for=provider_for)
            else:
                r = approve_and_place_draft(conn, settings, actor, q["id"], comment, provider_for=provider_for)
        except (MessageError, PermissionDenied, ValueError) as e:
            if "today's limit" in str(e):
                limit_hit = str(e)
            skip(str(e))
            continue
        out["approved"].append(q["id"])
        if r["status"] == "sent":
            out["sent"].append(q["id"])
        elif r["status"] == "created":
            out["drafted"].append(q["id"])
        elif r["status"] in ("failed", "skipped"):
            skip(r["message"])
    if progress:
        progress(len(queue), len(queue), "done")
    return out


def confirm_gmail_sent(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       message_id: int, provider: MailProvider) -> bool:
    """Reconcile a draft after its owner sends it manually in Gmail."""
    actor.require(Perm.MESSAGES_SEND)
    m = get(conn, message_id)
    if m["status"] != "approved" or not m["gmail_draft_id"] or not m["rfc822_message_id"]:
        raise MessageError("Create the Gmail draft first.")
    if m["gmail_owner_user_id"] != actor.id:
        raise PermissionDenied("Only the user who created this Gmail draft can sync it.")
    sent = provider.find_sent_by_message_id(m["rfc822_message_id"])
    if sent is None:
        return False
    now = sent.sent_at or utcnow()
    with transaction(conn):
        conn.execute("UPDATE messages SET status='sent', sent_by=?, sent_at=?, sent_to=?, sent_from=?,"
                     " external_id=?, thread_id=?, send_error=NULL, updated_at=? WHERE id=?",
                     (actor.id, now, sent.to_address, sent.from_address, sent.external_id,
                      sent.thread_id, utcnow(), message_id))
        _event(conn, message_id, "executed", actor, m["version"], m["approved_hash"],
               comment="User confirmed by matching the Gmail Sent copy.")
        log_interaction(conn, settings, actor, company_id=m["company_id"], channel="email",
                        direction="outbound", subject=sent.subject or m["subject"],
                        body=sent.body or m["body"], contact_id=m["contact_id"],
                        message_id=message_id, language=m["language_code"],
                        external_id=sent.external_id, thread_id=sent.thread_id,
                        from_address=sent.from_address,
                        meta={"to": sent.to_address, "mode": settings.outbound_mode,
                              "sent_manually_from_gmail": True}, in_transaction=True)
        if m["kind"] == "first_contact":
            schedule_follow_ups(conn, settings, message_id, now)
        if m["follow_up_of"]:
            conn.execute("UPDATE follow_ups SET status='done' WHERE draft_message_id=?", (message_id,))
        conn.execute("UPDATE companies SET status='contacted', updated_at=? WHERE id=? AND status IN"
                     " ('new','researching','qualified')", (now, m["company_id"]))
        _after_send(conn, m)
        audit.log(conn, "message.sent_from_gmail", actor_user_id=actor.id,
                  environment=settings.app_env, entity_type="message", entity_id=message_id,
                  details={"to": sent.to_address, "gmail_message_id": sent.external_id})
    return True


def gmail_draft_url(draft_id: str) -> str:
    return f"https://mail.google.com/mail/u/0/#drafts/{draft_id}"


def execute_email(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                  message_id: int, provider: MailProvider) -> str:
    """Test-only in-memory sender retained for the existing service-level tests."""
    if settings.app_env != "test" or not isinstance(provider, FakeMailProvider):
        raise MessageError("Live email is no longer sent by Ocean Air. Create a Gmail draft instead.")
    actor.require(Perm.MESSAGES_SEND)
    outreach_control.require_running(conn)
    with transaction(conn):
        m = get(conn, message_id)
        if m["channel"] != "email":
            raise MessageError("Only email messages can be sent by this test helper.")
        refusal = _ready_to_execute(conn, settings, actor, m)
        if refusal:
            raise MessageError(refusal)
        if sent_today(conn, actor.id) >= settings.daily_email_limit:
            raise MessageError(f"Daily limit of {settings.daily_email_limit} emails reached.")
        contact = conn.execute("SELECT * FROM contacts WHERE id=?", (m["contact_id"],)).fetchone()
        real_to = contact["email"]
        if settings.outbound_mode == "test":
            if not settings.test_email_address:
                raise MessageError("Test mode: set TEST_EMAIL_ADDRESS in .env first.")
            to, subject = settings.test_email_address, f"[TEST → {real_to}] {m['subject']}"
        else:
            to, subject = real_to, m["subject"]
        assets = conn.execute("SELECT a.* FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
                              " WHERE ma.message_id=? ORDER BY a.id", (message_id,)).fetchall()
        thread = m["thread_id"]
        if not thread and m["follow_up_of"]:
            thread = get(conn, m["follow_up_of"])["thread_id"]
        conn.execute("UPDATE messages SET status='sending', updated_at=? WHERE id=?", (utcnow(), message_id))
    cids = [(f"asset{a['id']}@oceanair", a["alt_text"] or a["title"]) for a in assets]
    text, html_doc = render_email(body=m["body"], signature_lines=_signature(conn, actor),
                                  opt_out=lang.opt_out_line(m["language_code"]), asset_cids=cids,
                                  website=settings.company_website)
    email = OutgoingEmail(to=to, subject=subject, text=text, html=html_doc,
                          from_name=f"{actor.full_name} · OceanAir Travels",
                          inline_images=[(cid, banners.for_message(conn, m, a, enabled=settings.banner_company_name))
                                         for (cid, _), a in zip(cids, assets)],
                          thread_id=thread)
    try:
        external_id, thread_id = provider.send(email)
    except (MailError, OSError) as e:
        with transaction(conn):
            conn.execute("UPDATE messages SET status='failed', send_error=?, updated_at=? WHERE id=?",
                         (str(e)[:500], utcnow(), message_id))
        raise MessageError(f"Sending failed: {e}") from None
    now = utcnow()
    with transaction(conn):
        conn.execute("UPDATE messages SET status='sent', sent_by=?, sent_at=?, sent_to=?, sent_from=?,"
                     " external_id=?, thread_id=?, send_error=NULL, updated_at=? WHERE id=?",
                     (actor.id, now, to, provider.address, external_id, thread_id, now, message_id))
        log_interaction(conn, settings, actor, company_id=m["company_id"], channel="email",
                        direction="outbound", subject=subject, body=m["body"],
                        contact_id=m["contact_id"], message_id=message_id,
                        language=m["language_code"], external_id=external_id, thread_id=thread_id,
                        from_address=provider.address, meta={"to": to, "mode": "test"},
                        in_transaction=True)
        if m["kind"] == "first_contact":
            schedule_follow_ups(conn, settings, message_id, now)
        if m["follow_up_of"]:
            conn.execute("UPDATE follow_ups SET status='done' WHERE draft_message_id=?", (message_id,))
        conn.execute("UPDATE companies SET status='contacted', updated_at=? WHERE id=? AND status IN"
                     " ('new','researching','qualified')", (now, m["company_id"]))
        _after_send(conn, m)
    return external_id


def whatsapp_link(conn: sqlite3.Connection, message_id: int) -> str:
    outreach_control.require_running(conn)
    m = get(conn, message_id)
    c = conn.execute("SELECT phone_e164 FROM contacts WHERE id=?", (m["contact_id"],)).fetchone()
    if m["channel"] != "whatsapp" or not c or not c["phone_e164"]:
        raise MessageError("Not a WhatsApp message with a phone number.")
    return f"https://wa.me/{c['phone_e164'].lstrip('+')}?text={urlquote(m['body'])}"


def mark_sent_manually(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                       message_id: int, note: str = "") -> None:
    """Record that a person sent an approved WhatsApp or LinkedIn message themselves."""
    actor.require(Perm.MESSAGES_SEND)
    with transaction(conn):
        m = get(conn, message_id)
        if m["channel"] == "email":
            raise MessageError("Emails are sent by the system, not marked manually.")
        refusal = _ready_to_execute(conn, settings, actor, m)
        if refusal:
            raise MessageError(refusal)
        now = utcnow()
        conn.execute("UPDATE messages SET status='sent', sent_by=?, sent_at=?, updated_at=? WHERE id=?",
                     (actor.id, now, now, message_id))
        _event(conn, message_id, "executed", actor, m["version"], m["approved_hash"],
               comment=f"sent manually via {m['channel']}. {note}".strip())
        log_interaction(conn, settings, actor, company_id=m["company_id"], channel=m["channel"],
                        direction="outbound", body=m["body"], contact_id=m["contact_id"],
                        message_id=message_id, language=m["language_code"],
                        meta={"manual": True, "note": note}, in_transaction=True)
        if m["kind"] == "first_contact":
            schedule_follow_ups(conn, settings, message_id, now)
        conn.execute("UPDATE companies SET status='contacted', updated_at=? WHERE id=? AND status IN"
                     " ('new','researching','qualified')", (now, m["company_id"]))
        _after_send(conn, m)
        audit.log(conn, "message.sent_manually", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="message", entity_id=message_id, details={"channel": m["channel"]})


# --------------------------------------------------------------------------- queues for the UI

def approval_queue(conn: sqlite3.Connection, actor: CurrentUser) -> list[dict]:
    rows = conn.execute(
        "SELECT m.*, c.name AS company, u.full_name AS author FROM messages m JOIN companies c"
        " ON c.id=m.company_id LEFT JOIN users u ON u.id=m.created_by WHERE m.status='submitted'"
        " ORDER BY m.submitted_at").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["can_approve"] = message_approval_refusal(conn, actor, r) is None
        d["why_not"] = message_approval_refusal(conn, actor, r)
        out.append(d)
    return out


def list_messages(conn: sqlite3.Connection, actor: CurrentUser, *, status: str | None = None,
                  company_id: int | None = None) -> list[sqlite3.Row]:
    actor.require(Perm.LEADS_VIEW)
    sql = ("SELECT m.id, c.name AS company, m.channel, m.kind, m.language_code AS lang, m.subject,"
           " m.status, m.version, u.full_name AS author, m.updated_at, m.sent_at FROM messages m"
           " JOIN companies c ON c.id=m.company_id LEFT JOIN users u ON u.id=m.created_by WHERE 1=1")
    args: list = []
    if actor.role_code == "sales_agent":
        sql += " AND c.assigned_user_id=?"
        args.append(actor.id)
    if status:
        sql += " AND m.status=?"
        args.append(status)
    if company_id:
        sql += " AND m.company_id=?"
        args.append(company_id)
    return conn.execute(sql + " ORDER BY m.updated_at DESC", args).fetchall()
