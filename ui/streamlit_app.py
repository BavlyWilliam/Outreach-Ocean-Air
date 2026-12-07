"""Ocean Air B2B platform: web interface.

Run with:  streamlit run ui/streamlit_app.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # installed with streamlit
import streamlit as st

from app import audit, auth, outreach_control
from app.config import ConfigError, get_settings
from app.db import connect, migrate
from app.rbac import Perm
from ui import admin_page, catalogue_page, commercial_page, leads_page, outreach_page, today_page

st.set_page_config(page_title="Ocean Air B2B", page_icon="🌍", layout="wide")


@st.cache_resource
def _prepare_database():
    """Runs once per server start: create or upgrade the schema."""
    s = get_settings()
    c = connect(s.database_path)
    migrate(c)
    c.close()
    return s


try:
    settings = _prepare_database()
    # SQLite connections belong to one thread, and Streamlit reruns the script
    # on different threads, so each run opens its own (cheap) connection.
    conn = connect(settings.database_path)
except ConfigError as e:
    st.error(f"Configuration problem: {e}")
    st.stop()


def _user() -> auth.CurrentUser | None:
    sid = st.session_state.get("sid")
    if not sid:
        return None
    try:
        return auth.current_user(conn, settings, sid)
    except auth.AuthError as e:
        st.session_state.pop("sid", None)
        st.warning(str(e))
        return None


def login_page() -> None:
    st.title("Ocean Air B2B")
    st.caption(f"Environment: {settings.app_env}")
    tab_login, tab_code = st.tabs(["Log in", "First time or reset password"])
    with tab_login:
        with st.form("login"):
            email = st.text_input("Email")
            password = st.text_input("Password", type="password")
            if st.form_submit_button("Log in"):
                try:
                    st.session_state["sid"] = auth.login(conn, settings, email=email,
                                                         password=password)
                    st.rerun()
                except auth.AuthError as e:
                    st.error(str(e))
    with tab_code:
        st.write("Use the one-time code you received from the System Owner to choose "
                 "your password. The code works once.")
        with st.form("redeem"):
            email = st.text_input("Email", key="r_email")
            code = st.text_input("One-time code", placeholder="OA-XXXX-XXXX-XXXX-XXXX-XXXX")
            pw1 = st.text_input("New password", type="password",
                                help="At least 12 characters, with upper case, lower case and a digit.")
            pw2 = st.text_input("Repeat new password", type="password")
            if st.form_submit_button("Set password and log in"):
                if pw1 != pw2:
                    st.error("Passwords do not match.")
                else:
                    try:
                        st.session_state["sid"] = auth.redeem_token(
                            conn, settings, email=email, code=code, new_password=pw1)
                        st.rerun()
                    except (auth.AuthError, ValueError) as e:
                        st.error(str(e))


def _remember_code(email: str, t: auth.IssuedToken) -> None:
    """Keep the new code on screen (top of the page) until the owner says it is copied.
    Only its fingerprint is stored, so once hidden it can't be shown again."""
    st.session_state["new_code"] = (email, t)
    st.rerun()


def _show_code(email: str, t: auth.IssuedToken) -> None:
    st.toast(f"One-time code for {email} is ready at the top of this page.")
    st.success(f"One-time code for {email}. Copy it now: once you hide it, it can't be shown again "
               f"(issue a new one instead). Valid until {t.expires_at} UTC.")
    st.code(t.plaintext)
    st.caption("The app does not email it. Send it privately. They open the app, choose 'First time or reset "
               "password', and enter their email, this code and a password of their choice.")
    if st.button("I've copied it, hide the code"):
        st.session_state.pop("new_code", None)
        st.rerun()


def users_and_access(user: auth.CurrentUser) -> None:
    st.header("Users and access")
    if msg := st.session_state.pop("flash", None):
        st.success(msg)
    if "new_code" in st.session_state:
        _show_code(*st.session_state["new_code"])
    users = conn.execute(
        "SELECT id, email, full_name, job_title, role_code, is_active,"
        " CASE WHEN password_hash = '!' THEN 'waiting for activation' ELSE 'active login' END"
        " AS login_status, created_at FROM users ORDER BY id").fetchall()
    st.dataframe(pd.DataFrame([dict(r) for r in users]), hide_index=True)
    others = [u for u in users if u["role_code"] != "owner"]

    with st.expander("Add a user"):
        with st.form("new_user", clear_on_submit=True):
            email = st.text_input("Email")
            name = st.text_input("Full name")
            role = st.selectbox("Role", ["sales_manager", "vp", "sales_agent", "viewer"])
            if st.form_submit_button("Create user and invitation code"):
                try:
                    _, t = auth.create_user(conn, settings, user, email=email, full_name=name,
                                            role_code=role)
                except Exception as e:  # show validation errors to the owner
                    st.error(str(e))
                else:
                    _remember_code(email, t)

    with st.expander("Edit a user (name and job title in the email signature, role)"):
        target = st.selectbox("User", [u["email"] for u in users], key="edit_user")
        row = next(u for u in users if u["email"] == target)
        with st.form("edit_user_form"):
            name = st.text_input("Full name", value=row["full_name"])
            title = st.text_input("Job title", value=row["job_title"] or "")
            roles = ["sales_manager", "vp", "sales_agent", "viewer"]
            role = None if row["role_code"] == "owner" else st.selectbox(
                "Role", roles, index=roles.index(row["role_code"]) if row["role_code"] in roles else 0,
                help="sales_agent: drafts and sends their own approved emails, cannot approve. "
                     "sales_manager: also approves first-contact emails in their own language and discounts up to 15%.")
            st.caption("Emails are signed: name · job title · OceanAir Travels · Dubai, UAE.")
            if st.form_submit_button("Save"):
                try:
                    auth.update_profile(conn, settings, user, row["id"], full_name=name, job_title=title)
                    if role and role != row["role_code"]:
                        auth.change_role(conn, settings, user, row["id"], role)
                except Exception as e:  # show validation errors to the owner
                    st.error(str(e))
                else:
                    st.session_state["flash"] = "Saved."
                    st.rerun()

    if others:
        with st.expander("New code (invitation or forgotten password)"):
            target = st.selectbox("User", [u["email"] for u in others if u["is_active"]],
                                  key="code_user")
            if st.button("Issue one-time code"):
                uid = next(u["id"] for u in others if u["email"] == target)
                _remember_code(target, auth.issue_token(conn, settings, user, user_id=uid))

        with st.expander("Activate or deactivate a user"):
            target = st.selectbox("User", [u["email"] for u in others], key="act_user")
            row = next(u for u in others if u["email"] == target)
            if row["is_active"]:
                if st.button("Deactivate now (logs them out immediately)"):
                    auth.set_active(conn, settings, user, row["id"], False)
                    st.rerun()
            elif st.button("Reactivate"):
                auth.set_active(conn, settings, user, row["id"], True)
                st.rerun()

    st.subheader("One-time codes")
    tokens = auth.list_tokens(conn, user)
    st.dataframe(pd.DataFrame([dict(t) for t in tokens]), hide_index=True)
    unused = [t["id"] for t in tokens if not t["used_at"] and not t["revoked_at"]]
    if unused:
        tid = st.selectbox("Unused code id", unused)
        if st.button("Cancel this code"):
            auth.revoke_token(conn, settings, user, int(tid))
            st.rerun()


def audit_page() -> None:
    st.header("Audit log")
    rows = audit.recent(conn, 500)
    st.dataframe(pd.DataFrame([dict(r) for r in rows]), hide_index=True)


PAGES = [
    # (label, permission needed, renderer)
    ("Today", None, lambda u: today_page.render(conn, settings, u)),
    ("Dashboard", None, lambda u: admin_page.dashboard(conn, settings, u)),
    ("Lead discovery", Perm.DISCOVERY_RUN, lambda u: leads_page.discovery_page(conn, settings, u)),
    ("Companies", Perm.LEADS_VIEW, lambda u: leads_page.companies_page(conn, settings, u)),
    ("Outreach", Perm.LEADS_VIEW, lambda u: outreach_page.render(conn, settings, u)),
    ("Deals and quotations", Perm.QUOTES_CREATE, lambda u: commercial_page.render(conn, settings, u)),
    ("Catalogue", Perm.CATALOGUE_VIEW, lambda u: catalogue_page.render(conn, settings, u)),
    ("Creative assets", Perm.CATALOGUE_VIEW, lambda u: admin_page.assets_page(conn, settings, u)),
    ("Sales analytics", Perm.REPORTS_VIEW, lambda u: admin_page.reports_page(conn, settings, u)),
    ("Settings", Perm.LEADS_VIEW, lambda u: admin_page.settings_page(conn, settings, u)),
    ("Users and access", Perm.USERS_MANAGE, lambda u: users_and_access(u)),
    ("Audit log", Perm.AUDIT_VIEW, lambda u: audit_page()),
]


def main() -> None:
    user = _user()
    if not user:
        login_page()
        return
    st.sidebar.write(f"**{user.full_name}**  \n{user.email}  \nRole: {user.role_code}")
    st.sidebar.caption(f"Environment: {settings.app_env} · sending: {settings.outbound_mode}")
    if outreach_control.status(conn):
        st.sidebar.error("All outreach is stopped (see Today).")
    allowed = [(label, render) for label, perm, render in PAGES if perm is None or user.can(perm)]
    label = st.sidebar.radio("Go to", [p[0] for p in allowed])
    if st.sidebar.button("Log out"):
        auth.logout(conn, settings, st.session_state.pop("sid"))
        st.rerun()
    dict(allowed)[label](user)


main()
