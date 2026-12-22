"""Ocean Air B2B platform: web interface.

Run with:  streamlit run ui/streamlit_app.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd  # installed with streamlit
import streamlit as st

from app import audit, auth, followups, outreach_control
from app.config import ConfigError, get_settings
from app.db import connect, migrate
from app.rbac import Perm
from app import today as today_mod
from ui import admin_page, catalogue_page, commercial_page, leads_page, outreach_page, theme, today_page
from ui.common import mail_provider, model, pretty_df

st.set_page_config(page_title="Ocean Air B2B", page_icon=theme.page_icon(), layout="wide")
theme.apply()


@st.cache_resource
def _prepare_database():
    """Runs once per server start: create or upgrade the schema, then keep sending due follow-ups."""
    s = get_settings()
    c = connect(s.database_path)
    migrate(c)
    c.close()
    followups.start_background(s, lambda uid: mail_provider(s, uid), model(s, "light"))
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
    _, middle, _ = st.columns([1, 1.15, 1])
    with middle:
        _login_forms()
        st.html('<div class="oa-login-foot">Ocean Air Travels · internal use only</div>')


def _login_forms() -> None:
    theme.login_brand(settings)
    with st.form("login"):
        email = st.text_input("Email", placeholder="name@company.com")
        password = st.text_input("Password", type="password")
        if st.form_submit_button("Log in", type="primary", icon=":material/login:", width="stretch"):
            try:
                st.session_state["sid"] = auth.login(conn, settings, email=email, password=password)
                st.rerun()
            except auth.AuthError as e:
                st.error(str(e))
    st.caption("Forgot your password? The System Owner sets a new one in *Users and access*.")


ROLES = ["sales_manager", "vp", "sales_agent", "viewer"]
ROLE_HELP = ("sales_agent: drafts and sends their own approved emails, cannot approve. "
             "sales_manager: also approves first-contact emails in their own language and discounts up to 15%.")
PASSWORD_HELP = "At least 12 characters, with upper case, lower case and a digit."


def users_and_access(user: auth.CurrentUser) -> None:
    theme.page_header("Users and access", "Accounts, roles and passwords. Everyone logs in with their email "
                      "and password. Only the System Owner sees this page.")
    if msg := st.session_state.pop("flash", None):
        st.success(msg, icon=":material/check_circle:")
    users = conn.execute(
        "SELECT id, email, full_name, job_title, role_code, is_active,"
        " CASE WHEN password_hash = '!' THEN 'no password yet' ELSE 'can log in' END"
        " AS login_status, created_at FROM users ORDER BY id").fetchall()
    st.dataframe(pretty_df(pd.DataFrame([dict(r) for r in users])), hide_index=True)
    others = [u for u in users if u["role_code"] != "owner"]

    with st.expander("Add a user"):
        with st.form("new_user", clear_on_submit=True):
            c1, c2 = st.columns(2)
            email = c1.text_input("Email (their username)")
            name = c2.text_input("Full name (email signature)")
            title = c1.text_input("Job title (email signature)", placeholder="B2B Partnerships")
            role = c2.selectbox("Role", ROLES, help=ROLE_HELP)
            pw1 = c1.text_input("Password", type="password", help=PASSWORD_HELP)
            pw2 = c2.text_input("Repeat password", type="password")
            if st.form_submit_button("Create user", type="primary", icon=":material/person_add:"):
                if pw1 != pw2:
                    st.error("Passwords do not match.")
                else:
                    try:
                        auth.create_user(conn, settings, user, email=email, full_name=name, role_code=role,
                                         password=pw1, job_title=title)
                    except Exception as e:  # show validation errors to the owner
                        st.error(str(e))
                    else:
                        st.session_state["flash"] = (f"User created: {email.strip()}. They log in with this "
                                                     "email and the password you set.")
                        st.rerun()

    with st.expander("Edit a user (name and job title in the email signature, role)"):
        target = st.selectbox("User", [u["email"] for u in users], key="edit_user")
        row = next(u for u in users if u["email"] == target)
        with st.form("edit_user_form"):
            name = st.text_input("Full name", value=row["full_name"])
            title = st.text_input("Job title", value=row["job_title"] or "")
            role = None if row["role_code"] == "owner" else st.selectbox(
                "Role", ROLES, index=ROLES.index(row["role_code"]) if row["role_code"] in ROLES else 0,
                help=ROLE_HELP)
            st.caption("Emails are signed: name · job title · OceanAir Travels · Dubai, UAE.")
            if st.form_submit_button("Save", type="primary", icon=":material/save:"):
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
        with st.expander("Set a new password (first password or forgotten one)"):
            st.caption("The user is logged out everywhere and a lock-out after wrong passwords is cleared. "
                       "Your own password: python -m app.cli reset-owner-password")
            with st.form("set_password", clear_on_submit=True):
                target = st.selectbox("User", [u["email"] for u in others], key="pw_user")
                pw1 = st.text_input("New password", type="password", help=PASSWORD_HELP)
                pw2 = st.text_input("Repeat new password", type="password")
                if st.form_submit_button("Set password", type="primary", icon=":material/key:"):
                    if pw1 != pw2:
                        st.error("Passwords do not match.")
                    else:
                        uid = next(u["id"] for u in others if u["email"] == target)
                        try:
                            auth.set_password(conn, settings, user, uid, pw1)
                        except Exception as e:  # show validation errors to the owner
                            st.error(str(e))
                        else:
                            st.session_state["flash"] = f"New password set for {target}."
                            st.rerun()

        with st.expander("Activate or deactivate a user"):
            target = st.selectbox("User", [u["email"] for u in others], key="act_user")
            row = next(u for u in others if u["email"] == target)
            if row["is_active"]:
                if st.button("Deactivate now (logs them out immediately)", key=theme.DANGER + "deactivate",
                             icon=":material/block:"):
                    auth.set_active(conn, settings, user, row["id"], False)
                    st.rerun()
            elif st.button("Reactivate", type="primary", icon=":material/restart_alt:"):
                auth.set_active(conn, settings, user, row["id"], True)
                st.rerun()


def audit_page() -> None:
    theme.page_header("Audit log", "The latest 500 recorded actions: who did what, and when (UTC).")
    rows = audit.recent(conn, 500)
    st.dataframe(pretty_df(pd.DataFrame([dict(r) for r in rows]), values=False), hide_index=True)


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
    allowed = [(label, render) for label, perm, render in PAGES if perm is None or user.can(perm)]
    labels = [p[0] for p in allowed]
    st.session_state["_oa_pages"] = labels           # lets "Open <page>" buttons check the user's menu
    if st.session_state.get(theme.NAV_KEY) not in labels:
        st.session_state.pop(theme.NAV_KEY, None)
    theme.sidebar_brand()
    theme.nav_css(labels, {"Today": _today_count(user)})
    with st.sidebar:
        if outreach_control.status(conn):
            st.error("All outreach is stopped (see Today).", icon=":material/pan_tool:")
        label = st.radio("Go to", labels, key=theme.NAV_KEY, label_visibility="collapsed", width="stretch")
        theme.user_card(user, settings)
        if st.button("Log out", icon=":material/logout:", width="stretch"):
            auth.logout(conn, settings, st.session_state.pop("sid"))
            st.rerun()
    dict(allowed)[label](user)


def _today_count(user: auth.CurrentUser) -> int:
    """How many things wait for this user (the number on Today in the menu). Never blocks the page."""
    try:
        return today_mod.total(today_mod.build(conn, user))
    except Exception:  # a count is a convenience; the Today page shows any real problem
        return 0


main()
