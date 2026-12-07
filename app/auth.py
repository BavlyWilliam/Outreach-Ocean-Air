"""Users, one-time invitation codes, and login sessions.

How access works:
  * The System Owner sets their own password once (create-owner) and logs in
    with email + password.
  * The owner creates a user and the system issues a one-time invitation code.
    The owner never sets or sees anyone else's password.
  * The new user enters email + invitation code + a password of their choice.
    The code is then used up. From then on they log in with email + password.
  * Forgotten password: the owner issues a password-reset code, which works
    the same way and ends the user's open sessions.
  * Removing access: deactivate the user. Their sessions end immediately.
Every outcome is written to the audit log.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Literal

from . import audit, security
from .config import Settings
from .db import transaction, utcnow
from .rbac import Perm, PermissionDenied, role_permissions

MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15
UNUSABLE_PASSWORD = "!"  # stored until the user activates; never matches any password
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
GENERIC_LOGIN_ERROR = "Login failed. Check your email and password."
GENERIC_CODE_ERROR = "That code is not valid for this email. It may be used, revoked or expired."

Purpose = Literal["activation", "password_reset"]


class AuthError(Exception):
    """Login or session failure. The message is safe to show to the user."""


@dataclass(frozen=True)
class CurrentUser:
    id: int
    email: str
    full_name: str
    role_code: str
    permissions: frozenset[Perm] = field(default_factory=frozenset)

    def can(self, perm: Perm) -> bool:
        return perm in self.permissions

    def require(self, perm: Perm) -> None:
        if not self.can(perm):
            raise PermissionDenied(f"{self.email} lacks permission {perm.value}")


@dataclass(frozen=True)
class IssuedToken:
    token_id: int
    plaintext: str          # shown once to the owner; only its hash is stored
    expires_at: str
    purpose: str


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _validate_email(email: str) -> str:
    email = email.strip()
    if not _EMAIL_RE.match(email):
        raise ValueError(f"Not a valid email address: {email!r}")
    return email


def _load_user(conn: sqlite3.Connection, user_id: int) -> CurrentUser:
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return CurrentUser(id=row["id"], email=row["email"], full_name=row["full_name"],
                       role_code=row["role_code"], permissions=role_permissions(row["role_code"]))


def _new_session(conn: sqlite3.Connection, settings: Settings, user_id: int) -> str:
    session_id = security.new_session_id()
    now = _now()
    conn.execute(
        "INSERT INTO sessions (session_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
        (security.keyed_hash(session_id, settings.token_pepper), user_id, _iso(now),
         _iso(now + timedelta(minutes=settings.session_ttl_minutes))))
    return session_id


def _end_sessions(conn: sqlite3.Connection, user_id: int) -> None:
    conn.execute("UPDATE sessions SET revoked_at=? WHERE user_id=? AND revoked_at IS NULL",
                 (utcnow(), user_id))


def _register_failure(conn: sqlite3.Connection, settings: Settings, user, action: str,
                      details: dict) -> None:
    if user:
        count = user["failed_login_count"] + 1
        locked = (_iso(_now() + timedelta(minutes=LOCKOUT_MINUTES))
                  if count >= MAX_FAILED_LOGINS else None)
        conn.execute("UPDATE users SET failed_login_count=?, locked_until=? WHERE id=?",
                     (0 if locked else count, locked, user["id"]))
    audit.log(conn, action, actor_user_id=user["id"] if user else None,
              environment=settings.app_env, details=details)


def _is_locked(user) -> bool:
    return bool(user and user["locked_until"] and user["locked_until"] > _iso(_now()))


# --------------------------------------------------------------------------- users

def create_owner(conn: sqlite3.Connection, settings: Settings, *, email: str,
                 full_name: str, password: str) -> CurrentUser:
    """One-time bootstrap of the System Owner. Refuses if an owner exists."""
    email = _validate_email(email)
    security.check_password_strength(password)
    with transaction(conn):
        if conn.execute("SELECT 1 FROM users WHERE role_code='owner'").fetchone():
            raise PermissionDenied("An owner already exists.")
        now = utcnow()
        uid = conn.execute(
            "INSERT INTO users (email, full_name, role_code, password_hash, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?)",
            (email, full_name.strip(), "owner", security.hash_password(password), now, now),
        ).lastrowid
        audit.log(conn, "user.owner_created", actor_user_id=uid, environment=settings.app_env,
                  entity_type="user", entity_id=uid, details={"email": email})
    return _load_user(conn, uid)


def create_user(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, *,
                email: str, full_name: str, role_code: str,
                ttl_days: int | None = None) -> tuple[int, IssuedToken]:
    """Create a user and their one-time activation code. Owner only."""
    actor.require(Perm.USERS_MANAGE)
    if role_code == "owner":
        raise PermissionDenied("The owner role cannot be assigned.")
    email = _validate_email(email)
    with transaction(conn):
        if not conn.execute("SELECT 1 FROM roles WHERE code=?", (role_code,)).fetchone():
            raise ValueError(f"Unknown role: {role_code}")
        now = utcnow()
        uid = conn.execute(
            "INSERT INTO users (email, full_name, role_code, password_hash, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?)",
            (email, full_name.strip(), role_code, UNUSABLE_PASSWORD, now, now),
        ).lastrowid
        audit.log(conn, "user.created", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="user", entity_id=uid, details={"email": email, "role": role_code})
    return uid, issue_token(conn, settings, actor, user_id=uid, purpose="activation",
                            ttl_days=ttl_days)


def change_role(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                user_id: int, role_code: str) -> None:
    actor.require(Perm.USERS_MANAGE)
    if user_id == actor.id:
        raise PermissionDenied("You cannot change your own role.")
    if role_code == "owner":
        raise PermissionDenied("The owner role cannot be assigned.")
    with transaction(conn):
        old = conn.execute("SELECT role_code FROM users WHERE id=?", (user_id,)).fetchone()
        if not old:
            raise ValueError("No such user.")
        conn.execute("UPDATE users SET role_code=?, updated_at=? WHERE id=?",
                     (role_code, utcnow(), user_id))
        audit.log(conn, "user.role_changed", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="user", entity_id=user_id,
                  details={"from": old["role_code"], "to": role_code})


def update_profile(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                   user_id: int, *, full_name: str, job_title: str) -> None:
    """Name and job title: they appear in the signature of every email the user
    places in Gmail. Owner only (the owner may also edit their own)."""
    actor.require(Perm.USERS_MANAGE)
    full_name, job_title = full_name.strip(), job_title.strip()
    if len(full_name) < 2:
        raise ValueError("Enter the full name as it should appear in the email signature.")
    with transaction(conn):
        old = conn.execute("SELECT full_name, job_title FROM users WHERE id=?", (user_id,)).fetchone()
        if not old:
            raise ValueError("No such user.")
        conn.execute("UPDATE users SET full_name=?, job_title=?, updated_at=? WHERE id=?",
                     (full_name, job_title, utcnow(), user_id))
        audit.log(conn, "user.profile_changed", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="user", entity_id=user_id,
                  details={"from": [old["full_name"], old["job_title"]], "to": [full_name, job_title]})


def set_active(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
               user_id: int, active: bool) -> None:
    """Deactivating removes access immediately: open sessions end now."""
    actor.require(Perm.USERS_MANAGE)
    if user_id == actor.id:
        raise PermissionDenied("You cannot deactivate yourself.")
    with transaction(conn):
        conn.execute("UPDATE users SET is_active=?, updated_at=? WHERE id=?",
                     (1 if active else 0, utcnow(), user_id))
        if not active:
            _end_sessions(conn, user_id)
        audit.log(conn, "user.activated" if active else "user.deactivated",
                  actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="user", entity_id=user_id)


def owner_reset_password(conn: sqlite3.Connection, settings: Settings, *, email: str,
                         new_password: str) -> None:
    """Command-line recovery for the owner. Requires access to the server itself
    (the database and .env), which is the owner's authority."""
    security.check_password_strength(new_password)
    with transaction(conn):
        row = conn.execute("SELECT id FROM users WHERE email=? AND role_code='owner'",
                           (email.strip(),)).fetchone()
        if not row:
            raise AuthError("No owner with that email.")
        conn.execute("UPDATE users SET password_hash=?, failed_login_count=0, locked_until=NULL,"
                     " updated_at=? WHERE id=?",
                     (security.hash_password(new_password), utcnow(), row["id"]))
        _end_sessions(conn, row["id"])
        audit.log(conn, "auth.owner_password_reset_cli", actor_user_id=row["id"],
                  environment=settings.app_env, entity_type="user", entity_id=row["id"])


def verify_owner_password(conn: sqlite3.Connection, settings: Settings, email: str,
                          password: str) -> CurrentUser:
    """Used by the command line for owner-only commands."""
    row = conn.execute("SELECT * FROM users WHERE email=? AND role_code='owner' AND is_active=1",
                       (email.strip(),)).fetchone()
    if not row or _is_locked(row) or not security.verify_password(password, row["password_hash"]):
        with transaction(conn):
            _register_failure(conn, settings, row, "auth.cli_owner_failed", {"email": email})
        raise AuthError("Owner email or password is wrong (or the account is locked).")
    return _load_user(conn, row["id"])


# --------------------------------------------------------------------------- invitation codes

def issue_token(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser, *,
                user_id: int, purpose: Purpose | None = None, ttl_days: int | None = None,
                label: str = "") -> IssuedToken:
    """Issue a one-time code. Owner only. Any older unused code for the user is revoked."""
    actor.require(Perm.USERS_MANAGE)
    ttl_days = ttl_days or settings.token_default_ttl_days
    if not 1 <= ttl_days <= 30:
        raise ValueError("A code must expire within 1 to 30 days.")
    with transaction(conn):
        user = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not user:
            raise ValueError("No such user.")
        if user["role_code"] == "owner":
            raise PermissionDenied("The owner signs in with a password, not a code.")
        if purpose is None:
            purpose = "activation" if user["password_hash"] == UNUSABLE_PASSWORD else "password_reset"
        now = _now()
        conn.execute("UPDATE access_tokens SET revoked_at=?, revoked_by=? WHERE user_id=?"
                     " AND used_at IS NULL AND revoked_at IS NULL", (_iso(now), actor.id, user_id))
        plaintext = security.new_token()
        expires = _iso(now + timedelta(days=ttl_days))
        tid = conn.execute(
            "INSERT INTO access_tokens (user_id, token_hash, token_prefix, scopes_json, label,"
            " created_at, created_by, expires_at, purpose) VALUES (?,?,?,?,?,?,?,?,?)",
            (user_id, security.keyed_hash(plaintext, settings.token_pepper), plaintext[:7],
             "[]", label, _iso(now), actor.id, expires, purpose),
        ).lastrowid
        audit.log(conn, "token.issued", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="access_token", entity_id=tid,
                  details={"user_id": user_id, "purpose": purpose, "expires_at": expires})
    return IssuedToken(tid, plaintext, expires, purpose)


def revoke_token(conn: sqlite3.Connection, settings: Settings, actor: CurrentUser,
                 token_id: int) -> None:
    """Cancel an unused code. To remove a user's access, deactivate the user."""
    actor.require(Perm.USERS_MANAGE)
    with transaction(conn):
        cur = conn.execute("UPDATE access_tokens SET revoked_at=?, revoked_by=? WHERE id=?"
                           " AND revoked_at IS NULL AND used_at IS NULL",
                           (utcnow(), actor.id, token_id))
        if cur.rowcount == 0:
            raise ValueError("Code not found, already used, or already revoked.")
        audit.log(conn, "token.revoked", actor_user_id=actor.id, environment=settings.app_env,
                  entity_type="access_token", entity_id=token_id)


def list_tokens(conn: sqlite3.Connection, actor: CurrentUser) -> list[sqlite3.Row]:
    actor.require(Perm.USERS_MANAGE)
    return conn.execute(
        "SELECT t.id, u.email, t.purpose, t.token_prefix, t.created_at, t.expires_at,"
        " t.used_at, t.revoked_at FROM access_tokens t JOIN users u ON u.id = t.user_id"
        " ORDER BY t.id DESC").fetchall()


def redeem_token(conn: sqlite3.Connection, settings: Settings, *, email: str, code: str,
                 new_password: str) -> str:
    """Use a one-time code to set a password. Logs the user in; returns a session id."""
    security.check_password_strength(new_password)
    now = _iso(_now())
    with transaction(conn):
        user = conn.execute("SELECT * FROM users WHERE email=?", (email.strip(),)).fetchone()
        tok = conn.execute("SELECT * FROM access_tokens WHERE token_hash=?",
                           (security.keyed_hash(security.normalise_token(code),
                                                settings.token_pepper),)).fetchone()
        reason = None
        if not user or not user["is_active"]:
            reason = "unknown_or_inactive_user"
        elif _is_locked(user):
            reason = "locked"
        elif not tok or tok["user_id"] != user["id"]:
            reason = "bad_code"
        elif tok["used_at"]:
            reason = "code_already_used"
        elif tok["revoked_at"]:
            reason = "code_revoked"
        elif tok["expires_at"] <= now:
            reason = "code_expired"
        if reason:
            _register_failure(conn, settings, user, "auth.code_failed",
                              {"email": email, "reason": reason})
        else:
            conn.execute("UPDATE access_tokens SET used_at=?, last_used_at=? WHERE id=?",
                         (now, now, tok["id"]))
            conn.execute("UPDATE users SET password_hash=?, failed_login_count=0,"
                         " locked_until=NULL, updated_at=? WHERE id=?",
                         (security.hash_password(new_password), now, user["id"]))
            _end_sessions(conn, user["id"])
            audit.log(conn, f"auth.{tok['purpose']}", actor_user_id=user["id"],
                      environment=settings.app_env, entity_type="access_token",
                      entity_id=tok["id"])
            return _new_session(conn, settings, user["id"])
    raise AuthError(GENERIC_CODE_ERROR)


# --------------------------------------------------------------------------- login / sessions

def login(conn: sqlite3.Connection, settings: Settings, *, email: str, password: str) -> str:
    """Email + password. Returns a new session id (stored only as a hash)."""
    with transaction(conn):
        user = conn.execute("SELECT * FROM users WHERE email=?", (email.strip(),)).fetchone()
        reason = None
        if not user or not user["is_active"]:
            reason = "unknown_or_inactive_user"
        elif _is_locked(user):
            reason = "locked"
        elif not security.verify_password(password, user["password_hash"]):
            reason = "bad_password"
        if reason:
            _register_failure(conn, settings, user, "auth.login_failed",
                              {"email": email, "reason": reason})
        else:
            conn.execute("UPDATE users SET failed_login_count=0, locked_until=NULL WHERE id=?",
                         (user["id"],))
            audit.log(conn, "auth.login", actor_user_id=user["id"], environment=settings.app_env)
            return _new_session(conn, settings, user["id"])
    raise AuthError(GENERIC_LOGIN_ERROR)


def current_user(conn: sqlite3.Connection, settings: Settings, session_id: str) -> CurrentUser:
    """Resolve a session to a user, re-checking the user and expiry every time."""
    row = conn.execute(
        "SELECT s.*, u.is_active FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.session_hash=?",
        (security.keyed_hash(session_id, settings.token_pepper),)).fetchone()
    if not row or row["revoked_at"] or row["expires_at"] <= _iso(_now()) or not row["is_active"]:
        raise AuthError("Your session has ended. Please log in again.")
    return _load_user(conn, row["user_id"])


def logout(conn: sqlite3.Connection, settings: Settings, session_id: str) -> None:
    with transaction(conn):
        row = conn.execute("SELECT id, user_id FROM sessions WHERE session_hash=?",
                           (security.keyed_hash(session_id, settings.token_pepper),)).fetchone()
        if row:
            conn.execute("UPDATE sessions SET revoked_at=? WHERE id=?", (utcnow(), row["id"]))
            audit.log(conn, "auth.logout", actor_user_id=row["user_id"],
                      environment=settings.app_env)
