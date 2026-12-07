"""What needs me today: one list per user of the things waiting for them.

Read-only. Each item says where in the app to act. What a user sees follows the
same rules as the rest of the app: sales agents see their own companies only;
approvals and discounts appear only for people allowed to decide them; emails
to place in Gmail appear only for the seller whose mailbox they go out from.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

from . import outreach_control
from .approvals import message_approval_refusal
from .auth import CurrentUser
from .db import utcnow
from .mail import gmail_token_path
from .messages import sender_refusal
from .rbac import Perm

REPLY_DAYS = 14

# (key, title, where to act)
SECTIONS = (
    ("approve", "Waiting for your approval", "Outreach → Approval centre"),
    ("fix", "Your drafts sent back to you", "Outreach → My drafts"),
    ("to_gmail", "Approved emails to place in your Gmail", "Outreach → Outbox → Create Gmail draft"),
    ("in_gmail", "In your Gmail Drafts: send them, then confirm", "Outreach → Outbox → Check whether it was sent"),
    ("manual", "Approved WhatsApp / LinkedIn messages to send yourself", "Outreach → Outbox → I sent it"),
    ("replies", f"Replies in the last {REPLY_DAYS} days", "Companies → open the company (timeline)"),
    ("followups", "Follow-ups due", "Outreach → Follow-ups and inbox → Draft due follow-ups"),
    ("discounts", "Discount requests waiting for your decision", "Deals and quotations"),
    ("unfinished", "Your drafts not submitted yet", "Outreach → My drafts → Submit"),
    ("qualified", "Qualified companies nobody has written to yet", "Companies → open → Draft outreach"),
)


def _mine(actor: CurrentUser, alias: str = "c") -> tuple[str, list]:
    """Owner and managers see everyone's; a sales agent sees their own companies."""
    if actor.role_code == "sales_agent" or not actor.can(Perm.MESSAGES_APPROVE):
        return f" AND {alias}.assigned_user_id = ?", [actor.id]
    return "", []


def build(conn: sqlite3.Connection, actor: CurrentUser, now: str | None = None) -> dict:
    now = now or utcnow()
    out: dict = {key: [] for key, _, _ in SECTIONS}
    mine, args = _mine(actor)

    rows = conn.execute("SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
                        " WHERE m.status='submitted' ORDER BY m.submitted_at").fetchall()
    out["approve"] = [{"id": r["id"], "company": r["company"], "kind": r["kind"], "language": r["language_code"],
                       "channel": r["channel"], "submitted": r["submitted_at"]}
                      for r in rows if message_approval_refusal(conn, actor, r) is None]

    out["fix"] = [dict(r) for r in conn.execute(
        "SELECT m.id, c.name AS company, m.status, m.language_code AS language, m.updated_at AS updated"
        " FROM messages m JOIN companies c ON c.id=m.company_id WHERE m.created_by=?"
        " AND m.status IN ('changes_requested','rejected') ORDER BY m.updated_at DESC", (actor.id,))]
    out["unfinished"] = [dict(r) for r in conn.execute(
        "SELECT m.id, c.name AS company, m.channel, m.language_code AS language, m.updated_at AS updated"
        " FROM messages m JOIN companies c ON c.id=m.company_id WHERE m.created_by=? AND m.status='draft'"
        " ORDER BY m.updated_at DESC", (actor.id,))]

    if actor.can(Perm.MESSAGES_SEND):
        approved = conn.execute(
            "SELECT m.*, c.name AS company FROM messages m JOIN companies c ON c.id=m.company_id"
            " WHERE m.status='approved'" + mine + " ORDER BY m.approved_at", args).fetchall()
        for m in approved:
            if sender_refusal(conn, actor, m):
                continue  # goes out from another seller's mailbox
            row = {"id": m["id"], "company": m["company"], "language": m["language_code"],
                   "approved": m["approved_at"]}
            if m["channel"] != "email":
                out["manual"].append({**row, "channel": m["channel"]})
            elif not m["gmail_draft_id"]:
                out["to_gmail"].append(row)
            elif m["gmail_owner_user_id"] == actor.id:
                out["in_gmail"].append(row)

    since = (datetime.now(timezone.utc) - timedelta(days=REPLY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out["replies"] = [dict(r) for r in conn.execute(
        "SELECT i.company_id, c.name AS company, i.from_address AS sender, i.subject, i.classification,"
        " i.occurred_at AS received FROM interactions i JOIN companies c ON c.id=i.company_id"
        " WHERE i.direction='inbound' AND i.occurred_at>=?"
        " AND coalesce(i.classification,'') NOT IN ('out_of_office','bounce','unsubscribe')" + mine
        + " ORDER BY i.occurred_at DESC", (since, *args))]

    out["followups"] = [dict(r) for r in conn.execute(
        "SELECT f.message_id AS first_message, c.name AS company, f.step, f.due_at AS due FROM follow_ups f"
        " JOIN messages m ON m.id=f.message_id JOIN companies c ON c.id=m.company_id"
        " WHERE f.status='scheduled' AND f.due_at<=?" + mine + " ORDER BY f.due_at", (now, *args))]

    levels = [lvl for lvl, perm in (("standard", Perm.DISCOUNT_APPROVE_STANDARD), ("high", Perm.DISCOUNT_APPROVE_HIGH))
              if actor.can(perm)]
    if levels:
        out["discounts"] = [dict(r) for r in conn.execute(
            "SELECT d.id, c.name AS company, d.discount_bp/100.0 AS discount_pct, d.currency,"
            " d.required_level AS level, d.requested_at AS requested FROM discount_requests d"
            " JOIN companies c ON c.id=d.company_id WHERE d.status='pending' AND d.requested_by != ?"
            f" AND d.required_level IN ({','.join('?' * len(levels))}) ORDER BY d.requested_at",
            (actor.id, *levels))]

    out["qualified"] = [dict(r) for r in conn.execute(
        "SELECT c.id, c.name AS company, c.preferred_language AS language, c.score FROM companies c"
        " WHERE c.status='qualified' AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.company_id=c.id"
        " AND m.status != 'cancelled')" + mine + " ORDER BY c.score DESC LIMIT 10", args)]

    out["paused"] = outreach_control.status(conn)
    out["gmail_connected"] = gmail_token_path(actor.id).exists()
    return out


def total(items: dict) -> int:
    return sum(len(items[k]) for k, _, _ in SECTIONS)
