"""One "stop all outreach" switch.

While it is on, nothing new reaches a prospect from this app: no email is placed
in Gmail Drafts, nothing is sent, and no WhatsApp link is opened. Drafting,
approving and recording what already happened keep working, so nobody loses work.

Who may use it:
  * stop:   anyone who can send (messages.send) or manage settings. A brake
            should be easy to pull.
  * resume: the System Owner only (settings.manage).

Limits: emails already sitting in someone's Gmail Drafts are not removed. The
app cannot stop a person pressing Send in Gmail, so the banner tells them not to.

A second switch, "live sending" (owner only, off by default): while it is on, the
owner sees "Approve and send", which sends an email at once from the assigned
seller's mailbox. While it is off, approved emails only go to Gmail Drafts. The
stop switch above still wins: while outreach is stopped nothing is sent.
"""
from __future__ import annotations

import sqlite3

from . import audit
from .auth import CurrentUser
from .config import Settings
from .db import transaction, utcnow
from .rbac import Perm, PermissionDenied

FLAG = "outreach_paused"
LIVE_FLAG = "live_sending"


class OutreachPaused(ValueError):
    """Raised by every send path while outreach is stopped. Safe to show."""


def status(conn: sqlite3.Connection) -> dict | None:
    """None while outreach runs; otherwise who stopped it, when and why."""
    row = conn.execute("SELECT f.value, f.reason, f.updated_at, u.full_name FROM app_flags f"
                       " LEFT JOIN users u ON u.id=f.updated_by WHERE f.key=?", (FLAG,)).fetchone()
    if not row or row["value"] != "1":
        return None
    return {"reason": row["reason"], "since": row["updated_at"], "by": row["full_name"] or "?"}


def require_running(conn: sqlite3.Connection) -> None:
    st = status(conn)
    if st:
        raise OutreachPaused(f"All outreach is stopped (by {st['by']}, {st['since']}"
                             + (f": {st['reason']}" if st["reason"] else "")
                             + "). The System Owner can resume it in Settings.")


def _write_flag(conn: sqlite3.Connection, key: str, on: bool, reason: str, actor: CurrentUser) -> None:
    conn.execute("INSERT INTO app_flags (key, value, reason, updated_by, updated_at) VALUES (?,?,?,?,?)"
                 " ON CONFLICT(key) DO UPDATE SET value=excluded.value, reason=excluded.reason,"
                 " updated_by=excluded.updated_by, updated_at=excluded.updated_at",
                 (key, "1" if on else "0", reason.strip(), actor.id, utcnow()))


def _set(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, on: bool, reason: str) -> None:
    with transaction(conn):
        _write_flag(conn, FLAG, on, reason, actor)
        audit.log(conn, "outreach.stopped" if on else "outreach.resumed", actor_user_id=actor.id,
                  environment=settings.app_env, details={"reason": reason.strip()})


def stop(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, reason: str) -> None:
    if not (actor.can(Perm.MESSAGES_SEND) or actor.can(Perm.SETTINGS_MANAGE)):
        raise PermissionDenied("You cannot stop outreach.")
    if not reason.strip():
        raise ValueError("Say why outreach is stopped (shown to everyone).")
    _set(conn, settings, actor, True, reason)


def resume(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser) -> None:
    if not actor.can(Perm.SETTINGS_MANAGE):
        raise PermissionDenied("Only the System Owner can resume outreach.")
    _set(conn, settings, actor, False, "")


# --------------------------------------------------------------------------- live sending

class LiveSendingOff(ValueError):
    """Raised when the app is asked to send while live sending is switched off. Safe to show."""


def live_sending(conn: sqlite3.Connection) -> dict | None:
    """None while the app only places Gmail drafts; otherwise who switched sending on, and when."""
    row = conn.execute("SELECT f.value, f.updated_at, u.full_name FROM app_flags f"
                       " LEFT JOIN users u ON u.id=f.updated_by WHERE f.key=?", (LIVE_FLAG,)).fetchone()
    if not row or row["value"] != "1":
        return None
    return {"since": row["updated_at"], "by": row["full_name"] or "?"}


def require_live_sending(conn: sqlite3.Connection) -> None:
    if not live_sending(conn):
        raise LiveSendingOff("Live sending is off: approved emails go to Gmail Drafts only. "
                             "The System Owner can switch it on in Settings → Live sending.")


def set_live_sending(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, on: bool) -> None:
    """Owner only. Every change is in the audit log."""
    if not (actor.can(Perm.SETTINGS_MANAGE) and actor.can(Perm.MESSAGES_SEND_DIRECT)):
        raise PermissionDenied("Only the System Owner can switch live sending on or off.")
    with transaction(conn):
        _write_flag(conn, LIVE_FLAG, on, "", actor)
        audit.log(conn, "outreach.live_sending_on" if on else "outreach.live_sending_off",
                  actor_user_id=actor.id, environment=settings.app_env,
                  details={"outbound_mode": settings.outbound_mode})
