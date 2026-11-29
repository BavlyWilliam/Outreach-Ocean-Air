"""Command-line administration for the System Owner.

Usage (from the project folder, with the virtual environment active):
    python -m app.cli new-secret                      random value for TOKEN_PEPPER
    python -m app.cli init-db                         create or upgrade the database
    python -m app.cli create-owner                    you, once
    python -m app.cli create-user                     new user + one-time invitation code
    python -m app.cli new-code --email X              new code (activation or password reset)
    python -m app.cli list-codes
    python -m app.cli revoke-code ID                  cancel an unused code
    python -m app.cli deactivate --email X            remove a user's access immediately
    python -m app.cli reset-owner-password            if you forget your own password
    python -m app.cli audit
Everything except new-secret, init-db, create-owner and reset-owner-password
asks for the owner's email and password.
Passwords are hidden while you type: nothing appears on screen. Type, then Enter.
"""
from __future__ import annotations

import argparse
import getpass
import sys

from . import audit, auth, security
from .config import ConfigError, get_settings
from .db import connect, migrate


def _conn():
    s = get_settings()
    c = connect(s.database_path)
    migrate(c)
    return s, c


def _owner(s, c):
    email = input("Owner email: ")
    pw = getpass.getpass("Owner password (hidden while typing): ")
    return auth.verify_owner_password(c, s, email, pw)


def _new_password() -> str:
    print(f"Choose a password: at least {security.MIN_PASSWORD_LENGTH} characters with upper case,"
          " lower case and a digit.\nNothing appears on screen while you type. Press Enter when done.")
    while True:
        pw = getpass.getpass("New password: ")
        if pw != getpass.getpass("Repeat password: "):
            print("Passwords do not match. Try again.")
            continue
        try:
            security.check_password_strength(pw)
            return pw
        except ValueError as e:
            print(e)


def _show_code(email: str, t: auth.IssuedToken) -> None:
    kind = "INVITATION" if t.purpose == "activation" else "PASSWORD-RESET"
    print(f"\n{kind} CODE for {email} (shown once, works once):\n\n    {t.plaintext}\n")
    print(f"Valid until {t.expires_at} UTC. Send it privately. They open the app, choose")
    print("'First time or reset password', and enter their email, this code and a new password.\n")


def _user_id(c, email: str) -> int:
    row = c.execute("SELECT id FROM users WHERE email=?", (email.strip(),)).fetchone()
    if not row:
        raise ValueError("No user with that email.")
    return row["id"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("new-secret")
    sub.add_parser("init-db")
    sub.add_parser("create-owner")
    sub.add_parser("create-user")
    nc = sub.add_parser("new-code")
    nc.add_argument("--email", required=True)
    nc.add_argument("--days", type=int, default=None)
    sub.add_parser("list-codes")
    rv = sub.add_parser("revoke-code")
    rv.add_argument("code_id", type=int)
    de = sub.add_parser("deactivate")
    de.add_argument("--email", required=True)
    sub.add_parser("reset-owner-password")
    au = sub.add_parser("audit")
    au.add_argument("--limit", type=int, default=50)
    a = p.parse_args(argv)

    if a.cmd == "new-secret":
        print(security.new_secret())
        return 0
    try:
        s, c = _conn()
    except ConfigError as e:
        print(f"Configuration problem: {e}", file=sys.stderr)
        return 2

    try:
        if a.cmd == "init-db":
            print(f"Database ready: {s.database_path} (environment: {s.app_env})")
        elif a.cmd == "create-owner":
            u = auth.create_owner(c, s, email=input("Your email: "),
                                  full_name=input("Your full name: "), password=_new_password())
            print(f"Owner created: {u.email}. Log in to the app with this email and password.")
        elif a.cmd == "create-user":
            owner = _owner(s, c)
            roles = [r["code"] for r in c.execute("SELECT code FROM roles WHERE code!='owner'")]
            email = input("New user's email: ")
            name = input("Full name: ")
            role = input(f"Role {roles}: ").strip()
            _, t = auth.create_user(c, s, owner, email=email, full_name=name, role_code=role)
            _show_code(email, t)
        elif a.cmd == "new-code":
            owner = _owner(s, c)
            _show_code(a.email, auth.issue_token(c, s, owner, user_id=_user_id(c, a.email),
                                                 ttl_days=a.days))
        elif a.cmd == "list-codes":
            owner = _owner(s, c)
            for t in auth.list_tokens(c, owner):
                state = ("used" if t["used_at"] else "revoked" if t["revoked_at"] else "unused")
                print(f"{t['id']:>4}  {t['email']:<32} {t['purpose']:<15} {t['token_prefix']}…"
                      f"  {state:<8} expires {t['expires_at']}")
        elif a.cmd == "revoke-code":
            auth.revoke_token(c, s, _owner(s, c), a.code_id)
            print(f"Code {a.code_id} cancelled.")
        elif a.cmd == "deactivate":
            owner = _owner(s, c)
            auth.set_active(c, s, owner, _user_id(c, a.email), False)
            print(f"{a.email} deactivated. Their sessions have ended.")
        elif a.cmd == "reset-owner-password":
            auth.owner_reset_password(c, s, email=input("Owner email: "),
                                      new_password=_new_password())
            print("Owner password changed.")
        elif a.cmd == "audit":
            owner = _owner(s, c)
            for r in audit.recent(c, a.limit):
                print(f"{r['occurred_at']}  {r['actor_email'] or '-':<30} {r['action']:<26}"
                      f" {r['entity_type'] or ''}:{r['entity_id'] or ''}  {r['details_json']}")
    except (auth.AuthError, PermissionError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
