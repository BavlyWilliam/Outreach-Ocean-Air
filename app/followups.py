"""The one follow-up a company gets, sent by the app itself (owner decision 2026-12-22).

  * Its text is written together with the first email, shown under it, and approved with it by the same
    person in the same click. Nothing else is ever sent by itself.
  * It goes out FOLLOWUP_BUSINESS_DAYS (3) business days after the first email really went out, from the
    same seller's Gmail and in the same conversation. Never on a weekend or a public holiday.
  * Right before it goes, the app reads that seller's Gmail. If the company answered (in the conversation
    or in a new email), opted out, bounced, or the seller already wrote again by hand, it is cancelled.
    If Gmail cannot be read, it waits: silence is better than a wrong reminder.
  * A company that has not replied never gets a third email (messages.two_email_limit).

check() does one round. It runs every CHECK_EVERY seconds while the app is open (start_background), and as
`python -m app.cli followups` from a scheduled task. Two rounds at once cannot send the same follow-up
twice: each one is claimed in the database first.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime

from . import audit, inbox, messages, outreach_control
from .auth import CurrentUser, _load_user
from .business_days import ISO, is_business_day
from .config import Settings
from .db import connect, transaction, utcnow
from .leads import log_interaction
from .mail import MailError, MailProvider
from .rbac import Perm, PermissionDenied

FIRST_CHECK = 60            # seconds after the app starts
CHECK_EVERY = 30 * 60
THREAD_NAME = "ocean-air-follow-ups"
LAST_CHECK = "followups_last_check"      # app_flags: value 'ok' or 'problem', reason = what was said
# A company in one of these states is not reminded of a first email.
SETTLED = ("do_not_contact", "not_fit", "partner", "negotiating", "replied")


def planned(conn: sqlite3.Connection, actor: CurrentUser) -> list[sqlite3.Row]:
    """The follow-ups that will go out by themselves, soonest first."""
    actor.require(Perm.LEADS_VIEW)
    mine = " AND c.assigned_user_id=?" if actor.role_code == "sales_agent" else ""
    return conn.execute(
        "SELECT f.id, f.due_at, m.id AS message_id, m.company_id, c.name AS company, m.follow_up_body, m.sent_at, m.sent_to,"
        " m.sent_from, m.subject FROM follow_ups f JOIN messages m ON m.id=f.message_id JOIN companies c ON c.id=m.company_id"
        " WHERE f.status='scheduled'" + mine + " ORDER BY f.due_at, f.id", (actor.id,) if mine else ()).fetchall()


def cancel(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, follow_up_id: int) -> None:
    """A person decides that this company gets no reminder."""
    with transaction(conn):
        f = conn.execute("SELECT f.*, m.sent_by FROM follow_ups f JOIN messages m ON m.id=f.message_id WHERE f.id=?",
                         (follow_up_id,)).fetchone()
        if not f or f["status"] != "scheduled":
            raise ValueError("This follow-up is not waiting any more.")
        if not (actor.can(Perm.MESSAGES_APPROVE) or f["sent_by"] == actor.id):
            raise PermissionDenied("Only the System Owner or the seller it goes out from can stop a follow-up.")
        _cancel(conn, settings, f["id"], f"stopped by {actor.full_name}", actor.id)


def _cancel(conn: sqlite3.Connection, settings: Settings, follow_up_id: int, reason: str, actor_id: int | None) -> None:
    conn.execute("UPDATE follow_ups SET status='cancelled', cancel_reason=? WHERE id=? AND status='scheduled'",
                 (reason[:300], follow_up_id))
    audit.log(conn, "followup.cancelled", actor_user_id=actor_id, environment=settings.app_env,
              entity_type="follow_up", entity_id=follow_up_id, details={"reason": reason[:300]})


def last_check(conn: sqlite3.Connection) -> dict | None:
    """When the last round ran and what went wrong in it, or None before the first one."""
    row = conn.execute("SELECT value, reason, updated_at FROM app_flags WHERE key=?", (LAST_CHECK,)).fetchone()
    return {"at": row["updated_at"], "problem": row["reason"] if row["value"] == "problem" else None} if row else None


def check(conn: sqlite3.Connection, settings: Settings, provider_for, model=None, *, now: str | None = None,
          sleep=time.sleep) -> dict:
    """One round: learn from Gmail which first emails went out, then send the follow-ups that are due.
    Returns {"sent", "cancelled", "waiting": [{"company", "note"}], "problems": [str]}; never raises for one
    company. The outcome is kept for the screens (last_check)."""
    out: dict = {"sent": [], "cancelled": [], "waiting": [], "problems": []}
    try:
        if settings.followup_business_days:
            _round(conn, settings, provider_for, model, now or utcnow(), sleep, out)
    except Exception as e:  # noqa: BLE001 - said on screen, tried again in the next round
        out["problems"].append(str(e)[:300])
        raise
    finally:
        out["problems"] = list(dict.fromkeys(out["problems"]))
        with transaction(conn):
            conn.execute("INSERT INTO app_flags (key, value, reason, updated_by, updated_at) VALUES (?,?,?,NULL,?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value, reason=excluded.reason,"
                         " updated_by=NULL, updated_at=excluded.updated_at",
                         (LAST_CHECK, "problem" if out["problems"] else "ok", " ".join(out["problems"])[:1000], utcnow()))
    return out


def _round(conn, settings: Settings, provider_for, model, now: str, sleep, out: dict) -> None:
    boxes: dict = {}

    def box(uid: int) -> MailProvider:
        if uid not in boxes:
            try:
                boxes[uid] = provider_for(uid)
            except Exception as e:  # noqa: BLE001 - not connected, expired, network: said once
                name = conn.execute("SELECT full_name FROM users WHERE id=?", (uid,)).fetchone()["full_name"]
                boxes[uid] = MailError(f"{name}'s Gmail is not ready: {e}")
        if isinstance(boxes[uid], Exception):
            raise boxes[uid]
        return boxes[uid]

    # First emails sent by hand from Gmail Drafts: the days count from when that happened.
    for x in messages.sync_gmail_drafts(conn, settings, None, box, with_follow_up_only=True)["skipped"]:
        out["problems"].append(x["note"].removeprefix("Gmail: "))

    due = conn.execute("SELECT f.id, f.message_id, c.name AS company FROM follow_ups f JOIN messages m ON m.id=f.message_id"
                       " JOIN companies c ON c.id=m.company_id WHERE f.status='scheduled' AND f.due_at<=?"
                       " ORDER BY f.due_at, f.id", (now,)).fetchall()
    if not due:
        return
    paused = outreach_control.status(conn)
    hold = ("all outreach is stopped" if paused else
            None if is_business_day(datetime.strptime(now, ISO).date()) else "it is not a business day")
    for f in due:
        note = (lambda key, text="": out[key].append({"company": f["company"], "note": text}))
        if hold:
            note("waiting", hold)
            continue
        first = messages.get(conn, f["message_id"])
        try:
            provider = box(first["sent_by"])
            reason = _not_needed(conn, settings, first, provider, model)
            if reason:
                with transaction(conn):
                    _cancel(conn, settings, f["id"], reason, None)
                note("cancelled", reason)
                continue
            first = messages.get(conn, f["message_id"])
            refusal = messages._sending_refusal(conn, settings, {**dict(first), "gmail_draft_id": None})
            if refusal:                 # today's limit: tomorrow
                note("waiting", refusal)
                continue
        except (MailError, OSError) as e:
            note("waiting", "Gmail could not be read")
            out["problems"].append(str(e)[:300])
            continue
        if out["sent"]:
            sleep(settings.send_gap_seconds)
        try:
            mid = _claim(conn, settings, f["id"], first)
        except messages.MessageError as e:      # not the approved text: never sent, and the others still go
            with transaction(conn):
                _cancel(conn, settings, f["id"], str(e), None)
            note("cancelled", str(e))
            out["problems"].append(f"The follow-up to {f['company']} was stopped: {e}")
            continue
        if mid is None:                 # another round took it, or it was cancelled a moment ago
            continue
        try:
            messages.deliver(conn, settings, None, mid, lambda _uid: provider)
        except (ValueError, PermissionDenied) as e:
            # It stays approved in the Outbox for a person: a send that failed halfway is never repeated blindly.
            with transaction(conn):
                conn.execute("UPDATE messages SET send_error=coalesce(send_error, ?) WHERE id=?", (str(e)[:500], mid))
            out["problems"].append(f"The follow-up to {f['company']} did not go out (Outreach → Outbox, #{mid}): {e}")
            continue
        note("sent", f"to {messages.get(conn, mid)['sent_to']}")


def _claim(conn: sqlite3.Connection, settings: Settings, follow_up_id: int, first) -> int | None:
    """Take this follow-up for this round and make its approved message, or None if it is not free."""
    with transaction(conn):
        if conn.execute("UPDATE follow_ups SET status='drafted' WHERE id=? AND status='scheduled'",
                        (follow_up_id,)).rowcount != 1:
            return None
        mid = messages.approved_follow_up(conn, settings, first, _load_user(conn, first["sent_by"]))
        conn.execute("UPDATE follow_ups SET draft_message_id=? WHERE id=?", (mid, follow_up_id))
    return mid


def _settled(conn: sqlite3.Connection, first) -> str | None:
    status = conn.execute("SELECT status FROM companies WHERE id=?", (first["company_id"],)).fetchone()[0]
    if messages.has_replied(conn, first["company_id"]):
        return "they replied"
    return f"the company is marked {status.replace('_', ' ')}" if status in SETTLED else None


def _not_needed(conn: sqlite3.Connection, settings: Settings, first, provider: MailProvider, model) -> str | None:
    """Why this company must not get its follow-up, after looking in the seller's Gmail. None = send it.
    Raises MailError when Gmail cannot be read."""
    reason = _settled(conn, first)
    if reason:
        return reason
    if messages._seller_id(conn, first) != first["sent_by"]:
        return "the company now belongs to another seller, whose Gmail does not hold this conversation"
    ours = provider.address.lower()
    conversation = [i for i in provider.thread_messages(first["thread_id"]) if not i.is_draft] if first["thread_id"] else []
    incoming = [i for i in conversation if i.from_address.lower() != ours]
    again = next((i for i in conversation if i.from_address.lower() == ours and i.external_id != first["external_id"]), None)
    target = messages._written_to(conn, first) if settings.outbound_mode == "live" else None
    if target:      # in test mode nothing reached the company, so only the conversation says anything
        incoming += provider.find_received_from(target, first["sent_at"])
        latest = provider.find_sent_to(target)
        if latest and not latest.is_draft and latest.external_id != first["external_id"] and latest.sent_at >= first["sent_at"]:
            again = again or latest
    inbox.record_replies(conn, settings, model, incoming, first)
    reason = _settled(conn, first)
    if reason:
        return reason
    if again:
        with transaction(conn):
            log_interaction(conn, settings, None, company_id=first["company_id"], channel="email", direction="outbound",
                            subject=again.subject, body=again.body[:20000], contact_id=first["contact_id"],
                            language=first["language_code"], occurred_at=again.sent_at, external_id=again.external_id,
                            thread_id=again.thread_id, from_address=again.from_address,
                            meta={"to": again.to_address, "found_in_gmail": True}, in_transaction=True)
        return f"{provider.address} already wrote to them again on {again.sent_at[:10]}"
    # The Message-ID the partner really received, so the reminder shows under the first email in their mail too.
    sent = next((i for i in conversation if i.external_id == first["external_id"]), None)
    real_id = {k.lower(): v for k, v in sent.headers.items()}.get("message-id") if sent else None
    if real_id and real_id != first["rfc822_message_id"]:
        conn.execute("UPDATE messages SET rfc822_message_id=? WHERE id=?", (real_id, first["id"]))
    failing = [c["message"] for c in messages.check_message(
        conn, company_id=first["company_id"], contact_id=first["contact_id"], channel="email", kind="follow_up",
        language=first["language_code"], subject=f"Re: {first['subject']}", body=first["follow_up_body"],
        ai_generated=False) if c["severity"] == "error"]
    return failing[0] if failing else messages.two_email_limit(conn, first)


# ----------------------------------------------------------------- while the app is open

def start_background(settings: Settings, provider_for, model=None) -> bool:
    """Check every CHECK_EVERY seconds for as long as this process runs. Once per process; never in tests."""
    if (settings.app_env == "test" or not settings.followup_business_days
            or any(t.name == THREAD_NAME for t in threading.enumerate())):
        return False
    threading.Thread(target=_loop, args=(settings, provider_for, model), name=THREAD_NAME, daemon=True).start()
    return True


def _loop(settings: Settings, provider_for, model) -> None:
    time.sleep(FIRST_CHECK)
    while True:
        try:
            conn = connect(settings.database_path)
            try:
                check(conn, settings, provider_for, model)
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - check() has recorded it; the next round tries again
            print(f"Follow-ups: {e}")
        time.sleep(CHECK_EVERY)
