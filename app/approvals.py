"""Who may approve what. Pure functions: easy to read, easy to test.

Messages (owner decision 2026-12-01):
  * The System Owner (messages.approve) approves any outbound message.
    A VP has the same permission.
  * A sales manager (messages.approve_first_contact, i.e. Amira) may approve
    a message only if ALL of these hold:
      - it is a first-contact EMAIL,
      - in a language assigned to her (language_owners: Spanish),
      - it contains no prices, discounts, rates or other commercial terms,
      - it is not linked to a quotation.
  * Nobody else approves. The AI never approves anything.
  * A first email and its one follow-up are approved together (owner decision 2026-12-22): the
    approver reads both texts, and the app sends the second by itself (app/followups.py).

Quotations: anything with prices needs quotes.approve (owner, VP).
Discounts: see app/pricing.py.
Every approval is tied to a content hash; any later edit invalidates it.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3

from .auth import CurrentUser
from .rbac import Perm


def content_hash(*parts) -> str:
    blob = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()


def message_hash(conn: sqlite3.Connection, msg: sqlite3.Row | dict) -> str:
    assets = [r[0] for r in conn.execute(
        "SELECT asset_id FROM message_assets WHERE message_id=? ORDER BY asset_id", (msg["id"],))]
    # The follow-up is approved with its first email. Without one the hash is what it always was.
    follow_up = [msg["follow_up_body"]] if msg["follow_up_body"] else []
    return content_hash(msg["channel"], msg["language_code"], msg["contact_id"], msg["subject"] or "",
                        msg["body"], assets, msg["quote_id"], *follow_up)


def owned_languages(conn: sqlite3.Connection, user_id: int) -> set[str]:
    return {r[0] for r in conn.execute("SELECT language_code FROM language_owners WHERE user_id=?",
                                       (user_id,))}


def message_approval_refusal(conn: sqlite3.Connection, user: CurrentUser,
                             msg: sqlite3.Row | dict) -> str | None:
    """None if `user` may approve `msg` now, else the reason they may not."""
    if msg["status"] != "submitted":
        return "Only a submitted message can be approved."
    failing = [c for c in json.loads(msg["checks_json"]) if c.get("severity") == "error"]
    if failing:
        return "The message has failing checks: " + "; ".join(c["message"] for c in failing)
    if user.can(Perm.MESSAGES_APPROVE):
        return None
    if not user.can(Perm.MESSAGES_APPROVE_FIRST_CONTACT):
        return "You are not allowed to approve messages."
    if msg["kind"] != "first_contact":
        return "You can approve first-contact messages only. This one needs the System Owner."
    if msg["channel"] != "email":
        return "You can approve first-contact emails only. WhatsApp and LinkedIn need the System Owner."
    if msg["language_code"] not in owned_languages(conn, user.id):
        return ("You can approve messages only in your own languages "
                f"({', '.join(sorted(owned_languages(conn, user.id))) or 'none assigned'}).")
    if msg["has_commercial_terms"] or msg["quote_id"]:
        return "This message mentions prices or commercial terms, so the System Owner must approve it."
    return None


def quote_approval_refusal(user: CurrentUser, quote: sqlite3.Row | dict,
                           pending_discounts: int) -> str | None:
    if quote["status"] != "submitted":
        return "Only a submitted quotation can be approved."
    if pending_discounts:
        return f"{pending_discounts} discount request(s) are not approved yet."
    if not user.can(Perm.QUOTES_APPROVE):
        return "Only the System Owner (or VP) can issue quotations."
    return None
