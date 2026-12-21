"""Going live (2026-12-20): two one-off clean-ups of work done during testing.

  * reset_test_drafts: emails approved during testing were placed in Gmail Drafts
    addressed to TEST_EMAIL_ADDRESS ("[TEST → ...]"). Unlink those drafts so the
    app can make the real one, or send it. The [TEST] drafts themselves stay in
    Gmail: delete them there by hand, and never send them (they are addressed to
    the System Owner). Refused while test mode is still on.
  * add_default_banners: a banner is picked when an email is written, so emails
    written before the banners were approved have none. Give each unsent
    first-contact email the banner a new draft in its language gets (the
    language's master header for Spanish and Italian). Changing an approved or
    submitted email withdraws its approval and puts it back in the Approval
    centre, so nothing goes out unreviewed.

  * fix_qatar_mentions: OceanAir offers only desert safaris in Qatar. Drafts written
    before that rule list Qatar among its destinations; take it out of those lists
    (exact sentences, so nothing else in the email changes). Anything that still
    mentions Qatar afterwards is listed for a person to check.

  * replace_gmail_drafts (2026-12-20, new banners): approved emails already waiting in
    a seller's Gmail Drafts carry the banners of the day they were placed there. Swap each
    for a new draft built from today's approved banners (Doha out of the headers, the
    partner's name on each banner). A draft already sent from Gmail is left alone. The
    email's text and its approval do not change.

All are owner only, recorded in the audit log, and safe to run twice.
"""
from __future__ import annotations

import json
import sqlite3

from . import audit, messages
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .drafting import suggest_assets
from .leads import get_company
from .rbac import Perm

# Qatar in a list of destinations -> the same list without it (texts of the drafts of 2026-12-01).
QATAR_FIXES = (
    ("Croacia, Catar y Omán", "Croacia y Omán"),
    ("in Oman, Qatar, Marocco e Croazia", "in Oman, Marocco e Croazia"),
    ("in aree come il Qatar,", "in Marocco e negli Emirati Arabi Uniti,"),
    ("Oman, Qatar, Croazia e Marocco", "Oman, Croazia e Marocco"),
    ("la Croazia, il Qatar e l'Oman", "la Croazia e l'Oman"),
    ("Croazia, Qatar e Oman", "Croazia e Oman"),
    ("Oman, Qatar, Egitto", "Oman, Egitto"),
)

# Statuses that may still reach a prospect.
UNSENT = ("draft", "changes_requested", "submitted", "approved", "failed")
BACK_TO_APPROVAL = ("submitted", "approved", "failed")


def _draft_mode(conn: sqlite3.Connection, message_id: int, draft_id: str) -> str | None:
    """The outbound mode a Gmail draft was created in, from the audit log (None = unknown)."""
    for r in conn.execute("SELECT details_json FROM audit_log WHERE action='message.gmail_draft_created'"
                          " AND entity_type='message' AND entity_id=? ORDER BY id DESC", (str(message_id),)):
        details = json.loads(r["details_json"] or "{}")
        if details.get("draft_id") == draft_id:
            return details.get("mode")
    return None


def reset_test_drafts(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser) -> list[dict]:
    """Unlink every [TEST] Gmail draft from its approved, unsent email.
    Returns [{"id", "company", "mailbox"}]: delete those drafts in that Gmail mailbox."""
    actor.require(Perm.SETTINGS_MANAGE)
    if settings.outbound_mode == "test":
        raise ValueError("Test mode is still on (OUTBOUND_MODE=test), so a new draft would be a [TEST] draft "
                         "again. Set OUTBOUND_MODE=live and APP_ENV=prod in .env, restart, then run this.")
    rows = conn.execute(
        "SELECT m.id, m.kind, m.gmail_draft_id, c.name AS company, u.email AS mailbox FROM messages m"
        " JOIN companies c ON c.id=m.company_id LEFT JOIN users u ON u.id=m.gmail_owner_user_id"
        " WHERE m.channel='email' AND m.gmail_draft_id IS NOT NULL AND m.status IN ('approved','failed')"
        " ORDER BY m.id").fetchall()
    out = []
    with transaction(conn):
        for r in rows:
            if _draft_mode(conn, r["id"], r["gmail_draft_id"]) != "test":
                continue
            # A first contact's thread was started by the [TEST] draft: the real email starts its own.
            conn.execute("UPDATE messages SET gmail_draft_id=NULL, gmail_owner_user_id=NULL,"
                         " rfc822_message_id=NULL, send_error=NULL, updated_at=?,"
                         " thread_id=CASE WHEN kind='first_contact' THEN NULL ELSE thread_id END WHERE id=?",
                         (utcnow(), r["id"]))
            audit.log(conn, "message.test_draft_unlinked", actor_user_id=actor.id, environment=settings.app_env,
                      entity_type="message", entity_id=r["id"],
                      details={"draft_id": r["gmail_draft_id"], "mailbox": r["mailbox"]})
            out.append({"id": r["id"], "company": r["company"], "mailbox": r["mailbox"] or "?"})
    return out


def add_default_banners(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser) -> dict:
    """Give unsent first-contact emails without a banner the banner a new draft would get.
    Returns {"added": [{"id", "company", "banner", "back_to_approval"}],
             "skipped": [{"id", "company", "reason"}]}."""
    actor.require(Perm.SETTINGS_MANAGE)
    rows = conn.execute(
        "SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
        " WHERE m.channel='email' AND m.kind='first_contact' AND m.status IN (%s)"
        " AND NOT EXISTS (SELECT 1 FROM message_assets ma WHERE ma.message_id=m.id) ORDER BY m.id"
        % ",".join("?" * len(UNSENT)), UNSENT).fetchall()
    added, skipped = [], []
    for m in rows:
        if m["gmail_draft_id"]:
            skipped.append({"id": m["id"], "company": m["company"],
                            "reason": "already in Gmail Drafts (run the [TEST] draft reset first)"})
            continue
        company = get_company(conn, actor, m["company_id"])
        banner = suggest_assets(conn, company, m["language_code"])
        if not banner:
            skipped.append({"id": m["id"], "company": m["company"],
                            "reason": f"no approved banner for language '{m['language_code']}'"})
            continue
        messages.edit(conn, settings, actor, m["id"], subject=m["subject"], body=m["body"], asset_ids=banner)
        back = m["status"] in BACK_TO_APPROVAL
        if back:
            try:
                messages.submit(conn, settings, actor, m["id"])
            except ValueError as e:   # failing checks: it stays a draft, with the reason
                back = False
                skipped.append({"id": m["id"], "company": m["company"],
                                "reason": f"banner added, but it stays a draft: {e}"})
        title = conn.execute("SELECT title FROM creative_assets WHERE id=?", (banner[0],)).fetchone()["title"]
        added.append({"id": m["id"], "company": m["company"], "banner": title, "back_to_approval": back})
    if added:
        with transaction(conn):
            audit.log(conn, "message.default_banners_added", actor_user_id=actor.id,
                      environment=settings.app_env, details={"messages": [a["id"] for a in added]})
    return {"added": added, "skipped": skipped}


def fix_qatar_mentions(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser) -> dict:
    """Take Qatar out of the destination lists of unsent messages (QATAR_FIXES).
    Returns {"fixed": [{"id", "company"}], "check": [{"id", "company", "reason"}]}: "check"
    lists what still mentions Qatar, or could not be changed, for a person to read."""
    actor.require(Perm.SETTINGS_MANAGE)
    rows = conn.execute(
        "SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
        " WHERE m.status IN (%s) ORDER BY m.id" % ",".join("?" * len(UNSENT)), UNSENT).fetchall()
    fixed, check = [], []
    for m in rows:
        text = f"{m['subject'] or ''}\n{m['body']}"
        if not messages.QATAR_RE.search(text):
            continue
        body = m["body"]
        for old, new in QATAR_FIXES:
            body = body.replace(old, new)
        if body == m["body"]:
            check.append({"id": m["id"], "company": m["company"],
                          "reason": "mentions Qatar: check it offers only the Doha desert safari"})
            continue
        if m["gmail_draft_id"]:
            check.append({"id": m["id"], "company": m["company"],
                          "reason": "lists Qatar, but is already in Gmail Drafts: fix it there or cancel it"})
            continue
        messages.edit(conn, settings, actor, m["id"], subject=m["subject"], body=body)
        if m["status"] in BACK_TO_APPROVAL:
            try:
                messages.submit(conn, settings, actor, m["id"])
            except ValueError as e:
                check.append({"id": m["id"], "company": m["company"], "reason": f"fixed, stays a draft: {e}"})
        fixed.append({"id": m["id"], "company": m["company"]})
        if messages.QATAR_RE.search(f"{m['subject'] or ''}\n{body}"):
            check.append({"id": m["id"], "company": m["company"],
                          "reason": "still mentions Qatar: check it offers only the Doha desert safari"})
    if fixed:
        with transaction(conn):
            audit.log(conn, "message.qatar_removed", actor_user_id=actor.id, environment=settings.app_env,
                      details={"messages": [f["id"] for f in fixed]})
    return {"fixed": fixed, "check": check}


def replace_gmail_drafts(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, provider_for) -> dict:
    """Swap the real (not [TEST]) Gmail drafts of approved, unsent emails for new drafts with
    today's banners. `provider_for(user_id)` returns a seller's MailProvider.

    Per email, in this order, so nothing is lost or sent twice:
      1. the banners must be approved (else skipped: approve them on Creative assets);
      2. a draft already sent from Gmail is left alone (Check inbox records it);
      3. the old draft is deleted in the seller's Gmail, then the new one is placed there.
    Returns {"replaced": [{"id", "company", "mailbox"}], "skipped": [{"id", "company", "reason"}]}."""
    actor.require(Perm.SETTINGS_MANAGE)
    if settings.outbound_mode == "test":
        raise ValueError("Test mode is on (OUTBOUND_MODE=test): new drafts would be [TEST] drafts. "
                         "Set OUTBOUND_MODE=live, restart, then run this.")
    rows = conn.execute(
        "SELECT m.id, m.kind, m.gmail_draft_id, m.gmail_owner_user_id, m.rfc822_message_id, c.name AS company,"
        " u.email AS mailbox FROM messages m JOIN companies c ON c.id=m.company_id"
        " LEFT JOIN users u ON u.id=m.gmail_owner_user_id"
        " WHERE m.channel='email' AND m.status='approved' AND m.gmail_draft_id IS NOT NULL ORDER BY m.id").fetchall()
    out: dict = {"replaced": [], "skipped": []}
    for r in rows:
        skip = (lambda reason: out["skipped"].append({"id": r["id"], "company": r["company"], "reason": reason}))
        if _draft_mode(conn, r["id"], r["gmail_draft_id"]) == "test":
            skip("a [TEST] draft: run the go-live clean-up instead")
            continue
        waiting = [a["title"] for a in conn.execute(
            "SELECT a.title FROM creative_assets a JOIN message_assets ma ON ma.asset_id=a.id"
            " WHERE ma.message_id=? AND a.status!='approved'", (r["id"],))]
        if waiting:
            skip("banner waiting for approval: " + ", ".join(waiting) + " (Creative assets page)")
            continue
        try:
            provider = provider_for(r["gmail_owner_user_id"])
            sent = r["rfc822_message_id"] and provider.find_sent_by_message_id(r["rfc822_message_id"])
            if sent:
                skip("already sent from Gmail: press Check inbox to record it")
                continue
            if not provider.delete_draft(r["gmail_draft_id"]) and r["rfc822_message_id"] \
                    and provider.find_sent_by_message_id(r["rfc822_message_id"]):
                skip("sent from Gmail a moment ago: press Check inbox to record it")
                continue
        except Exception as e:  # noqa: BLE001 - MailError, not connected, expired, network
            skip(f"{r['mailbox'] or 'the seller'}'s Gmail: {str(e)[:200]} (the old draft is untouched)")
            continue
        with transaction(conn):
            conn.execute("UPDATE messages SET gmail_draft_id=NULL, gmail_owner_user_id=NULL,"
                         " rfc822_message_id=NULL, send_error=NULL, updated_at=?,"
                         " thread_id=CASE WHEN kind='first_contact' THEN NULL ELSE thread_id END WHERE id=?",
                         (utcnow(), r["id"]))
            audit.log(conn, "message.gmail_draft_deleted_for_new_banners", actor_user_id=actor.id,
                      environment=settings.app_env, entity_type="message", entity_id=r["id"],
                      details={"draft_id": r["gmail_draft_id"], "mailbox": r["mailbox"]})
        placed = messages.auto_gmail_draft(conn, settings, actor, r["id"], provider_for)
        if placed["status"] == "created":
            out["replaced"].append({"id": r["id"], "company": r["company"], "mailbox": r["mailbox"] or "?"})
        else:
            skip("old draft deleted, new one not placed: " + placed["message"]
                 + " (open the email in Outbox and press Create Gmail draft)")
    return out
